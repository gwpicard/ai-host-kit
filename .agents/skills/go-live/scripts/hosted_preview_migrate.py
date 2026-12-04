"""Migrate one ready private PR database and stage least-privilege app credentials on its server."""

import argparse
import os
import re
import secrets
import subprocess
import sys
import tarfile

sys.dont_write_bytecode = True
import hosted_preview_database_runtime as runtime
import runtime_credentials as credentials
from runtime_credentials import migrate, pg, runtime_plan

PRESENT = ["web", "web/settings", "worker", "worker/settings"]


def selected(args, *, checking=False, cleanup=False):
    place, api, plan, uuid, _, runtime_path = runtime.selected(args, not (checking or cleanup))
    binding = plan["binding"]
    resource = runtime.reservation.body_for(plan)
    started = pg.host_fit.rv.read_json(runtime_path)
    pg.require(
        started["binding"] == pg.fingerprint([plan, uuid])
        and started["uuid"] == uuid
        and (started["state"] == "ready" or cleanup and started["state"] in ("stop-attempted", "stopped")),
        "Use this revision’s verified preview database runtime.",
    )
    tool, source = migrate.committed_inputs(args.repo, args.commit)
    pg.require(
        tool == runtime.reservation.committed_handover(args.repo, args.commit)
        and tool["tool"]["name"] == binding["tool"]
        and source["commit"] == binding["commit"]
        and re.fullmatch("sha256:[0-9a-f]{64}", args.image_id),
        "Use the built image and committed starter source for the reserved pull request revision.",
    )
    target = dict(
        source,
        server=str(place["infrastructure"]["server_id"]),
        database=resource["postgres_db"],
        uuid=uuid,
        image=args.image_id,
        tag="ai-host-kit/" + binding["tool"] + ":" + args.commit,
        place_sha256=binding["place_sha256"],
        preview_reservation_sha256=pg.fingerprint(plan),
    )
    roles = credentials.database_roles(tool, runtime_plan.runtime_config(tool), target)
    path = runtime_path.with_suffix("").with_suffix(".migration.json")
    if cleanup:
        saved = pg.host_fit.rv.read_json(path)["target"]
        pg.require(
            set(saved) == set(target) | {"attachment"} and all(saved[k] == v for k, v in target.items()),
            "The saved preview migration must match the source, image, database and place.",
        )
        target = saved
    else:
        pg.verify(place, api, resource, dict(target=resource, uuid=uuid))
        runtime.node(place, uuid, target["database"], "owned")
        target["attachment"] = migrate.remote("identify", place, target)
    return place, plan, target, roles, path


def effect(plan, target, roles):
    b = plan["binding"]
    return dict(
        action="tool-migrate-preview-database",
        place_sha256=b["place_sha256"],
        plan_sha256=pg.fingerprint([target, roles]),
        effect=f"Initialise the private preview database {target['uuid']} on {b['place']} for {b['repository']} pull request {b['pull']} "
        f"at {b['commit'][:12]}. Create restricted database accounts. Run image {target['image'][7:19]} with the migration account "
        f"and verify {len(target['hashes'])} SQL checksums and the declared queues. The temporary migration container can read or change "
        "this preview database through one socket. It has no network interface beyond loopback. Remove its container and socket after use, "
        "including interrupted runs. Keep generated passwords on the preview server. Stage only the declared web and worker database "
        "settings for later read-only mounts. Docker and server administrators can read them. No preview application or public route starts.",
    )


def read_attempt(path, target, roles):
    saved = pg.host_fit.rv.read_json(path)
    pg.require(
        saved["target"] == target
        and saved["roles"] == roles
        and re.fullmatch("[a-f0-9]{32}", saved["attempt"])
        and saved["state"] in ("attempted", "migrated", "verified"),
        "Select the original preview migration attempt.",
    )
    return saved


def handoff(target, roles):
    return {
        role: dict(
            source="/root/.ai-host-kit-" + target["uuid"] + "-runtime-db/" + role,
            read_only=True,
            variables=names,
        )
        for role, names in roles.items()
    }


def execute(args):
    fresh = args.stage in ("plan", "apply")
    cleanup = args.stage == "cleanup"
    flags = dict(checking=args.stage == "check", cleanup=cleanup)
    place, plan, target, roles, path = selected(args, **flags)
    reviewed = effect(plan, target, roles)
    if fresh:
        pg.require(
            not os.path.lexists(path),
            "A migration attempt exists. Check or reconcile it before another change.",
        )
        migrate.remote("plan", place, target)
        pg.gate.effect_sha(reviewed)
        if args.stage == "plan":
            print(reviewed["effect"])
            return
        pg.gate.approve_effect(reviewed, args.approval)
    with pg.place_lock(place):
        again = selected(args, **flags)
        pg.require(again == (place, plan, target, roles, path), "The selected preview changed during review.")
        if args.stage != "check":
            pg.gate.match_effect(reviewed, args.approval)
        if args.stage == "apply":
            pg.require(runtime.active(args, plan["binding"]), "The pull request changed before migration.")
            migrate.remote("plan", place, target)
            saved = dict(target=target, roles=roles, attempt=secrets.token_hex(16), state="attempted")
            pg.write_record(saved, path, lambda _: None)
            counts = migrate.remote("apply", place, target)
        else:
            saved = read_attempt(path, target, roles)
            if cleanup:
                migrate.remote("preview-clean", place, target)
                print("Verified removal of temporary migration containers and sockets for this attempt.")
                return
            counts = migrate.remote("check", place, target)
        packet = dict(migration=target, roles=roles, attempt=saved["attempt"])
        observed = migrate.remote("credentials-observe", place, packet)
        if args.stage == "check" or saved["state"] == "verified":
            pg.require(
                saved["state"] == "verified"
                and saved.get("verification") == counts
                and saved.get("mounts") == handoff(target, roles)
                and observed == dict(state="verified", present=PRESENT),
                "The migration or role handoff is incomplete. Inspect the attempt before reconciling.",
            )
        else:
            pg.require(
                runtime.active(args, plan["binding"]),
                "The pull request changed before staging role credentials.",
            )
            if saved["state"] == "attempted":
                saved = dict(saved, state="migrated", verification=counts)
                pg.save(path, saved)
            pg.require(saved["verification"] == counts, "The migration verification has changed.")
            if observed["state"] != "verified":
                pg.require(observed["state"] in ("absent", "partial"), "The staged file status is unknown.")
                migrate.remote("credentials-write", place, dict(packet, expected=observed))
            pg.require(
                migrate.remote("credentials-observe", place, packet)
                == dict(state="verified", present=PRESENT),
                "Both role-specific settings files must verify before handoff.",
            )
            pg.require(
                runtime.active(args, plan["binding"]),
                "The pull request changed before the role handoff could be recorded.",
            )
            pg.save(path, dict(saved, state="verified", mounts=handoff(target, roles)))
    print(
        "Verified preview SQL checksums, restricted database accounts, declared queues and role-specific credential mounts."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("plan", "apply", "check", "reconcile", "cleanup"))
    runtime.reservation.arguments(parser)
    parser.add_argument("--image-id", required=True)
    args = parser.parse_args()
    if bool(args.approval) != (args.stage in ("apply", "reconcile", "cleanup")):
        parser.error("Apply takes a new approval path. Reconcile and cleanup use that original approval.")
    try:
        execute(args)
    except (pg.Refused, pg.gate.GateRefused, migrate.build_image.BuildRefused) as exc:
        sys.exit(str(exc))
    except (
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        OSError,
        tarfile.TarError,
        subprocess.SubprocessError,
    ):
        sys.exit(
            "Could not verify the selected preview migration and role handoff. Keep the attempt. Private output was withheld."
        )
