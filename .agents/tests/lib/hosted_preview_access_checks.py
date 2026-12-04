"""Use two synthetic sessions and a local HTTPS gate. No credential, provider or external network access."""

from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

root = Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else root / ".agents/skills"
sys.path.insert(0, str(skills / "go-live/scripts"))
import hosted_preview_access as gate

t = TestCase()
host = "pr33.preview.example"
origin = "https://" + host
revision = "f" * 40
public = "93.184.216.34"
scope = {"commit": revision, "database": "ok", "jobs": "ok", "status": "ok"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        assert self.headers["host"] == host and self.path == "/api/health"
        cookie = self.headers.get("Cookie")
        self.server.requests.append(cookie)
        if self.server.closed:
            status = self.server.closed
        elif cookie == "gate=reviewer":
            status = 200
        elif cookie == "gate=outsider":
            status = self.server.outside
        elif cookie is None:
            status = self.server.anon
        else:
            status = 401
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "https://unrelated.example/private")
        self.end_headers()
        if status == 200:
            self.wfile.write(json.dumps(scope).encode())


def run(tmp):
    key, cert = tmp / "key", tmp / "crt"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=" + host,
            "-addext",
            "subjectAltName=DNS:" + host,
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        capture_output=True,
        check=True,
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, keyfile=key)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    server.requests = []
    server.anon = 401
    server.outside = 403
    server.closed = 0
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    pull = {"id": "PR_1", "number": 33, "state": "OPEN", "headRefOid": revision}
    binding = {
        "repository": "example/tool",
        "pull": 33,
        "pull_id": "PR_1",
        "commit": revision,
        "live_uuid": "live",
        "preview_server": 1,
        "place_sha256": "a" * 64,
        "body": {"postgres_db": "pr33"},
    }
    plan = {"binding": binding, "nonce": "a" * 32}
    pf = gate.pg.fingerprint(plan)
    tool = json.loads((root / ".agents/tests/fixtures/contracts/handover/valid.json").read_bytes())
    roles = {"web": ["DATABASE_URL"], "worker": ["DATABASE_URL"]}
    target = {
        "uuid": "preview",
        "database": "pr33",
        "server": "1",
        "commit": revision,
        "place_sha256": "a" * 64,
        "preview_reservation_sha256": pf,
    }
    source = {
        "commit": revision,
        "hashes": {"001.sql": "f" * 64},
        "auth": False,
        "schedules": [],
        "context": "c" * 64,
    }
    target.update(
        source, image="sha256:" + "a" * 64, tag="ai-host-kit/" + tool["tool"]["name"] + ":" + revision
    )
    migrated = {
        "verification": {"roles": 2, "queues": 0, "migrations": 1},
        "state": "verified",
        "target": target,
        "roles": roles,
        "mounts": gate.migration.handoff(target, roles),
    }
    reserved = {"state": "reserved", "plan_sha256": pf, "uuid": "preview"}
    args = SimpleNamespace(
        repo=tmp,
        migration=tmp / "preview.migration.json",
        stage="check",
        origin=origin,
        receipt=tmp / "open.json",
        reviewer_session=tmp / "reviewer",
        outsider_session=tmp / "outsider",
    )

    def save(path, data):
        path.write_text(json.dumps(data))
        path.chmod(0o600)

    def write_session(path, cookie):
        save(path, {"origin": origin, "cookie": "gate=" + cookie})

    save(args.migration, migrated)
    save(tmp / "preview.plan.json", plan)
    save(tmp / "preview.reservation.json", reserved)
    write_session(args.reviewer_session, "reviewer")
    write_session(args.outsider_session, "outsider")
    health = {
        "health": {"path": "/api/health", "commit_env": "SOURCE_COMMIT", "checks": ["database", "worker"]}
    }
    dns = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (public, 443))]

    def connect(address, timeout):
        assert address == (public, 443) and timeout == 5
        raw = socket.socket()
        raw.settimeout(timeout)
        raw.connect(server.server_address)
        return raw

    try:
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, SSL_CERT_FILE=str(cert)))
            stack.enter_context(patch.object(socket, "getaddrinfo", return_value=dns))
            stack.enter_context(patch.object(socket, "create_connection", side_effect=connect))
            read = stack.enter_context(
                patch.object(gate.runtime.reservation, "pull_state", return_value=("example/tool", pull))
            )
            stack.enter_context(
                patch.object(
                    gate.migration.migrate, "committed_inputs", return_value=(dict(tool, **health), source)
                )
            )
            for invalid in (
                "http://" + host,
                origin + ":443",
                origin + "/health",
                "https://user@" + host,
                "https://100.64.0.1",
                "https://site.test.internal",
            ):
                with t.assertRaises(gate.pg.Refused):
                    gate.origin(invalid)
            with (
                patch.object(socket, "getaddrinfo", return_value=dns + [(0, 0, 0, "", ("127.0.0.1", 443))]),
                t.assertRaises(gate.pg.Refused),
            ):
                gate.execute(args)
            elsewhere = tmp / "elsewhere"
            save(elsewhere, {"origin": "https://other.example", "cookie": "gate=reviewer"})
            with patch.object(args, "reviewer_session", elsewhere), t.assertRaises(gate.pg.Refused):
                gate.execute(args)
            with (
                patch.object(args, "outsider_session", args.reviewer_session),
                t.assertRaises(gate.pg.Refused),
            ):
                gate.execute(args)
            sym = tmp / "symlink"
            sym.symlink_to(args.reviewer_session)
            with patch.object(args, "reviewer_session", sym), t.assertRaises(OSError):
                gate.execute(args)
            args.reviewer_session.chmod(0o644)
            with t.assertRaises(gate.pg.Refused):
                gate.execute(args)
            args.reviewer_session.chmod(0o600)
            assert not server.requests
            for anon, outside in ((302, 403), (200, 403), (401, 401), (403, 200)):
                server.anon = anon
                server.outside = outside
                with t.assertRaises(gate.pg.Refused):
                    gate.execute(args)
                assert not args.receipt.exists()
            server.anon = 401
            server.outside = 403
            with patch.dict(scope, commit="d" * 40), t.assertRaises(gate.pg.Refused):
                gate.execute(args)
            with patch.dict(scope, jobs="stale"), t.assertRaises(gate.pg.Refused):
                gate.execute(args)
            with patch.dict(os.environ, SSL_CERT_FILE=str(tmp / "missing")), t.assertRaises(ssl.SSLError):
                gate.execute(args)
            stale = dict(pull, headRefOid="e" * 40)
            with (
                patch.object(
                    gate.runtime.reservation,
                    "pull_state",
                    side_effect=[("example/tool", pull), ("example/tool", stale)],
                ),
                t.assertRaises(gate.pg.Refused),
            ):
                gate.execute(args)
            server.requests.clear()
            gate.execute(args)
            assert server.requests == [None, "gate=outsider", "gate=reviewer", None]
            first = gate.pg.host_fit.rv.read_json(args.receipt)
            assert first["reviewer_health"] == "passed" and first["commit"] == revision
            assert not any(x in args.receipt.read_text() for x in ("gate=reviewer", "gate=outsider"))
            args.access_receipt = args.receipt
            args.receipt = tmp / "closed.json"
            args.stage = "check-closed"
            server.requests.clear()
            with t.assertRaises(gate.pg.Refused):
                gate.execute(args)
            assert not server.requests
            pull["headRefOid"] = "d" * 40
            with t.assertRaises(gate.pg.Refused):
                gate.execute(args)
            server.closed = 404
            with patch.object(args, "origin", "https://another.example"), t.assertRaises(gate.pg.Refused):
                gate.execute(args)
            save(tmp / "preview.reservation.json", dict(reserved, uuid="wrong"))
            with t.assertRaises(gate.pg.Refused):
                gate.execute(args)
            save(tmp / "preview.reservation.json", reserved)
            gate.execute(args)
            assert all(v is None for v in server.requests)
            closed = gate.pg.host_fit.rv.read_json(args.receipt)
            assert (
                closed["previous_observation_sha256"] == gate.pg.fingerprint(first)
                and closed["anonymous_http"] == 404
            )
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


with tempfile.TemporaryDirectory() as name:
    run(Path(name))
print(
    "Verified gate sessions over local TLS, health and PR identity, anonymous and outsider denials, and credential-free closure checks."
)
