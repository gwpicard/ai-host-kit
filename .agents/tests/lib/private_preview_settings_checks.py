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

            with patch.object(runtime.node, "credential_file", side_effect=fail):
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


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
