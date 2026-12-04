"""Rehearse release and rollback against real source commits and a simulated private environment."""

from contextlib import ExitStack, nullcontext, redirect_stdout
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
SKILLS = Path(os.environ.get("TEST_INSTALLED_HOST_SKILLS", ROOT / ".agents/skills"))
sys.path.insert(0, str(SKILLS / "change-live/scripts"))
import runtime_update as update
import update_node

test = TestCase()
pg = update.pg


def save(path, data):
    path.write_text(json.dumps(data))


def simulate(work, legacy):
    repo = work / "repo"
    repo.mkdir(parents=True)
    handover = json.loads((ROOT / ".agents/tests/fixtures/contracts/handover/valid.json").read_text())
    handover["postgres"]["sign_in"].update(
        owner="tool_owner", runtime_role="tool_auth", migration="db/migrations/sign_in.sql"
    )
    handover["config"].append(
        dict(name="MIGRATION_DATABASE_URL", kind="secret", phase="runtime", source="host")
    )
    for folder in ("hosting", "db/migrations", "scripts"):
        (repo / folder).mkdir(parents=True)
    save(repo / "hosting/handover.json", handover)
    (repo / "Dockerfile").write_text("FROM scratch\n")
    sql = repo / "db/migrations/sign_in.sql"
    sql.write_text("SELECT 1;\n")
    (repo / "scripts/entrypoint.sh").write_text("echo fixture\n")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    def commit(description):
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", description)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    old = commit("Original tool")
    (repo / "web.txt").write_text("next release")
    new = commit("Second release")
    sql.write_text("SELECT 2;\n")
    changed = commit("Different SQL bytes")
    uu = "servicea"
    tool = handover["tool"]["name"]
    host = dict(
        tool=tool,
        place="work",
        recipe="coolify-hetzner",
        address="https://tool.test.ts.net",
        health_address="https://tool.test.ts.net/api/health",
    )
    place = dict(place=dict(name="work"), infrastructure=dict(server_id=17, tailnet_ipv4="100.64.0.1"))
    body = dict(
        server_uuid="srv",
        project_uuid="proj",
        environment_uuid="env",
        destination_uuid="dest",
        postgres_db="db",
    )
    original, candidate, database = (
        work / name for name in ("original.json", "candidate.json", "database.json")
    )
    save(database, dict(uuid="db", target=body, state="verified"))
    old_image, new_image = ("sha256:" + c * 64 for c in "ab")
    template = dict(
        db_packet={"migration": {"uuid": "db"}}, profile={"name": "tool", "web": {"PORT": "3000"}}
    )

    def tag(commit):
        return "ai-host-kit/" + tool + ":" + commit

    def compose(commit):
        overlay = "/root/.ai-host-kit-" + uu + "-updates/launchers/" + new if commit == new else None
        return update.service.compose(
            template, tag(commit), legacy_root="/opt/tool" if legacy else None, launcher_root=overlay
        )

    description = None if legacy else "AI Host Kit private release " + "a" * 32
    receipt = dict(
        state="verified",
        place="work",
        service=tool,
        uuid=uu,
        origin=host["address"],
        access="private",
        commit=old,
        image_id=old_image,
        verified_utc="2020-01-01T00:00:00+00:00",
        checks=dict(health=dict(status="ok", commit=old, database="ok", jobs="ok")),
    )
    if not legacy:
        receipt.update(
            settings_binding={"sha": "abc"},
            database_uuid="db",
            definition_sha256=pg.fingerprint(
                dict(
                    {k: v for k, v in body.items() if k != "postgres_db"},
                    name=tool,
                    description=description,
                    docker_compose_raw=compose(old),
                    instant_deploy=False,
                    connect_to_docker_network=True,
                    redact_all_env_values_in_logs=True,
                )
            ),
        )
    save(original, receipt)
    original_bytes = original.read_bytes()

    class API:
        coolify_token = "test"
        raw = compose(old)
        active = old
        lose = None
        envs = []
        writes = []
        healthy = True

        @staticmethod
        def coolify_url(path):
            return path

        def request(self, method, path, token):
            assert method == "GET"
            if path == "projects/proj/production":
                return dict(id=14, name="production", uuid="env", services=[dict(name=tool, uuid=uu)])
            if path == "services/" + uu + "/envs":
                return self.envs
            assert path == "services/" + uu
            return dict(
                uuid=uu,
                name=tool,
                server={"uuid": "srv"},
                destination={"uuid": "dest"},
                environment_id=14,
                description=description,
                docker_compose_raw=self.raw,
                status="running:healthy",
                connect_to_docker_network=True,
                redact_all_env_values_in_logs=True,
                applications=[dict(name=role, image=tag(self.active)) for role in ("web", "worker")],
                databases=[],
            )

        def coolify_write(self, method, route, payload, uuid):
            assert uuid == uu
            self.writes.append(method)
            if method == "PATCH":
                assert route == "services/{uuid}" and set(payload) == {"docker_compose_raw"}
                self.raw = payload["docker_compose_raw"]
            else:
                assert method == "POST" and route == "services/{uuid}/restart" and payload is None
                self.active = new if self.raw == compose(new) else old
            if self.lose == method:
                raise TimeoutError("fixture simulated lost reply")

    api = API()
    place_path = work / "place.json"
    opts = [
        "--place",
        str(place_path),
        "--repo",
        str(repo),
        "--record",
        str(work / "host.json"),
        "--database-receipt",
        str(database),
    ]

    def cli(stage, direction="release", current=original, target=candidate, **options):
        args = [str(update.__file__), direction, stage, *opts, "--current", str(current)]
        if stage != "candidate":
            args += ["--target", str(target)]
        if stage in ("define", "restart"):
            args += ["--approval", str(work / (direction + "-" + stage + ".approval"))]
        for k, v in options.items():
            args += ["--" + k.replace("_", "-"), str(v)]
        with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()) as output:
            update.main()
        assert "redact-me-private" not in output.getvalue()
        return output.getvalue()

    def roles(tool, place, receipt, commit, image):
        expected = new_image if api.active == new else old_image
        ok = (
            commit == receipt["commit"] == api.active
            and image == expected
            and receipt["version_launcher"] == (api.active == new)
        )
        return (0 if ok else 1), "fixture"

    def health(host, commit):
        return (0 if api.healthy and commit == api.active else 1), "fixture", api.active

    def remote(mode, place, p):
        assert place["infrastructure"]["server_id"] == 17
        return update_node.claim(work / "claims", p, mode, group=os.getgid())

    def approve(effect, path):
        save(
            path,
            dict(
                method="foreground-terminal",
                effect=effect["effect"],
                effect_sha256=pg.gate.effect_sha(effect),
                words="",
                approved_at="2025-01-01T00:00:00+00:00",
            ),
        )

    def verify(place, api, body, data):
        pg.require(data["uuid"] == "db" and data["target"] == body, "database changed")

    with ExitStack() as stack:

        def mock(obj, key, *args, **kw):
            return stack.enter_context(patch.object(obj, key, *args, **kw))

        mock(pg, "current_place", return_value=(place, {"tailnet_suffix": "test.ts.net"}))
        mock(pg.host_fit, "read", return_value=host)
        mock(pg, "load_target", return_value=(place, api, body))
        mock(pg, "verify", verify)
        mock(pg, "place_lock", return_value=nullcontext())
        mock(update.service, "require_private_server")
        mock(update.service, "tail_service", return_value={"ports": ["tcp:443"]})
        mock(update.runtime_check, "observe_roles", roles)
        mock(update.tool_health, "observe", health)
        mock(update, "server_read", remote)
        mock(pg.gate, "approve_effect", approve)
        with test.assertRaises(pg.Refused):
            cli("candidate", commit=changed, image_id=new_image)
        cli("candidate", commit=new, image_id=new_image, candidate_out=candidate)
        with test.assertRaises(FileExistsError):
            cli("candidate", commit=new, image_id=new_image, candidate_out=candidate)
        assert not (work / "claims").exists()
        bogus = work / "substituted.json"
        save(bogus, dict(json.loads(candidate.read_text()), uuid="other"))
        with test.assertRaises(pg.Refused):
            cli("plan", target=bogus)
        cli("plan")
        api.raw += "unreviewed secret redact-me-private"
        with test.assertRaises(pg.Refused):
            cli("plan")
        api.raw = compose(old)
        api.envs = ["redact-me-private"]
        with test.assertRaises(pg.Refused):
            cli("plan")
        api.envs = []
        with (
            patch.object(pg.gate, "approve_effect", side_effect=pg.gate.GateRefused("cancelled")),
            test.assertRaises(pg.gate.GateRefused),
        ):
            cli("define")

        def drift(effect, path):
            approve(effect, path)
            api.healthy = False

        with patch.object(pg.gate, "approve_effect", drift), test.assertRaises(pg.Refused):
            cli("define")
        api.healthy = True
        assert api.writes == [] and not (work / "claims").exists()
        api.lose = "PATCH"
        with test.assertRaises(TimeoutError):
            cli("define")
        assert api.raw == compose(new) and api.active == old
        journal = next(work.glob(tool + "-update-*.json"))
        assert json.loads(journal.read_text())["state"] == "definition-attempted"
        journal.unlink()
        with test.assertRaises(pg.Refused):
            cli("define")
        cli("reconcile-definition")
        cli("plan-restart")
        with test.assertRaises(pg.Refused):
            cli("verify")
        api.lose = "POST"
        with test.assertRaises(TimeoutError):
            cli("restart")
        with test.assertRaises(pg.Refused):
            cli("restart")
        api.healthy = False
        with test.assertRaises(pg.Refused):
            cli("verify")
        api.healthy = True
        assert json.loads(journal.read_text())["state"] == "restart-attempted"
        cli("verify")
        released = next(work.glob("*-deployment.json"))
        written = released.read_bytes()
        cli("verify")
        assert released.read_bytes() == written
        facts, _ = update.rollback.receipt(released, place, host)
        assert facts["commit"] == new and facts["image_id"] == new_image and facts["database_uuid"] == "db"
        api.lose = None

        def back(stage, target=original):
            return cli(stage, direction="rollback", current=released, target=target)

        save(bogus, dict(receipt, database_uuid="other"))
        with test.assertRaises(pg.Refused):
            back("plan", bogus)
        save(bogus, dict(receipt, verified_utc="2099-01-01T00:00:00+00:00"))
        with test.assertRaises(pg.Refused):
            back("plan", bogus)
        for stage in ("plan", "define", "reconcile-definition", "plan-restart", "restart", "verify"):
            back(stage)
        (recovered,) = set(work.glob("*-deployment.json")) - {released}
        facts, _ = update.rollback.receipt(recovered, place, host)
        assert (
            facts["commit"] == old
            and facts["image_id"] == old_image
            and api.raw == compose(old)
            and api.active == old
        )
        assert (
            facts["generation"] != json.loads(written)["generation"]
            and facts["parent_generation"] == json.loads(written)["generation"]
        )
        assert api.writes == ["PATCH", "POST", "PATCH", "POST"] and original.read_bytes() == original_bytes
        with test.assertRaises((pg.Refused, update_node.node.MigrationRefused)):
            cli("define")


def route_checks():
    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def read(self, limit):
            return b"{}"

    class Opener:
        def __init__(self):
            self.calls = []

        def open(self, request, timeout):
            self.calls.append((request.method, request.full_url, json.loads(request.data)))
            return Response()

    api = pg.API.__new__(pg.API)
    api.coolify_token = "fixture"
    api.coolify_url = lambda path: "https://fixture.invalid/" + path
    api.opener = Opener()
    api.coolify_write("PATCH", "services/{uuid}", {"docker_compose_raw": "reviewed"}, "abc")
    api.coolify_write("POST", "services/{uuid}/restart", None, "abc")
    assert api.opener.calls == [
        (
            "PATCH",
            "https://fixture.invalid/services/abc",
            {"docker_compose_raw": base64.b64encode(b"reviewed").decode()},
        ),
        ("POST", "https://fixture.invalid/services/abc/restart", {}),
    ]
    for method, route, payload in (
        ("PATCH", "services/{uuid}", {}),
        ("PATCH", "services/{uuid}", {"name": "new"}),
        ("POST", "services/{uuid}/restart", {"latest": True}),
    ):
        with test.assertRaises(pg.Refused):
            api.coolify_write(method, route, payload, "abc")
    assert len(api.opener.calls) == 2


def probe_checks(work):
    old, new = "a" * 40, "b" * 40
    base = dict(commit=old, image="sha256:" + "1" * 64, context="7" * 64, tag="demo:" + old, overlay=False)
    target = dict(commit=new, image="sha256:" + "2" * 64, context="8" * 64, tag="demo:" + new, overlay=True)
    packet = {
        "from": base,
        "to": target,
        "active": "from",
        "legacy": "/opt/demo",
        "service": "svc",
        "db": dict(uuid="db", database="demo", auth=True, hashes={"one.sql": "abc"}, schedules=["nightly"]),
    }
    db = update_node.node.Database(packet["db"])
    app, dbroot = work / "app", work / "db"
    for role in ("web", "worker"):
        for folder in (app, dbroot):
            (folder / role).mkdir(parents=True)
            file = folder / role / "settings"
            file.write_text(
                "export SOURCE_COMMIT=" + old + "\n"
                if folder == app
                else "export DATABASE_URL=postgresql://tool_app:fixture@db:5432/demo\n"
                + (
                    "export AUTH_DATABASE_URL=postgresql://tool_auth:fixture@db:5432/demo\n"
                    if role == "web"
                    else ""
                )
            )
            # macOS temp roots can assign their own group to new files.
            os.chown(file, -1, os.getgid())
            file.chmod(0o440)
        update_node.read_config(app, dbroot, role, db, packet, os.getgid())
    file = dbroot / "worker/settings"
    original = file.read_text()
    for changed in (
        original.replace("@db:", "@other:"),
        original + "export MIGRATION_DATABASE_URL=unexpected\n",
        original + "AUTH_DATABASE_URL=extra\n",
        original + "export AUTH_DATABASE_URL=extra\n",
        original.replace("tool_app:", "tool_owner:"),
    ):
        file.chmod(0o600)
        file.write_text(changed)
        file.chmod(0o440)
        with test.assertRaises(update_node.node.MigrationRefused):
            update_node.read_config(app, dbroot, "worker", db, packet, os.getgid())
    refused = update_node.node.MigrationRefused
    fault = None

    def rows(db, table, cols):
        if table == "private.schema_migrations":
            return [("one.sql", "wrong" if fault == "sql" else "abc")]
        assert table == "job_queue.queue"
        return [] if fault == "queue" else [("nightly",)]

    def docker(argv):
        if argv[1] == "image":
            select = base if argv[-1] == base["tag"] else target
            return " ".join(
                (select["image"], select["commit"], "incorrect" if fault == "label" else select["context"])
            )
        assert argv[1] == "container" and argv[-1] in ("worker-svc", "web-svc")
        if "NetworkSettings" in argv[-2]:
            return json.dumps({"bridge": {"NetworkID": "other" if fault == "network" else "network"}})
        return "running " + ("changed" if fault == "image" else packet[packet["active"]]["image"])

    def launch(path, expected, group, mode):
        assert group == 1000 and mode == 0o440 and path.name == "start"
        if "launchers" in path.parts:
            assert ("export SOURCE_COMMIT=" + new + "\n").encode() in expected
        else:
            assert b"export SOURCE_COMMIT=" not in expected

    with (
        patch.object(update_node.node.Database, "inspect", return_value=({"network": "network"}, "ip")),
        patch.object(update_node.node.Database, "table", rows),
        patch.object(update_node.node, "run", docker),
        patch.object(update_node.node, "credential_file", launch),
        patch.object(update_node, "read_config"),
    ):
        update_node.probe(packet)
        for fault in ("sql", "queue", "label", "network", "image"):
            with test.assertRaises(refused):
                update_node.probe(packet)
        fault = None
        packet["active"] = "to"
        update_node.probe(packet)


with tempfile.TemporaryDirectory() as work:
    route_checks()
    probe_checks(Path(work).resolve())
    for legacy in (False, True):
        simulate(Path(work).resolve() / str(legacy), legacy)
print("Private Compose release and rollback checks passed.")
