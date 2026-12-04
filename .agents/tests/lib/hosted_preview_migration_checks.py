"""Exercise preview orchestration, real synthetic Unix-socket traffic, and a labelled Docker engine stand-in."""

from contextlib import ExitStack, nullcontext
import json
import os
from pathlib import Path
import shlex
import socket
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

root = Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else root / ".agents/skills"
sys.path.insert(0, str(skills / "go-live/scripts"))
import hosted_preview_migrate as m
import preview_migration_node as confined

t = TestCase()
pg = m.pg
image = "sha256:" + "1" * 64
commit = "c" * 40
attach = dict(container="a" * 64, network="b" * 64)


def operations(work):
    ready = work / "preview.runtime.json"
    approval = work / "approved"
    args = SimpleNamespace(repo=work, commit=commit, image_id=image, approval=approval)
    tool = json.loads((root / ".agents/tests/fixtures/contracts/handover/valid.json").read_text())
    name = tool["tool"]["name"]
    tool["access"] = "private"
    place = dict(place=dict(name="preview-site"), infrastructure=dict(server_id=17))
    body = dict(postgres_db="preview_33")
    binding = dict(
        tool=name,
        place="preview-site",
        place_sha256=pg.fingerprint(place),
        repository="example/tool",
        pull=33,
        commit=commit,
        body=body,
    )
    plan = dict(binding=binding, nonce="0" * 32)
    uid = "reserved-db"
    ready.write_text(json.dumps(dict(binding=pg.fingerprint([plan, uid]), uuid=uid, state="ready")))
    args.stage = "plan"
    src = dict(commit=commit, auth=True, context="0" * 64, hashes={"001.sql": "8" * 64}, schedules=[])
    counts = dict(migrations=1, roles=3, queues=0)
    ready_state = dict(state="verified", present=m.PRESENT)
    state = dict(
        sql=False,
        credential_state=dict(state="absent", present=[]),
        attempts=0,
        writes=0,
        clean=0,
        active=True,
    )

    def remote(stage, selected, packet):
        if stage == "identify":
            return attach
        if stage == "plan":
            assert packet["uuid"] == uid and packet["image"] == image and packet["attachment"] == attach
            return {"empty": True}
        if stage == "apply":
            state.update(sql=True, attempts=state["attempts"] + 1)
            raise TimeoutError("lost after completed migration")
        if stage == "check":
            pg.require(state["sql"], "migration incomplete")
            return counts
        if stage == "credentials-observe":
            return state["credential_state"]
        if stage == "credentials-write":
            assert packet["migration"]["uuid"] == uid and packet["expected"] == state["credential_state"]
            assert packet["roles"] == dict(web=["DATABASE_URL", "AUTH_DATABASE_URL"], worker=["DATABASE_URL"])
            state["writes"] += 1
            if state["writes"] == 1:
                state["credential_state"] = dict(state="partial", present=["web"])
                raise TimeoutError("interrupted file staging")
            state["credential_state"] = ready_state
            state["active"] = False  # Simulate closure while the remote handoff is in flight.
            return ready_state
        if stage == "preview-clean":
            state["clean"] += 1
            return dict(cleaned=True)
        raise AssertionError(stage)

    with ExitStack() as stack:

        def mock(o, k, **kw):
            return stack.enter_context(patch.object(o, k, **kw))

        mock(m.runtime, "selected", return_value=(place, "provider", plan, uid, {}, ready))
        mock(m.runtime.reservation, "committed_handover", return_value=tool)
        mock(m.migrate, "committed_inputs", return_value=(tool, src))
        mock(m.runtime, "node")
        mock(pg, "verify")
        mock(pg, "place_lock", return_value=nullcontext())
        mock(m.runtime, "active", side_effect=lambda *a: state["active"])
        mock(m.migrate, "remote", side_effect=remote)

        def approve(value, path):
            path.write_text(pg.gate.effect_sha(value))

        def match(value, path):
            pg.require(path.read_text() == pg.gate.effect_sha(value), "changed approval")

        checked = mock(pg.gate, "approve_effect", side_effect=approve)
        mock(pg.gate, "match_effect", side_effect=match)

        def call(stage):
            args.stage = stage
            m.execute(args)

        call("plan")
        checked.side_effect = pg.gate.GateRefused("declined")
        with t.assertRaises(pg.gate.GateRefused):
            call("apply")
        assert state["attempts"] == 0
        checked.side_effect = approve
        state["active"] = False
        with t.assertRaises(pg.Refused):
            call("apply")
        state["active"] = True
        with t.assertRaises(TimeoutError):
            call("apply")
        with t.assertRaises(pg.Refused):
            call("apply")
        with t.assertRaises(pg.Refused):
            call("check")
        with t.assertRaises(TimeoutError):
            call("reconcile")
        with t.assertRaises(pg.Refused):
            call("reconcile")
        pending = json.loads((work / "preview.migration.json").read_bytes())
        assert pending["state"] == "migrated" and "mounts" not in pending
        state["active"] = True
        call("reconcile")
        call("check")
        call("reconcile")
        call("cleanup")
        result = json.loads((work / "preview.migration.json").read_bytes())
        assert (
            result["verification"] == counts
            and set(result["mounts"]) == {"web", "worker"}
            and result["mounts"]["worker"]["variables"] == ["DATABASE_URL"]
        )
        assert all(
            v["read_only"] and v["source"].startswith("/root/.ai-host-kit-reserved-db-runtime-db/")
            for v in result["mounts"].values()
        )
        assert "postgresql://" not in json.dumps(result) and "MIGRATION_DATABASE_URL" not in json.dumps(
            result
        )
        assert state["clean"] == 1 and state["writes"] == 2 and state["attempts"] == 1
        with patch.dict(attach, container="d" * 64), t.assertRaises(pg.Refused):
            call("check")
        with patch.object(args, "image_id", "sha256:" + "d" * 64), t.assertRaises(pg.Refused):
            call("cleanup")
        assert state["clean"] == 1


def dispatch():
    original = {"uuid": "preview", "database": "preview_33", "auth": True, "attachment": attach}
    with patch.object(confined.node, "run") as sql:
        db = confined.PreviewDatabase(original)
        db.sql("SELECT 1;")
        assert sql.call_args.args[0][:4] == ["docker", "exec", "-i", attach["container"]]
        assert db.uuid == "preview"
    place = {"infrastructure": {"tailnet_ipv4": "100.64.0.1"}}
    marker = {"preview_reservation_sha256": "a" * 64}
    for target, stage, response, preview in (
        ({}, "identify", attach, False),
        (marker, "identify", attach, True),
        (marker, "preview-clean", {"cleaned": True}, True),
        ({"migration": marker}, "credentials-observe", {"state": "absent", "present": []}, True),
    ):
        reply = SimpleNamespace(returncode=0, stdout=json.dumps(response))
        with patch.object(m.migrate.subprocess, "run", return_value=reply) as ssh:
            assert m.migrate.remote(stage, place, target) == response
            cmd = ssh.call_args.args[0]
            assert cmd[:3] == ["tailscale", "ssh", "root@100.64.0.1"]
            interpreter, flag, code, operation = shlex.split(cmd[3])
            assert (interpreter, flag, operation) == ("python3", "-c", stage)
            compile(code, "<synthetic-remote>", "exec")
            assert ("preview.execute(" in code) == preview


def forwarding(work):
    name = work / "test.sock"
    a, b = socket.socketpair()
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    with a, b, client, confined.relay(name, lambda: b, os.getgid()):
        client.settimeout(2)
        a.settimeout(2)
        client.connect(str(name))
        client.sendall(b"synthetic request")
        assert a.recv(100) == b"synthetic request"
        a.sendall(b"synthetic reply")
        assert client.recv(100) == b"synthetic reply"
    assert not name.exists()
    endpoint = "172.18.11.3"
    db = SimpleNamespace(plan={"attachment": attach}, uuid="preview")
    row = json.dumps({"bridge": {"NetworkID": attach["network"], "IPAddress": endpoint}})
    with (
        patch.object(confined.node, "run", return_value=attach["container"] + "|" + row) as inspect,
        patch.object(confined.socket, "create_connection") as connect,
    ):
        conn = confined.endpoint(db, endpoint)()
        assert conn is connect.return_value
        connect.assert_called_once_with((endpoint, 5432), timeout=3)
        assert inspect.call_count == 2
        inspect.side_effect = [attach["container"] + "|" + row, "x|" + row]
        with t.assertRaises(confined.node.MigrationRefused):
            confined.endpoint(db, endpoint)()
        assert conn.close.called
        with t.assertRaises(confined.node.MigrationRefused):
            confined.endpoint(db, "127.0.0.1")


def cleanup_and_confinement(work):
    store = work / "roles"
    store.mkdir()
    credential = "synthetic-password-never-in-args"
    (store / "tool_owner").write_text(credential)
    (store / "tool_owner").chmod(0o600)
    db = SimpleNamespace(uuid="reserved", name="preview", plan=dict(image=image, attachment=attach))
    cid = "e" * 64
    name = "test-migrate"
    label = "fixture=private"
    target = work / "temporary"
    state = dict(created=False, fail=False, lost_create=False, foreign_name=False)
    mount = dict(Type="bind", Source=str(target / "socket"), Destination=confined.MOUNT, RW=False)

    def docker(cmd, **unused):
        if cmd[1:3] == ["image", "inspect"]:
            return "null"
        if cmd[1] == "ps":
            if state["foreign_name"] and cmd[-1].startswith("name="):
                return "f" * 64
            return cid if state["created"] else ""
        if cmd[1] == "inspect":
            return "|".join(["/" + name, image, "none", json.dumps([mount])])
        if cmd[1] == "start":
            assert state["created"]
            return cid
        if cmd[1] == "wait":
            return "1" if state["fail"] else "0"
        if cmd[1] == "rm":
            assert cmd[-1] == cid
            state["created"] = False
            return cid
        raise AssertionError(cmd)

    def create(cmd, **kw):
        assert (
            not state["created"]
            and cmd[-2:] == [image, "migrate"]
            and "--network" in cmd
            and cmd[cmd.index("--network") + 1] == "none"
        )
        assert (
            cmd.count("--mount") == 1
            and cmd[cmd.index("--mount") + 1]
            == f"type=bind,src={target}/socket,dst={confined.MOUNT},readonly"
        )
        assert cmd[cmd.index("--user") + 1] == "1000:1000" and "--read-only" in cmd and "--log-driver" in cmd
        assert credential not in " ".join(cmd) and "docker.sock" not in " ".join(cmd)
        uri = kw["env"]["MIGRATION_DATABASE_URL"]
        assert uri.startswith("postgresql://tool_owner:" + credential + "@localhost:5432/preview?host=")
        assert {p.name for p in (target / "socket").iterdir()} == {confined.SOCKET}
        state["created"] = True
        if state["lost_create"]:
            raise TimeoutError("synthetic create acknowledgement lost")
        return cid

    with (
        patch.object(confined, "layout", return_value=(name, label, target)),
        patch.object(confined.node, "run", side_effect=docker),
        patch.object(confined.subprocess, "check_output", side_effect=create),
    ):
        confined.migrate(db, store, "172.18.0.10", os.getgid())
        assert not target.exists() and not state["created"]
        state["fail"] = True
        with t.assertRaises(confined.node.MigrationRefused):
            confined.migrate(db, store, "172.18.0.10", os.getgid())
        assert not target.exists() and not state["created"]
        state["lost_create"] = True
        with t.assertRaises(TimeoutError):
            confined.migrate(db, store, "172.18.0.10", os.getgid())
        assert not target.exists() and not state["created"]
        state["foreign_name"] = True
        with t.assertRaises(confined.node.MigrationRefused):
            confined.clean(db, os.getgid())
        state["foreign_name"] = False
        state["created"] = True
        mount["Source"] = "/unrelated"
        with t.assertRaises(confined.node.MigrationRefused):
            confined.clean(db, os.getgid())
        assert state["created"]
        mount["Source"] = str(target / "socket")
        confined.clean(db, os.getgid())
        assert not state["created"]
        target.mkdir(mode=0o700)
        os.chown(target, -1, os.getegid())
        folder = target / "socket"
        folder.mkdir(mode=0o700)
        os.chown(folder, -1, os.getegid())
        link = folder / confined.SOCKET
        link.symlink_to(store / "tool_owner")
        with t.assertRaises(confined.node.MigrationRefused):
            confined.clean(db, os.getgid())
        assert link.is_symlink() and (store / "tool_owner").read_text() == credential


with tempfile.TemporaryDirectory(dir="/tmp", prefix="pw-") as name:
    work = Path(name).resolve()
    dispatch()
    operations(work)
    forwarding(work)
    cleanup_and_confinement(work)
print(
    "Verified PR and resource binding, role-specific handoff, recovered interruptions, confined synthetic socket traffic and exact cleanup."
)
