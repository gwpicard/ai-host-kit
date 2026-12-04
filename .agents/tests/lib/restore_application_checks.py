"""Check orchestration without Docker. --real exercises the actual saved app against isolated PostgreSQL and S3."""

import argparse
import base64
import gzip
import hashlib
import io
import re
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tarfile
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
skills = Path(os.environ.get("HOST_KIT_TEST_SKILLS", ROOT / ".agents/skills"))
sys.path.insert(0, str(skills / "change-live/scripts"))
import restore_app as app
import restore_drill as drill
import restore_reader as reader


def streamed_build(folder):
    repo = folder / "source"
    repo.mkdir()
    (repo / "src").mkdir()
    (repo / "hosting").mkdir()
    sources = {
        "Dockerfile": f"FROM {reader.NODE} AS dependencies\n",
        "hosting/handover.json": "{}",
        "src/file-port.ts": "export const test = true;\n",
        "package.json": "{}",
        "package-lock.json": "{}",
    }
    for name, content in sources.items():
        (repo / name).write_text(content)
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "-qm", "Reader source"], check=True)
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    docker = SimpleNamespace(cli=["docker"], env={})
    expected_image = "sha256:" + "f" * 64

    def fake_build(command, **kwargs):
        if command[0] != "docker":
            return drill.run(command, **kwargs)
        assert command[1] == "build" and command[-1] == "-"
        content = gzip.decompress(kwargs["data"])
        context_hash = hashlib.sha256(content).hexdigest()
        assert "org.ai-host-kit.restore-context=" + context_hash in command
        with tarfile.open(fileobj=io.BytesIO(content)) as archive:
            assert archive.extractfile("src/file-port.ts").read().decode() == sources["src/file-port.ts"]
            assert archive.extractfile("Dockerfile").read().decode() == reader.DOCKERFILE
            assert archive.extractfile("restore_file_port.mjs").read() == reader.PROBE.read_bytes()
        Path(command[command.index("--iidfile") + 1]).write_text(expected_image)
        return b""

    destination = folder / "streamed-reader.json"
    with patch.object(reader, "run", side_effect=fake_build), patch.object(reader, "Scratch", return_value=docker):
        reader.build(repo, commit, destination)
    assert app.record(destination)["image"] == expected_image


def focused(folder):
    folder = folder.resolve()
    result = b"owner-read other-user-refused uninvited-refused\n"
    fixture = dict(
        image="sha256:" + "b" * 64, source_commit="a" * 40, handover_sha256="e" * 64, context_sha256="c" * 64
    )
    owner = "00000000-0000-4000-8000-000000000001"
    row = "00000000-0000-4000-8000-000000000002"
    path = folder / "reader.json"
    drill.save(path, fixture)

    class Scratch:
        env = dict(RUSTFS_ACCESS_KEY="scratch", RUSTFS_SECRET_KEY="scratch")
        response = result

        def docker(self, *args, data=None):
            if args[:2] == ("image", "inspect"):
                obj = dict(
                    Id=fixture["image"],
                    Config={
                        "Labels": {
                            reader.LABEL: fixture["source_commit"],
                            "org.ai-host-kit.restore-context": fixture["context_sha256"],
                            "org.ai-host-kit.restore-handover": fixture["handover_sha256"],
                        }
                    },
                )
                return json.dumps([obj]).encode()
            assert args == ("exec", "-i", "app", "node", "/app/reader.mjs")
            req = json.loads(data)
            assert req["ownerId"] == owner and req["rowId"] == row and req["sha256"] == "d" * 64
            assert len({req[k] for k in ("ownerEmail", "otherEmail", "uninvitedEmail")}) == 3
            return self.response

        @contextmanager
        def container(self, kind, options, image, *cmd, join=None):
            assert kind == "app" and join == "isolated-pg" and image == fixture["image"]
            assert "--read-only" in options and "ALL" in options and "POSTGRES_PASSWORD" not in options
            yield "app"

    scratch = Scratch()
    assert reader.verified(scratch, path) == fixture
    services = SimpleNamespace(pg="isolated-pg", scratch=scratch, sql=lambda db, sql: b"1")
    original = dict(owner_id=owner, storage_scope="f" * 64)
    manifest = dict(row_id=row, file_sha256="d" * 64)
    app.isolated_access(services, fixture, original, manifest)
    scratch.response = b"owner-read"
    try:
        app.isolated_access(services, fixture, original, manifest)
    except drill.Refused:
        pass
    else:
        raise AssertionError("The owner check alone did not establish the outsider refusal.")
    manifest.update(tool="demo", place="trial")
    pgplan = {
        "database_uuid": "db-1",
        "database": "demo_db",
        "handover_sha256": fixture["handover_sha256"],
        "place_sha256": "9" * 64,
    }
    deployed = dict(
        state="verified",
        access="private",
        database_uuid="db-1",
        place="trial",
        service="demo",
        commit=fixture["source_commit"],
        image_id=fixture["image"],
        checks={"health": dict(status="ok", commit=fixture["source_commit"], database="ok", jobs="ok")},
    )
    for name, value in [
        ("restore.json", manifest),
        ("source-row.json", original),
        (app.pair.db.PLAN, pgplan),
        ("deployment.json", deployed),
    ]:
        drill.save(folder / name, value)

    def cancel(effect, path):
        app.pg.gate.effect_sha(effect)
        assert "entire" in effect["effect"] and "source revision" in effect["effect"]
        raise app.pg.gate.GateRefused("fixture declined")

    bound = dict(
        manifest=manifest,
        source=original,
        database_plan=pgplan,
        database_export="old-db",
        file_export="old-file",
    )
    with (
        patch.object(app.pair, "verified_inputs", return_value=bound),
        patch.object(app, "Scratch", return_value=scratch),
        patch.object(app, "exercise") as run,
        patch.object(app.pg.gate, "approve_effect", side_effect=cancel) as approve,
    ):
        call = lambda: app.execute(
            folder, "eu", path, folder / "deployment.json", folder / "approval", folder / "outcome"
        )
        try:
            call()
        except app.pg.gate.GateRefused:
            pass
        else:
            raise AssertionError("cancelled private restore ran")
        assert approve.call_count == 1 and not run.called and not (folder / "outcome").exists()
        (folder / "deployment.json").unlink()
        drill.save(folder / "deployment.json", dict(deployed, commit="1" * 40))
        try:
            call()
        except drill.Refused:
            pass
        else:
            raise AssertionError("a different deployed revision was accepted")
        assert approve.call_count == 1 and not run.called
        for change in (dict(database_uuid="other"), dict(access="public")):
            (folder / "deployment.json").unlink()
            drill.save(folder / "deployment.json", dict(deployed, **change))
            try:
                call()
            except drill.Refused:
                pass
            else:
                raise AssertionError("The wrong deployment database or public access was accepted")
        (folder / "deployment.json").unlink()
        drill.save(folder / "deployment.json", deployed)
        with (
            patch.object(app.pg.gate, "approve_effect"),
            patch.object(app.pg.gate, "match_effect"),
            patch.object(app, "inputs", return_value=(manifest, b"PGDMP", b"")),
        ):

            def replace_receipts(*args):
                drill.save(folder / app.pair.db.RECEIPT, {"replaced": True})
                drill.save(folder / "file-restore-receipt.json", {"replaced": True})
                for replaced in (path, folder / "deployment.json"):
                    replaced.unlink()
                    drill.save(replaced, {"replaced": True})

            run.side_effect = replace_receipts
            call()
            saved = app.record(folder / "outcome")
            assert saved["database_export"] == "old-db" and saved["file_export"] == "old-file"
            assert saved["reader_receipt"] == app.pg.fingerprint(fixture)
            assert saved["deployment_receipt"] == app.pg.fingerprint(deployed)
            assert saved["handover_sha256"] == fixture["handover_sha256"]
    print(
        "Passed reader identity, isolated network selection, scratch-only accounts and missing access-result refusal."
    )


def real_run(repo, commit, reader_receipt):
    scratch = drill.Scratch()
    selected = reader.verified(scratch, reader_receipt)
    assert selected["source_commit"] == commit
    owner = "00000000-0000-4000-8000-000000000001"
    obj = secrets.token_bytes(137)
    scope = app.pg.fingerprint(["s3", "http://127.0.0.1:9000", "us-east-1", "original-files"])
    with app.cluster(scratch) as services:
        services.sql("postgres", "CREATE DATABASE original;")
        for name in ("001_records.sql", "002_files.sql", "002_jobs.sql", "002_sign_in.sql"):
            services.sql(
                "original",
                drill.run(["git", "-C", str(repo), "show", commit + ":db/migrations/" + name]).decode(),
            )
        app_secret, auth_secret = secrets.token_hex(24), secrets.token_hex(24)
        services.sql(
            "postgres",
            f"ALTER ROLE tool_app LOGIN PASSWORD '{app_secret}'; ALTER ROLE tool_auth LOGIN PASSWORD '{auth_secret}';",
        )
        services.sql(
            "original",
            f"""
          INSERT INTO sign_in."user"(id,name,email,role,kind) VALUES ('{owner}', 'Trial owner','source@example.invalid','member','outsider');
          INSERT INTO sign_in.invitations(email,"expiresAt") VALUES ('source@example.invalid',now()+interval '1 hour');
        """,
        )
        drill.expect_object(services, "PUT", "original-files")
        seed_code = """
          import {readFileSync} from "node:fs";
          import {files, signIn, close} from "/app/reader.mjs";
          try {
            const member = await signIn("source@example.invalid", "member");
            const bytes = Buffer.from(readFileSync(0, "utf8"), "base64");
            const record = await files().save(member, "Disposable recovery test", bytes);
            if (record.owner_id !== member.userId) throw new Error("owner differs");
            process.stdout.write(record.id);
          } finally { await close(); }
        """
        with app.runner(services, selected, "original", "original-files", app_secret, auth_secret) as node:
            row = scratch.docker(
                "exec", "-i", node, "node", "--input-type=module", "-e", seed_code, data=base64.b64encode(obj)
            ).decode()
        assert re.fullmatch(app.pair.UUID, row)
        row_digest = services.sql(
            "original",
            f"SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') FROM public.files t WHERE id='{row}' AND owner_id='{owner}' AND storage_scope='{scope}';",
        ).decode()
        assert (
            re.fullmatch(app.pair.SHA, row_digest)
            and drill.expect_object(services, "GET", "original-files", "files/" + row) == obj
        )
        dump = scratch.docker("exec", services.pg, "pg_dump", "-U", "postgres", "-Fc", "original")
    manifest = dict(
        row_id=row,
        row_key="id",
        row_table="public.files",
        row_sha256=row_digest,
        object_key="files/" + row,
        file_sha256=drill.digest(obj),
        dump_sha256=drill.digest(dump),
    )
    start = time.monotonic()
    app.exercise(scratch, selected, dict(owner_id=owner, storage_scope=scope), manifest, dump, obj)
    print(
        f"Passed real owner file read, separate signed-in viewer refusal and uninvited sign-in refusal on two scratch restores in {time.monotonic() - start:.1f} seconds."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--reader-receipt", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        streamed_build(Path(folder))
        focused(Path(folder))
    if args.real:
        if not (args.repo and args.commit and args.reader_receipt):
            parser.error("--real requires --repo, --commit and --reader-receipt")
        real_run(args.repo, args.commit, args.reader_receipt)
