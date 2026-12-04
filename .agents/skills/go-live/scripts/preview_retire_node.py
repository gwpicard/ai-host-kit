"""Read and retire only the reviewed stopped PR database volume and its Host-owned credentials."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import urllib.request


def require(value):
    if not value:
        raise ValueError("Selected preview resources changed")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def docker(*args):
    return subprocess.check_output(
        ["docker", *args], stderr=subprocess.DEVNULL, text=True, timeout=30
    ).strip()


def metadata(server):
    require(os.geteuid() == 0)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open("http://169.254.169.254/hetzner/v1/metadata/instance-id", timeout=5) as reply:
        require(reply.read(64).decode("ascii").strip() == server)


def directory(path, mode):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == mode)


def checked_file(path, mode, *, group=None):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == mode
            and (group is None or info.st_gid == group)
            and 0 < info.st_size <= 4096
        )
        body = stream.read(4097)
        require(len(body) == info.st_size)
        return body


def role_files(root, packet, group):
    target = packet["target"]
    store = root / (".ai-host-kit-" + target["uuid"] + "-db")
    mounted = root / (".ai-host-kit-" + target["uuid"] + "-runtime-db")
    require(
        re.fullmatch(r"[a-z][a-z0-9_]{0,62}", target["database"])
        and re.fullmatch(r"[a-f0-9]{32}", packet["attempt"])
    )
    accounts = ["tool_owner", "tool_app"] + (["tool_auth"] if target["auth"] else [])
    directory(store, 0o700)
    require({p.name for p in store.iterdir()} == {"target", *accounts})
    require(checked_file(store / "target", 0o600) == (digest(target) + "\n").encode())
    passwords = {}
    for role in accounts:
        password = checked_file(store / role, 0o600)
        require(re.fullmatch(rb"[A-Za-z0-9_-]{32,100}\n", password))
        passwords[role] = password[:-1].decode("ascii")
    directory(mounted, 0o700)
    require({p.name for p in mounted.iterdir()} == {"attempt", "web", "worker"})
    require(
        checked_file(mounted / "attempt", 0o600)
        == (digest(target) + "\n" + packet["attempt"] + "\n").encode()
    )
    files = [store / "target", *(store / role for role in accounts), mounted / "attempt"]
    for role in ["web", "worker"]:
        folder = mounted / role
        directory(folder, 0o750)
        require(folder.stat().st_gid == group and {p.name for p in folder.iterdir()} == {"settings"})
        variables = {"DATABASE_URL": "tool_app"}
        if role == "web" and target["auth"]:
            variables["AUTH_DATABASE_URL"] = "tool_auth"
        expected = "".join(
            f"export {name}=postgresql://{account}:{passwords[account]}@{target['uuid']}:5432/{target['database']}\n"
            for name, account in variables.items()
        )
        require(checked_file(folder / "settings", 0o440, group=group) == expected.encode("ascii"))
        files.append(folder / "settings")
    return files, [mounted / "web", mounted / "worker", mounted, store]


def identify_volume(name):
    if name not in docker("volume", "ls", "-q").splitlines():
        return None
    data = json.loads(docker("volume", "inspect", "--format", "{{json .}}", name))
    require(
        data["Name"] == name
        and data["Driver"] == "local"
        and data["Scope"] == "local"
        and not data["Options"]
        and isinstance(data["CreatedAt"], str)
        and data["CreatedAt"]
    )
    mount = Path(data["Mountpoint"])
    docker_root = Path(docker("info", "--format", "{{.DockerRootDir}}"))
    require(
        docker_root.is_absolute()
        and mount.is_absolute()
        and mount.resolve() == (docker_root.resolve() / "volumes" / name / "_data")
    )
    info = mount.lstat()
    require(stat.S_ISDIR(info.st_mode))
    return digest(
        [
            data["Name"],
            data["Driver"],
            data["Scope"],
            data["CreatedAt"],
            data["Labels"],
            str(mount),
            info.st_dev,
            info.st_ino,
        ]
    )


def unused(uuid, volume, protected):
    docker_root = Path(docker("info", "--format", "{{.DockerRootDir}}"))
    require(docker_root.is_absolute())
    protected = [path.resolve() for path in [*protected, docker_root / "volumes" / volume / "_data"]]
    ids = docker("ps", "-aq", "--no-trunc").splitlines()
    require(all(re.fullmatch("[a-f0-9]{64}", v) for v in ids))
    # One read per batch. Only mount metadata is inspected, never a container's environment.
    for offset in range(0, len(ids), 32):
        lines = docker(
            "inspect", "--format", "{{.Name}}|{{json .Mounts}}", *ids[offset : offset + 32]
        ).splitlines()
        require(len(lines) == len(ids[offset : offset + 32]))
        for line in lines:
            name, raw = line.split("|", 1)
            require(name != "/" + uuid)
            for mount in json.loads(raw):
                require(mount.get("Name") != volume)
                if mount["Type"] == "bind":
                    source = Path(mount["Source"]).resolve()
                    require(
                        all(
                            source != p and source not in p.parents and p not in source.parents
                            for p in protected
                        )
                    )


def observe(root, packet, group):
    target = packet["target"]
    uuid = target["uuid"]
    require(
        re.fullmatch(r"[a-f0-9]{32}", packet["attempt"])
        and re.fullmatch(r"[A-Za-z0-9-]{1,64}", uuid)
        and re.fullmatch(r"[a-f0-9]{64}", target["preview_reservation_sha256"])
    )
    volume = "postgres-data-" + uuid
    roots = [root / (".ai-host-kit-" + uuid + "-db"), root / (".ai-host-kit-" + uuid + "-runtime-db")]
    # The validated directory tree moves as a unit under the same root for resumable cleanup.
    trash = root / (".ai-host-kit-" + uuid + "-retiring-" + packet["attempt"])
    protected = roots + [trash]
    unused(uuid, volume, protected)
    return volume, identify_volume(volume), roots, trash


def paths_for_move(roots, trash):
    return [(path, trash / path.name) for path in roots]


def retire(stage, packet, *, root=Path("/root"), group=1000, configurations=Path("/data/coolify/databases")):
    volume, fingerprint, roots, trash = observe(root, packet, group)
    expected = packet.get("volume_sha256")
    if stage == "plan":
        require(fingerprint and not os.path.lexists(trash))
        role_files(root, packet, group)
        return {"volume_sha256": fingerprint}
    require(re.fullmatch("[a-f0-9]{64}", expected or ""))
    require(not os.path.lexists(configurations / packet["target"]["uuid"]))
    if stage == "gone":
        require(fingerprint is None and not any(os.path.lexists(path) for path in [*roots, trash]))
        return {"gone": True}
    require(stage == "clean" and fingerprint in (expected, None))
    if not os.path.lexists(trash):
        if not any(os.path.lexists(path) for path in roots):
            # A previous completed cleanup must also have removed the exact volume.
            require(fingerprint is None)
            return {"gone": True}
        role_files(root, packet, group)
        trash.mkdir(mode=0o700)
    directory(trash, 0o700)
    if not any(trash.iterdir()) and not any(os.path.lexists(p) for p in roots):
        require(fingerprint is None)
        trash.rmdir()
        return {"gone": True}
    # Quarantine only the two previously validated credential directories. If interrupted between
    # renames, restore the original layout for a full content check before attempting any removal.
    pairs = paths_for_move(roots, trash)
    allowed = {t.name for _, t in pairs}
    require({p.name for p in trash.iterdir()} <= allowed | {"verified"})
    marker = trash / "verified"
    if not os.path.lexists(marker):
        for old, new in pairs:
            require(os.path.lexists(old) != os.path.lexists(new))
            if os.path.lexists(new):
                new.rename(old)
        role_files(root, packet, group)
        for old, new in pairs:
            old.rename(new)
        files, _ = role_files(trash, packet, group)
        stable = {
            str(path.relative_to(trash)): hashlib.sha256(path.read_bytes()).hexdigest() for path in files
        }
        marker_data = {"operation": digest([packet["target"], packet["attempt"], expected]), "files": stable}
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump(marker_data, stream)
            stream.flush()
            os.fsync(stream.fileno())
    require(not any(os.path.lexists(p) for p in roots))
    sealed = json.loads(checked_file(marker, 0o600))
    require(sealed["operation"] == digest([packet["target"], packet["attempt"], expected]))
    if fingerprint is not None:
        # Docker refuses removal while another container holds this volume. Do not force.
        unused(packet["target"]["uuid"], volume, [*roots, trash])
        require(identify_volume(volume) == expected)
        require(docker("volume", "rm", volume) == volume and identify_volume(volume) is None)
    # Only the sealed, root-owned quarantine is eligible. Never recurse into an unexpected entry.
    store, mounted = [dest for _, dest in pairs]
    allowed_files = {
        store: ["target", "tool_owner", "tool_app"] + (["tool_auth"] if packet["target"]["auth"] else []),
        mounted / "web": ["settings"],
        mounted / "worker": ["settings"],
        mounted: ["attempt"],
    }
    for folder, names in allowed_files.items():
        if not os.path.lexists(folder):
            continue
        directory(folder, 0o750 if folder.parent == mounted else 0o700)
        permitted = set(names) | ({"web", "worker"} if folder == mounted else set())
        require({p.name for p in folder.iterdir()} <= permitted)
        for name in names:
            path = folder / name
            if os.path.lexists(path):
                content = checked_file(
                    path, 0o440 if name == "settings" else 0o600, group=group if name == "settings" else None
                )
                require(hashlib.sha256(content).hexdigest() == sealed["files"][str(path.relative_to(trash))])
                path.unlink()
        folder.rmdir()
    marker.unlink()
    trash.rmdir()
    return retire("gone", packet, root=root, group=group, configurations=configurations)


if __name__ == "__main__":
    try:
        packet = json.load(sys.stdin)
        metadata(packet["target"]["server"])
        # The same host lock serialises independent clients and any residual preview migrations.
        name = "ahk-preview-migrate-" + digest(packet["target"])[:24]
        fd = os.open("/run/lock/" + name, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
        try:
            require(os.fstat(fd).st_uid == 0 and stat.S_ISREG(os.fstat(fd).st_mode))
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print(json.dumps(retire(sys.argv[1], packet)))
        finally:
            os.close(fd)
    except Exception:
        sys.exit(1)
