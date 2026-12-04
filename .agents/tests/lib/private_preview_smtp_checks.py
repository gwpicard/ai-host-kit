"""Exercise exact SMTP repair, immutable ownership, TLS and uncertain provider writes."""

import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock

ROOT = Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / ".agents/skills"
sys.path.insert(0, str(skills / "go-live/scripts"))
import runtime_node as runtime
import private_preview_smtp_node as remote
import private_preview_smtp as cli

pg = cli.pg


class Files(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "runtime"
        self.store = self.base / "database"
        self.store.mkdir(mode=0o700)
        self.group = os.getgid()
        self.packet = dict(
            binding="b" * 64,
            attempt="a" * 32,
            service_uuid="iv8f2knropt1mwbqmrwpsarf",
            db_packet={
                "migration": {"commit": "ce0b3fc1d6d3000e961df2d13b36002ae76e7063"}
            },
            profile={
                "name": "fixture-preview",
                "staff": "none",
                "keys": [
                    "AWS_ACCESS_KEY_ID",
                    "AWS_SECRET_ACCESS_KEY",
                    "SMTP_USER",
                    "SMTP_PASSWORD",
                ],
                "shared": {
                    "SMTP_HOST": "smtp.example.invalid",
                    "SMTP_PORT": "465",
                    "SMTP_SECURE": "true",
                },
                "web": {"AUTH_BASE_URL": "https://preview.fixture.ts.net"},
                "preview": {"gate": {"fixture": "gate"}, "source": "// fixture\n"},
            },
            expected={"state": "absent", "present": []},
        )
        values = {key: "synthetic-" + key for key in self.packet["profile"]["keys"]}
        with patch.object(runtime, "smtp_preflight"):
            runtime.perform(
                "write", self.packet, self.store, self.root, self.group, lambda: values
            )
        self.plan = remote.snapshot(self.root, self.packet, self.group)

    def verify(self, state):
        self.assertEqual(
            runtime.smtp_observe(self.root, self.plan, self.packet, self.group),
            {"state": state},
        )

    def test_patch_changes_only_two_exports_and_preserves_every_other_byte(self):
        before = {name: (self.root / name).read_bytes() for name in self.plan["before"]}
        self.verify("absent")
        remote.patch(self.root, self.plan, self.packet, self.group)
        self.verify("verified")
        for name, data in before.items():
            expected = (
                remote.changed(data)
                if name in ("web/settings", "worker/settings")
                else data
            )
            self.assertEqual((self.root / name).read_bytes(), expected)
        runtime.verify_smtp_amendment(
            self.root, dict(self.packet, smtp_amendment=self.plan), self.group
        )
        with self.assertRaises(FileExistsError):
            runtime.node.credential_file(
                runtime.smtp_marker(self.root),
                runtime.manifest(self.plan),
                self.group,
                0o600,
                write=True,
            )

    def test_interrupted_patch_is_observed_not_replayed_and_explicit_resume_completes(
        self,
    ):
        original = remote.replace

        def fail(path, *args):
            if path == self.root / "worker/settings":
                raise TimeoutError("Synthetic interrupted patch")
            return original(path, *args)

        with patch.object(remote, "replace", side_effect=fail):
            with self.assertRaises(TimeoutError):
                remote.patch(self.root, self.plan, self.packet, self.group)
        self.verify("partial")
        with self.assertRaises(runtime.node.MigrationRefused):
            remote.patch(self.root, self.plan, self.packet, self.group)
        with self.assertRaises(runtime.node.MigrationRefused):
            runtime.verify_smtp_amendment(
                self.root, dict(self.packet, smtp_amendment=self.plan), self.group
            )
        runtime.verify_smtp_amendment(
            self.root,
            dict(self.packet, smtp_amendment_pending=self.plan),
            self.group,
            pending=True,
        )
        remote.patch(self.root, self.plan, self.packet, self.group, resume=True)
        self.verify("verified")

    def test_interrupted_atomic_rename_preserves_protected_known_temporary(self):
        original = remote.os.replace

        def fail(source, destination):
            if destination == self.root / "web/settings":
                raise TimeoutError("Synthetic interrupted rename")
            return original(source, destination)

        with patch.object(remote.os, "replace", side_effect=fail):
            with self.assertRaises(TimeoutError):
                remote.patch(self.root, self.plan, self.packet, self.group)
        self.verify("partial")
        remote.patch(self.root, self.plan, self.packet, self.group, resume=True)
        self.verify("verified")
        self.assertFalse(any(self.base.glob("*-pending")))

    def test_changed_marker_secret_gate_or_unrelated_setting_is_refused(self):
        for name in ("web/auth", "gate/gate.mjs", "web/settings"):
            path = self.root / name
            original = path.read_bytes()
            path.chmod(0o640)
            path.write_bytes(original + b"unrelated-change\n")
            path.chmod(0o440)
            with self.assertRaises(runtime.node.MigrationRefused):
                remote.patch(self.root, self.plan, self.packet, self.group)
            path.chmod(0o640)
            path.write_bytes(original)
            path.chmod(0o440)
        bad = copy.deepcopy(self.plan)
        bad["service_uuid"] = "other-service"
        with self.assertRaises(runtime.node.MigrationRefused):
            runtime.validate_smtp_plan(bad, self.packet)
        bad = copy.deepcopy(self.plan)
        bad["to"]["SMTP_PORT"] = "25"
        with self.assertRaises(runtime.node.MigrationRefused):
            runtime.validate_smtp_plan(bad, self.packet)

    def test_partial_amendment_can_be_cleaned_without_database_health(self):
        import io
        import private_preview_node as preview_node

        original = remote.replace

        def fail(path, *args):
            if path == self.root / "worker/settings":
                raise TimeoutError()
            return original(path, *args)

        with patch.object(remote, "replace", side_effect=fail):
            with self.assertRaises(TimeoutError):
                remote.patch(self.root, self.plan, self.packet, self.group)
        packet = copy.deepcopy(self.packet)
        packet["smtp_amendment_pending"] = self.plan
        packet["db_packet"]["migration"].update(uuid="preview-db", server="12")
        packet["profile"]["name"] = "fixture-preview"
        database = SimpleNamespace(
            uuid="preview-db",
            inspect=MagicMock(side_effect=OSError("Database stopped")),
        )
        verify = runtime.verify_smtp_amendment
        with patch.object(preview_node, "Path", return_value=self.root), patch.object(
            preview_node, "os", SimpleNamespace(geteuid=lambda: 0, path=os.path)
        ), patch.object(
            preview_node.node, "Database", return_value=database
        ), patch.object(
            preview_node.urllib.request,
            "build_opener",
            return_value=SimpleNamespace(open=lambda *a, **k: io.BytesIO(b"12")),
        ), patch.object(
            preview_node, "inspect_container", return_value=None
        ), patch.object(
            preview_node.node,
            "run",
            side_effect=lambda argv: (
                "" if argv[:3] == ["docker", "ps", "-aq"] else "{}"
            ),
        ), patch.object(
            preview_node.runtime,
            "verify_smtp_amendment",
            side_effect=lambda root, p, group, pending=False: verify(
                root, p, self.group, pending=pending
            ),
        ):
            self.assertEqual(preview_node.execute("clean", packet), {"gone": True})
        database.inspect.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_initial_tls_failure_precedes_receive_and_any_settings_write(self):
        packet = copy.deepcopy(self.packet)
        packet["expected"] = {"state": "absent", "present": []}
        root = self.base / "new-runtime"
        with patch.object(runtime, "smtp_preflight", side_effect=OSError), patch(
            "builtins.print"
        ), patch.object(runtime.secrets, "token_urlsafe") as secret:
            with self.assertRaises(OSError):
                runtime.perform(
                    "write",
                    packet,
                    self.store,
                    root,
                    self.group,
                    lambda: self.fail("Credentials transferred before TLS preflight"),
                )
            secret.assert_not_called()
            self.assertFalse(root.exists())

    def test_real_claim_validator_accepts_actual_slot_and_binds_service(self):
        import shlex
        import remote_claim

        place = {"infrastructure": {"server_id": 12, "tailnet_ipv4": "100.64.0.2"}}
        with patch.object(
            remote_claim.pg, "tailscale_env", return_value={}
        ), patch.object(
            remote_claim.subprocess, "run", return_value=SimpleNamespace(returncode=0)
        ) as transport:
            cli.restart_claim(place, self.plan, "spend")
            cli.restart_claim(place, self.plan, "observe")
        rows = [shlex.split(call.args[0][-1]) for call in transport.call_args_list]
        for row, stage in zip(rows, ("spend", "observe")):
            self.assertEqual(row[3], stage)
            self.assertEqual(row[4], "12")
            self.assertEqual(len(row[5]), 61)
            self.assertEqual(pg.identity(row[5]), row[5])
            self.assertEqual(row[5], "smtp-" + row[6][:56])
            self.assertEqual(row[7], "preview")
        other = {**self.plan, "service_uuid": "different-service"}
        self.assertNotEqual(
            pg.fingerprint([self.plan, "smtp-restart", self.plan["service_uuid"]]),
            pg.fingerprint([other, "smtp-restart", other["service_uuid"]]),
        )

    def test_fresh_plan_probes_tls_before_any_attempt_or_approval(self):
        prepared = cli.service.prepared
        with patch.object(
            prepared.settings, "exchange", side_effect=OSError("Blocked port")
        ) as exchange:
            with self.assertRaises(OSError):
                prepared.runtime_observation({}, self.packet, None, writing=True)
            self.assertEqual(exchange.call_args.args[0], "preflight")
        with patch.object(
            runtime, "smtp_preflight", side_effect=OSError("Blocked port")
        ):
            with self.assertRaises(OSError):
                runtime.perform(
                    "preflight",
                    self.packet,
                    self.store,
                    self.base / "fresh",
                    self.group,
                    lambda: self.fail("Read-only TLS preflight received credentials"),
                )
        self.assertFalse((self.base / "fresh").exists())
        with patch.object(
            prepared.settings,
            "exchange",
            return_value={"state": "verified", "present": []},
        ) as exchange:
            prepared.runtime_observation(
                {}, self.packet, {"state": "verified"}, writing=False
            )
            self.assertEqual(exchange.call_args.args[0], "observe")
            prepared.runtime_observation(
                {}, self.packet, {"state": "attempted"}, writing=True
            )
            self.assertEqual(exchange.call_args.args[0], "observe")
            prepared.runtime_observation(
                {}, self.packet, {"state": "verified"}, teardown=True
            )
            self.assertEqual(exchange.call_count, 2)

    def test_smtp_tls_probe_never_authenticates_or_sends_mail(self):
        mail = MagicMock()
        mail.__enter__.return_value = mail
        mail.ehlo.return_value = (250, b"ready")
        mail.has_extn.return_value = True
        mail.starttls.return_value = (220, b"ready")
        profile = copy.deepcopy(self.packet["profile"])
        profile["shared"].update(SMTP_PORT="587", SMTP_SECURE="false")
        with patch.object(runtime.smtplib, "SMTP", return_value=mail) as connect:
            runtime.smtp_preflight(profile)
        connect.assert_called_once()
        mail.starttls.assert_called_once()
        mail.login.assert_not_called()
        mail.sendmail.assert_not_called()
        mail.send_message.assert_not_called()
        mail.has_extn.return_value = False
        with patch.object(runtime.smtplib, "SMTP", return_value=mail):
            with self.assertRaises(runtime.node.MigrationRefused):
                runtime.smtp_preflight(profile)

    def test_real_node_environment_probe_accepts_framework_process_titles(self):
        import subprocess

        script = """const code=JSON.parse(process.argv[1]),commit=process.argv[2];
const fs={readdirSync:()=>['1','99'],readlinkSync:()=>'/usr/local/bin/node',readFileSync:(path)=>{
 if(path.endsWith('/comm'))throw Error('Use executable identity after Next changes comm');
 return 'SOURCE_COMMIT='+commit+'\\0SMTP_PORT=587\\0SMTP_SECURE=false\\0';}};
new Function('require','process',code)(()=>fs,{pid:99,argv:['node',commit],stdout:process.stdout});
"""
        reply = subprocess.run(
            [
                "node",
                "-e",
                script,
                json.dumps(remote.PROCESS_CHECK),
                self.plan["commit"],
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(json.loads(reply.stdout), {"processes": True, "smtp": True})

    def test_append_only_amendment_overlays_effective_profile_without_changing_ownership(
        self,
    ):
        settings_path = self.base / "settings.json"
        service_path = settings_path.with_suffix(".service.json")
        service_path.write_text(json.dumps({"uuid": self.packet["service_uuid"]}))
        final = settings_path.with_suffix(".smtp-amendment.json")
        attempt = final.with_suffix(".attempt.json")
        attempt.write_text(
            json.dumps({"plan": self.plan, "approved_effect_sha256": "a" * 64})
        )
        base = copy.deepcopy(self.packet)
        with self.assertRaises(pg.Refused):
            cli.service.prepared.smtp_amendment(copy.deepcopy(base), settings_path)
        pending = copy.deepcopy(base)
        cli.service.prepared.smtp_amendment(pending, settings_path, teardown=True)
        self.assertEqual(pending["binding"], base["binding"])
        self.assertEqual(pending["smtp_amendment_pending"], self.plan)
        final.write_text(
            json.dumps(
                {
                    "state": "verified",
                    "plan": self.plan,
                    "remote_marker_sha256": pg.fingerprint(self.plan),
                }
            )
        )
        with self.assertRaises(pg.Refused):
            cli.service.prepared.smtp_amendment(copy.deepcopy(base), settings_path)
        restart = settings_path.with_suffix(".smtp-restart.json")
        restart_attempt = restart.with_suffix(".attempt.json")
        restart_attempt.write_text(
            json.dumps({"plan_sha256": pg.fingerprint(self.plan)})
        )
        with self.assertRaises(pg.Refused):
            cli.service.prepared.smtp_amendment(copy.deepcopy(base), settings_path)
        usable = copy.deepcopy(base)
        cli.service.prepared.smtp_amendment(usable, settings_path, teardown=True)
        self.assertEqual(usable["smtp_amendment"], self.plan)
        restart.write_text(
            json.dumps(
                {
                    "state": "verified",
                    "plan_sha256": pg.fingerprint(self.plan),
                    "service_uuid": self.plan["service_uuid"],
                    "commit": self.plan["commit"],
                    "smtp": self.plan["to"],
                    "processes": "verified",
                    "health": "verified",
                    "private_route": "verified",
                }
            )
        )
        effective = copy.deepcopy(base)
        cli.service.prepared.smtp_amendment(effective, settings_path)
        self.assertEqual(effective["binding"], base["binding"])
        self.assertEqual(effective["attempt"], base["attempt"])
        self.assertEqual(effective["profile"]["shared"]["SMTP_PORT"], "587")
        self.assertEqual(base["profile"]["shared"]["SMTP_PORT"], "465")
        self.assertEqual(effective["profile"]["preview"], base["profile"]["preview"])


class CombinedApproval(unittest.TestCase):
    def setUp(self):
        Files.setUp(self)
        self.settings_path = self.base / "settings.json"
        self.service_path = self.settings_path.with_suffix(".service.json")
        self.saved = {"state": "running", "uuid": self.packet["service_uuid"]}
        self.service_path.write_text(json.dumps(self.saved))
        self.place = {
            "place": {"name": "fixture"},
            "infrastructure": {"server_id": 12, "tailnet_ipv4": "100.64.0.2"},
        }
        self.calls = []
        self.lose = False
        self.approvals = {}
        self.claims = set()
        self.args = SimpleNamespace(stage="plan", approval=self.base / "approval.json")
        self.root_packet = copy.deepcopy(self.packet)
        self.addCleanup(patch.stopall)
        patch.object(cli, "selection", side_effect=self.selection).start()
        patch.object(cli, "remote", side_effect=self.transport).start()
        patch.object(cli, "restart_claim", side_effect=self.claim).start()
        patch.object(cli.pg.gate, "approve_effect", side_effect=self.approve).start()
        patch.object(cli.pg.gate, "match_effect", side_effect=self.match).start()
        patch.object(
            cli.service.runtime_service,
            "tail_service",
            return_value={"ports": ["tcp:443"]},
        ).start()

    def claim(self, place, plan, stage):
        digest = pg.fingerprint([plan, "smtp-restart", plan["service_uuid"]])
        if stage == "spend":
            pg.require(
                digest not in self.claims,
                "Synthetic server restart claim already spent.",
            )
            self.claims.add(digest)
        else:
            pg.require(digest in self.claims, "Synthetic server restart claim missing.")

    def api(self):
        import io

        owner = self
        api = pg.API(self.place, "", "synthetic-fixture")

        def send(req, timeout):
            owner.assertEqual(req.get_method(), "POST")
            owner.assertTrue(
                req.full_url.endswith(
                    "/services/" + owner.packet["service_uuid"] + "/restart"
                )
            )
            owner.assertEqual(json.loads(req.data), {})
            owner.calls.append("restart")
            if owner.lose:
                raise TimeoutError("Synthetic lost restart reply")

            class Answer(io.BytesIO):
                status = 200

                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    self.close()

            return Answer(b"{}")

        api.opener = SimpleNamespace(open=send)
        return api

    def selection(self, args):
        packet = copy.deepcopy(self.root_packet)
        cli.service.prepared.smtp_amendment(packet, self.settings_path, teardown=True)
        selected = (
            self.place,
            self.api(),
            {"binding": {"commit": self.plan["commit"]}},
            packet,
            {"name": "pr-dbde3418f279658b61aa6d87"},
            "c" * 64,
            self.service_path,
            self.saved,
        )
        return selected, packet, self.settings_path.with_suffix(".smtp-amendment.json")

    def transport(self, stage, place, packet):
        if stage == "plan":
            return self.plan
        if stage in ("apply", "resume"):
            self.calls.append(stage)
            return remote.patch(
                self.root, self.plan, packet, self.group, resume=stage == "resume"
            )
        if stage == "observe":
            return runtime.smtp_observe(self.root, self.plan, packet, self.group)
        self.assertEqual(stage, "process")
        runtime.verify_smtp_amendment(self.root, packet, self.group)
        return {"state": "verified"}

    def approve(self, effect, path):
        self.approvals[str(path)] = pg.gate.effect_sha(effect)
        self.calls.append("approved")

    def match(self, effect, path):
        self.assertEqual(self.approvals[str(path)], pg.gate.effect_sha(effect))

    def go(self, stage):
        self.args.stage = stage
        return cli.execute(self.args)

    def test_one_new_combined_approval_covers_exact_patch_and_one_restart(self):
        self.go("plan")
        self.go("apply")
        self.assertEqual(self.calls, ["approved", "apply", "restart"])
        final = self.settings_path.with_suffix(".smtp-amendment.json")
        original = final.read_bytes()
        self.go("check")
        self.go("check")
        self.assertEqual(final.read_bytes(), original)
        self.assertEqual(self.calls, ["approved", "apply", "restart"])
        with self.assertRaises(pg.Refused):
            self.go("restart")
        with self.assertRaises(pg.Refused):
            self.go("apply")
        self.assertEqual(self.calls.count("restart"), 1)

    def test_restored_local_restart_journal_cannot_repeat_server_claim(self):
        self.go("plan")
        self.go("apply")
        attempt = self.settings_path.with_suffix(".smtp-restart.attempt.json")
        attempt.unlink()
        with self.assertRaises(pg.Refused):
            self.go("restart")
        self.assertEqual(self.calls.count("restart"), 1)

    def test_lost_restart_reply_does_not_repeat_patch_or_provider_write(self):
        self.go("plan")
        self.lose = True
        with self.assertRaises(TimeoutError):
            self.go("apply")
        self.assertEqual(self.calls, ["approved", "apply", "restart"])
        with self.assertRaises(pg.Refused):
            self.go("restart")
        self.go("reconcile")
        self.go("check")
        self.assertEqual(self.calls, ["approved", "apply", "restart"])

    def test_normal_cli_plan_uses_real_effect_validator_and_generated_target(self):
        argv = [
            "private_preview_smtp.py",
            "plan",
            "--repo",
            str(self.base),
            "--place",
            str(self.base / "place.json"),
            "--live-database",
            str(self.base / "live.json"),
            "--pull-request",
            "1",
            "--commit",
            self.plan["commit"],
            "--preview-environment",
            "preview",
            "--image-id",
            "sha256:" + "1" * 64,
            "--config",
            str(self.base / "profile.json"),
            "--live-files-plan",
            str(self.base / "files.json"),
        ]
        real = pg.gate.effect_sha
        with patch.object(sys, "argv", argv), patch.object(
            pg.gate, "effect_sha", wraps=real
        ) as validator:
            cli.main()
        validator.assert_called_once()
        self.assertEqual(
            validator.call_args.args[0]["action"], "tool-amend-private-preview-smtp"
        )
        self.assertEqual(self.calls, [])

    def test_real_gate_checks_generated_plan_effect_and_explicit_batch_wording(self):
        self.go("plan")
        reviewed = cli.effect(self.place, self.packet, self.plan)
        self.assertEqual(len(pg.gate.effect_sha(reviewed)), 64)
        self.assertIn(
            "restart only this exact existing preview service once", reviewed["effect"]
        )
        self.assertIn("briefly interrupts", reviewed["effect"])
        for key in ("action", "place_sha256"):
            unsafe = {**reviewed, key: "invalid"}
            with self.assertRaises(pg.gate.GateRefused):
                pg.gate.effect_sha(unsafe)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
