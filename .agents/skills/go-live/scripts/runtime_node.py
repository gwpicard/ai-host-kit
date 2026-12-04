"""Remote launcher staging. Only operational status and file names leave the server."""

from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import smtplib
import ssl
import sys
import subprocess

import migration_node as node


def public_tree(profile):
    rows = {
        "web": {"settings", "start", "auth", "mail"},
        "worker": {"settings", "start"},
    }
    if profile["staff"] != "none":
        rows["web"].add("staff")
    if "preview" in profile:
        rows["gate"] = {"config.json", "gate.mjs"}
    return rows


def smtp_preflight(profile):
    shared = profile["shared"]
    host, port = shared["SMTP_HOST"], int(shared["SMTP_PORT"])
    node.require(
        port in (465, 587) and shared["SMTP_SECURE"] == str(port == 465).lower()
    )
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=8, context=context) as mail:
            node.require(mail.ehlo()[0] == 250)
    else:
        with smtplib.SMTP(host, port, timeout=8) as mail:
            node.require(mail.ehlo()[0] == 250 and mail.has_extn("starttls"))
            node.require(
                mail.starttls(context=context)[0] == 220 and mail.ehlo()[0] == 250
            )


def smtp_marker(root):
    return root.with_name(root.name + "-smtp-amendment")


def validate_smtp_plan(plan, packet):
    node.require(
        isinstance(plan, dict)
        and set(plan)
        == {
            "schema",
            "binding",
            "settings_attempt",
            "service_uuid",
            "commit",
            "from",
            "to",
            "before",
            "after",
        }
        and plan["schema"] == 1
        and plan["binding"] == packet["binding"]
        and plan["settings_attempt"] == packet["attempt"]
        and plan["commit"] == packet["db_packet"]["migration"]["commit"]
        and re.fullmatch(r"[a-z0-9]{1,64}", plan["service_uuid"])
        and (
            "service_uuid" not in packet
            or plan["service_uuid"] == packet["service_uuid"]
        )
        and plan["from"] == {"SMTP_PORT": "465", "SMTP_SECURE": "true"}
        and plan["to"] == {"SMTP_PORT": "587", "SMTP_SECURE": "false"}
    )
    names = {
        role + "/" + name
        for role, files in public_tree(packet["profile"]).items()
        for name in files
    }
    node.require(set(plan["before"]) == set(plan["after"]) == names)
    node.require(
        all(
            re.fullmatch(r"[0-9a-f]{64}", value)
            for hashes in (plan["before"], plan["after"])
            for value in hashes.values()
        )
    )
    node.require(
        {name for name in names if plan["before"][name] != plan["after"][name]}
        == {"web/settings", "worker/settings"}
    )


def smtp_temporary(root, label, group):
    marker = smtp_marker(root)
    path = marker.with_name(marker.name + "-" + label + "-pending")
    info = path.lstat()
    if stat.S_IMODE(info.st_mode) == 0o600:
        return protected(path, root.stat().st_gid, 0o600, 65536)
    return protected(
        path,
        group if label != "complete" else root.stat().st_gid,
        0o440 if label != "complete" else 0o600,
        65536,
    )


def smtp_observe(root, plan, packet, group):
    validate_smtp_plan(plan, packet)
    node.checked_directory(root, 0o700)
    rows = public_tree(packet["profile"])
    node.require({p.name for p in root.iterdir()} == {"attempt", "complete", *rows})
    node.credential_file(
        root / "attempt",
        (packet["binding"] + "\n" + packet["attempt"] + "\n").encode(),
        root.stat().st_gid,
        0o600,
    )
    for role, files in rows.items():
        node.checked_directory(root / role, 0o750, group)
        node.require({p.name for p in (root / role).iterdir()} == files)
    marker = smtp_marker(root)
    exists = os.path.lexists(marker)
    if exists:
        node.credential_file(marker, manifest(plan), root.parent.stat().st_gid, 0o600)
    for label in ("web", "worker", "complete"):
        temporary = marker.with_name(marker.name + "-" + label + "-pending")
        if os.path.lexists(temporary):
            value = smtp_temporary(root, label, group)
            node.require(
                exists
                and (
                    value == manifest(plan["after"])
                    if label == "complete"
                    else hashlib.sha256(value).hexdigest()
                    == plan["after"][label + "/settings"]
                )
            )
    actual = {}
    for name in sorted(plan["before"]):
        value = protected(root / name, group, 0o440, 65536)
        actual[name] = hashlib.sha256(value).hexdigest()
        allowed = (
            {plan["before"][name], plan["after"][name]}
            if exists
            else {plan["before"][name]}
        )
        node.require(actual[name] in allowed)
    complete = protected(root / "complete", root.stat().st_gid, 0o600, 8192)
    node.require(
        complete in (manifest(plan["before"]), manifest(plan["after"]))
        if exists
        else complete == manifest(plan["before"])
    )
    state = (
        "absent"
        if not exists
        else (
            "verified"
            if actual == plan["after"] and complete == manifest(plan["after"])
            else "partial"
        )
    )
    return {"state": state}


def verify_smtp_amendment(root, packet, group, *, pending=False):
    key = "smtp_amendment_pending" if pending else "smtp_amendment"
    if key in packet:
        observed = smtp_observe(root, packet[key], packet, group)
        node.require(
            observed["state"] in ("absent", "partial", "verified")
            if pending
            else observed["state"] == "verified"
        )


def protected(path, group, mode, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        node.require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.geteuid()
            and info.st_gid == group
            and stat.S_IMODE(info.st_mode) == mode
            and info.st_size <= limit
        )
        return stream.read(limit + 1)


def inspect(root, marker, rows, group):
    if not os.path.lexists(root):
        return {"state": "absent", "present": []}
    node.require(marker is not None)
    node.checked_directory(root, 0o700)
    node.require({p.name for p in root.iterdir()} <= {"attempt", "complete", *rows})
    node.credential_file(root / "attempt", marker, root.stat().st_gid, 0o600)
    found, hashes = [], {}
    for role, files in sorted(rows.items()):
        folder = root / role
        if not os.path.lexists(folder):
            continue
        node.checked_directory(folder, 0o750, group)
        found.append(role)
        node.require({p.name for p in folder.iterdir()} <= files)
        for name in sorted(files):
            path = folder / name
            if os.path.lexists(path):
                data = protected(path, group, 0o440, 65536)
                key = role + "/" + name
                hashes[key] = hashlib.sha256(data).hexdigest()
                found.append(key)
    if os.path.lexists(root / "complete"):
        actual = protected(root / "complete", root.stat().st_gid, 0o600, 8192)
        node.require(
            len(hashes) == sum(len(names) for names in rows.values())
            and actual == manifest(hashes)
        )
        return {"state": "verified", "present": sorted(found)}
    return {"state": "partial", "present": sorted(found)}


def manifest(hashes):
    return json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()


def render(profile, commit, values, auth):
    node.require(
        set(values) == set(profile["keys"])
        and all(
            isinstance(v, str)
            and 1 <= len(v) <= 4096
            and all(ord(c) >= 32 and ord(c) != 127 for c in v)
            for v in values.values()
        )
    )
    result = {}
    for role in ("web", "worker"):
        settings = dict(profile["shared"], SOURCE_COMMIT=commit)
        settings.update(
            {
                key: values[key]
                for key in (
                    "AWS_ACCESS_KEY_ID",
                    "AWS_SECRET_ACCESS_KEY",
                    "SMTP_USER",
                    "SMTP_PASSWORD",
                )
            }
        )
        if role == "web":
            settings.update(profile["web"])
            result.update(
                {"web/auth": auth, "web/mail": values["SMTP_PASSWORD"].encode()}
            )
            if profile["staff"] != "none":
                result["web/staff"] = values["STAFF_CLIENT_SECRET"].encode()
        result[role + "/settings"] = "".join(
            "export " + k + "=" + shlex.quote(v) + "\n"
            for k, v in sorted(settings.items())
        ).encode()
        result[role + "/start"] = (
            "set -eu\n. /run/kit-database/settings\n. /run/kit/settings\n"
            "exec sh scripts/entrypoint.sh " + role + "\n"
        ).encode()
    if "preview" in profile:
        result["gate/config.json"] = json.dumps(
            profile["preview"]["gate"], sort_keys=True
        ).encode()
        result["gate/gate.mjs"] = profile["preview"]["source"].encode()
    return result


def perform(stage, packet, store, root, group, receive):
    profile, attempt = packet["profile"], packet["attempt"]
    node.require(attempt is None or re.fullmatch("[a-f0-9]{32}", attempt))
    marker = (packet["binding"] + "\n" + attempt + "\n").encode() if attempt else None
    rows = public_tree(profile)
    with ExitStack() as stack:
        fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, fd)
        fcntl.flock(
            fd, fcntl.LOCK_NB | (fcntl.LOCK_SH if stage == "observe" else fcntl.LOCK_EX)
        )
        before = inspect(root, marker, rows, group)
        if stage in ("observe", "preflight"):
            verify_smtp_amendment(root, packet, group)
            if stage == "preflight":
                node.require(before["state"] == "absent" and "preview" in profile)
                smtp_preflight(profile)
            return before
        node.require(
            stage == "write"
            and attempt is not None
            and before == packet["expected"]
            and before["state"] in ("absent", "partial")
        )
        if before["state"] == "absent" and "preview" in profile:
            smtp_preflight(profile)
        # Signal readiness only after the current server, image, database,
        # role files, target and existing attempt all matched on this connection.
        values = receive()
        auth = (
            protected(root / "web/auth", group, 0o440, 128)
            if "web/auth" in before["present"]
            else secrets.token_urlsafe(48).encode()
        )
        node.require(re.fullmatch(rb"[A-Za-z0-9_-]{64}", auth))
        data = render(profile, packet["db_packet"]["migration"]["commit"], values, auth)
        node.require(
            set(data)
            == {role + "/" + name for role, names in rows.items() for name in names}
        )
        for name in before["present"]:
            if "/" in name:
                node.credential_file(root / name, data[name], group, 0o440)
        if before["state"] == "absent":
            root.mkdir(mode=0o700)
            node.credential_file(
                root / "attempt", marker, root.stat().st_gid, 0o600, write=True
            )
        for role in sorted(rows):
            folder = root / role
            if role not in before["present"]:
                folder.mkdir(mode=0o700)
                os.chown(folder, -1, group)
                folder.chmod(0o750)
            for name in sorted(rows[role]):
                key = role + "/" + name
                if key not in before["present"]:
                    node.credential_file(
                        folder / name, data[key], group, 0o440, write=True
                    )
        hashes = {
            name: hashlib.sha256(value).hexdigest() for name, value in data.items()
        }
        node.credential_file(
            root / "complete", manifest(hashes), root.stat().st_gid, 0o600, write=True
        )
        for directory in (root / "web", root / "worker", root, root.parent):
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return inspect(root, marker, rows, group)


def service_claim(mode, packet, store, root, group):
    # A claim survives replacing or restoring a local receipt. Two operators
    # sharing a server cannot both dispatch the same create or start.
    marker = (packet["binding"] + "\n" + packet["attempt"] + "\n").encode()
    node.require(
        inspect(root, marker, public_tree(packet["profile"]), group)["state"]
        == "verified"
    )
    operation = packet["operation"]
    kind = operation["kind"]
    node.require(
        kind in ("create", "start")
        and re.fullmatch("[a-f0-9]{64}", operation["definition"])
        and (
            (kind == "create" and operation["uuid"] is None)
            or (kind == "start" and re.fullmatch("[a-z0-9]{1,64}", operation["uuid"]))
        )
    )
    name = packet["profile"]["name"]
    node.require(re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", name))
    claim = store.parent / (".ai-host-kit-route-" + name + "-" + kind)
    expected = manifest(
        dict(binding=packet["binding"], attempt=packet["attempt"], operation=operation)
    )
    if mode == "claim-observe":
        if not os.path.lexists(claim):
            return {"claim": "unspent"}
        node.credential_file(claim, expected, store.parent.stat().st_gid, 0o600)
        return {"claim": "spent"}
    node.require(mode == "claim-spend")
    node.credential_file(claim, expected, store.parent.stat().st_gid, 0o600, write=True)
    fd = os.open(claim.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return {"claim": "spent"}


def run(stage):
    public = json.loads(sys.stdin.buffer.readline(256 * 1024))
    db_packet = public["db_packet"]
    checker = node.execute
    if "preview_reservation_sha256" in db_packet["migration"]:
        checker = node.preview_execute
    node.require(
        os.geteuid() == 0
        and checker("credentials-observe", db_packet)["state"] == "verified"
    )
    uuid = node.Database(db_packet["migration"]).uuid
    store = Path("/root") / (".ai-host-kit-" + uuid + "-db")
    root = store.with_name(".ai-host-kit-" + uuid + "-runtime-app")
    if stage in ("claim-observe", "claim-spend"):
        return service_claim(stage, public, store, root, 1000)

    def receive():
        print("ready", flush=True)
        return json.loads(sys.stdin.buffer.readline(65536))

    return perform(stage, public, store, root, 1000, receive)


if __name__ == "__main__":
    try:
        print(json.dumps(run(sys.argv[-1]), separators=(",", ":")), flush=True)
    except (
        ValueError,
        KeyError,
        AttributeError,
        TypeError,
        OSError,
        subprocess.SubprocessError,
    ):
        sys.exit(1)
