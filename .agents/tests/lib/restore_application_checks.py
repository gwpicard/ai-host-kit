"""Check orchestration without Docker. --real exercises the actual saved app against isolated PostgreSQL and S3."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import sys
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

            run.side_effect = replace_receipts
            call()
            saved = app.record(folder / "outcome")
            assert saved["database_export"] == "old-db" and saved["file_export"] == "old-file"
    print(
        "Passed reader identity, isolated network selection, scratch-only accounts and missing access-result refusal."
    )


def real_run(repo, commit, reader_receipt):
    scratch = drill.Scratch()
    selected = reader.verified(scratch, reader_receipt)
    assert selected["source_commit"] == commit
    owner = "00000000-0000-4000-8000-000000000001"
    row = "00000000-0000-4000-8000-000000000002"
    obj = secrets.token_bytes(137)
    scope = app.pg.fingerprint(["s3", "https://fsn1.your-objectstorage.com", "fsn1", "trial-files"])
    scratch.env["POSTGRES_PASSWORD"] = secrets.token_hex(24)
    with scratch.container(
        "source", ["--tmpfs", "/var/lib/postgresql/data:size=400m", "-e", "POSTGRES_PASSWORD"], drill.POSTGRES
    ) as pg:
        for attempt in range(60):
            try:
                scratch.docker("exec", pg, "pg_isready", "-h", "127.0.0.1", "-U", "postgres")
                break
            except drill.Refused:
                time.sleep(0.5)

        def sql(statement):
            return scratch.docker(
                "exec",
                "-i",
                pg,
                "psql",
                "-X",
                "-qAt",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "postgres",
                "-d",
                "postgres",
                data=statement.encode(),
            )

        sql("CREATE ROLE tool_app; CREATE ROLE tool_owner; CREATE ROLE tool_auth;")
        for name in ("001_records.sql", "002_files.sql", "002_jobs.sql", "002_sign_in.sql"):
            sql(drill.run(["git", "-C", str(repo), "show", commit + ":db/migrations/" + name]).decode())
        sql(
            f"INSERT INTO public.files (id,owner_id,title,storage_scope) VALUES ('{row}','{owner}','Scratch',{repr(scope)});"
        )
        row_digest = (
            sql("SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') FROM public.files t;")
            .decode()
            .strip()
        )
        dump = scratch.docker("exec", pg, "pg_dump", "-U", "postgres", "-Fc", "postgres")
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
        focused(Path(folder))
    if args.real:
        if not (args.repo and args.commit and args.reader_receipt):
            parser.error("--real requires --repo, --commit and --reader-receipt")
        real_run(args.repo, args.commit, args.reader_receipt)
