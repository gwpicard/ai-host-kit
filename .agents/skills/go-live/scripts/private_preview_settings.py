"""Stage protected private preview settings for one migrated pull request database."""

import argparse
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys

sys.dont_write_bytecode = True
import hosted_preview_migrate as migration
import runtime_settings as settings

pg = migration.pg


def saved_preview(args):
    tool, source = migration.migrate.committed_inputs(args.repo, args.commit)
    place, _, _ = pg.load_target(args, tool)
    if args.preview_place:
        from types import SimpleNamespace

        place, _, _ = pg.load_target(
            SimpleNamespace(place=args.preview_place, secrets=args.preview_secrets),
            tool,
        )
    repository, pull = migration.runtime.reservation.pull_state(
        args.repo, args.pull_request
    )
    identity = dict(
        repository=repository,
        pull=pull["number"],
        pull_id=pull["id"],
        commit=args.commit,
    )
    name = "preview-pr-" + str(args.pull_request) + "-" + pg.fingerprint(identity)[:20]
    base = (args.preview_place or args.place).with_name(name)
    plan = pg.host_fit.rv.read_json(base.with_suffix(".plan.json"))
    reserved = pg.host_fit.rv.read_json(base.with_suffix(".reservation.json"))
    path = base.with_suffix(".migration.json")
    record = pg.host_fit.rv.read_json(path)
    b, target = plan["binding"], record["target"]
    live = pg.host_fit.rv.read_json(args.live_database)
    pg.require(
        all(b[k] == v for k, v in identity.items())
        and b["body"]["environment_uuid"] == args.preview_environment
        and b["preview_server"] == place["infrastructure"]["server_id"]
        and b["place_sha256"] == pg.fingerprint(place)
        and live["state"] == "verified"
        and b["live_uuid"] == live["uuid"] != target["uuid"]
        and target["server"] == str(b["preview_server"])
        and target["place_sha256"] == b["place_sha256"]
        and target["database"] == b["body"]["postgres_db"]
        and reserved["state"] == "reserved"
        and reserved["uuid"] == target["uuid"]
        and reserved["plan_sha256"]
        == target["preview_reservation_sha256"]
        == pg.fingerprint(plan)
        and record["state"] == "verified"
        and all(target[k] == v for k, v in source.items())
        and target["image"] == args.image_id
        and target["commit"] == args.commit,
        "The saved preview ownership differs from the selected PR, source, environment or database.",
    )
    roles = migration.credentials.database_roles(
        tool, migration.runtime_plan.runtime_config(tool), target
    )
    pg.require(
        record["roles"] == roles
        and record["mounts"] == migration.handoff(target, roles),
        "The saved preview role handoff differs from its original migration.",
    )
    return place, plan, target, roles, path


def live_files_target(args, tool):
    live_place, journal = pg.current_place(args.place)
    plan = pg.host_fit.rv.read_json(args.live_files_plan)
    pg.require(
        isinstance(plan, dict)
        and set(plan) == {"target", "marker"}
        and isinstance(plan["marker"], str)
        and re.fullmatch(r"[0-9a-f]{64}", plan["marker"]),
        "Select the original live file plan in its supported format.",
    )
    target = plan["target"]
    fields = {
        "tool",
        "place",
        "place_sha256",
        "handover_sha256",
        "credential_sha256",
        "state",
        "declared",
        "bucket",
        "region",
        "lifetime",
    }
    pg.require(
        isinstance(target, dict) and set(target) == fields,
        "The original live file plan has missing or unrecognised target fields.",
    )
    pg.require(
        target["place"] == live_place["place"]["name"]
        and target["place_sha256"] == pg.fingerprint(live_place),
        "The original file plan belongs to another live place.",
    )
    original_path = getattr(
        args, "live_handover", None
    ) or args.live_database.with_name("handover.json")
    pg.require(
        original_path.is_file(),
        "Supply the original live handover with --live-handover.",
    )
    original = pg.host_fit.handover(original_path)
    buckets = [
        item
        for item in original.get("files", {}).get("buckets", [])
        if item["name"] == target["declared"]
    ]
    pg.require(
        original["tool"]["name"] == target["tool"] == tool["tool"]["name"]
        and target["handover_sha256"] == pg.fingerprint(original)
        and original.get("files", {}).get("port") == "s3"
        and len(buckets) == 1
        and buckets[0]["private"] is True
        and type(target["lifetime"]) is int
        and target["lifetime"] == buckets[0]["link_minutes"] * 60,
        "The live file plan differs from its original handover and declared private file scope.",
    )
    backend = pg.gate.s3_settings(journal["config"]["backend"])
    pg.require(
        target["state"] == backend
        and isinstance(target["credential_sha256"], str)
        and re.fullmatch(r"[0-9a-f]{64}", target["credential_sha256"])
        and isinstance(target["bucket"], str)
        and re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", target["bucket"])
        and ".." not in target["bucket"]
        and target["bucket"] != backend["bucket"]
        and isinstance(target["region"], str)
        and "https://" + target["region"] + ".your-objectstorage.com"
        in pg.gate.S3_ENDPOINTS,
        "The live file plan has an unsupported bucket, region or infrastructure-state target.",
    )
    result_path = getattr(
        args, "live_files_receipt", None
    ) or args.live_files_plan.with_name(args.live_files_plan.name + ".attempt.json")
    pg.require(
        result_path.is_file(),
        "Supply the completed live file check with --live-files-receipt.",
    )
    result = pg.host_fit.rv.read_json(result_path)
    if result.get("state") == "verified":
        pg.require(
            result.get("plan_sha256") == pg.fingerprint(plan)
            and all(
                result.get(key) is True
                for key in (
                    "anonymous_denied",
                    "signed_bytes_verified",
                    "expired_denied",
                    "removed",
                )
            ),
            "The completed live file check does not verify this original plan.",
        )
    else:
        legacy_fields = {
            "state",
            "bucket",
            "region",
            "object",
            "content_sha256",
            "signed_lifetime_seconds",
            "anonymous_status",
            "signed_status",
            "expired_status",
            "infrastructure_bucket_status",
            "deleted",
        }
        pg.require(
            set(result) == legacy_fields
            and result["state"] == "checked"
            and result["bucket"] == target["bucket"]
            and result["region"] == target["region"]
            and result["signed_lifetime_seconds"] == target["lifetime"]
            and result["anonymous_status"]
            == result["expired_status"]
            == result["infrastructure_bucket_status"]
            == 403
            and result["signed_status"] == 200
            and result["deleted"] is True
            and isinstance(result["object"], str)
            and 0 < len(result["object"]) <= 1024
            and isinstance(result["content_sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", result["content_sha256"]),
            "The historical live file check differs from the original bucket, region or access results.",
        )
    return plan


def smtp_amendment(packet, path, *, teardown=False):
    final = path.with_suffix(".smtp-amendment.json")
    attempt = final.with_suffix(".attempt.json")
    if not final.exists() and not attempt.exists():
        return
    pg.require(attempt.exists(), "The SMTP amendment has no original attempt record.")
    started = pg.host_fit.rv.read_json(attempt)
    pg.require(
        set(started) == {"plan", "approved_effect_sha256"}
        and isinstance(started["approved_effect_sha256"], str)
        and re.fullmatch(r"[0-9a-f]{64}", started["approved_effect_sha256"]),
        "Unexpected SMTP amendment attempt.",
    )
    plan = started["plan"]
    settings.runtime_node.validate_smtp_plan(plan, packet)
    service = pg.host_fit.rv.read_json(path.with_suffix(".service.json"))
    pg.require(
        plan["service_uuid"] == service["uuid"],
        "The SMTP amendment belongs to another preview service.",
    )
    if not final.exists():
        pg.require(
            teardown,
            "The SMTP amendment is pending. Reconcile it before claiming the preview is running.",
        )
        packet["smtp_amendment_pending"] = plan
        return
    receipt = pg.host_fit.rv.read_json(final)
    pg.require(
        receipt
        == {
            "state": "verified",
            "plan": plan,
            "remote_marker_sha256": pg.fingerprint(plan),
        },
        "The SMTP amendment receipt differs from its original attempt.",
    )
    pg.require(
        all(packet["profile"]["shared"].get(k) == v for k, v in plan["from"].items()),
        "Retain the original SMTP configuration; the approved amendment records its replacement.",
    )
    if not teardown:
        restart = path.with_suffix(".smtp-restart.json")
        expected = {
            "state": "verified",
            "plan_sha256": pg.fingerprint(plan),
            "service_uuid": plan["service_uuid"],
            "commit": plan["commit"],
            "smtp": plan["to"],
            "processes": "verified",
            "health": "verified",
            "private_route": "verified",
        }
        pg.require(
            restart.exists() and pg.host_fit.rv.read_json(restart) == expected,
            "Verify the approved SMTP restart and its actual processes before claiming the amended preview is running.",
        )
    packet["smtp_amendment"] = plan
    packet["profile"]["shared"].update(plan["to"])


def runtime_observation(place, packet, saved, *, writing=False, teardown=False):
    if teardown:
        return {"state": "teardown", "present": []}
    # Detect a blocked initial SMTP choice while the profile can still change.
    return settings.exchange(
        "preflight" if writing and saved is None else "observe", place, packet
    )


def selection(args, *, writing=False, teardown=False):
    place, plan, target, roles, path = (
        saved_preview(args)
        if teardown
        else migration.selected(args, checking=not writing)
    )
    record = pg.host_fit.rv.read_json(path)
    pg.require(
        record["state"] == "verified"
        and record["mounts"] == migration.handoff(target, roles),
        "Use the verified preview migration and its exact role mounts.",
    )
    tool, _ = migration.migrate.committed_inputs(args.repo, args.commit)
    config = pg.host_fit.rv.read_json(args.config)
    _, journal = pg.current_place(args.preview_place or args.place)
    profile = settings.profile.resolve(tool, place, journal, config)
    pg.require(
        profile["web"]["PORT"] == "3000"
        and tool.get("health", {}).get("path") == "/api/health"
        and tool["health"].get("commit_env") == "SOURCE_COMMIT"
        and set(tool["health"].get("checks", [])) == {"database", "worker"},
        "This private preview adapter requires the PostgreSQL template identity and health endpoints on port 3000.",
    )
    original_files = live_files_target(args, tool)
    pg.require(
        profile["staff"] == "none"
        and original_files["target"]["bucket"] != profile["storage"]["bucket"],
        "This private preview uses invited email sign-in and a dedicated bucket separate from the live files.",
    )
    path = path.with_suffix(".private-settings.json")
    saved = pg.host_fit.rv.read_json(path) if path.exists() else None
    import hashlib

    gate_salt = hashlib.sha256(
        ("preview-gate/" + pg.fingerprint(plan)).encode()
    ).hexdigest()[:32]
    if saved and not writing:
        gate = saved["gateway"]
        pg.require(
            set(gate) == {"origin", "upstream", "username", "salt", "verifier"}
            and gate["origin"] == profile["origin"]
            and gate["upstream"] == "web"
            and gate["username"] == "reviewer"
            and gate["salt"] == gate_salt
            and re.fullmatch(r"[0-9a-f]{128}", gate["verifier"]),
            "The saved private gateway verifier differs from its approved target.",
        )
    else:
        pg.require(
            args.gate_password_file is not None,
            "Supply the dedicated preview gate password file before staging.",
        )
        fd = os.open(
            args.gate_password_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        )
        with os.fdopen(fd, "r") as source:
            info = os.fstat(source.fileno())
            pg.require(
                stat.S_ISREG(info.st_mode)
                and info.st_nlink == 1
                and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600
                and info.st_size <= 257,
                "Use an owner-only file containing the dedicated preview gate password.",
            )
            password = source.read(258).strip()
        pg.require(
            24 <= len(password) <= 256 and all(32 <= ord(c) <= 126 for c in password),
            "Use a dedicated random preview password with at least 24 characters.",
        )
        verifier = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(gate_salt),
            n=16384,
            r=8,
            p=1,
            dklen=64,
        ).hex()
        gate = dict(
            origin=profile["origin"],
            upstream="web",
            username="reviewer",
            salt=gate_salt,
            verifier=verifier,
        )
    gateway_image = json.loads(
        Path(__file__).with_name("private_preview_gateway.json").read_text()
    )["image"]
    profile["preview"] = dict(
        image=gateway_image,
        gate=gate,
        source=Path(__file__).with_name("private_preview_gate.mjs").read_text(),
    )
    role_packet = dict(migration=target, roles=roles, attempt=record["attempt"])
    values, stamps = (
        (None, saved["input_files"])
        if saved and not writing
        else settings.profile.protected_inputs(args.runtime_key, profile)
    )
    if writing:
        settings.profile.check_storage(profile, values)
        key = tuple(values[k] for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"))
        live_region = original_files["target"]["region"]
        live_storage = settings.profile.files.S3(
            "https://" + live_region + ".your-objectstorage.com", live_region, key
        )
        pg.require(
            settings.profile.files.send(
                live_storage.request("HEAD", original_files["target"]["bucket"])
            )[0]
            == 403,
            "The preview key must be refused access to the live application bucket.",
        )
    binding = pg.fingerprint([plan, record, profile, stamps])
    if saved:
        pg.require(
            saved["binding"] == binding and saved["state"] in ("attempted", "verified"),
            "Select the original preview settings and input files.",
        )
    packet = dict(
        profile={k: v for k, v in profile.items() if k != "state"},
        db_packet=role_packet,
        binding=binding,
        attempt=saved["attempt"] if saved else None,
    )
    smtp_amendment(packet, path, teardown=teardown)
    observed = runtime_observation(
        place, packet, saved, writing=writing, teardown=teardown
    )
    return place, plan, packet, stamps, path, saved, observed, values


def execute(args):
    writing = args.stage in ("plan", "apply", "resume")
    place, plan, packet, stamps, path, saved, observed, values = selection(
        args, writing=writing
    )
    if args.stage in ("check", "reconcile"):
        pg.require(
            saved is not None and observed["state"] == "verified",
            "The private preview settings remain incomplete.",
        )
        if args.stage == "reconcile" and saved["state"] == "attempted":
            pg.save(path, dict(saved, state="verified"))
        pg.require(
            saved["state"] == "verified" or args.stage == "reconcile",
            "Reconcile the uncertain settings first.",
        )
        print("Verified the preview role settings and private gateway files.")
        return
    resume = args.stage == "resume"
    pg.require(
        (saved is None and observed["state"] == "absent")
        or (
            resume
            and saved
            and saved["state"] == "attempted"
            and observed["state"] in ("absent", "partial")
        ),
        "Inspect the existing settings attempt before another write.",
    )
    reviewed = settings.effect(place, packet, observed, resume)
    reviewed["action"] = "tool-stage-private-preview-settings"
    reviewed[
        "effect"
    ] += " Stage the private access gateway with its independent pinned Node runtime. Host Kit’s independent password gate protects every route, including health, sign-in and callbacks. Only the gateway receives its salted verifier; the application receives no gate credential. The application’s own invited sign-in remains separate."
    pg.gate.effect_sha(reviewed)
    if args.stage == "plan":
        print(reviewed["effect"])
        return
    pg.gate.approve_effect(reviewed, args.approval)
    with pg.place_lock(place):
        again = selection(args, writing=True)
        pg.require(
            again[:7] == (place, plan, packet, stamps, path, saved, observed),
            "The preview settings changed during review.",
        )
        pg.require(
            set(values) == set(again[7])
            and all(hmac.compare_digest(values[k], again[7][k]) for k in values),
            "The protected runtime inputs changed during review.",
        )
        pg.gate.match_effect(reviewed, args.approval)
        if saved is None:
            packet["attempt"] = secrets.token_hex(16)
            saved = dict(
                state="attempted",
                attempt=packet["attempt"],
                binding=packet["binding"],
                input_files=stamps,
                gateway=packet["profile"]["preview"]["gate"],
            )
            pg.write_record(saved, path, lambda _: None)
        packet["expected"] = observed
        pg.require(
            settings.exchange("write", place, packet, values)["state"] == "verified",
            "Inspect the uncertain private preview settings before retrying.",
        )
        pg.save(path, dict(saved, state="verified"))
    print("Staged and verified the private preview role settings and gateway.")


def add_args(parser):
    migration.runtime.reservation.arguments(parser)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--live-files-plan", type=Path, required=True)
    parser.add_argument("--live-handover", type=Path)
    parser.add_argument("--live-files-receipt", type=Path)
    parser.add_argument("--gate-password-file", type=Path)
    parser.add_argument("--runtime-key", action="append", type=Path, default=[])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage", choices=("plan", "apply", "resume", "check", "reconcile")
    )
    add_args(parser)
    args = parser.parse_args()
    pg.require(
        (args.stage in ("apply", "resume")) == bool(args.approval),
        "Apply and resume require a new approval file.",
    )
    execute(args)


if __name__ == "__main__":
    try:
        main()
    except (pg.Refused, pg.gate.GateRefused) as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit(
            "Could not complete private preview settings. Inspect the saved attempt; values withheld."
        )
