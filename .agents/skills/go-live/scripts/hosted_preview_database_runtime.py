"""Start a reserved private preview database once and stop it when its pull request revision ends."""

import argparse
import os
import shlex
import subprocess
import sys
import time

sys.dont_write_bytecode = True
import hosted_preview_database as reservation
from hosted_preview_database import pg


def selected(args, open_head):
    place, api, binding, base = reservation.select(args, open_head=open_head)
    plan = reservation.planned(base.with_suffix(".plan.json"), binding, create=False)
    receipt = pg.host_fit.rv.read_json(base.with_suffix(".reservation.json"))
    pg.require(
        receipt.get("state") == "reserved" and receipt["plan_sha256"] == pg.fingerprint(plan),
        "Use the verified stopped resource reservation for this revision.",
    )
    uuid = pg.identity(receipt["uuid"])
    observed, row = reservation.resource(place, api, plan, receipt)
    pg.require(observed == uuid, "The database UUID differs from the original reservation.")
    return place, api, plan, uuid, row, base.with_suffix(".runtime.json")


def review(plan, uuid):
    b = plan["binding"]
    return dict(
        action="tool-run-preview-database",
        place_sha256=b["place_sha256"],
        plan_sha256=pg.fingerprint([plan, uuid]),
        effect=f"Start private PostgreSQL resource {uuid} for {b['repository']} pull request {b['pull']} "
        f"at {b['commit'][:12]} on {b['place']} server {b['preview_server']}. {reservation.database_label(b)} Coolify creates a database volume. "
        "Docker network peers with credentials and server administrators can reach it. No public port or "
        "application starts. The selected server uses CPU, memory and disk. When GitHub reports that this "
        "pull request closed, merged or changed revision, the closure command may stop only this database. "
        "Its definition and volume remain until separately retired. Both actions record one-use markers on the server.",
    )


def claim(place, plan, uuid, action, stage):
    digest = pg.fingerprint([plan, uuid, action])
    slot = "db-" + action + "-" + digest[:48]
    reservation.claim_marker(place, slot, digest, stage, purpose="preview")


def node(place, uuid, db, mode):
    # The named volume is created by Coolify for this exact resource. Nothing from the live database is read.
    script = """set -eu
test "$(curl --noproxy '*' -fsS --max-time 4 http://169.254.169.254/hetzner/v1/metadata/instance-id)" = "$1"
case "$4" in
empty-volume) all=$(docker volume ls -q) || exit 1
              if printf '%s\\n' "$all" | grep -Fxq "postgres-data-$2"; then exit 1; fi;;
stopped) running=$(docker ps --format '{{.Names}}') || exit 1
         attached=$(docker ps -q --filter "volume=postgres-data-$2") || exit 1
         test -z "$attached"
         if printf '%s\\n' "$running" | grep -Fxq "$2"; then exit 1; fi;;
owned|ready) test "$(docker inspect --format '{{.Config.Image}}' "$2")" = "$5"
       test "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination \"/var/lib/postgresql/data\"}}{{.Type}}:{{.Name}}:{{.RW}}{{end}}{{end}}' "$2")" = "volume:postgres-data-${2}:true"
       if [ "$4" = owned ]; then exit 0; fi
       test "$(docker exec "$2" psql -X -w -U postgres -d "$3" -Atc \"SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'\")" = 0;;
*) exit 1;;
esac"""
    infra = place["infrastructure"]
    command = shlex.join(
        ["sh", "-c", script, "preview-runtime", str(infra["server_id"]), uuid, db, mode, pg.IMAGE]
    )
    checked = subprocess.run(
        ["tailscale", "ssh", "root@" + pg.tailnet_address(infra["tailnet_ipv4"]), command],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        env=pg.tailscale_env(),
        timeout=20,
    )
    pg.require(
        checked.returncode == 0 and not checked.stdout,
        "Could not verify the reserved container, data volume or empty database on its server.",
    )


def before_start(place, api, plan, uuid, row):
    pg.require(
        row["status"].split(":")[0] in ("stopped", "exited")
        and not any(
            row.get(k)
            for k in (
                "custom_docker_run_options",
                "init_scripts",
                "postgres_initdb_args",
                "postgres_host_auth_method",
                "postgres_conf",
                "custom_postgres_conf",
            )
        ),
        "Start only the stopped database with its original PostgreSQL settings.",
    )
    storage = reservation.read(api, "databases/" + uuid + "/storages")
    volumes = storage["persistent_storages"]
    pg.require(
        storage["file_storages"] == []
        and len(volumes) == 1
        and volumes[0]["name"] == "postgres-data-" + uuid
        and volumes[0]["mount_path"] == "/var/lib/postgresql/data"
        and volumes[0]["host_path"] in (None, ""),
        "The preview must have only its own default PostgreSQL data volume.",
    )
    pg.require(
        reservation.read(api, "databases/" + uuid + "/envs") == [],
        "Inspect custom database environment settings before starting the preview.",
    )
    reservation.stopped_on_server(place, uuid)
    node(place, uuid, plan["binding"]["body"]["postgres_db"], "empty-volume")


def active(args, binding):
    repo, pull = reservation.pull_state(args.repo, binding["pull"])
    pg.require(
        repo == binding["repository"]
        and pull["id"] == binding["pull_id"]
        and pull["number"] == binding["pull"],
        "The pull request identity differs from the reservation.",
    )
    return pull["state"] == "OPEN" and pull["headRefOid"] == binding["commit"]


def execute(args):
    starting = args.stage in ("plan-start", "start")
    place, api, plan, uuid, row, path = selected(args, starting)
    effect = review(plan, uuid)
    binding = plan["binding"]
    digest = pg.fingerprint([plan, uuid])
    body = reservation.body_for(plan)
    if starting:
        pg.require(
            not os.path.lexists(path),
            "A runtime attempt already exists. Use check-running or close-if-finished.",
        )
        before_start(place, api, plan, uuid, row)
        pg.gate.effect_sha(effect)
        if args.stage == "plan-start":
            print(effect["effect"])
            return
        pg.gate.approve_effect(effect, args.approval)
    with pg.place_lock(place):
        place, api, current, current_uuid, row, current_path = selected(args, starting)
        pg.require(
            current == plan and current_uuid == uuid and current_path == path,
            "The preview changed during review.",
        )
        if args.stage == "start":
            pg.gate.match_effect(effect, args.approval)
            before_start(place, api, plan, uuid, row)
            pg.require(active(args, binding), "The pull request closed or changed during review.")
            state = dict(binding=digest, uuid=uuid, state="start-attempted")
            pg.write_record(state, path, lambda _: None)
            claim(place, plan, uuid, "start", "spend")
            api.coolify_write("POST", "databases/{uuid}/start", None, uuid)
        else:
            state = pg.host_fit.rv.read_json(path)
            pg.require(
                state["binding"] == digest and state["uuid"] == uuid, "Select this exact runtime attempt."
            )
        claim(place, plan, uuid, "start", "observe")
        if args.stage != "close-if-finished":
            pg.require(state["state"] in ("start-attempted", "ready"), "This runtime has entered closure.")
            health = pg.verify(place, api, body, dict(target=body, uuid=uuid))
            if state["state"] == "start-attempted":
                node(place, uuid, body["postgres_db"], "ready")
                pg.save(path, dict(state, state="ready", health=health))
            print("Verified the running private preview database and its dedicated volume.")
            return
        pg.gate.match_effect(effect, args.approval)
        if state["state"] == "ready":
            if active(args, binding):
                print("This pull request revision is still open.")
                return
            # Shutdown also works for an unhealthy PostgreSQL process. Its actual volume must still identify this reservation.
            if row["status"].split(":")[0] in ("stopped", "exited"):
                node(place, uuid, body["postgres_db"], "stopped")
                state = dict(state, state="stopped", stop_requested_by_kit=False)
                pg.save(path, state)
            else:
                node(place, uuid, body["postgres_db"], "owned")
                pg.require(not active(args, binding), "The selected revision is open again.")
                state = dict(state, state="stop-attempted", stop_requested_by_kit=True)
                pg.save(path, state)
                claim(place, plan, uuid, "stop", "spend")
                api.coolify_write("POST", "databases/{uuid}/stop", {"docker_cleanup": False}, uuid)
        pg.require(
            state["state"] in ("stop-attempted", "stopped"), "First reconcile the start with check-running."
        )
        if state["stop_requested_by_kit"]:
            claim(place, plan, uuid, "stop", "observe")
        _, row = reservation.resource(place, api, plan, dict(uuid=uuid))
        pg.require(
            row["status"].split(":")[0] in ("stopped", "exited"),
            "Coolify has not confirmed the stop. Repeat the closure check.",
        )
        node(place, uuid, body["postgres_db"], "stopped")
        if state["state"] != "stopped":
            pg.save(path, dict(state, state="stopped"))
    print("Verified the preview database is stopped. Its data volume and Coolify definition are retained.")


def watch(args):
    _, _, plan, uuid, _, path = selected(args, False)
    pg.gate.match_effect(review(plan, uuid), args.approval)
    digest = pg.fingerprint([plan, uuid])
    close = argparse.Namespace(**dict(vars(args), stage="close-if-finished"))
    while True:
        state = pg.host_fit.rv.read_json(path)
        pg.require(
            state["binding"] == digest
            and state["uuid"] == uuid
            and state["state"] in ("ready", "stop-attempted", "stopped"),
            "First reconcile the selected database start with check-running.",
        )
        if state["state"] != "ready" or not active(args, plan["binding"]):
            execute(close)
            if pg.host_fit.rv.read_json(path)["state"] == "stopped":
                return
        time.sleep(60)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=("plan-start", "start", "check-running", "close-if-finished", "watch"))
    reservation.arguments(p)
    args = p.parse_args()
    if bool(args.approval) != (args.stage in ("start", "close-if-finished", "watch")):
        p.error("Pass a new approval for start and the same approval for closure.")
    try:
        if args.stage == "watch":
            watch(args)
        else:
            execute(args)
    except (pg.Refused, pg.gate.GateRefused) as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        sys.exit(
            "Could not verify the preview runtime. Keep its saved attempt and check its actual state before any retry."
        )
