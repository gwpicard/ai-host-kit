"""Review a fixed private-preview SMTP465 to STARTTLS587 amendment and exact-service restart."""

import argparse
import copy
import json
from pathlib import Path
import shlex
import subprocess
import sys

sys.dont_write_bytecode = True
import private_preview_service as service
from remote_claim import claim_marker

pg = service.pg


def remote(stage, place, packet):
    base = Path(__file__).parent
    modules = ("migration_node", "runtime_node", "private_preview_node")
    loader = "import sys,types;"
    for index, name in enumerate(modules, 1):
        loader += (
            "m=types.ModuleType("
            + repr(name)
            + ");sys.modules[m.__name__]=m;exec(compile(sys.argv["
            + str(index)
            + "],"
            + repr(name + ".py")
            + ",'exec'),m.__dict__);"
        )
    loader += "exec(compile(sys.argv[4],'private_preview_smtp_node.py','exec'))"
    command = shlex.join(
        [
            "python3",
            "-I",
            "-c",
            loader,
            *[
                (base / (name + ".py")).read_text()
                for name in (*modules, "private_preview_smtp_node")
            ],
            stage,
        ]
    )
    result = subprocess.run(
        [
            "tailscale",
            "ssh",
            "root@" + pg.tailnet_address(place["infrastructure"]["tailnet_ipv4"]),
            command,
        ],
        input=json.dumps(packet),
        capture_output=True,
        text=True,
        timeout=100,
        env=pg.tailscale_env(),
    )
    pg.require(
        result.returncode == 0,
        "The SMTP inspection or amendment is unconfirmed. Preserve the attempt and inspect before retrying.",
    )
    value = json.loads(result.stdout)
    if stage != "plan":
        pg.require(
            isinstance(value, dict)
            and set(value) == {"state"}
            and value["state"] in ("absent", "partial", "verified"),
            "Unexpected SMTP amendment reply.",
        )
    return value


def selection(args):
    # Teardown selection recovers immutable ownership even during a partial amendment.
    original = copy.copy(args)
    original.stage = "plan-retire"
    selected = service.selection(original)
    place, api, reservation, packet, body, binding, path, saved = selected
    pg.require(
        saved and saved["state"] == "running",
        "Use the existing verified running private preview service.",
    )
    row = service.observe(api, body, saved)
    pg.require(
        row and service.active(args, reservation),
        "The exact current preview revision is no longer available.",
    )
    packet = dict(packet, service_uuid=saved["uuid"])
    # Service path is <settings-stem>.service.json.
    settings_path = path.with_name(path.name.removesuffix(".service.json") + ".json")
    final = settings_path.with_suffix(".smtp-amendment.json")
    return selected, packet, final


def effect(place, packet, plan, *, resume=False):
    return dict(
        action="tool-amend-private-preview-smtp",
        place_sha256=pg.fingerprint(place),
        plan_sha256=pg.fingerprint([plan, "resume-repair" if resume else "repair"]),
        effect=(
            "Complete the recorded partial SMTP amendment after matching its exact known files. "
            if resume
            else "Amend only SMTP_PORT 465 to 587 and SMTP_SECURE true to false in this preview's web and worker settings. "
        )
        + "Verify unauthenticated STARTTLS on the same SMTP host before writing. Retain the same sender, mail residency, credentials, gate, source, database, files and original ownership markers. Record the amendment separately; retain the original profile. Then restart only this exact existing preview service once to reload the verified settings. This briefly interrupts this preview's web, worker and password gateway. No public access changes. No message is sent. "
        + "SMTP host "
        + packet["profile"]["shared"]["SMTP_HOST"]
        + ". Service "
        + plan["service_uuid"]
        + ", source "
        + plan["commit"][:12]
        + ", place "
        + place["place"]["name"]
        + ".",
    )


def restart_claim(place, plan, stage):
    digest = pg.fingerprint([plan, "smtp-restart", plan["service_uuid"]])
    slot = "smtp-" + digest[:56]
    claim_marker(place, slot, digest, stage, purpose="preview")


def dispatch_restart(args, selected, packet, plan, attempt_path, restart_attempt):
    place, api, _, _, _, _, _, _ = selected
    pg.require(
        not restart_attempt.exists(),
        "A restart attempt exists. Check without resending.",
    )
    started = pg.host_fit.rv.read_json(attempt_path)
    resume_path = attempt_path.with_name(
        attempt_path.name.replace(".attempt.json", ".resume-attempt.json")
    )
    resumed = resume_path.exists()
    if resumed:
        started = pg.host_fit.rv.read_json(resume_path)
    reviewed = effect(place, packet, plan, resume=resumed)
    pg.require(
        started
        == {"plan": plan, "approved_effect_sha256": pg.gate.effect_sha(reviewed)},
        "The restart is not covered by the exact saved combined repair approval.",
    )
    pg.gate.match_effect(reviewed, args.approval)
    pg.require(
        remote("observe", place, packet) == {"state": "verified"},
        "The amended files changed before restart.",
    )
    again, fresh_packet, _ = selection(args)
    pg.require(
        again[0] == selected[0]
        and again[2] == selected[2]
        and again[4:] == selected[4:]
        and fresh_packet["binding"] == packet["binding"]
        and fresh_packet["attempt"] == packet["attempt"]
        and fresh_packet.get("smtp_amendment") == plan,
        "The exact preview changed before its approved restart.",
    )
    write_once(
        restart_attempt,
        {
            "plan_sha256": pg.fingerprint(plan),
            "service_uuid": plan["service_uuid"],
            "approved_effect_sha256": pg.gate.effect_sha(reviewed),
        },
    )
    restart_claim(place, plan, "spend")
    api.coolify_write("POST", "services/{uuid}/restart", None, plan["service_uuid"])


def write_once(path, record):
    pg.write_record(record, path, lambda _: None)


def execute(args):
    selected, packet, final = selection(args)
    place, api, reservation, _, body, _, service_path, saved = selected
    attempt_path = final.with_suffix(".attempt.json")
    restart_path = final.with_name(
        final.name.replace(".smtp-amendment.json", ".smtp-restart.json")
    )
    restart_attempt = restart_path.with_suffix(".attempt.json")
    plan_path = final.with_suffix(".plan.json")
    if args.stage == "plan":
        pg.require(
            not any(p.exists() for p in (plan_path, attempt_path, final)),
            "An SMTP plan or amendment already exists.",
        )
        plan = remote("plan", place, packet)
        service.prepared.settings.runtime_node.validate_smtp_plan(plan, packet)
        reviewed = effect(place, packet, plan)
        pg.gate.effect_sha(reviewed)
        write_once(plan_path, plan)
        print(reviewed["effect"])
        return
    plan = pg.host_fit.rv.read_json(plan_path)
    service.prepared.settings.runtime_node.validate_smtp_plan(plan, packet)
    packet["smtp_plan"] = plan
    if args.stage in ("apply", "resume"):
        resume = args.stage == "resume"
        marker_path = (
            attempt_path.with_name(
                attempt_path.name.replace(".attempt.json", ".resume-attempt.json")
            )
            if resume
            else attempt_path
        )
        pg.require(
            not marker_path.exists() and not final.exists(),
            "An amendment attempt already exists. Reconcile without repeating it.",
        )
        pg.require(
            attempt_path.exists() == resume,
            "Resume only the recorded partial amendment; apply only a new plan.",
        )
        reviewed = effect(place, packet, plan, resume=resume)
        pg.gate.approve_effect(reviewed, args.approval)
        again, fresh_packet, fresh_final = selection(args)
        pg.require(
            selected[0] == again[0]
            and selected[2] == again[2]
            and selected[4:] == again[4:]
            and fresh_final == final
            and fresh_packet == {k: v for k, v in packet.items() if k != "smtp_plan"},
            "The preview changed during approval.",
        )
        pg.gate.match_effect(reviewed, args.approval)
        write_once(
            marker_path,
            {"plan": plan, "approved_effect_sha256": pg.gate.effect_sha(reviewed)},
        )
        observed = remote(args.stage, place, packet)
        pg.require(
            observed == {"state": "verified"},
            "The amendment remains uncertain. Reconcile it before continuing.",
        )
        write_once(
            final,
            {
                "state": "verified",
                "plan": plan,
                "remote_marker_sha256": pg.fingerprint(plan),
            },
        )
        dispatch_restart(args, selected, packet, plan, attempt_path, restart_attempt)
        print(
            "Verified the SMTP amendment and requested its separately recorded one-use restart under the same combined approval. Check processes and health without repeating the restart."
        )
        return
    if args.stage == "reconcile":
        pg.require(attempt_path.exists(), "No SMTP amendment attempt exists.")
        observed = remote("observe", place, packet)
        pg.require(
            observed == {"state": "verified"},
            "The SMTP amendment is absent or partial. No retry was sent; inspect it or prepare a separately approved resume.",
        )
        expected = {
            "state": "verified",
            "plan": plan,
            "remote_marker_sha256": pg.fingerprint(plan),
        }
        if not final.exists():
            write_once(final, expected)
        pg.require(
            pg.host_fit.rv.read_json(final) == expected,
            "The SMTP amendment receipt changed.",
        )
        print("Reconciled the exact verified SMTP amendment without another write.")
        return
    pg.require(final.exists(), "Verify or reconcile the SMTP amendment first.")
    reviewed = effect(
        place,
        packet,
        plan,
        resume=attempt_path.with_name(
            attempt_path.name.replace(".attempt.json", ".resume-attempt.json")
        ).exists(),
    )
    pg.gate.effect_sha(reviewed)
    if args.stage == "plan-restart":
        pg.require(
            not restart_attempt.exists() and not restart_path.exists(),
            "A restart attempt exists. Check without resending.",
        )
        print(reviewed["effect"])
        return
    if args.stage == "restart":
        pg.require(not restart_path.exists(), "A verified restart already exists.")
        dispatch_restart(args, selected, packet, plan, attempt_path, restart_attempt)
        print(
            "Requested the exact preview restart using the saved combined repair approval. Check without repeating it."
        )
        return
    pg.require(
        args.stage == "check" and restart_attempt.exists(),
        "The exact combined repair must have a recorded restart attempt.",
    )
    restart_record = pg.host_fit.rv.read_json(restart_attempt)
    expected_restart = {
        "plan_sha256": pg.fingerprint(plan),
        "service_uuid": plan["service_uuid"],
        "approved_effect_sha256": pg.gate.effect_sha(reviewed),
    }
    pg.require(
        restart_record == expected_restart,
        "The recorded restart belongs to another amendment or approval.",
    )
    restart_claim(place, plan, "observe")
    pg.require(
        remote("process", place, packet) == {"state": "verified"},
        "The live Node processes or health have not verified the new SMTP port.",
    )
    pg.require(
        service.runtime_service.tail_service(api, packet["profile"]["name"]).get(
            "ports"
        )
        == ["tcp:443"],
        "The existing private route changed.",
    )
    result = {
        "state": "verified",
        "plan_sha256": pg.fingerprint(plan),
        "service_uuid": plan["service_uuid"],
        "commit": plan["commit"],
        "smtp": plan["to"],
        "processes": "verified",
        "health": "verified",
        "private_route": "verified",
    }
    if not restart_path.exists():
        write_once(restart_path, result)
    pg.require(
        pg.host_fit.rv.read_json(restart_path) == result,
        "The verified restart receipt changed.",
    )
    print(
        "Verified the existing Node processes, source, health and private route after the SMTP restart. No email was sent."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage",
        choices=(
            "plan",
            "apply",
            "reconcile",
            "resume",
            "plan-restart",
            "restart",
            "check",
        ),
    )
    service.prepared.add_args(parser)
    args = parser.parse_args()
    pg.require(
        (args.stage in ("apply", "resume", "restart")) == bool(args.approval),
        "Amendment, resume and recovery restart require the exact combined approval path.",
    )
    execute(args)


if __name__ == "__main__":
    try:
        main()
    except (pg.Refused, pg.gate.GateRefused) as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit(
            "The SMTP operation stopped. Keep all original and amendment receipts; values withheld. Inspect before any retry."
        )
