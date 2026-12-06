"""Rehearse the protected launcher, service create and start without a provider or Docker."""

from contextlib import ExitStack, nullcontext, redirect_stdout
import copy
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / ".agents/skills/go-live/scripts"))
import runtime_service as service
import runtime_settings as settings
import runtime_profile as profile
import runtime_node as node

test = TestCase()
commit = "1" * 40
image = "sha256:" + "2" * 64
db_body = dict(
    name="demo-postgres",
    server_uuid="server",
    destination_uuid="destination",
    project_uuid="project",
    environment_uuid="environment",
)
migration = dict(
    uuid="db123",
    tag="ai-host-kit/demo:" + commit,
    commit=commit,
    image=image,
    server="123",
    database_target=db_body,
)
place = dict(
    place={"name": "test-place"},
    infrastructure={
        "plumbing": {"tailnet_service_name": "canary"},
        "server_id": 123,
        "firewall_id": 45,
        "tailnet_ipv4": "100.64.0.1",
    },
    encrypted_state={"location": "s3://state-bucket/key"},
)
journal = dict(tailnet_suffix="demo.ts.net", config={"backend": {}})
backend = dict(
    endpoint="https://fsn1.your-objectstorage.com", region="fsn1", bucket="state-bucket", key="key"
)
secret_keys = {
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "SMTP_PASSWORD",
    "SMTP_USER",
    "AUTH_SECRET_FILE",
    "AUTH_DATABASE_URL",
    "DATABASE_URL",
    "STAFF_CLIENT_SECRET_FILE",
    "SMTP_PASSWORD_FILE",
}
setting_keys = "PORT HOSTNAME NODE_ENV JOBS_MODE FILES_ADAPTER FILES_LINK_SECONDS FILES_S3_BUCKET FILES_S3_REGION FILES_S3_ENDPOINT FILES_S3_FORCE_PATH_STYLE SMTP_HOST SMTP_PORT SMTP_SECURE MAIL_FROM AUTH_BASE_URL SMTP_FROM STAFF_PROVIDER STAFF_CLIENT_ID STAFF_ISSUER GOOGLE_WORKSPACE_DOMAIN MICROSOFT_TENANT_ID SOURCE_COMMIT".split()
tool = dict(
    tool={"name": "demo"},
    health={"path": "/api/health", "checks": ["database", "worker"], "commit_env": "SOURCE_COMMIT"},
    jobs={"runner": "worker"},
    postgres={"sign_in": {"present": True}},
    processes={"web": {"port": 3000}},
    config=[
        dict(name=k, kind=("secret" if k in secret_keys else "setting"), phase="runtime", source="host")
        for k in sorted(secret_keys | set(setting_keys))
    ],
    sign_in={"staff_provider": "google"},
    email={"transport": "smtp", "sender_domain": "example.invalid", "inbound": False},
    files={"port": "s3", "buckets": [{"name": "uploads", "private": True, "link_minutes": 1}]},
    residency="eu",
)
base = dict(
    tailnet_name="demo-app",
    files={"declared": "uploads", "bucket": "app-bucket", "region": "fsn1"},
    smtp={"host": "smtp.example.invalid", "sender": "mail@example.invalid", "port": 587, "residency": "eu"},
    staff={"provider": "google", "client_id": "fake-client", "workspace_domain": "example.invalid"},
)
values = dict(
    AWS_ACCESS_KEY_ID="test-access-id",
    AWS_SECRET_ACCESS_KEY="test-private-storage-key",
    SMTP_USER="smtp-login@example.invalid",
    SMTP_PASSWORD="test%pass'$(touch should-not-exist)",
    STAFF_CLIENT_SECRET="test-private-directory-secret",
)
with patch.object(profile.pg.gate, "s3_settings", return_value=backend):
    public = profile.resolve(tool, place, journal, base)
    assert (
        public["origin"] == "https://demo-app.demo.ts.net"
        and public["web"]["STAFF_ISSUER"] == "https://accounts.google.com"
    )
    for parent, key, val in [
        ("smtp", "sender", "other@wrong.invalid"),
        ("smtp", "residency", "any"),
        ("smtp", "host", "x;evil"),
        ("files", "bucket", "state-bucket"),
        ("files", "declared", "foreign"),
        ("staff", "provider", "none"),
        ("staff", "workspace_domain", "https://bad.invalid"),
    ]:
        changed = copy.deepcopy(base)
        changed[parent][key] = val
        with test.assertRaises(profile.pg.Refused):
            profile.resolve(tool, place, journal, changed)
    with patch.dict(tool["sign_in"], staff_provider="microsoft"):
        changed = dict(
            base,
            staff=dict(
                provider="microsoft",
                client_id="client",
                tenant_id="a" * 8 + "-" + ("a" * 4 + "-") * 3 + "a" * 12,
            ),
        )
        assert profile.resolve(tool, place, journal, changed)["web"]["STAFF_ISSUER"].endswith("/v2.0")
    with patch.dict(tool["sign_in"], staff_provider="none"):
        assert (
            "STAFF_CLIENT_SECRET"
            not in profile.resolve(tool, place, journal, dict(base, staff={"provider": "none"}))["keys"]
        )

with tempfile.TemporaryDirectory() as work:
    repo = Path(work)
    store = repo / "db-store"
    store.mkdir(mode=0o700)
    remote_root = repo / "remote-app"
    receipt_path = repo / "demo-postgres-runtime-settings.json"
    keys = repo / "app.env"
    keys.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    keys.chmod(0o600)
    config = repo / "config.json"
    config.write_text(json.dumps(base))
    args = [
        "--config",
        str(config),
        "--repo",
        work,
        "--place",
        str(repo / "place.json"),
        "--commit",
        commit,
        "--image-id",
        image,
    ]
    approval = repo / "approval.json"
    db_packet = {
        "migration": migration,
        "roles": {"web": ["DATABASE_URL", "AUTH_DATABASE_URL"], "worker": ["DATABASE_URL"]},
        "attempt": "b" * 32,
    }
    db_data = (
        place,
        db_packet,
        {"target_sha256": "c" * 64},
        repo / "db-receipt.json",
        {"state": "verified"},
        {"state": "verified"},
    )
    transmissions = []
    fault = None

    def exchange(mode, selected, packet, credentials=None):
        def receive():
            transmissions.append(True)
            return credentials

        if mode == "observe":
            assert credentials is None
        if mode in ("claim-observe", "claim-spend"):
            return node.service_claim(mode, packet, store, remote_root, os.getgid())
        result = node.perform(mode, packet, store, remote_root, os.getgid(), receive)
        if mode == "write" and fault == "reply":
            raise TimeoutError()
        return result

    def approve(effect, path):
        path.write_text(
            json.dumps(
                dict(
                    effect_sha256=profile.pg.gate.effect_sha(effect),
                    effect=effect["effect"],
                    words="",
                    approved_at="2026-01-01T00:00:00Z",
                    method="foreground-terminal",
                )
            )
        )

    def cli(module, mode=None):
        cmd = ["runtime.py", "--repair"] + ([mode] if mode else []) + args
        if module is settings and mode in (None, "plan", "apply", "resume"):
            cmd += ["--runtime-key", str(keys)]
        if mode in ("apply", "resume", "create", "start"):
            cmd += ["--approval", str(approval)]
        with patch.object(sys, "argv", cmd), redirect_stdout(io.StringIO()) as out:
            try:
                module.main()
            finally:
                assert all(v not in out.getvalue() for v in values.values())

    with ExitStack() as stack:

        def mock(obj, key, *a, **kw):
            return stack.enter_context(patch.object(obj, key, *a, **kw))

        mock(settings.db_stage, "inspect", return_value=db_data)
        mock(settings.db_stage.migrate, "committed_inputs", return_value=(tool, {}))
        mock(settings.pg, "current_place", return_value=(place, journal))
        mock(settings.pg.gate, "s3_settings", return_value=backend)
        mock(settings.profile, "check_storage")
        mock(settings.pg, "place_lock", return_value=nullcontext())
        mock(settings.pg.gate, "approve_effect", approve)
        mock(settings, "exchange", exchange)
        cli(settings)
        assert not remote_root.exists() and not receipt_path.exists() and not transmissions
        with patch.object(
            settings.pg.gate, "approve_effect", side_effect=settings.pg.gate.GateRefused("cancelled")
        ):
            with test.assertRaises(settings.pg.gate.GateRefused):
                cli(settings, "apply")

        def change_input(effect, path):
            approve(effect, path)
            keys.write_text(
                keys.read_text().replace("test-private-directory-secret", "changed-directory-secret")
            )

        with (
            patch.object(settings.pg.gate, "approve_effect", change_input),
            test.assertRaises(settings.pg.gate.GateRefused),
        ):
            cli(settings, "apply")
        assert not transmissions and not receipt_path.exists()
        keys.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
        normal_write = node.node.credential_file

        def drop_partial(path, *a, **kw):
            if path.name == "staff" and kw.get("write"):
                raise TimeoutError()
            return normal_write(path, *a, **kw)

        with patch.object(node.node, "credential_file", drop_partial), test.assertRaises(TimeoutError):
            cli(settings, "apply")
        assert json.loads(receipt_path.read_text())["state"] == "attempted"
        original_auth = (remote_root / "web/auth").read_bytes()
        with test.assertRaises(settings.pg.Refused):
            cli(settings, "apply")
        fault = "reply"
        with test.assertRaises(TimeoutError):
            cli(settings, "resume")
        fault = None
        assert original_auth == (remote_root / "web/auth").read_bytes() and len(original_auth) == 64
        cli(settings, "check")
        cli(settings, "reconcile")
        cli(settings, "check")
        assert len(transmissions) == 2 and json.loads(receipt_path.read_text())["state"] == "verified"
        assert (remote_root / "web/mail").read_text() == values["SMTP_PASSWORD"]
        assert (remote_root / "web/staff").read_text() == values["STAFF_CLIENT_SECRET"]
        worker = (remote_root / "worker/settings").read_text()
        assert all(x not in worker for x in ("STAFF_", "AUTH_", "MIGRATION", values["STAFF_CLIENT_SECRET"]))
        assert not (remote_root / "worker/auth").exists()
        assert stat.S_IMODE((remote_root / "web/settings").stat().st_mode) == 0o440
        assert not (repo / "should-not-exist").exists()
        # Verify the shell reads the original literal password and executes none of its contents.
        result = subprocess.run(
            [
                "/bin/sh",
                "-c",
                '. "$1"; printf "%s" "$SMTP_PASSWORD"',
                "check",
                str(remote_root / "worker/settings"),
            ],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        )
        assert result.stdout == values["SMTP_PASSWORD"] and not (repo / "should-not-exist").exists()
        assert all(v not in receipt_path.read_text() + approval.read_text() for v in values.values())

        class API:
            rows = []
            data = None
            routes = []
            writes = []
            online = False
            envs = []
            closed = True

            def coolify_url(self, route):
                return route

            coolify_token = "synthetic-provider-read"

            def request(self, method, route, token):
                assert method == "GET"
                self.routes.append(route)
                if route == "projects/project/production":
                    return dict(uuid="environment", name="production", id=7, services=list(self.rows))
                if route == "services/abc123":
                    return self.data
                if route == "services/abc123/envs":
                    return self.envs
                raise AssertionError("unexpected provider route")

            def cloud(self, method, route):
                assert method == "GET" and route == "servers/123"
                return {"server": {"id": 123, "public_net": {"firewalls": [{"id": 45, "status": "applied"}]}}}

            def firewall_rules(self, uuid):
                return [] if self.closed else ["open"]

            def create_service(self, body):
                assert body["instant_deploy"] is False
                self.writes.append("create")
                self.rows = [dict(name="demo", uuid="abc123")]
                self.data = dict(
                    body,
                    uuid="abc123",
                    server={"uuid": "server"},
                    destination={"uuid": "destination"},
                    environment_id=7,
                    status="exited:unhealthy",
                    databases=[],
                    applications=[
                        dict(name=n, image=migration["tag"], status="exited:unhealthy")
                        for n in ("web", "worker")
                    ],
                )
                if fault == "create-reply":
                    raise TimeoutError()
                return "abc123"

            def start_service(self, uuid):
                assert uuid == "abc123"
                self.writes.append("start")
                self.online = True
                self.data["status"] = "running:unknown"
                for row in self.data["applications"]:
                    row["status"] = "running:unknown"
                if fault == "start-reply":
                    raise TimeoutError()

        api = API()
        mock(pg := settings.pg, "load_target", return_value=(place, api, db_body))
        mock(pg, "hidden_value", return_value="synthetic-scoped-token")
        mock(service, "tail_service", side_effect=lambda a, n: {"ports": ["tcp:443"]} if api.online else None)
        checked = mock(service.runtime_check, "inspect", return_value=(0, "passed"))
        health_read = mock(service.tool_health, "observe", return_value=(0, "passed", commit))
        deployment = repo / "demo-deployment.json"
        cli(service)
        assert not api.writes and not deployment.exists()
        api.closed = False
        with test.assertRaises(pg.Refused):
            cli(service, "create")
        api.closed = True
        with (
            patch.object(pg.gate, "approve_effect", side_effect=pg.gate.GateRefused("cancelled")),
            test.assertRaises(pg.gate.GateRefused),
        ):
            cli(service, "create")
        assert not api.writes and not deployment.exists()
        fault = "create-reply"
        with test.assertRaises(TimeoutError):
            cli(service, "create")
        assert api.writes == ["create"] and json.loads(deployment.read_text())["state"] == "creating"
        with test.assertRaises(pg.Refused):
            cli(service, "create")
        with patch.dict(api.data, description="another operation"), test.assertRaises(pg.Refused):
            cli(service, "reconcile-create")
        fault = None
        cli(service, "reconcile-create")
        assert json.loads(deployment.read_text())["uuid"] == "abc123"
        rendered = api.data["docker_compose_raw"]
        assert rendered.count("pull_policy: never") == 2 and rendered.count(":/run/kit-database:ro") == 2
        assert "ports:" not in rendered and all(v not in rendered for v in values.values())
        cli(service, "plan-start")
        saved = deployment.read_bytes()
        deployment.unlink()
        with test.assertRaises(pg.Refused):
            cli(service, "create")
        deployment.write_bytes(saved)
        # A second machine cannot dispatch using an already-spent server claim.
        claimed_packet = settings.selection(
            type(
                "Args",
                (),
                dict(
                    stage="check",
                    config=config,
                    repo=repo,
                    place=repo / "place.json",
                    commit=commit,
                    image_id=image,
                    secrets=None,
                    database_receipt=None,
                ),
            )()
        )[1]
        duplicate = dict(
            claimed_packet,
            operation=dict(kind="create", definition=json.loads(saved)["definition_sha256"], uuid=None),
        )
        with test.assertRaises(FileExistsError):
            node.service_claim("claim-spend", duplicate, store, remote_root, os.getgid())
        api.envs = [dict(key="UNEXPECTED", value="private-stand-in")]
        with test.assertRaises(pg.Refused):
            cli(service, "start")
        api.envs = []
        with patch.dict(api.data["destination"], uuid="foreign"), test.assertRaises(pg.Refused):
            cli(service, "start")
        with patch.dict(api.data, docker_compose_raw=rendered + "# changed"), test.assertRaises(pg.Refused):
            cli(service, "start")

        # A local administrator can change the service between approval and start.
        def alter_definition(effect, path):
            approve(effect, path)
            api.data["docker_compose_raw"] += "  changed"

        with patch.object(pg.gate, "approve_effect", alter_definition), test.assertRaises(pg.Refused):
            cli(service, "start")
        api.data["docker_compose_raw"] = rendered
        assert api.writes == ["create"]
        fault = "start-reply"
        with test.assertRaises(TimeoutError):
            cli(service, "start")
        assert json.loads(deployment.read_text())["state"] == "starting"
        with test.assertRaises(pg.Refused):
            cli(service, "start")
        with (
            patch.object(service.runtime_check, "inspect", return_value=(1, "mismatch")),
            test.assertRaises(pg.Refused),
        ):
            cli(service, "check")
        assert json.loads(deployment.read_text())["state"] == "starting"
        with (
            patch.object(service.tool_health, "observe", return_value=(0, "wrong target", "f" * 40)),
            test.assertRaises(pg.Refused),
        ):
            cli(service, "check")
        assert "verified_utc" not in json.loads(deployment.read_text())
        cli(service, "check")
        first_verified = deployment.read_bytes()
        cli(service, "check")
        assert deployment.read_bytes() == first_verified
        health_read.assert_called_with({"health_address": "https://demo-app.demo.ts.net/api/health"}, commit)
        final = json.loads(deployment.read_text())
        sys.path.insert(0, str(Path(service.__file__).resolve().parents[2] / "change-live" / "scripts"))
        import rollback_readiness

        actual, at = rollback_readiness.receipt(
            deployment,
            place,
            {"tool": "demo", "place": "test-place", "recipe": "coolify-hetzner", "address": final["origin"]},
        )
        assert actual["checks"]["health"]["commit"] == commit and at.tzinfo is not None
        assert final["state"] == "verified" and final["commit"] == commit and final["image_id"] == image
        assert checked.call_args.args[0].deployment == deployment
        assert api.writes == ["create", "start"] and len(transmissions) == 2
        assert all(v not in deployment.read_text() + approval.read_text() for v in values.values())
        # A replaced role file is a failed live preflight, even after the receipt was verified.
        (remote_root / "worker/settings").chmod(0o600)
        with test.assertRaises(node.node.MigrationRefused):
            cli(service, "check")

print(
    "Verified protected launcher staging, stable session material, scoped service creation, start and two interrupted provider replies."
)

# Exercise the real two-message protocol with a local SSH stand-in. Only an
# authenticated target's fixed readiness message can release the second message.
with tempfile.TemporaryDirectory() as work:
    root = Path(work)
    stub = root / "tailscale"
    mode_path = root / "mode"
    receipt = root / "received"
    stub.write_text(
        "#!"
        + sys.executable
        + "\n"
        + """import json,pathlib,shlex,sys
root=pathlib.Path(__file__).parent
command=shlex.split(sys.argv[3])
assert sys.argv[1:3]==['ssh','root@100.64.0.1'] and command[:3]==['python3','-I','-c']
for source in command[3:6]: compile(source,'candidate.py','exec')
header=json.loads(sys.stdin.buffer.readline())
assert 'private-test-value' not in json.dumps(header)+sys.argv[3]
mode=(root/'mode').read_text()
if command[-1]=='write':
    if mode=='bad':
        print('wrong-target',flush=True)
        sys.stdin.buffer.readline()
        sys.exit(1)
    print('ready',flush=True)
    data=json.loads(sys.stdin.buffer.readline())
    assert data=={'test':'private-test-value'}
    (root/'received').write_text('yes')
if mode=='unexpected':
    print('private-test-value',flush=True)
else:
    print('{"state":"absent","present":[]}',flush=True)
"""
    )
    stub.chmod(0o700)
    packet = {"profile": {"staff": "none"}}
    with patch.object(
        settings.pg, "tailscale_env", return_value={"PATH": work + ":/bin:/usr/bin", "HOME": work}
    ):
        mode_path.write_text("ok")
        assert settings.exchange("observe", place, packet)["state"] == "absent" and not receipt.exists()
        mode_path.write_text("bad")
        with test.assertRaises(settings.pg.Refused) as refused:
            settings.exchange("write", place, packet, {"test": "private-test-value"})
        assert "private-test-value" not in str(refused.exception) and not receipt.exists()
        mode_path.write_text("ok")
        settings.exchange("write", place, packet, {"test": "private-test-value"})
        assert receipt.read_text() == "yes"
        mode_path.write_text("unexpected")
        with test.assertRaises(ValueError) as refused:
            settings.exchange("observe", place, packet)
        assert "private-test-value" not in str(refused.exception)
print("Verified that protected inputs are withheld until the selected remote target completes its preflight.")
