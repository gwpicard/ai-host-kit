"""Rehearse preview gateway file staging with the existing protected runtime protocol."""

from pathlib import Path
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / ".agents/skills"
sys.path.insert(0, str(skills / "go-live/scripts"))
import runtime_node as runtime


class ProtectedStaging(unittest.TestCase):
    def test_gateway_is_part_of_verified_manifest_and_partial_resume_preserves_session_key(
        self,
    ):
        profile = {
            "staff": "none",
            "keys": [
                "AWS_ACCESS_KEY_ID",
                "AWS_SECRET_ACCESS_KEY",
                "SMTP_USER",
                "SMTP_PASSWORD",
            ],
            "shared": {"NODE_ENV": "production"},
            "web": {"AUTH_BASE_URL": "https://preview.fixture.ts.net"},
            "preview": {
                "gate": {
                    "origin": "https://preview.fixture.ts.net",
                    "upstream": "web",
                    "username": "reviewer",
                    "salt": "a" * 32,
                    "verifier": "b" * 128,
                },
                "source": "// synthetic gateway module\n",
            },
        }
        packet = {
            "profile": profile,
            "attempt": "b" * 32,
            "binding": "c" * 64,
            "db_packet": {"migration": {"commit": "d" * 40}},
        }
        values = {name: "synthetic-" + name for name in profile["keys"]}
        with tempfile.TemporaryDirectory() as work:
            store = Path(work) / "database"
            store.mkdir(mode=0o700)
            root = Path(work) / "runtime"
            packet["expected"] = {"state": "absent", "present": []}
            original = runtime.node.credential_file
            interrupted = False

            def fail(path, *args, **kwargs):
                nonlocal interrupted
                if str(path).endswith("/worker/settings") and not interrupted:
                    interrupted = True
                    raise TimeoutError("Interrupted protected file write")
                return original(path, *args, **kwargs)

            with patch.object(
                runtime.node, "credential_file", side_effect=fail
            ), patch.object(runtime, "smtp_preflight"):
                with self.assertRaises(TimeoutError):
                    runtime.perform(
                        "write", packet, store, root, os.getgid(), lambda: values
                    )
            marker = (packet["binding"] + "\n" + packet["attempt"] + "\n").encode()
            rows = runtime.public_tree(profile)
            observed = runtime.inspect(root, marker, rows, os.getgid())
            self.assertEqual(observed["state"], "partial")
            auth = (root / "web/auth").read_bytes()
            packet["expected"] = observed
            self.assertEqual(
                runtime.perform(
                    "write", packet, store, root, os.getgid(), lambda: values
                )["state"],
                "verified",
            )
            self.assertEqual((root / "web/auth").read_bytes(), auth)
            self.assertEqual(
                json.loads((root / "gate/config.json").read_text()),
                profile["preview"]["gate"],
            )
            self.assertEqual(
                set((root / "gate").iterdir()),
                {root / "gate/config.json", root / "gate/gate.mjs"},
            )
            gate = root / "gate/gate.mjs"
            gate.chmod(0o640)
            gate.write_text("// replaced gate\n")
            gate.chmod(0o440)
            with self.assertRaises(runtime.node.MigrationRefused):
                runtime.inspect(root, marker, rows, os.getgid())

    def test_teardown_does_not_read_gate_password_or_probe_database_health(self):
        import hashlib
        import private_preview_settings as prepared

        with tempfile.TemporaryDirectory() as work:
            migration_path = Path(work) / "preview.migration.json"
            settings_path = migration_path.with_suffix(".private-settings.json")
            args = type(
                "Args",
                (),
                dict(
                    config=Path(work) / "profile.json",
                    live_files_plan=Path(work) / "files.json",
                    preview_place=None,
                    place=Path(work) / "place.json",
                    repo=Path(work),
                    commit="d" * 40,
                    gate_password_file=Path(work) / "missing-password",
                    runtime_key=[],
                ),
            )()
            place = {"place": {"name": "fixture"}}
            plan = {"binding": {"commit": args.commit}}
            target = {"uuid": "preview-db"}
            roles = {
                "web": ["DATABASE_URL", "AUTH_DATABASE_URL"],
                "worker": ["DATABASE_URL"],
            }
            mounts = prepared.migration.handoff(target, roles)
            record = {"state": "verified", "mounts": mounts, "attempt": "b" * 32}
            profile = {
                "origin": "https://preview.fixture.ts.net",
                "staff": "none",
                "web": {"PORT": "3000"},
                "storage": {"bucket": "preview-files"},
            }
            gate = {
                "origin": profile["origin"],
                "upstream": "web",
                "username": "reviewer",
                "salt": hashlib.sha256(
                    ("preview-gate/" + prepared.pg.fingerprint(plan)).encode()
                ).hexdigest()[:32],
                "verifier": "a" * 128,
            }
            gateway = json.loads(
                (skills / "go-live/scripts/private_preview_gateway.json").read_text()
            )
            final_profile = {
                **profile,
                "preview": {
                    "image": gateway["image"],
                    "gate": gate,
                    "source": (
                        skills / "go-live/scripts/private_preview_gate.mjs"
                    ).read_text(),
                },
            }
            stamps = []
            saved = {
                "state": "verified",
                "binding": prepared.pg.fingerprint(
                    [plan, record, final_profile, stamps]
                ),
                "attempt": "c" * 32,
                "input_files": stamps,
                "gateway": gate,
            }
            settings_path.write_text(json.dumps(saved))
            tool = {
                "tool": {"name": "fixture"},
                "health": {
                    "path": "/api/health",
                    "commit_env": "SOURCE_COMMIT",
                    "checks": ["database", "worker"],
                },
            }
            documents = {
                migration_path: record,
                args.config: {},
                args.live_files_plan: {
                    "target": {
                        "tool": "fixture",
                        "handover_sha256": "a" * 64,
                        "bucket": "live-files",
                    }
                },
                settings_path: saved,
            }
            from contextlib import ExitStack

            with ExitStack() as stack:
                stack.enter_context(
                    patch.object(
                        prepared,
                        "saved_preview",
                        return_value=(place, plan, target, roles, migration_path),
                    )
                )
                stack.enter_context(
                    patch.object(
                        prepared.migration,
                        "selected",
                        side_effect=AssertionError("database is unavailable"),
                    )
                )
                stack.enter_context(
                    patch.object(
                        prepared.migration.migrate,
                        "committed_inputs",
                        return_value=(tool, {}),
                    )
                )
                stack.enter_context(
                    patch.object(prepared.pg, "current_place", return_value=(place, {}))
                )
                stack.enter_context(
                    patch.object(
                        prepared.pg.host_fit.rv,
                        "read_json",
                        side_effect=lambda path: documents[path],
                    )
                )
                stack.enter_context(
                    patch.object(
                        prepared.settings.profile,
                        "resolve",
                        side_effect=lambda *_: dict(profile),
                    )
                )
                stack.enter_context(
                    patch.object(
                        prepared,
                        "live_files_target",
                        return_value=documents[args.live_files_plan],
                    )
                )
                stack.enter_context(
                    patch.object(
                        prepared.settings,
                        "exchange",
                        side_effect=AssertionError(
                            "database credential probe must not run"
                        ),
                    )
                )
                result = prepared.selection(args, teardown=True)
            self.assertEqual(result[6], {"state": "teardown", "present": []})
            self.assertFalse(args.gate_password_file.exists())


class LiveFileBoundary(unittest.TestCase):
    def setUp(self):
        import private_preview_settings as prepared

        self.prepared = prepared
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        folder = Path(self.temp.name)
        self.args = type(
            "Args",
            (),
            dict(
                place=folder / "live-place.json",
                preview_place=folder / "different-preview-place.json",
                live_database=folder / "live-db.json",
                live_files_plan=folder / "live-files-plan.json",
                live_handover=folder / "original-handover.json",
                live_files_receipt=folder / "live-file-result.json",
            ),
        )()
        for path in (self.args.live_handover, self.args.live_files_receipt):
            path.write_text("{}")
        self.place = {"place": {"name": "live"}, "infrastructure": {"server_id": 1}}
        self.backend = {
            "bucket": "state-bucket",
            "key": "state",
            "region": "fsn1",
            "endpoint": "https://fsn1.your-objectstorage.com",
            "workspace_key_prefix": "places",
        }
        self.original = {
            "tool": {"name": "fixture"},
            "files": {
                "port": "s3",
                "buckets": [
                    {"name": "private-files", "private": True, "link_minutes": 1}
                ],
            },
            "sign_in": {"staff_provider": "google"},
        }
        self.preview_tool = {
            "tool": {"name": "fixture"},
            "sign_in": {"staff_provider": "none"},
        }
        self.plan = {
            "marker": "f" * 64,
            "target": {
                "tool": "fixture",
                "place": "live",
                "place_sha256": prepared.pg.fingerprint(self.place),
                "handover_sha256": prepared.pg.fingerprint(self.original),
                "credential_sha256": "c" * 64,
                "state": self.backend.copy(),
                "declared": "private-files",
                "bucket": "original-live-files",
                "region": "fsn1",
                "lifetime": 60,
            },
        }
        self.result = {
            "state": "verified",
            "plan_sha256": prepared.pg.fingerprint(self.plan),
            "anonymous_denied": True,
            "signed_bytes_verified": True,
            "expired_denied": True,
            "removed": True,
        }
        from contextlib import ExitStack

        stack = ExitStack()
        self.addCleanup(stack.close)
        self.current = stack.enter_context(
            patch.object(
                prepared.pg,
                "current_place",
                return_value=(self.place, {"config": {"backend": {}}}),
            )
        )
        stack.enter_context(
            patch.object(prepared.pg.gate, "s3_settings", return_value=self.backend)
        )
        stack.enter_context(
            patch.object(prepared.pg.host_fit, "handover", return_value=self.original)
        )
        stack.enter_context(
            patch.object(
                prepared.pg.host_fit.rv,
                "read_json",
                side_effect=lambda path: (
                    self.plan if path == self.args.live_files_plan else self.result
                ),
            )
        )

    def read(self):
        return self.prepared.live_files_target(self.args, self.preview_tool)

    def test_original_live_place_and_old_handover_are_preserved_with_separate_preview_place(
        self,
    ):
        self.assertEqual(self.read(), self.plan)
        self.current.assert_called_once_with(self.args.place)
        self.assertNotEqual(
            self.plan["target"]["handover_sha256"],
            self.prepared.pg.fingerprint(self.preview_tool),
        )

    def test_same_tool_plan_from_another_place_is_refused(self):
        other = {"place": {"name": "live"}, "infrastructure": {"server_id": 999}}
        self.plan["target"]["place_sha256"] = self.prepared.pg.fingerprint(other)
        with self.assertRaisesRegex(self.prepared.pg.Refused, "another live place"):
            self.read()

    def test_declared_scope_lifetime_bucket_region_and_state_are_validated(self):
        import copy

        original = copy.deepcopy(self.plan)
        for key, value in [
            ("declared", "another-scope"),
            ("lifetime", 59),
            ("bucket", "../another"),
            ("region", "unsupported"),
            ("handover_sha256", "a" * 64),
            ("state", {**self.backend, "bucket": "different-state"}),
        ]:
            self.plan = copy.deepcopy(original)
            self.plan["target"][key] = value
            with self.assertRaises(self.prepared.pg.Refused):
                self.read()
        self.plan = copy.deepcopy(original)
        self.plan["target"]["unexpected"] = "extra"
        with self.assertRaises(self.prepared.pg.Refused):
            self.read()

    def test_native_completed_check_is_bound_to_the_exact_plan(self):
        self.result["plan_sha256"] = "a" * 64
        with self.assertRaisesRegex(self.prepared.pg.Refused, "original plan"):
            self.read()

    def test_historical_checked_receipt_binds_original_physical_bucket_and_region(self):
        self.result = {
            "state": "checked",
            "bucket": "original-live-files",
            "region": "fsn1",
            "object": "synthetic/object",
            "content_sha256": "d" * 64,
            "signed_lifetime_seconds": 60,
            "anonymous_status": 403,
            "signed_status": 200,
            "expired_status": 403,
            "infrastructure_bucket_status": 403,
            "deleted": True,
        }
        self.assertEqual(self.read(), self.plan)
        for key, value in [
            ("bucket", "other-place-files"),
            ("region", "hel1"),
            ("signed_lifetime_seconds", 61),
        ]:
            old = self.result[key]
            self.result[key] = value
            with self.assertRaisesRegex(self.prepared.pg.Refused, "historical"):
                self.read()
            self.result[key] = old

    def test_native_defaults_select_the_old_handover_and_completed_attempt(self):
        self.args.live_handover = None
        self.args.live_files_receipt = None
        self.args.live_database.with_name("handover.json").write_text("{}")
        self.args.live_files_plan.with_name(
            self.args.live_files_plan.name + ".attempt.json"
        ).write_text("{}")
        self.assertEqual(self.read(), self.plan)


class RealTransportReplies(unittest.TestCase):
    def exchange(self, reply, preview=True, write=False, preflight=False):
        import subprocess
        import runtime_settings as settings

        profile = {"staff": "none"}
        if preview:
            profile["preview"] = {}
        packet = {"profile": profile}
        if preview:
            packet["db_packet"] = {
                "migration": {"preview_reservation_sha256": "a" * 64}
            }
        # Run the real pipe framing and response validator. Only SSH is replaced
        # by a local process with a fixed, synthetic remote inspection response.
        original = subprocess.Popen
        child = """import json,sys
header=json.loads(sys.stdin.buffer.readline())
if sys.argv[2]=='write':
 print('ready',flush=True)
 assert json.loads(sys.stdin.buffer.readline())=={'fixture':'private-value'}
print(sys.argv[1],flush=True)
"""

        def ssh(argv, **kwargs):
            self.assertEqual(argv[:3], ["tailscale", "ssh", "root@100.64.0.1"])
            return original(
                [
                    sys.executable,
                    "-I",
                    "-c",
                    child,
                    json.dumps(reply),
                    "write" if write else "observe",
                ],
                **kwargs,
            )

        with patch.object(settings.subprocess, "Popen", side_effect=ssh), patch.object(
            settings.pg, "tailscale_env", return_value=dict(os.environ)
        ):
            return settings.exchange(
                "write" if write else "preflight" if preflight else "observe",
                {"infrastructure": {"tailnet_ipv4": "100.64.0.1"}},
                packet,
                {"fixture": "private-value"} if write else None,
            )

    def names(self, preview=True):
        profile = {"staff": "none", **({"preview": {}} if preview else {})}
        tree = runtime.public_tree(profile)
        return sorted(
            [
                *tree,
                *(role + "/" + name for role, names in tree.items() for name in names),
            ]
        )

    def test_real_transport_accepts_preview_absent_partial_and_verified_results(self):
        for reply in (
            {"state": "absent", "present": []},
            {"state": "partial", "present": ["gate", "gate/config.json"]},
            {"state": "verified", "present": self.names()},
        ):
            self.assertEqual(self.exchange(reply), reply)
        absent = {"state": "absent", "present": []}
        self.assertEqual(self.exchange(absent, preflight=True), absent)
        verified = {"state": "verified", "present": self.names()}
        self.assertEqual(self.exchange(verified, write=True), verified)

    def test_real_transport_retains_existing_web_worker_profile(self):
        reply = {"state": "verified", "present": self.names(preview=False)}
        self.assertEqual(self.exchange(reply, preview=False), reply)

    def test_real_transport_refuses_foreign_duplicate_or_incomplete_responses(self):
        import runtime_settings as settings

        for reply in (
            {"state": "partial", "present": ["foreign"]},
            {"state": "partial", "present": ["gate/foreign"]},
            {"state": "partial", "present": ["gate", "gate"]},
            {"state": "partial", "present": ["web", "gate"]},
            {"state": "verified", "present": ["gate", "gate/config.json"]},
            {"state": "verified", "present": self.names(), "extra": True},
        ):
            with self.assertRaises(settings.pg.Refused):
                self.exchange(reply)
        with self.assertRaises(settings.pg.Refused):
            self.exchange({"state": "partial", "present": ["gate"]}, preview=False)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
