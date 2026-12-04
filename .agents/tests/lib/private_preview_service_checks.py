"""Exercise private preview provider writes, uncertain results and exact-resource retirement."""

from contextlib import ExitStack, nullcontext
import base64
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / ".agents/skills"
sys.path.insert(0, str(skills / "go-live/scripts"))
import private_preview_service as preview

pg = preview.pg


class Provider(pg.API):
    def __init__(self):
        super().__init__(
            {"infrastructure": {"tailnet_ipv4": "100.100.100.10"}}, "", "fixture"
        )
        self.opener = SimpleNamespace(open=self.send)
        self.row = None
        self.calls = []
        self.lose = None
        self.envs = []
        self.env_reads = []

    def send(self, req, timeout):
        route = req.full_url.split("/api/v1/", 1)[1]
        data = json.loads(req.data) if req.data is not None else None
        if req.get_method() == "GET":
            assert route == "services/preview-service/envs" and self.row
            self.env_reads.append(route)
            response = copy.deepcopy(self.envs)
        elif route == "services":
            self.calls.append((req.get_method(), route, data))
            body = copy.deepcopy(data)
            body["docker_compose_raw"] = base64.b64decode(
                body["docker_compose_raw"]
            ).decode()
            self.row = dict(
                body,
                uuid="preview-service",
                environment_id=3,
                status="exited:unhealthy",
                server={"uuid": "server"},
                destination={"uuid": "destination"},
                databases=[],
                applications=[
                    dict(name=role, image="image:source", status="exited")
                    for role in ("web", "worker", "gate")
                ],
            )
            response = {"uuid": "preview-service"}
        elif route.endswith("/start"):
            self.calls.append((req.get_method(), route, data))
            self.row["status"] = "running:healthy"
            for app in self.row["applications"]:
                app["status"] = "running"
            response = {"message": "Service started."}
        else:
            assert route.endswith("/stop") and data == {"docker_cleanup": False}
            self.calls.append((req.get_method(), route, data))
            self.row["status"] = "exited:unhealthy"
            for app in self.row["applications"]:
                app["status"] = "exited"
            response = {"message": "Service stopping request queued."}
        if self.lose == route:
            self.lose = None
            raise TimeoutError("Lost provider reply")

        class Answer(io.BytesIO):
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.close()

        return Answer(json.dumps(response).encode())

    def request(self, method, url, token):
        route = url.split("/api/v1/", 1)[1]
        if method == "GET":
            if route == "services/preview-service/envs" and self.row:
                return super().request(method, url, token)
            if route == "projects/project/previews":
                return {"id": 3, "services": [self.row] if self.row else []}
            if route == "services/preview-service" and self.row:
                return copy.deepcopy(self.row)
            raise HTTPError(url, 404, "absent", {}, None)
        assert method == "DELETE" and token == "retire-fixture"
        assert (
            route
            == "services/preview-service?delete_configurations=true&delete_volumes=false&docker_cleanup=false&delete_connected_networks=false"
        )
        self.calls.append((method, route, None))
        self.row = None
        if self.lose == "delete":
            self.lose = None
            raise TimeoutError("Lost removal reply")
        return {"message": "Service deletion request queued."}


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "service.json"
        self.api = Provider()
        self.open = True
        self.claims = set()
        self.approvals = {}
        self.place = {"place": {"name": "fixture"}, "infrastructure": {"server_id": 12}}
        self.plan = {"binding": {"commit": "a" * 40}}
        self.packet = {
            "profile": {
                "name": "fixture-preview",
                "storage": {"bucket": "preview-files"},
            },
            "db_packet": {
                "migration": {"image": "sha256:" + "1" * 64, "uuid": "preview-db"}
            },
        }
        self.body = {
            "name": "preview-app-fixture",
            "description": "owned",
            "server_uuid": "server",
            "destination_uuid": "destination",
            "project_uuid": "project",
            "environment_uuid": "previews",
            "instant_deploy": False,
            "connect_to_docker_network": True,
            "redact_all_env_values_in_logs": True,
            "docker_compose_raw": json.dumps(
                {
                    "services": {
                        r: {"image": "image:source"} for r in ("web", "worker", "gate")
                    }
                }
            ),
        }
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(preview, "selection", self.selection))
        stack.enter_context(patch.object(preview, "active", lambda *_: self.open))
        stack.enter_context(patch.object(preview, "claim", self.claim))
        stack.enter_context(
            patch.object(
                preview,
                "remote",
                lambda stage, *_: (
                    {"running": True}
                    if stage == "running"
                    else {"unused": True} if stage == "unused" else {"gone": True}
                ),
            )
        )
        stack.enter_context(
            patch.object(
                preview.runtime_service,
                "tail_service",
                lambda *_: (
                    None
                    if not self.api.row or self.api.row["status"].startswith("exited")
                    else {"ports": ["tcp:443"]}
                ),
            )
        )
        stack.enter_context(patch.object(pg, "place_lock", lambda *_: nullcontext()))
        stack.enter_context(patch.object(pg.gate, "effect_sha", lambda *_: None))
        stack.enter_context(
            patch.object(
                pg.gate,
                "approve_effect",
                lambda effect, path: self.approvals.update({str(path): effect}),
            )
        )
        stack.enter_context(patch.object(pg.gate, "match_effect", self.match))
        stack.enter_context(
            patch.object(pg.gate, "secret", lambda *_: "retire-fixture")
        )

    def selection(self, args):
        saved = json.loads(self.path.read_text()) if self.path.exists() else None
        return (
            self.place,
            self.api,
            self.plan,
            self.packet,
            self.body,
            "b" * 64,
            self.path,
            saved,
        )

    def claim(self, place, binding, kind, uuid=None, stage="spend"):
        item = (binding, kind, uuid)
        if stage == "spend":
            pg.require(
                item not in self.claims, "The one-use fixture claim was already spent."
            )
            self.claims.add(item)
        else:
            pg.require(item in self.claims, "The fixture claim is absent.")

    def match(self, effect, path):
        self.assertEqual(self.approvals[str(path)], effect)

    def go(self, stage, approval=None):
        return preview.execute(SimpleNamespace(stage=stage, approval=approval))

    def state(self):
        return json.loads(self.path.read_text())["state"]

    def started(self):
        self.go("create", "create-approval")
        self.go("start", "start-approval")
        self.go("check")

    def test_create_start_check_close_retire_exact_service(self):
        self.started()
        self.assertEqual(self.state(), "running")
        self.go("close-if-finished", "start-approval")
        self.assertEqual(len(self.api.calls), 2)
        self.open = False
        self.go("close-if-finished", "start-approval")
        self.go("reconcile")
        self.assertEqual(self.state(), "stopped")
        self.go("retire", "retire-approval")
        self.go("reconcile", "retire-approval")
        self.go("check-retired")
        self.assertEqual(self.state(), "retired")
        self.assertEqual(len(self.api.calls), 4)

    def test_lost_create_reply_is_reconciled_without_another_request(self):
        self.api.lose = "services"
        with self.assertRaises(TimeoutError):
            self.go("create", "create-approval")
        self.assertEqual(self.state(), "creating")
        with self.assertRaises(pg.Refused):
            self.go("create", "another-approval")
        self.go("reconcile")
        self.assertEqual(self.state(), "created")
        self.assertEqual(len(self.api.calls), 1)

    def test_lost_start_reply_checks_running_roles_without_restarting(self):
        self.go("create", "create-approval")
        self.api.lose = "services/preview-service/start"
        with self.assertRaises(TimeoutError):
            self.go("start", "start-approval")
        self.go("check")
        self.assertEqual(self.state(), "running")
        self.assertEqual(len(self.api.calls), 2)

    def test_lost_stop_and_delete_replies_do_not_repeat_provider_writes(self):
        self.started()
        self.open = False
        self.api.lose = "services/preview-service/stop"
        with self.assertRaises(TimeoutError):
            self.go("close-if-finished", "start-approval")
        self.go("reconcile")
        self.api.lose = "delete"
        with self.assertRaises(TimeoutError):
            self.go("retire", "retire-approval")
        self.go("reconcile", "retire-approval")
        self.assertEqual(self.state(), "retired")
        self.assertEqual(len(self.api.calls), 4)

    def test_other_service_identity_or_modified_compose_is_refused(self):
        self.go("create", "create-approval")
        self.api.row["uuid"] = "other-service"
        with self.assertRaises(pg.Refused):
            self.go("plan-start")
        self.api.row["uuid"] = "preview-service"
        self.api.row["docker_compose_raw"] = "changed"
        with self.assertRaises(pg.Refused):
            self.go("plan-start")
        self.assertEqual(len(self.api.calls), 1)

    def test_environment_overrides_are_refused_before_plan_or_start_write(self):
        self.go("create", "create-approval")
        self.assertTrue(self.api.env_reads)
        before = len(self.api.calls)
        for overrides in (
            [{"key": "NODE_OPTIONS", "value": "--synthetic-fixture"}],
            [{"key": "AUTH_BASE_URL", "value": "https://other.invalid"}],
            {"unexpected": []},
        ):
            self.api.envs = overrides
            for stage in ("plan-start", "start"):
                with self.assertRaises(pg.Refused):
                    self.go(stage, "start-approval" if stage == "start" else None)
            self.assertEqual(len(self.api.calls), before)
            self.assertEqual(self.state(), "created")
        self.api.envs = []
        self.go("start", "start-approval")
        self.assertEqual(len(self.api.calls), before + 1)
        self.assertEqual(self.api.calls[-1][1], "services/preview-service/start")

    def test_closed_revision_cannot_create_or_start_and_open_revision_cannot_retire(
        self,
    ):
        self.open = False
        with self.assertRaises(pg.Refused):
            self.go("create", "create-approval")
        self.open = True
        self.go("create", "create-approval")
        self.open = False
        with self.assertRaises(pg.Refused):
            self.go("start", "start-approval")
        self.open = True
        with self.assertRaises(pg.Refused):
            self.go("retire", "retire-approval")
        self.assertEqual(len(self.api.calls), 1)

    def test_normal_cli_entrypoints_advertise_their_real_arguments(self):
        import subprocess

        for name in (
            "private_preview_settings.py",
            "private_preview_service.py",
            "private_preview_access.py",
            "private_preview_smtp.py",
        ):
            reply = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(skills / "go-live/scripts" / name),
                    "--help",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(reply.returncode, 0, reply.stderr)
            self.assertIn("--preview-environment", reply.stdout)

    def stopped_service(self):
        self.started()
        self.open = False
        self.go("close-if-finished", "start-approval")
        self.go("reconcile")
        self.api.row["server"].update(
            sentinel_updated_at="before",
            updated_at="before",
            ip="100.64.0.2",
            status="ready",
        )
        self.api.row["destination"]["server"] = copy.deepcopy(self.api.row["server"])

    def test_retirement_tolerates_only_server_heartbeat_ticks_during_both_prompts(self):
        self.stopped_service()

        def tick(value):
            self.api.row["server"].update(sentinel_updated_at=value, updated_at=value)
            self.api.row["destination"]["server"].update(
                sentinel_updated_at=value, updated_at=value
            )

        def approve(effect, path):
            self.approvals[str(path)] = effect
            tick("after-approval")

        def token(*_):
            tick("after-token")
            return "retire-fixture"

        with patch.object(pg.gate, "approve_effect", side_effect=approve), patch.object(
            pg.gate, "secret", side_effect=token
        ):
            self.go("retire", "retire-approval")
        self.assertEqual(self.state(), "deleting")
        self.assertEqual(self.api.calls[-1][0], "DELETE")
        self.go("reconcile", "retire-approval")
        self.go("check-retired")
        self.assertEqual(self.state(), "retired")

    def test_changed_role_state_or_definition_during_approval_or_token_stops_delete(
        self,
    ):
        self.stopped_service()
        original = copy.deepcopy(self.api.row)
        for phase in ("approval", "token"):
            for label, change in (
                ("server-identity", lambda r: r["server"].update(uuid="other")),
                ("server-address", lambda r: r["server"].update(ip="100.64.0.9")),
                ("server-state", lambda r: r["server"].update(status="unavailable")),
                ("service-state", lambda r: r.update(status="running:healthy")),
                ("definition", lambda r: r.update(docker_compose_raw="changed")),
                ("hardening", lambda r: r.update(redact_all_env_values_in_logs=False)),
                (
                    "route",
                    lambda r: r["applications"][0].update(
                        fqdn="https://outside.invalid"
                    ),
                ),
                ("role-state", lambda r: r["applications"][0].update(status="running")),
                (
                    "role-image",
                    lambda r: r["applications"][0].update(image="other-image"),
                ),
            ):
                self.api.row = copy.deepcopy(original)
                before = len(self.api.calls)

                def approve(effect, path):
                    self.approvals[str(path)] = effect
                    if phase == "approval":
                        change(self.api.row)

                def token(*_):
                    if phase == "token":
                        change(self.api.row)
                    return "retire-fixture"

                with self.subTest(phase=phase, change=label), patch.object(
                    pg.gate, "approve_effect", side_effect=approve
                ), patch.object(pg.gate, "secret", side_effect=token):
                    with self.assertRaises(pg.Refused):
                        self.go("retire", "retire-approval")
                self.assertEqual(len(self.api.calls), before)
                self.assertEqual(self.state(), "stopped")
        self.api.row = original

    def test_service_comparison_does_not_mutate_or_ignore_other_metadata_paths(self):
        self.stopped_service()
        row = copy.deepcopy(self.api.row)
        changed = copy.deepcopy(row)
        for server in (changed["server"], changed["destination"]["server"]):
            server.update(sentinel_updated_at="later", updated_at="later")
        self.assertTrue(preview.same_service(row, changed))
        self.assertEqual(self.api.row, row)
        self.assertEqual(row["server"]["updated_at"], "before")
        for label, change in (
            ("top-timestamp", lambda r: r.update(updated_at="later")),
            (
                "child-timestamp",
                lambda r: r["applications"][0].update(updated_at="later"),
            ),
            (
                "nested-server-uuid",
                lambda r: r["destination"]["server"].update(uuid="other"),
            ),
            (
                "nested-server-address",
                lambda r: r["destination"]["server"].update(ip="100.64.0.9"),
            ),
            (
                "unknown-hardening",
                lambda r: r["server"].update(settings={"privileged": True}),
            ),
        ):
            altered = copy.deepcopy(row)
            change(altered)
            with self.subTest(change=label):
                self.assertFalse(preview.same_service(row, altered))
        self.assertTrue(preview.same_service(None, None))
        self.assertFalse(preview.same_service(None, row))

    def test_gate_runtime_and_mount_are_independent_from_the_pr_image(self):
        packet = {
            "db_packet": {
                "migration": {"uuid": "preview-db", "tag": "untrusted-pr-image"}
            },
            "profile": {
                "name": "private-preview",
                "preview": {"image": "node@sha256:" + "a" * 64},
            },
        }
        parsed = json.loads(preview.compose(packet))["services"]
        self.assertEqual(parsed["gate"]["image"], packet["profile"]["preview"]["image"])
        self.assertNotEqual(parsed["gate"]["image"], parsed["web"]["image"])
        self.assertEqual(
            parsed["gate"]["volumes"],
            ["/root/.ai-host-kit-preview-db-runtime-app/gate:/run/preview-gate:ro"],
        )
        self.assertNotIn("environment", parsed["gate"])
        for role in ("web", "worker"):
            self.assertEqual(parsed[role]["user"], "1000:1000")
            self.assertEqual(parsed[role]["cap_drop"], ["ALL"])
            self.assertEqual(parsed[role]["security_opt"], ["no-new-privileges:true"])
            self.assertFalse(any("/gate" in mount for mount in parsed[role]["volumes"]))


class PrivateAccessDNS(unittest.TestCase):
    def run_access(self, addresses, expected=None):
        import socket
        import private_preview_access as access

        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            for name in ("gate", "outside"):
                path = folder / name
                path.write_text(name * 12)
                path.chmod(0o600)
            args = SimpleNamespace(
                gate_password_file=folder / "gate",
                outsider_password_file=folder / "outside",
                commit="c" * 40,
                receipt=folder / "receipt.json",
            )
            place = {"place": {"name": "fixture"}}
            plan = {"fixture": "reservation"}
            packet = {
                "profile": {"origin": "https://preview.fixture.ts.net"},
                "db_packet": {"migration": {"uuid": "preview-database"}},
            }
            selected = (
                place,
                object(),
                plan,
                packet,
                {},
                "b" * 64,
                folder / "service.json",
                {"state": "running", "uuid": "preview-service"},
            )
            rows = [
                (
                    socket.AF_INET6 if ":" in value else socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    (value, 443),
                )
                for value in addresses
            ]
            healthy = dict(status="ok", commit=args.commit, database="ok", jobs="ok")
            with patch.object(
                access.service, "selection", return_value=selected
            ), patch.object(
                access.service, "observe", return_value={"uuid": "preview-service"}
            ), patch.object(
                access.service, "remote"
            ), patch.object(
                access.socket, "getaddrinfo", return_value=rows
            ), patch.object(
                access,
                "observe",
                side_effect=[(401, None), (200, healthy), (401, None), (401, None)],
            ) as observed:
                if expected is None:
                    with self.assertRaises(pg.Refused):
                        access.execute(args)
                    observed.assert_not_called()
                    self.assertFalse(args.receipt.exists())
                else:
                    access.execute(args)
                    self.assertEqual(len(observed.call_args_list), 4)
                    self.assertTrue(
                        all(
                            call.args[1] == expected for call in observed.call_args_list
                        )
                    )
                    self.assertEqual(
                        json.loads(args.receipt.read_text())["reviewer_status"], 200
                    )

    def test_real_execute_accepts_dual_stack_and_ipv6_only_and_prefers_ipv4(self):
        for addresses, expected in (
            (["100.64.0.2"], "100.64.0.2"),
            (["fd7a:115c:a1e0::2", "100.64.0.2"], "100.64.0.2"),
            (["fd7a:115c:a1e0::2"], "fd7a:115c:a1e0::2"),
        ):
            self.run_access(addresses, expected)

    def test_real_execute_rejects_outside_or_mixed_dns_before_http(self):
        for addresses in (
            [],
            ["192.168.1.1"],
            ["10.0.0.1"],
            ["100.63.255.255"],
            ["100.128.0.1"],
            ["fd00::1"],
            ["fd7a:115c:a1df::1"],
            ["2001:4860:4860::8888"],
            ["100.64.0.2", "2001:4860:4860::8888"],
            ["fd7a:115c:a1e0::2", "192.168.1.1"],
            ["::ffff:100.64.0.2"],
            ["fd7a:115c:a1e0::2%en0"],
            ["not-an-address"],
        ):
            self.run_access(addresses)


class RealActionGuard(unittest.TestCase):
    def run_entrypoint(self, command, stage, write=False):
        import subprocess

        code = r"""
import contextlib,io,json,sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(sys.argv[1])/'go-live/scripts'))
import private_preview_service as service
import private_preview_settings as settings
pg=service.pg
command,stage,write=sys.argv[2],sys.argv[3],sys.argv[4]=='yes'
place={'place':{'name':'fixture'},'infrastructure':{'server_id':12}}
plan={'binding':{'commit':'c'*40}}
profile={'name':'fixture-preview','origin':'https://preview.fixture.ts.net','staff':'none','mail_region':'any',
 'storage':{'bucket':'preview-files','region':'fsn1'},'shared':{'SMTP_HOST':'smtp.example.invalid','SMTP_PORT':'465','MAIL_FROM':'sender@example.invalid'}}
packet={'profile':profile,'binding':'b'*64,'attempt':None,
 'db_packet':{'migration':{'commit':'c'*40,'image':'sha256:'+'1'*64,'server':'12','uuid':'preview-database'}}}
real=pg.gate.effect_sha
seen=[]
def validated(effect):
 result=real(effect);seen.append(effect);return result
pg.gate.effect_sha=validated
with tempfile.TemporaryDirectory() as work:
 path=Path(work)
 common=['--repo',work,'--place',str(path/'place.json'),'--live-database',str(path/'live.json'),
 '--pull-request','1','--commit','c'*40,'--preview-environment','preview','--image-id','sha256:'+'1'*64,
 '--config',str(path/'profile.json'),'--live-files-plan',str(path/'files.json')]
 if command=='settings':
  settings.selection=lambda *a,**k:(place,plan,packet,[],path/'settings.json',None,{'state':'absent','present':[]},{})
  main=settings.main
 else:
  saved=None if stage=='plan' else {'state':'created','uuid':'preview-service'}
  row=None if saved is None else {'uuid':'preview-service','status':'exited','applications':[{'status':'exited'}]}
  service.selection=lambda *a,**k:(place,None,plan,packet,{'name':'preview-app'},'b'*64,path/'service.json',saved)
  service.observe=lambda *a:row
  service.active=lambda *a:stage!='plan-retire'
  service.remote=lambda *a:{'unused':True}
  main=service.main
 sys.argv=['private_preview_'+command+'.py',stage,*common]
 if write:sys.argv+=['--approval',str(path/'approval.json')]
 output=io.StringIO()
 refused=False
 try:
  with contextlib.redirect_stdout(output):main()
 except pg.gate.GateRefused:
  if not write:raise
  refused=True
 if write:
  assert refused,'a foreground approval was not required'
  assert not (path/'approval.json').exists()
  assert not (path/'settings.json').exists()
 assert seen,'normal entrypoint did not invoke the real approval validator'
 print(json.dumps({'actions':[effect['action'] for effect in seen],'foreground_required':refused}))
"""
        reply = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                code,
                str(skills),
                command,
                stage,
                "yes" if write else "no",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(reply.returncode, 0, reply.stderr)
        return json.loads(reply.stdout)

    def test_normal_source_or_packaged_plans_use_supported_real_actions(self):
        for command, stage, action in (
            ("settings", "plan", "tool-stage-private-preview-settings"),
            ("service", "plan", "tool-create-private-preview"),
            ("service", "plan-start", "tool-start-private-preview"),
            ("service", "plan-retire", "tool-retire-private-preview"),
        ):
            result = self.run_entrypoint(command, stage)
            self.assertEqual(result["actions"], [action])

    def test_real_generated_names_pass_real_validator_for_every_service_action(self):
        import hashlib

        real_fingerprint = pg.fingerprint
        failed_plan_fingerprint = (
            "dbde3418f279658b61aa6d87712cb0294977aedc9e8567786be642fef2047f9e"
        )
        with tempfile.TemporaryDirectory() as work:
            args = SimpleNamespace(
                stage="plan", repo=Path(work), commit="c" * 40, preview_place=None
            )
            place = {"place": {"name": "fixture"}, "infrastructure": {"server_id": 12}}
            packet = {
                "binding": "b" * 64,
                "attempt": "a" * 32,
                "db_packet": {
                    "migration": {"uuid": "preview-database", "tag": "image:source"}
                },
                "profile": {
                    "name": "fixture-preview",
                    "storage": {"bucket": "preview-files"},
                    "preview": {"image": "node@sha256:" + "a" * 64},
                },
            }
            for index in range(129):
                plan = {
                    "binding": {
                        "commit": args.commit,
                        "body": {
                            "server_uuid": "server",
                            "project_uuid": "project",
                            "environment_uuid": "preview",
                            "destination_uuid": "destination",
                        },
                    },
                    "nonce": hashlib.sha256(str(index).encode()).hexdigest(),
                }
                digest = (
                    real_fingerprint(plan) if index < 128 else failed_plan_fingerprint
                )
                with patch.object(
                    preview.prepared,
                    "selection",
                    return_value=(
                        place,
                        plan,
                        packet,
                        [],
                        Path(work) / "settings.json",
                        {"state": "verified"},
                        {"state": "verified"},
                        {},
                    ),
                ), patch.object(
                    preview.prepared.migration.migrate,
                    "committed_inputs",
                    return_value=({}, None),
                ), patch.object(
                    pg, "load_target", return_value=(None, object(), None)
                ), patch.object(
                    preview.runtime_service, "require_private_server"
                ), patch.object(
                    pg,
                    "fingerprint",
                    side_effect=lambda value: (
                        digest if value is plan else real_fingerprint(value)
                    ),
                ):
                    selected = preview.selection(args)
                body, binding = selected[4], selected[5]
                self.assertEqual(body["name"], "pr-" + digest[:24])
                self.assertEqual(len(body["name"]), 27)
                for kind in ("create", "start", "retire"):
                    effect = preview.effect(
                        place,
                        plan,
                        packet,
                        body,
                        binding,
                        kind,
                        None if kind == "create" else "preview-service",
                    )
                    self.assertEqual(len(pg.gate.effect_sha(effect)), 64)
                if index == 128:
                    unsafe = preview.effect(
                        place,
                        plan,
                        packet,
                        {**body, "name": "preview-app-" + digest[:24]},
                        binding,
                        "create",
                    )
                    with self.assertRaises(pg.gate.GateRefused):
                        pg.gate.effect_sha(unsafe)

    def test_real_gate_still_requires_owner_foreground_confirmation(self):
        result = self.run_entrypoint("settings", "apply", write=True)
        self.assertTrue(result["foreground_required"])
        self.assertTrue(
            all(
                action == "tool-stage-private-preview-settings"
                for action in result["actions"]
            )
        )

    def test_real_action_validation_rejects_unknown_malformed_and_unsafe_effects(self):
        valid = {
            "action": "tool-stage-private-preview-settings",
            "place_sha256": "a" * 64,
            "plan_sha256": "b" * 64,
            "effect": "Stage the isolated private preview settings.",
        }
        self.assertEqual(len(pg.gate.effect_sha(valid)), 64)
        invalid = [
            {**valid, "action": "tool-stage-private-preview-setting"},
            {**valid, "place_sha256": "bad"},
            {**valid, "effect": ""},
            {
                **valid,
                "effect": "Stage password=" + "synthetic-private-value",
            },
            {**valid, "progress_sha256": "bad"},
        ]
        for effect in invalid:
            with self.assertRaises(pg.gate.GateRefused):
                pg.gate.effect_sha(effect)
        with tempfile.TemporaryDirectory() as work:
            with self.assertRaises(pg.gate.GateRefused):
                pg.gate.match_effect(valid, Path(work) / "missing.json")


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
