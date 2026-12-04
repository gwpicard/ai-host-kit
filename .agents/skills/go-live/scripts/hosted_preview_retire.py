"""Retire the original stopped PR database and its role files after the selected revision ends."""

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tarfile
from types import SimpleNamespace
from urllib.error import HTTPError

sys.dont_write_bytecode = True
import hosted_preview_access as access
from hosted_preview_access import pg, runtime

reservation = runtime.reservation


def remote(place, stage, packet):
    code = Path(__file__).with_name("preview_retire_node.py").read_text()
    addr = pg.tailnet_address(place["infrastructure"]["tailnet_ipv4"])
    result = subprocess.run(
        ["tailscale", "ssh", "root@" + addr, shlex.join(["python3", "-c", code, stage])],
        input=json.dumps(packet),
        text=True,
        capture_output=True,
        timeout=100,
        env=pg.tailscale_env(),
    )
    pg.require(
        result.returncode == 0,
        "Could not verify the exact unused volume, credentials or provider configuration on the preview server.",
    )
    value = json.loads(result.stdout)
    pg.require(
        (
            stage == "plan"
            and set(value) == {"volume_sha256"}
            and re.fullmatch("[a-f0-9]{64}", value["volume_sha256"])
        )
        or (stage in ("clean", "gone") and value == {"gone": True}),
        "Unexpected preview retirement reply.",
    )
    return value


def selected(args):
    place, api, binding, base = reservation.select(args, open_head=False)
    plan = reservation.planned(base.with_suffix(".plan.json"), binding, create=False)
    owned, active = access.read_ownership(
        SimpleNamespace(repo=args.repo, migration=base.with_suffix(".migration.json"))
    )
    pg.require(not active, "Wait for the pull request to close, merge or move beyond this revision.")
    record = pg.host_fit.rv.read_json(base.with_suffix(".migration.json"))
    stopped = pg.host_fit.rv.read_json(base.with_suffix(".runtime.json"))
    uuid = pg.identity(owned["preview_database_uuid"])
    pg.require(
        stopped["state"] == "stopped"
        and stopped["uuid"] == uuid
        and stopped["binding"] == pg.fingerprint([plan, uuid])
        and record["target"]["preview_reservation_sha256"] == pg.fingerprint(plan)
        and pg.fingerprint(record) == owned["prepared_database_sha256"]
        and re.fullmatch("[a-f0-9]{32}", record["attempt"]),
        "Select the original stopped database and verified preview migration.",
    )
    reservation.marker(place, plan, "observe")
    packet = {"target": record["target"], "attempt": record["attempt"]}
    return place, api, plan, uuid, packet, base.with_suffix(".retirement.json")


def extras(api, uuid):
    for suffix in ("envs", "backups", "tags"):
        pg.require(
            reservation.read(api, "databases/" + uuid + "/" + suffix) == [],
            "The database has extra environment settings, backup schedules or tags. Inspect it before retirement.",
        )
    storages = reservation.read(api, "databases/" + uuid + "/storages")
    pg.require(
        isinstance(storages, dict)
        and set(storages) == {"file_storages", "persistent_storages"}
        and storages["file_storages"] == []
        and isinstance(storages["persistent_storages"], list)
        and len(storages["persistent_storages"]) <= 1,
        "Only the original PostgreSQL data volume may be present.",
    )
    return storages["persistent_storages"]


def provider(place, api, plan, uuid):
    body = reservation.body_for(plan)
    matches = pg.inventory(api, body)
    if not matches:
        try:
            reservation.read(api, "databases/" + uuid)
        except HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        raise pg.Refused(
            "The original database still exists outside the expected inventory."
        )
    pg.require(
        matches == [uuid], "A different or duplicate preview database is present."
    )
    actual, row = reservation.resource(place, api, plan, {"uuid": uuid})
    pg.require(
        actual == uuid
        and row.get("uuid") == uuid
        and isinstance(row.get("status"), str)
        and row["status"].split(":")[0] in ("stopped", "exited"),
        "Retirement requires the original stopped database.",
    )
    reservation.stopped_on_server(place, uuid)
    rows = extras(api, uuid)
    if not rows:
        return {"storage_uuid": None}
    item = rows[0]
    pg.require(
        isinstance(item, dict)
        and item.get("name") == "postgres-data-" + uuid
        and item.get("mount_path") == "/var/lib/postgresql/data"
        and item.get("host_path") in (None, "")
        and "host_path" in item
        and item.get("resource_type") == "App\\Models\\StandalonePostgresql"
        and type(item.get("resource_id")) is int
        and item["resource_id"] > 0
        # 4.7.5 hides database.id. The authenticated storages endpoint scopes
        # this morph relation to the already verified public database UUID.
        and (
            "id" not in row
            or (type(row["id"]) is int and item["resource_id"] == row["id"])
        )
        and "standalone_sqlite_id" in item
        and item["standalone_sqlite_id"] is None,
        "The database storage is not its original dedicated volume.",
    )
    return {"storage_uuid": pg.identity(item.get("uuid"))}


def effect(plan, uuid, selection):
    b = plan["binding"]
    return dict(
        action="tool-retire-preview-database",
        place_sha256=b["place_sha256"],
        plan_sha256=pg.fingerprint([plan, uuid, selection]),
        effect=f"Permanently remove stopped preview database {uuid} on {b['place']} for {b['repository']} pull request {b['pull']} "
        f"at {b['commit'][:12]}. Unlink its dedicated storage definition, then delete its database definition and Coolify files. "
        "Remove the verified unused PostgreSQL volume and its migration, web and worker credentials on this server. All preview rows are lost. "
        "An existing database or volume backup schedule blocks this operation. Shared networks and server-wide Docker cleanup are excluded. "
        "This approval cannot remove the preview application or its public route.",
    )


def ensure_absent(stage):
    pg.require(stage is None, "Wait for the provider to remove the exact preview database definition.")


def execute(args):
    place, api, plan, uuid, packet, path = selected(args)
    migration_sha256 = pg.fingerprint(packet)
    existing = os.path.lexists(path)
    if args.stage in ("plan", "retire") and not existing:
        storage = provider(place, api, plan, uuid)
        pg.require(
            storage and storage["storage_uuid"],
            "The original default PostgreSQL storage must still be recorded.",
        )
        selection = dict(storage, **remote(place, "plan", packet), migration_sha256=migration_sha256)
        pg.write_record(
            {"selection": selection, "plan_sha256": pg.fingerprint(plan), "uuid": uuid, "state": "planned"},
            path,
            lambda _: None,
        )

    def state():
        item = pg.host_fit.rv.read_json(path)
        fields = item["selection"]
        pg.require(
            item["plan_sha256"] == pg.fingerprint(plan)
            and item["uuid"] == uuid
            and fields["migration_sha256"] == migration_sha256
            and re.fullmatch("[a-f0-9]{64}", fields["volume_sha256"])
            and pg.identity(fields["storage_uuid"])
            and item["state"] in ("planned", "storage-attempted", "database-attempted", "retired"),
            "The saved retirement plan differs from this preview.",
        )
        return item

    saved = state()
    selection = saved["selection"]
    reviewed = effect(plan, uuid, selection)
    packet = dict(packet, volume_sha256=selection["volume_sha256"])

    def current():
        pg.require(
            not runtime.active(args, plan["binding"]), "The selected pull request revision is open again."
        )

    if args.stage in ("plan", "retire"):
        pg.require(
            saved["state"] == "planned",
            "Use reconcile with the original approval for an attempted retirement.",
        )
        pg.require(
            provider(place, api, plan, uuid) == {"storage_uuid": selection["storage_uuid"]}
            and remote(place, "plan", packet)["volume_sha256"] == selection["volume_sha256"],
            "The reviewed storage or volume has changed.",
        )
        pg.gate.effect_sha(reviewed)
        if args.stage == "plan":
            print(reviewed["effect"])
            return
        pg.gate.approve_effect(reviewed, args.approval)
    with pg.place_lock(place):
        saved = state()
        pg.require(selection == saved["selection"], "The saved retirement selection changed during review.")
        if args.stage == "check":
            ensure_absent(provider(place, api, plan, uuid))
            pg.require(
                saved["state"] == "retired", "Reconcile the unfinished retirement with its original approval."
            )
            remote(place, "gone", packet)
            return
        pg.gate.match_effect(reviewed, args.approval)

        # A submitted API request is never resent. Recovery reads both the server marker and provider state.
        def next_write(kind):
            current()
            label = "prune-" + ("store" if kind == "storage" else "db")
            saved["state"] = kind + "-attempted"
            pg.save(path, saved)
            runtime.claim(place, plan, uuid, label, "spend")

        if saved["state"] == "planned":
            pg.require(args.stage == "retire", "A fresh reviewed retirement must begin this operation.")
            pg.require(
                provider(place, api, plan, uuid) == {"storage_uuid": selection["storage_uuid"]}
                and remote(place, "plan", packet)["volume_sha256"] == selection["volume_sha256"],
                "The original stopped database, unused volume or role files changed.",
            )
            token = pg.gate.secret(
                "COOLIFY_PREVIEW_RETIRE_TOKEN", "Delete token restricted to the selected preview database"
            )
            pg.require(
                token and token != api.coolify_token, "Use a separate, resource-scoped retirement token."
            )
            pg.require(
                provider(place, api, plan, uuid) == {"storage_uuid": selection["storage_uuid"]},
                "The approved database storage changed while obtaining the retirement credential.",
            )
            next_write("storage")
            api.retire_preview(uuid, selection["storage_uuid"], token)
        else:
            token = None
        if saved["state"] == "storage-attempted":
            runtime.claim(place, plan, uuid, "prune-store", "observe")
            pg.require(
                provider(place, api, plan, uuid) == {"storage_uuid": None},
                "The storage unlink is unconfirmed. Inspect the attempted request before proceeding.",
            )
            pg.require(
                remote(place, "plan", packet)["volume_sha256"] == selection["volume_sha256"],
                "The server no longer matches the original unused volume and credentials.",
            )
            if not token:
                token = pg.gate.secret(
                    "COOLIFY_PREVIEW_RETIRE_TOKEN", "Delete token restricted to the selected preview database"
                )
            pg.require(
                token and token != api.coolify_token, "Use a separate, resource-scoped retirement token."
            )
            pg.require(
                provider(place, api, plan, uuid) == {"storage_uuid": None},
                "The preview regained storage or a schedule during review.",
            )
            next_write("database")
            api.retire_preview(uuid, None, token)
        if saved["state"] == "database-attempted":
            runtime.claim(place, plan, uuid, "prune-store", "observe")
            runtime.claim(place, plan, uuid, "prune-db", "observe")
            ensure_absent(provider(place, api, plan, uuid))
            current()
            remote(place, "clean", packet)
            ensure_absent(provider(place, api, plan, uuid))
            remote(place, "gone", packet)
            pg.save(path, dict(saved, state="retired"))
        else:
            pg.require(saved["state"] == "retired", "Unexpected preview retirement state.")
            ensure_absent(provider(place, api, plan, uuid))
            remote(place, "gone", packet)
    print(
        "Verified removal of the stopped preview database, its provider configuration, data volume and staged credentials."
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=("plan", "retire", "reconcile", "check"))
    reservation.arguments(p)
    args = p.parse_args()
    if bool(args.approval) != (args.stage in ("retire", "reconcile")):
        p.error("Retire takes a fresh approval. Reconcile takes that original approval.")
    try:
        execute(args)
    except (pg.Refused, pg.gate.GateRefused) as exc:
        sys.exit(str(exc))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        tarfile.TarError,
        subprocess.SubprocessError,
    ):
        sys.exit("Could not verify preview retirement. Keep the saved attempt. Provider output was withheld.")
