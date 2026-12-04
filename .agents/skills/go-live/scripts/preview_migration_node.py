"""Confine one PR migration image to one verified PostgreSQL endpoint on the preview server."""

from contextlib import contextmanager
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import select
import socket
import socketserver
import stat
import subprocess
import threading

import migration_node as node

SOCKET = ".s.PGSQL.5432"
MOUNT = "/run/kit-preview-postgres"


class Relay(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = False  # server_close waits for every bounded connection to shut down.

    def __init__(self, path, connect):
        self.connect = connect
        self.closing = threading.Event()
        self.capacity = threading.BoundedSemaphore(12)
        super().__init__(str(path), Stream)

    def verify_request(self, request, address):
        return self.capacity.acquire(blocking=False)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.capacity.release()

    def handle_error(self, request, address):
        pass  # Database traffic, connection details and credentials stay private.


class Stream(socketserver.BaseRequestHandler):
    def handle(self):
        with self.server.connect() as database:
            self.request.settimeout(3)
            database.settimeout(3)
            other = {self.request: database, database: self.request}
            while not self.server.closing.is_set():
                for source in select.select(list(other), [], [], 0.25)[0]:
                    data = source.recv(65536)
                    if not data:
                        return
                    other[source].sendall(data)


@contextmanager
def relay(path, connect, group):
    with Relay(path, connect) as server:
        os.chown(path, -1, group)
        path.chmod(0o660)
        thread = threading.Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.closing.set()
            server.shutdown()
            thread.join()
            path.unlink(missing_ok=True)


def endpoint(db, address):
    # Inspect before and after the TCP connection. A recycled container name or reassigned IP is insufficient.
    attach = db.plan["attachment"]
    ip = ipaddress.IPv4Address(address)
    node.require(not (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local))
    address = str(ip)

    def check():
        fields = node.run(
            [
                "docker",
                "inspect",
                "--type",
                "container",
                "--format",
                "{{.Id}}|{{json .NetworkSettings.Networks}}",
                db.uuid,
            ]
        ).split("|", 1)
        networks = list(json.loads(fields[1]).values())
        node.require(
            fields[0] == attach["container"]
            and len(networks) == 1
            and networks[0]["NetworkID"] == attach["network"]
            and networks[0]["IPAddress"] == address
        )

    def connect():
        check()
        conn = socket.create_connection((address, 5432), timeout=3)
        try:
            check()
        except BaseException:
            conn.close()
            raise
        return conn

    return connect


def layout(db):
    binding = db.fingerprint()
    name = "ahk-preview-migrate-" + binding[:24]
    return name, "org.ai-host-kit.preview-migration=" + binding, Path("/run") / name


@contextmanager
def locked(db):
    name, _, _ = layout(db)
    fd = os.open("/run/lock/" + name, os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR, 0o600)
    try:
        info = os.fstat(fd)
        node.require(
            stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600
        )
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def directory(path, group, mode):
    info = path.lstat()
    node.require(
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and info.st_gid == group
        and stat.S_IMODE(info.st_mode) == mode
    )


def clean(db, group=1000):
    name, label, work = layout(db)
    ids = node.run(["docker", "ps", "-aq", "--no-trunc", "--filter", "label=" + label]).splitlines()
    named = node.run(["docker", "ps", "-aq", "--no-trunc", "--filter", "name=^/" + name + "$"]).splitlines()
    node.require(len(ids) <= 1 and ids == named)
    if ids:
        cid = ids[0]
        node.require(re.fullmatch("[a-f0-9]{64}", cid))
        # Never inspect/serialize Config.Env: that contains the short-lived container's migration password.
        fields = node.run(
            [
                "docker",
                "inspect",
                "--format",
                "{{.Name}}|{{.Image}}|{{.HostConfig.NetworkMode}}|{{json .Mounts}}",
                cid,
            ]
        ).split("|", 3)
        mounts = json.loads(fields[3])
        node.require(fields[:3] == ["/" + name, db.plan["image"], "none"] and len(mounts) == 1)
        mount = mounts[0]
        node.require(
            mount["Type"] == "bind"
            and mount["Source"] == str(work / "socket")
            and mount["Destination"] == MOUNT
            and mount["RW"] is False
        )
        node.run(["docker", "rm", "-f", "-v", cid])
    node.require(not node.run(["docker", "ps", "-aq", "--no-trunc", "--filter", "label=" + label]))
    if not os.path.lexists(work):
        return
    directory(work, os.getegid(), 0o700)
    node.require({p.name for p in work.iterdir()} <= {"socket"})
    folder = work / "socket"
    if os.path.lexists(folder):
        info = folder.lstat()
        node.require(
            stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_gid in (os.getegid(), group)
            and stat.S_IMODE(info.st_mode) in (0o700, 0o710)
        )
        node.require({p.name for p in folder.iterdir()} <= {SOCKET})
        path = folder / SOCKET
        if os.path.lexists(path):
            info = path.lstat()
            node.require(stat.S_ISSOCK(info.st_mode) and info.st_uid == os.geteuid())
            path.unlink()
        folder.rmdir()
    work.rmdir()


def migrate(db, store, address, group=1000):
    name, label, work = layout(db)
    node.require(not os.path.lexists(work))
    volumes = json.loads(
        node.run(["docker", "image", "inspect", "--format", "{{json .Config.Volumes}}", db.plan["image"]])
    )
    node.require(not volumes)
    work.mkdir(mode=0o700)
    try:
        os.chown(work, -1, os.getegid())
        folder = work / "socket"
        folder.mkdir(mode=0o700)
        os.chown(folder, -1, group)
        folder.chmod(0o710)
        with relay(folder / SOCKET, endpoint(db, address), group):
            password = node.private_file(store / "tool_owner")
            env = dict(
                os.environ,
                MIGRATION_DATABASE_URL=f"postgresql://tool_owner:{password}@localhost:5432/{db.name}?host=%2Frun%2Fkit-preview-postgres",
            )
            command = [
                "docker",
                "create",
                "--name",
                name,
                "--label",
                label,
                "--pull",
                "never",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--user",
                "1000:1000",
                "--memory",
                "512m",
                "--pids-limit",
                "128",
                "--cpus",
                "1",
                "--log-driver",
                "none",
                "--mount",
                f"type=bind,src={folder},dst={MOUNT},readonly",
                "-e",
                "MIGRATION_DATABASE_URL",
                db.plan["image"],
                "migrate",
            ]
            cid = subprocess.check_output(
                command, env=env, stderr=subprocess.DEVNULL, text=True, timeout=30
            ).strip()
            node.require(re.fullmatch("[a-f0-9]{64}", cid))
            node.run(["docker", "start", cid])
            node.require(node.run(["docker", "wait", cid], timeout=210) == "0")
    finally:
        clean(db, group)


class PreviewDatabase(node.Database):
    def __init__(self, plan):
        super().__init__(plan)
        if "attachment" in plan:
            # Keep trusted SQL on the original container even if Coolify reassigns its name after inspection.
            self.sql_container = plan["attachment"]["container"]
            node.require(re.fullmatch("[a-f0-9]{64}", self.sql_container))

    def migrate(self, store, network, address):
        migrate(self, store, address)


def execute(stage, packet):
    node.require(os.geteuid() == 0)
    plan = packet["migration"] if stage.startswith("credentials-") else packet
    node.require(re.fullmatch("[a-f0-9]{64}", plan["preview_reservation_sha256"]))
    if stage not in ("apply", "credentials-write", "preview-clean"):
        return node.execute(stage, packet, database_class=PreviewDatabase)
    metadata = node.urllib.request.build_opener(node.urllib.request.ProxyHandler({}))
    with metadata.open("http://169.254.169.254/hetzner/v1/metadata/instance-id", timeout=5) as response:
        node.require(response.read(64).decode("ascii").strip() == plan["server"])
    db = PreviewDatabase(plan)
    with locked(db):
        if stage == "preview-clean":
            clean(db)
            return {"cleaned": True}
        return node.execute(stage, packet, database_class=PreviewDatabase)
