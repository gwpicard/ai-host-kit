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

    def send(self, req, timeout):
        route = req.full_url.split("/api/v1/", 1)[1]
        data = json.loads(req.data)
        self.calls.append((req.get_method(), route, data))
        if route == "services":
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
            self.row["status"] = "running:healthy"
            for app in self.row["applications"]:
                app["status"] = "running"
            response = {"message": "Service started."}
        else:
            assert route.endswith("/stop") and data == {"docker_cleanup": False}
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


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
