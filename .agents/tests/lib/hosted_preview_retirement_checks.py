"""Use an in-memory Coolify service, temporary role files and a Docker stand-in."""

from contextlib import ExitStack, nullcontext
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

root = Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else root / ".agents/skills"
sys.path.insert(0, str(skills / "go-live/scripts"))
import hosted_preview_retire as retire
import preview_retire_node as node

t = TestCase()
uuid = "reserved-site"
target = {
    "uuid": uuid,
    "server": "18",
    "database": "preview",
    "preview_reservation_sha256": "a" * 64,
    "auth": True,
}
packet = {"target": target, "attempt": "f" * 32}
name = "postgres-data-" + uuid


def write(path, body, mode):
    path.write_text(body)
    path.chmod(mode)


def files(home):
    store = home / (".ai-host-kit-" + uuid + "-db")
    mounted = home / (".ai-host-kit-" + uuid + "-runtime-db")
    store.mkdir(mode=0o700)
    mounted.mkdir(mode=0o700)
    creds = {"tool_owner": "J" * 44, "tool_app": "K" * 44, "tool_auth": "L" * 44}
    write(store / "target", node.digest(target) + "\n", 0o600)
    for k, v in creds.items():
        write(store / k, v + "\n", 0o600)
    write(mounted / "attempt", node.digest(target) + "\n" + packet["attempt"] + "\n", 0o600)
    for role in ["web", "worker"]:
        folder = mounted / role
        folder.mkdir(mode=0o750)
        os.chown(folder, -1, os.getgid())
        folder.chmod(0o750)
        expected = (
            "export DATABASE_URL=postgresql://tool_app:" + creds["tool_app"] + "@" + uuid + ":5432/preview\n"
        )
        if role == "web":
            expected += (
                "export AUTH_DATABASE_URL=postgresql://tool_auth:"
                + creds["tool_auth"]
                + "@"
                + uuid
                + ":5432/preview\n"
            )
        write(folder / "settings", expected, 0o440)
        os.chown(folder / "settings", -1, os.getgid())
    return store, mounted


def node_checks(tmp):
    home = tmp / "secret-home"
    home.mkdir()
    store, mounted = files(home)
    dockerroot = tmp / "docker"
    mount = dockerroot / "volumes" / name / "_data"
    mount.mkdir(parents=True)
    config = tmp / "configs"
    config.mkdir()
    state = {"volume": True, "bind": None, "lost": False, "name": "/unrelated"}

    def docker(*cmd):
        if cmd[:2] == ("info", "--format"):
            return str(dockerroot)
        if cmd[0] == "ps":
            return "a" * 64 if state["bind"] else ""
        if cmd[0] == "inspect":
            return state["name"] + "|" + json.dumps([state["bind"]])
        if cmd[:2] == ("volume", "ls"):
            return name if state["volume"] else ""
        if cmd[:2] == ("volume", "inspect"):
            assert cmd[-1] == name
            return json.dumps(
                dict(
                    Name=name,
                    Driver="local",
                    Scope="local",
                    CreatedAt="now",
                    Options=None,
                    Labels={},
                    Mountpoint=str(mount),
                )
            )
        if cmd == ("volume", "rm", name):
            assert state["volume"]
            state["volume"] = False
            if state["lost"]:
                raise TimeoutError("synthetic lost volume removal reply")
            return name
        raise AssertionError(cmd)

    def call(stage, p):
        return node.retire(stage, p, root=home, group=os.getgid(), configurations=config)

    with patch.object(node, "docker", side_effect=docker):
        proof = call("plan", packet)
        approved = dict(packet, **proof)
        for attachment in (
            dict(Type="volume", Name=name),
            dict(Type="bind", Source=str(mounted / "web")),
            dict(Type="bind", Source=str(dockerroot / "volumes")),
        ):
            state["bind"] = attachment
            with t.assertRaises(ValueError):
                call("plan", packet)
        state["bind"] = None
        write(store / "extra", "unrelated", 0o600)
        with t.assertRaises(ValueError):
            call("clean", approved)
        (store / "extra").unlink()
        (config / uuid).mkdir()
        with t.assertRaises(ValueError):
            call("clean", approved)
        (config / uuid).rmdir()
        with t.assertRaises(ValueError):
            call("clean", dict(approved, volume_sha256="b" * 64))
        assert state["volume"] and store.exists()
        # A previous process may have moved just one validated directory before being interrupted.
        trash = home / (".ai-host-kit-" + uuid + "-retiring-" + packet["attempt"])
        trash.mkdir(mode=0o700)
        store.rename(trash / store.name)
        state["lost"] = True
        with t.assertRaises(TimeoutError):
            call("clean", approved)
        assert not state["volume"] and (trash / "verified").is_file()
        unrelated = home / "untouched"
        write(unrelated, "unrelated data", 0o600)
        first = trash / store.name / "target"
        original = first.read_bytes()
        first.write_text("changed")
        with t.assertRaises(ValueError):
            call("clean", approved)
        first.write_bytes(original)
        assert call("clean", approved) == {"gone": True}
        assert call("gone", approved) == {"gone": True}
        assert unrelated.read_text() == "unrelated data" and not trash.exists()
        trash.mkdir(mode=0o700)
        assert call("clean", approved) == {"gone": True} and not trash.exists()
        with t.assertRaises(ValueError):
            call("gone", dict(approved, attempt="../other"))


def route_checks():
    api = retire.pg.API({"infrastructure": {"tailnet_ipv4": "100.64.0.2"}}, "", "normal")
    with patch.object(api, "request", return_value={"message": "Storage deleted."}) as request:
        api.retire_preview(uuid, "stored-volume", "one-resource-only")
        assert request.call_args.args == (
            "DELETE",
            api.coolify_url("databases/" + uuid + "/storages/stored-volume"),
            "one-resource-only",
        )
        request.return_value = {"message": "Database deletion request queued."}
        api.retire_preview(uuid, None, "one-resource-only")
        assert request.call_args.args == (
            "DELETE",
            api.coolify_url(
                "databases/"
                + uuid
                + "?delete_configurations=true&delete_volumes=false&docker_cleanup=false&delete_connected_networks=false"
            ),
            "one-resource-only",
        )
        with t.assertRaises(retire.pg.Refused):
            api.retire_preview(uuid, None, "normal")
        with t.assertRaises(retire.pg.Refused):
            api.retire_preview("../wrong", None, "one-resource-only")
        assert request.call_count == 2


def serialized_storage_checks():
    # Pinned4.7.5 database_by_uuid hides database.id, while its parent-scoped
    # storages endpoint serializes the persistent-volume morph relation.
    uid = "serialized-preview"
    row = {"uuid": uid, "status": "exited:unhealthy"}
    volume = {
        "id": 7,
        "name": "postgres-data-" + uid,
        "mount_path": "/var/lib/postgresql/data",
        "host_path": None,
        "resource_type": "App\\Models\\StandalonePostgresql",
        "resource_id": 4,
        "uuid": "serialized-volume",
        "standalone_sqlite_id": None,
    }
    state = {"row": row, "volume": volume, "storages": None}
    calls = []

    def read(api, path):
        calls.append(path)
        if path == "databases/" + uid + "/storages":
            return (
                state["storages"]
                if state["storages"] is not None
                else {"persistent_storages": [state["volume"]], "file_storages": []}
            )
        assert path in [
            "databases/" + uid + "/" + name for name in ("envs", "backups", "tags")
        ]
        return []

    with patch.object(retire.reservation, "body_for", return_value={}), patch.object(
        retire.pg, "inventory", return_value=[uid]
    ), patch.object(
        retire.reservation, "resource", side_effect=lambda *a: (uid, state["row"])
    ), patch.object(
        retire.reservation, "stopped_on_server"
    ), patch.object(
        retire.reservation, "read", side_effect=read
    ):
        assert retire.provider({}, object(), {}, uid) == {
            "storage_uuid": "serialized-volume"
        }
        assert "databases/" + uid + "/storages" in calls
        for key, value in (
            ("name", "postgres-data-other"),
            ("mount_path", "/other"),
            ("host_path", "/host"),
            ("resource_type", "App\\Models\\StandaloneSqlite"),
            ("resource_id", None),
            ("resource_id", True),
            ("resource_id", 0),
            ("standalone_sqlite_id", 9),
            ("uuid", "../foreign"),
        ):
            state["volume"] = {**volume, key: value}
            with t.assertRaises(retire.pg.Refused):
                retire.provider({}, object(), {}, uid)
        for key in (
            "host_path",
            "resource_type",
            "resource_id",
            "standalone_sqlite_id",
            "uuid",
        ):
            state["volume"] = {k: v for k, v in volume.items() if k != key}
            with t.assertRaises(retire.pg.Refused):
                retire.provider({}, object(), {}, uid)
        state["volume"] = volume
        for bad in (
            {"uuid": "other", "status": "stopped"},
            {**row, "id": 8},
            {**row, "id": True},
        ):
            state["row"] = bad
            with t.assertRaises(retire.pg.Refused):
                retire.provider({}, object(), {}, uid)
        state["row"] = {**row, "id": 4}
        assert retire.provider({}, object(), {}, uid) == {
            "storage_uuid": "serialized-volume"
        }
        state["row"] = row
        for bad in (
            {"persistent_storages": [volume, volume], "file_storages": []},
            {"persistent_storages": [volume], "file_storages": [{}]},
            {"persistent_storages": [volume]},
            None,
        ):
            if bad is None:
                continue
            state["storages"] = bad
            with t.assertRaises(retire.pg.Refused):
                retire.provider({}, object(), {}, uid)


def operations(tmp, *, scheduled=False):
    saved = tmp / "retire.json"
    approval = tmp / "approved"
    place = {"place": {"name": "preview"}}
    plan = {
        "binding": {
            "place_sha256": "f" * 64,
            "place": "preview",
            "pull": 3,
            "repository": "example/tool",
            "commit": "a" * 40,
            "body": {"name": "preview"},
            "live_uuid": "live",
        }
    }
    uid = "test-db"
    st = dict(
        active=False,
        provider=True,
        storage=True,
        storage_uuid="default-volume",
        backup=False,
        config_files=True,
        requests=[],
        claims=set(),
        clean=0,
    )

    def read(api, route):
        if route == "databases/" + uid:
            if not st["provider"]:
                raise HTTPError(None, 404, "absent", {}, None)
            return {"uuid": uid}
        if route.endswith("/storages"):
            rows = (
                [
                    dict(
                        name="postgres-data-" + uid,
                        mount_path="/var/lib/postgresql/data",
                        host_path=None,
                        resource_id=4,
                        resource_type="App\\Models\\StandalonePostgresql",
                        standalone_sqlite_id=None,
                        uuid=st["storage_uuid"],
                    )
                ]
                if st["storage"]
                else []
            )
            return {"persistent_storages": rows, "file_storages": []}
        return ["existing backup"] if st["backup"] and route.endswith("/backups") else []

    def erase(id, storage, token):
        assert id == uid and token == "scoped"
        if storage:
            assert storage == "default-volume" and st["storage"]
            if scheduled:
                raise HTTPError(None, 422, "fixture volume has a schedule", {}, None)
            st["storage"] = False
        else:
            assert not st["storage"] and st["provider"]
            st["provider"] = False
        st["requests"].append(storage)
        raise TimeoutError("request completed; lost acknowledgement")

    api = SimpleNamespace(coolify_token="ordinary", retire_preview=erase)

    def remote(place, stage, p):
        if stage == "plan":
            return {"volume_sha256": "b" * 64}
        if stage == "clean":
            retire.pg.require(not st["config_files"], "provider deletion queued")
            st["clean"] += 1
        else:
            assert st["clean"] == 1
        return {"gone": True}

    def claim(place, plan, uid, kind, stage):
        if stage == "spend":
            assert kind not in st["claims"]
            st["claims"].add(kind)
        else:
            assert kind in st["claims"]

    args = SimpleNamespace(stage="plan", approval=approval)
    with ExitStack() as stack:

        def mock(module, name, **kw):
            return stack.enter_context(patch.object(module, name, **kw))

        mock(retire, "selected", return_value=(place, api, plan, uid, packet, saved))
        mock(retire, "remote", side_effect=remote)
        mock(retire.runtime, "active", side_effect=lambda *a: st["active"])
        mock(retire.runtime, "claim", side_effect=claim)
        mock(retire.reservation, "resource", return_value=(uid, {"uuid": uid, "status": "stopped"}))
        mock(retire.reservation, "stopped_on_server")
        mock(retire.reservation, "read", side_effect=read)
        mock(retire.pg, "inventory", side_effect=lambda *a: [uid] if st["provider"] else [])
        mock(retire.pg, "place_lock", return_value=nullcontext())
        mock(retire.pg.gate, "secret", return_value="scoped")
        approve = mock(retire.pg.gate, "approve_effect", side_effect=retire.pg.gate.GateRefused("declined"))
        mock(
            retire.pg.gate,
            "match_effect",
            side_effect=lambda val, p: retire.pg.require(
                p.read_text() == retire.pg.gate.effect_sha(val), "mismatch"
            ),
        )
        st["backup"] = True
        with t.assertRaises(retire.pg.Refused):
            retire.execute(args)
        assert not saved.exists()
        st["backup"] = False
        retire.execute(args)
        args.stage = "retire"
        st["storage_uuid"] = "replacement-volume"
        with t.assertRaises(retire.pg.Refused):
            retire.execute(args)
        assert not st["requests"] and approve.call_count == 0
        st["storage_uuid"] = "default-volume"
        with t.assertRaises(retire.pg.gate.GateRefused):
            retire.execute(args)
        assert not st["requests"]
        approve.side_effect = lambda val, p: p.write_text(retire.pg.gate.effect_sha(val))
        st["active"] = True
        with t.assertRaises(retire.pg.Refused):
            retire.execute(args)
        st["active"] = False
        if scheduled:
            with t.assertRaises(HTTPError):
                retire.execute(args)
            args.stage = "reconcile"
            with t.assertRaises(retire.pg.Refused):
                retire.execute(args)
            assert st["storage"] and st["provider"] and not st["requests"] and st["clean"] == 0
            return
        with t.assertRaises(TimeoutError):
            retire.execute(args)
        with t.assertRaises(retire.pg.Refused):
            retire.execute(args)
        args.stage = "reconcile"
        with t.assertRaises(TimeoutError):
            retire.execute(args)
        with t.assertRaises(retire.pg.Refused):
            retire.execute(args)
        st["config_files"] = False
        retire.execute(args)
        args.stage = "check"
        retire.execute(args)
        assert st["requests"] == ["default-volume", None] and st["clean"] == 1
        assert json.loads(saved.read_bytes())["state"] == "retired" and "scoped" not in saved.read_text()


with tempfile.TemporaryDirectory() as name_tmp:
    td = Path(name_tmp)
    node_checks(td)
    route_checks()
    serialized_storage_checks()
    operations(td)
    blocked = td / "scheduled"
    blocked.mkdir()
    operations(blocked, scheduled=True)
print(
    "Verified exact two-step provider retirement, backup and mount refusals, one-use writes, and interrupted volume and credential cleanup."
)
