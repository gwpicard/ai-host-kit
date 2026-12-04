"""Run the installed migration and test the staged role credentials against a real disposable database."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

ROOT = Path(__file__).resolve().parents[3]
PYTHON = "python@sha256:bf88c40985006a79ca25458159a4da1dffc457f9ae234e948b2d6df56ca5ebd2"
PG = "postgres@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73"


def run(cmd, *, data=None, timeout=40, env=None, required=True):
    proc = subprocess.run(cmd, input=data, capture_output=True, text=True, timeout=timeout, env=env)
    if required and proc.returncode:
        raise RuntimeError(f"{' '.join(cmd[:2])} returned {proc.returncode}")
    return proc


def docker(*args, **kw):
    return run(["docker", *args], **kw).stdout.strip()


def protected():
    ids = docker("ps", "-aq").split()
    rows = []
    if ids:
        lines = docker("inspect", "--format", "{{.Id}}|{{.Name}}|{{.State.Status}}|{{json .Mounts}}", *ids)
        for line in lines.splitlines():
            ident, name, state, mounts = line.split("|", 3)
            rows.append(
                (
                    ident,
                    name,
                    state,
                    sorted(
                        (m["Type"], m.get("Name", ""), m["Source"], m["Destination"])
                        for m in json.loads(mounts)
                    ),
                )
            )
    digest = hashlib.sha256(json.dumps(sorted(rows), separators=(",", ":")).encode()).hexdigest()
    return len(rows), digest


class Trial:
    def __init__(self, id):
        self.label = "org.ai-host-kit.preview-fixture=" + id
        self.base = "kit-preview-fixture-" + id[:12]
        self.db = self.base + "-db"
        self.net = self.base + "-net"
        self.vol = "ahk-pg-" + id[:12]
        self.controller = self.base + "-controller"
        self.migration_name = self.migration_label = self.migration_id = None
        self.attachment_reads = 0

    def close(self):
        if self.migration_label:
            ids = docker("ps", "-aq", "--no-trunc", "--filter", "label=" + self.migration_label).split()
            for cid in ids:
                identity = docker(
                    "inspect", "--format", "{{.Name}}|{{.Image}}|{{.HostConfig.NetworkMode}}", cid
                )
                assert identity == "/" + self.migration_name + "|" + self.image + "|none"
                docker("rm", "-fv", cid)
        for cid in docker("ps", "-aq", "--no-trunc", "--filter", "label=" + self.label).split():
            docker("rm", "-fv", cid)
        for network in docker("network", "ls", "-q", "--filter", "label=" + self.label).split():
            docker("network", "rm", network)
        for vol in docker("volume", "ls", "-q", "--filter", "label=" + self.label).split():
            docker("volume", "rm", vol)
        assert not docker("ps", "-aq", "--filter", "label=" + self.label)
        assert not docker("network", "ls", "-q", "--filter", "label=" + self.label)
        assert not docker("volume", "ls", "-q", "--filter", "label=" + self.label)

    def serve(self, request):
        cmd = request["cmd"]
        assert isinstance(cmd, list) and cmd[0] == "docker"
        op = cmd[1]
        allowed = False
        if op == "exec":
            allowed = cmd == [
                "docker",
                "exec",
                "-i",
                self.db_id,
                "psql",
                "-X",
                "-w",
                "-qAt",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "postgres",
                "-d",
                self.db_name,
            ]
        elif op == "image":
            allowed = cmd == [
                "docker",
                "image",
                "inspect",
                "--format",
                "{{json .Config.Volumes}}",
                self.image,
            ]
        elif op == "inspect":
            allowed = cmd == [
                "docker",
                "inspect",
                "--type",
                "container",
                "--format",
                "{{.Id}}|{{json .NetworkSettings.Networks}}",
                self.db,
            ] or (
                self.migration_id
                and cmd
                == [
                    "docker",
                    "inspect",
                    "--format",
                    "{{.Name}}|{{.Image}}|{{.HostConfig.NetworkMode}}|{{json .Mounts}}",
                    self.migration_id,
                ]
            )
        elif op == "ps":
            allowed = cmd[2:5] == ["-aq", "--no-trunc", "--filter"] and cmd[5] in (
                "label=" + self.migration_label,
                "name=^/" + self.migration_name + "$",
            )
        elif op == "create":
            mount = (
                "type=bind,src="
                + self.mount
                + "/"
                + "w"
                + "/socket,dst=/run/kit-preview-postgres,readonly"
            )
            valid = [
                "docker",
                "create",
                "--name",
                self.migration_name,
                "--label",
                self.migration_label,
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
                mount,
                "-e",
                "MIGRATION_DATABASE_URL",
                self.image,
                "migrate",
            ]
            allowed = cmd == valid and re.fullmatch(
                "postgresql://tool_owner:[A-Za-z0-9_-]{32,100}@localhost:5432/"
                + self.db_name
                + r"\?host=%2Frun%2Fkit-preview-postgres",
                request["migration_url"] or "",
            )
        elif op in ("start", "wait", "rm"):
            allowed = self.migration_id and cmd == [
                "docker",
                op,
                *(["-f", "-v"] if op == "rm" else []),
                self.migration_id,
            ]
        assert allowed
        if op != "exec":
            assert request["data"] is None
        if op != "create":
            assert request["migration_url"] is None
        env = dict(os.environ, MIGRATION_DATABASE_URL=request["migration_url"]) if op == "create" else None
        result = run(cmd, data=request["data"], timeout=min(220, request["timeout"]), env=env, required=False)
        if result.returncode:
            known = (
                "mounts denied",
                "bind source path does not exist",
                "permission denied",
                "read-only file system",
                "no such container",
                "no such image",
                "operation not permitted",
            )
            category = next((cause for cause in known if cause in result.stderr.lower()), "details withheld")
            print("Fixture Docker operation returned", op, result.returncode, category, flush=True)
            return dict(id=request["id"], ok=False, output="")
        if op == "create":
            self.migration_id = result.stdout.strip()
            assert re.fullmatch("[0-9a-f]{64}", self.migration_id)
            glance = docker(
                "inspect",
                "--format",
                "{{.HostConfig.NetworkMode}}|{{.HostConfig.ReadonlyRootfs}}|{{.Config.User}}|{{json .Mounts}}",
                self.migration_id,
            )
            mode, ro, user, mounts = glance.split("|", 3)
            mounts = json.loads(mounts)
            assert mode == "none" and ro == "true" and user == "1000:1000" and len(mounts) == 1
            assert (
                mounts[0]["Type"] == "bind"
                and mounts[0]["Destination"] == "/run/kit-preview-postgres"
                and mounts[0]["RW"] is False
            )
        if op == "inspect" and cmd[-1] == self.db:
            self.attachment_reads += 1
        return dict(id=request["id"], ok=True, output=result.stdout)

    def fixture(self, work, target):
        packet = {"target": target, "root": self.mount, "volume": self.vol, "address": self.addr}
        digest = hashlib.sha256(
            json.dumps(target, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        self.migration_name = "ahk-preview-migrate-" + digest[:24]
        self.migration_label = "org.ai-host-kit.preview-migration=" + digest
        with subprocess.Popen(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--name",
                self.controller,
                "--log-driver",
                "none",
                "--label",
                self.label,
                "--pull",
                "never",
                "--network",
                self.net,
                "--read-only",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "CHOWN",
                "--cap-add",
                "DAC_OVERRIDE",
                "--security-opt",
                "no-new-privileges",
                "--memory",
                "96m",
                "--pids-limit",
                "32",
                "--cpus",
                "0.25",
                "--mount",
                f"type=volume,src={self.vol},dst={self.mount},volume-nocopy",
                "--mount",
                f"type=bind,src={work},dst=/fixture,readonly",
                "--entrypoint",
                "python3",
                PYTHON,
                "-B",
                "-u",
                "/fixture/preview_migration_linux_fixture.py",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as proc:
            proc.stdin.write(json.dumps(packet) + "\n")
            proc.stdin.flush()
            lock = threading.Lock()

            def respond(req):
                try:
                    output = self.serve(req)
                except BaseException as e:
                    print("Fixture transport failed:", req["cmd"][1], type(e).__name__, flush=True)
                    output = dict(id=req["id"], ok=False, output="")
                with lock:
                    if proc.poll() is None:
                        proc.stdin.write(json.dumps(output) + "\n")
                        proc.stdin.flush()

            evidence = None
            with ThreadPoolExecutor(max_workers=5) as pool:
                try:
                    for line in proc.stdout:
                        row = json.loads(line)
                        if "id" in row:
                            pool.submit(respond, row)
                        elif "fixture_error" in row:
                            print("Linux fixture stopped:", row["fixture_error"], flush=True)
                        else:
                            evidence = row
                except BaseException:
                    # Release the pending wait and controller before joining the kit-owned transport threads.
                    self.close()
                    raise
            assert (
                proc.wait(timeout=20) == 0 and evidence and evidence["staged"] and evidence["removed_socket"]
            )
            return evidence

    def verify_role(self, role):
        role_dir = self.mount + "/.ai-host-kit-" + self.db + "-runtime-db/" + role
        script = Path(__file__).with_name("preview_migration_role.sh").read_text()
        docker(
            "run",
            "--rm",
            "--pull",
            "never",
            "--name",
            self.base + "-" + role,
            "--log-driver",
            "none",
            "--label",
            self.label,
            "--network",
            self.net,
            "--read-only",
            "--user",
            "1000:1000",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "40",
            "--memory",
            "112m",
            "--cpus",
            "0.25",
            "--mount",
            f"type=bind,src={role_dir},dst=/settings,readonly",
            "--entrypoint",
            "sh",
            self.image,
            "-ec",
            script,
            "role-check",
            role,
        )

    def run(self, work, target):
        self.image = target["image"]
        self.db_name = "synthetic_preview"
        docker("network", "create", "--internal", "--label", self.label, self.net)
        docker("volume", "create", "--label", self.label, self.vol)
        self.mount = docker("volume", "inspect", "--format", "{{.Mountpoint}}", self.vol)
        assert Path(self.mount).parent.name == self.vol
        pgdata = docker("image", "inspect", PG, "--format", "{{json .Config.Volumes}}")
        paths = list(json.loads(pgdata))
        assert len(paths) == 1
        self.db_id = docker(
            "run",
            "-d",
            "--label",
            self.label,
            "--name",
            self.db,
            "--pull",
            "never",
            "--network",
            self.net,
            "--memory",
            "320m",
            "--cpus",
            "0.6",
            "--pids-limit",
            "100",
            "--tmpfs",
            paths[0] + ":rw,size=160m",
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            "POSTGRES_DB",
            "-e",
            "POSTGRES_INITDB_ARGS",
            "--log-driver",
            "none",
            PG,
            env=dict(
                os.environ,
                POSTGRES_PASSWORD=secrets.token_urlsafe(34),
                POSTGRES_DB=self.db_name,
                POSTGRES_INITDB_ARGS="--auth-host=scram-sha-256 --auth-local=trust",
            ),
        )
        for _ in range(60):
            if (
                run(
                    [
                        "docker",
                        "exec",
                        self.db,
                        "pg_isready",
                        "-h",
                        "127.0.0.1",
                        "-U",
                        "postgres",
                        "-d",
                        self.db_name,
                    ],
                    required=False,
                ).returncode
                == 0
            ):
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("PostgreSQL readiness timeout")
        configure = docker(
            "exec", self.db, "psql", "-U", "postgres", "-d", self.db_name, "-Atc", "SHOW server_version"
        )
        endpoint = json.loads(docker("inspect", "--format", "{{json .NetworkSettings.Networks}}", self.db))[
            self.net
        ]
        self.addr = endpoint["IPAddress"]
        target.update(
            uuid=self.db,
            database=self.db_name,
            attachment=dict(container=self.db_id, network=endpoint["NetworkID"]),
        )
        checked = self.fixture(work, target)
        assert self.attachment_reads >= 2 and self.attachment_reads % 2 == 0
        self.verify_role("web")
        self.verify_role("worker")
        return {
            "postgres_version": configure,
            "migrations": checked["complete"]["migrations"],
            "roles": checked["complete"]["roles"],
            "queues": checked["complete"]["queues"],
            "network_none": True,
            "readonly_root": True,
            "uid_gid_1000": True,
            "bound_readonly_socket_mount": True,
            "engine_socket_exposed": False,
            "database_attachment_checks": self.attachment_reads,
            "socket_and_container_removed": True,
            "web_worker_logins_verified": True,
        }


def main(args):
    systems = Path(args.skills)
    sys.path.insert(0, str(systems / "go-live/scripts"))
    import migrate

    _, target = migrate.committed_inputs(args.repo, args.commit)
    target.update(image=args.app_image, server="synthetic", preview_reservation_sha256="e" * 64)
    labels = json.loads(docker("image", "inspect", "--format", "{{json .Config.Labels}}", args.app_image))
    assert (
        labels["org.opencontainers.image.revision"] == args.commit
        and labels["org.ai-host-kit.context"] == target["context"]
    )
    assert re.fullmatch("sha256:[0-9a-f]{64}", args.app_image)
    assert docker("info", "--format", "{{.OSType}}") == "linux"
    before = protected()
    assert (args.protected_sha256 is None or before[1] == args.protected_sha256) and not args.receipt.exists()
    trial = Trial(uuid.uuid4().hex)
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as work:
        work = Path(work).resolve()
        for name in ("migration_node.py", "preview_migration_node.py"):
            shutil.copyfile(systems / "go-live/scripts" / name, work / name)
        shutil.copyfile(
            Path(__file__).with_name("preview_migration_linux_fixture.py"),
            work / "preview_migration_linux_fixture.py",
        )
        try:
            outcome = trial.run(work, target)
        finally:
            trial.close()
    assert protected() == before
    result = dict(
        scope="Disposable Linux/PostgreSQL starter migration via the shipped preview socket",
        **outcome,
        app_commit=args.commit,
        app_image=args.app_image,
        postgres_image=PG,
        linux_fixture_image=PYTHON,
        host_commit=run(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).stdout.strip(),
        completed_utc=datetime.now(timezone.utc).isoformat(),
        seconds=round(time.monotonic() - started, 2),
        protected_containers=before[0],
        protected_sha256=before[1],
        cleanup_verified=True,
        limits="No provider, DNS or public audience was exercised. The trusted Linux fixture delegates its Docker command transport to the local harness.",
    )
    with args.receipt.open("x") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(
        "Verified the exact starter migrations, database accounts, queues, and staged web and worker logins on disposable PostgreSQL."
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("repo", "skills", "receipt"):
        p.add_argument("--" + name, type=Path, required=True)
    for name in ("commit", "app-image"):
        p.add_argument("--" + name, required=True)
    p.add_argument(
        "--protected-sha256", help="Require this previously observed container and mount fingerprint."
    )
    args = p.parse_args()

    def interrupt(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    main(args)
