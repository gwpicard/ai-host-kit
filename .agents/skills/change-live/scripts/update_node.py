"""Read both images and the live SQL ledger. A reviewed dispatch spends one server-side claim."""

import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from urllib.parse import urlsplit
import migration_node as node
import runtime_node as runtime


def assignments(path, group):
    raw = runtime.protected(path, group, 0o440, 65536).decode("utf-8")
    fields = {}
    for line in raw.splitlines():
        # Both supported launchers source literal, generated exports. Parse them as data.
        args = shlex.split(line)
        node.require(len(args) == 2 and args[0] == "export" and "=" in args[1])
        name, value = args[1].split("=", 1)
        node.require(
            re.fullmatch(r"[A-Z][A-Z0-9_]*", name)
            and name not in fields
            and line == "export " + name + "=" + shlex.quote(value)
        )
        fields[name] = value
    return fields


DB_KEYS = {"DATABASE_URL", "AUTH_DATABASE_URL", "MIGRATION_DATABASE_URL"}


def read_config(app, dbroot, role, db, packet, group):
    fields = assignments(app / role / "settings", group)
    for pin in (packet["from"], packet["to"]):
        if not pin["overlay"]:
            node.require(fields.get("SOURCE_COMMIT") == pin["commit"])
    if app != dbroot:
        node.require(not DB_KEYS.intersection(fields))
        fields = assignments(dbroot / role / "settings", group)
        node.require(set(fields) <= DB_KEYS)
    expected = {"DATABASE_URL": "tool_app"}
    if role == "web" and db.plan["auth"]:
        expected["AUTH_DATABASE_URL"] = "tool_auth"
    node.require(set(expected) == DB_KEYS.intersection(fields))
    for name, account in expected.items():
        uri = urlsplit(fields[name])
        node.require(
            uri.scheme == "postgresql"
            and uri.hostname == db.uuid
            and uri.port == 5432
            and uri.path == "/" + db.name
            and uri.username == account
            and uri.password
            and not uri.query
            and not uri.fragment
        )


def launcher(role, commit, legacy):
    return (
        "set -eu\n"
        + ("" if legacy else ". /run/kit-database/settings\n")
        + ". /run/kit/settings\n"
        + (f"export SOURCE_COMMIT={commit}\n" if commit else "")
        + "exec sh scripts/entrypoint.sh "
        + role
        + "\n"
    ).encode()


def probe(p):
    db = node.Database(p["db"])
    attachment, _ = db.inspect()
    ledger = db.table("private.schema_migrations", ["name", "checksum"])
    node.require(len(ledger) == len(db.plan["hashes"]) and dict(ledger) == db.plan["hashes"], 46)
    if db.plan["schedules"] is not None:
        queues = {row[0] for row in db.table("job_queue.queue", ["name"])}
        node.require(set(db.plan["schedules"]).issubset(queues), 46)
    for pin in (p["from"], p["to"]):
        fmt = '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}} {{index .Config.Labels "org.ai-host-kit.context"}}'
        node.require(
            node.run(["docker", "image", "inspect", "--format", fmt, pin["tag"]]).split()
            == [pin["image"], pin["commit"], pin["context"]]
        )
    for role in ("web", "worker"):
        name = role + "-" + p["service"]
        obs = node.run(["docker", "container", "inspect", "--format", "{{.State.Status}} {{.Image}}", name])
        node.require(obs == "running " + p[p["active"]]["image"])
        networks = json.loads(
            node.run(
                ["docker", "container", "inspect", "--format", "{{json .NetworkSettings.Networks}}", name]
            )
        )
        node.require(
            any(endpoint.get("NetworkID") == attachment["network"] for endpoint in networks.values())
        )
        app, dbroot = (
            (Path(p["legacy"]), Path(p["legacy"]))
            if p["legacy"]
            else (
                Path("/root/.ai-host-kit-" + db.uuid + "-runtime-app"),
                Path("/root/.ai-host-kit-" + db.uuid + "-runtime-db"),
            )
        )
        node.credential_file(app / role / "start", launcher(role, None, bool(p["legacy"])), 1000, 0o440)
        active = p[p["active"]]
        if active["overlay"]:
            path = (
                Path("/root/.ai-host-kit-" + p["service"] + "-updates/launchers")
                / active["commit"]
                / role
                / "start"
            )
            node.credential_file(path, launcher(role, active["commit"], bool(p["legacy"])), 1000, 0o440)
        read_config(app, dbroot, role, db, p, 1000)


def verified_marker(path):
    if not os.path.lexists(path):
        return None
    data = node.private_file(path)
    return json.loads(data)


def sync(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_marker(path, data):
    node.credential_file(
        path,
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode(),
        path.parent.stat().st_gid,
        0o600,
        write=True,
    )
    sync(path.parent)


def claim(root, p, stage, group=1000):
    gen, operation = p["source_generation"], p["operation"]
    node.require(all(re.fullmatch("[a-f0-9]{64}", v) for v in (gen, operation, p["next_generation"])))
    if not os.path.lexists(root):
        node.require(not p["parent_generation"])
        if stage == "observe":
            return {"definition": False, "restart": False}
        node.require(stage == "spend-definition")
        root.mkdir(mode=0o700)
        sync(root.parent)
        write_marker(root / "initial", {"generation": gen})
    node.checked_directory(root, 0o700)
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_NB | (fcntl.LOCK_SH if stage == "observe" else fcntl.LOCK_EX))
        if p["parent_generation"]:
            node.require(re.fullmatch("[a-f0-9]{64}", p["parent_generation"]))
            parent = verified_marker(root / ("restart-" + p["parent_generation"]))
            node.require(
                parent
                and parent.get("next_generation") == gen
                and parent.get("target_image") == p["from"]["image"]
                and parent.get("target_commit") == p["from"]["commit"]
            )
        else:
            node.require(verified_marker(root / "initial") == {"generation": gen})
        marker = dict(
            operation=operation,
            next_generation=p["next_generation"],
            target_image=p["to"]["image"],
            target_commit=p["to"]["commit"],
        )
        patch_path = root / ("definition-" + gen)
        restart_path = root / ("restart-" + gen)
        definition = verified_marker(patch_path)
        restart = verified_marker(restart_path)
        node.require(
            (definition is None or definition == marker)
            and (restart is None or (restart == marker and definition == marker))
        )
        if stage == "observe":
            if p["active"] == "to":
                # A later release may return to the same image. Never issue an old generation as current.
                node.require(not os.path.lexists(root / ("definition-" + p["next_generation"])))
            return dict(definition=bool(definition), restart=bool(restart))
        node.require(p["active"] == "from")
        if stage == "spend-definition":
            node.require(definition is None and restart is None)
            if p["to"]["overlay"]:
                version = root / "launchers" / p["to"]["commit"]
                for parent in (root / "launchers", version):
                    parent.mkdir(mode=0o700, exist_ok=True)
                    node.checked_directory(parent, 0o700)
                for role in ("web", "worker"):
                    folder = version / role
                    if not folder.exists():
                        folder.mkdir(mode=0o700)
                        os.chown(folder, -1, group)
                        folder.chmod(0o750)
                    node.checked_directory(folder, 0o750, group)
                    node.require({f.name for f in folder.iterdir()} <= {"start"})
                    node.credential_file(
                        folder / "start",
                        launcher(role, p["to"]["commit"], bool(p["legacy"])),
                        group,
                        0o440,
                        write=not os.path.lexists(folder / "start"),
                    )
                    sync(folder)
                sync(version)
                sync(version.parent)
            write_marker(patch_path, marker)
            return dict(definition=True, restart=False)
        node.require(stage == "spend-restart" and definition == marker and restart is None)
        if p["to"]["overlay"]:
            for role in ("web", "worker"):
                path = root / "launchers" / p["to"]["commit"] / role / "start"
                node.credential_file(path, launcher(role, p["to"]["commit"], bool(p["legacy"])), group, 0o440)
        write_marker(restart_path, marker)
        return dict(definition=True, restart=True)
    finally:
        os.close(fd)


def run():
    p = json.load(sys.stdin)
    node.require(
        os.geteuid() == 0
        and re.fullmatch("[a-z0-9]{1,64}", p["service"])
        and p["active"] in ("from", "to")
        and (not p["legacy"] or re.fullmatch("/opt/[a-z0-9][a-z0-9-]{0,80}", p["legacy"]))
    )
    for pin in (p["from"], p["to"]):
        node.require(
            re.fullmatch("[a-f0-9]{40}", pin["commit"])
            and re.fullmatch("sha256:[a-f0-9]{64}", pin["image"])
            and re.fullmatch("[a-f0-9]{64}", pin["context"])
            and type(pin["overlay"]) is bool
        )
    probe(p)
    return claim(Path("/root/.ai-host-kit-" + p["service"] + "-updates"), p, sys.argv[-1])


if __name__ == "__main__":
    try:
        print(json.dumps(run(), separators=(",", ":")))
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.SubprocessError):
        sys.exit(1)
