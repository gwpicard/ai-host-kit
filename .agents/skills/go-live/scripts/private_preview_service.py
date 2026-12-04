"""Create, start, inspect and retire one private pull request preview service."""

import argparse
import copy
import json
from pathlib import Path
import shlex
import subprocess
import sys
from urllib.error import HTTPError

sys.dont_write_bytecode = True
import private_preview_settings as prepared
import runtime_service
from remote_claim import claim_marker

pg = prepared.pg


def remote(stage, place, packet):
    base = Path(__file__).parent
    loader = (
        "import sys,types; m=types.ModuleType('migration_node');sys.modules[m.__name__]=m;"
        "exec(compile(sys.argv[1],'migration_node.py','exec'),m.__dict__);"
        "r=types.ModuleType('runtime_node');sys.modules[r.__name__]=r;"
        "exec(compile(sys.argv[2],'runtime_node.py','exec'),r.__dict__);"
        "exec(compile(sys.argv[3],'private_preview_node.py','exec'))"
    )
    command = shlex.join(
        [
            "python3",
            "-I",
            "-c",
            loader,
            *[
                (base / name).read_text()
                for name in (
                    "migration_node.py",
                    "runtime_node.py",
                    "private_preview_node.py",
                )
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
        text=True,
        capture_output=True,
        timeout=100,
        env=pg.tailscale_env(),
    )
    pg.require(
        result.returncode == 0,
        "The private preview containers, route or protected files did not verify.",
    )
    value = json.loads(result.stdout)
    pg.require(
        value
        == (
            {"running": True}
            if stage == "running"
            else {"unused": True} if stage == "unused" else {"gone": True}
        ),
        "Unexpected private preview inspection result.",
    )
    return value


def compose(packet):
    target = packet["db_packet"]["migration"]
    profile = packet["profile"]
    base = "/root/.ai-host-kit-" + target["uuid"]
    services = {}
    for role in ("web", "worker"):
        services[role] = dict(
            image=target["tag"],
            pull_policy="never",
            restart="unless-stopped",
            user="1000:1000",
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            entrypoint=["/bin/sh", "/run/kit/start"],
            command=[role],
            volumes=[
                base + "-runtime-app/" + role + ":/run/kit:ro",
                base + "-runtime-db/" + role + ":/run/kit-database:ro",
            ],
            labels={"traefik.enable": "false"},
        )
    services["gate"] = dict(
        image=profile["preview"]["image"],
        pull_policy="missing",
        restart="unless-stopped",
        entrypoint=["node", "/run/preview-gate/gate.mjs"],
        read_only=True,
        user="1000:1000",
        cap_drop=["ALL"],
        security_opt=["no-new-privileges:true"],
        volumes=[base + "-runtime-app/gate:/run/preview-gate:ro"],
        labels={
            "traefik.enable": "false",
            "docktail.service.enable": "true",
            "docktail.service.name": profile["name"],
            "docktail.service.port": "3000",
            "docktail.service.service-port": "443",
            "docktail.service.protocol": "http",
        },
    )
    return json.dumps({"services": services}, sort_keys=True, separators=(",", ":"))


def selection(args):
    teardown = args.stage in (
        "close-if-finished",
        "plan-retire",
        "retire",
        "check-retired",
    )
    if args.stage == "reconcile":
        teardown = True
    place, plan, packet, _, settings_path, saved, observed, _ = prepared.selection(
        args, teardown=teardown
    )
    pg.require(
        saved and saved["state"] == "verified",
        "Complete the private preview runtime settings first.",
    )
    # The selected migration verifies the original live database independently.
    tool, _ = prepared.migration.migrate.committed_inputs(args.repo, args.commit)
    if args.preview_place:
        from types import SimpleNamespace

        _, api, _ = pg.load_target(
            SimpleNamespace(place=args.preview_place, secrets=args.preview_secrets),
            tool,
        )
    else:
        _, api, _ = pg.load_target(args, tool)
    runtime_service.require_private_server(api, place)
    b = plan["binding"]
    body = {
        key: b["body"][key]
        for key in (
            "server_uuid",
            "project_uuid",
            "environment_uuid",
            "destination_uuid",
        )
    }
    body.update(
        name="pr-" + pg.fingerprint(plan)[:24],
        description="Host Kit private preview " + pg.fingerprint(plan),
        instant_deploy=False,
        connect_to_docker_network=True,
        redact_all_env_values_in_logs=True,
        docker_compose_raw=compose(packet),
    )
    binding = pg.fingerprint([plan, packet["binding"], packet["attempt"], body])
    path = settings_path.with_suffix(".service.json")
    receipt = pg.host_fit.rv.read_json(path) if path.exists() else None
    if receipt:
        pg.require(
            receipt["binding"] == binding,
            "The saved preview service has a different target or definition.",
        )
    removed = (
        receipt
        and receipt["state"] in ("deleting", "retired")
        and args.stage in ("reconcile", "check-retired")
    )
    pg.require(
        observed["state"] in ("verified", "teardown")
        or removed
        and observed["state"] == "absent",
        "The staged preview settings are missing or incomplete.",
    )
    return place, api, plan, packet, body, binding, path, receipt


def same_selection(left, right):
    return left[0] == right[0] and left[2:] == right[2:]


def active(args, plan):
    return prepared.migration.runtime.active(args, plan["binding"])


def observe(api, body, receipt):
    env = api.request(
        "GET",
        api.coolify_url(
            "projects/" + body["project_uuid"] + "/" + body["environment_uuid"]
        ),
        api.coolify_token,
    )
    peers = [r for r in env["services"] if r["name"] == body["name"]]
    if not peers:
        if receipt and receipt.get("uuid"):
            try:
                api.request(
                    "GET",
                    api.coolify_url("services/" + pg.identity(receipt["uuid"])),
                    api.coolify_token,
                )
            except HTTPError as exc:
                if exc.code == 404:
                    return None
                raise
            raise pg.Refused(
                "The original service still exists outside the expected environment."
            )
        return None
    pg.require(
        len(peers) == 1
        and (not receipt or peers[0]["uuid"] == receipt.get("uuid", peers[0]["uuid"])),
        "The preview service inventory is ambiguous or has another identity.",
    )
    uuid = pg.identity(peers[0]["uuid"])
    row = api.request("GET", api.coolify_url("services/" + uuid), api.coolify_token)
    pg.require(
        row["uuid"] == uuid
        and row["name"] == body["name"]
        and row["description"] == body["description"]
        and row["docker_compose_raw"] == body["docker_compose_raw"]
        and row["environment_id"] == env["id"]
        and row["server"]["uuid"] == body["server_uuid"]
        and row["destination"]["uuid"] == body["destination_uuid"]
        and row["connect_to_docker_network"] is True
        and row["redact_all_env_values_in_logs"] is True
        and row["databases"] == []
        and len(row["applications"]) == 3
        and {a["name"] for a in row["applications"]} == {"web", "worker", "gate"}
        and all(
            a["image"]
            == json.loads(body["docker_compose_raw"])["services"][a["name"]]["image"]
            and not any(
                a.get(k) for k in ("fqdn", "ports", "url", "is_removed_from_compose")
            )
            for a in row["applications"]
        )
        and api.request("GET", api.coolify_url("services/" + uuid + "/envs"), api.coolify_token) == [],
        "The preview service definition, target or application routing differs from the reviewed plan.",
    )
    return row


def same_service(left, right):
    def snapshot(row):
        value = copy.deepcopy(row)
        if isinstance(value, dict):
            servers = (value.get("server"), (value.get("destination") or {}).get("server"))
            for server in servers:
                if isinstance(server, dict):
                    # Coolify refreshes only these server heartbeat timestamps
                    # while the stopped service's identity and definition stay fixed.
                    server.pop("sentinel_updated_at", None)
                    server.pop("updated_at", None)
        return value

    return snapshot(left) == snapshot(right)


def effect(place, plan, packet, body, binding, kind, uuid=None):
    details = {
        "create": "Create the stopped preview web, worker and access gateway in the selected non-production environment.",
        "start": "Start the preview web, worker and access gateway. Register its private HTTPS route. Normal invited email sign-in can send mail. The independent Host-owned password gate admits holders of the dedicated preview credential on every route. The app’s own invited sign-in is separate. Download the pinned official Node runtime if it is absent. This approval also permits stopping this exact service when its PR closes or changes revision.",
        "retire": "Permanently remove this closed revision’s stopped preview service, its Coolify configuration and verified unused runtime files. Remove its private route. The separate preview database, its volume, shared networks and unrelated Docker resources are outside this operation.",
    }
    return dict(
        action="tool-" + kind + "-private-preview",
        place_sha256=pg.fingerprint(place),
        plan_sha256=pg.fingerprint([binding, kind, uuid]),
        effect=details[kind]
        + " Source "
        + plan["binding"]["commit"][:12]
        + ", place "
        + place["place"]["name"]
        + ", service "
        + body["name"]
        + ", server "
        + str(place["infrastructure"]["server_id"])
        + ". "
        + "Use preview database "
        + packet["db_packet"]["migration"]["uuid"]
        + " and private file bucket "
        + packet["profile"]["storage"]["bucket"]
        + ". No public host ports open. Runtime values remain on the selected server.",
    )


def claim(place, binding, kind, uuid=None, stage="spend"):
    slot = "app-" + pg.fingerprint([binding, kind, uuid])[:56]
    claim_marker(
        place, slot, pg.fingerprint([binding, kind, uuid]), stage, purpose="preview"
    )


def stopped(row):
    return row["status"].split(":")[0] in ("stopped", "exited", "created") and all(
        (r.get("status") or "exited").split(":")[0] in ("stopped", "exited", "created")
        for r in row["applications"]
    )


def execute(args):
    selected = selection(args)
    place, api, plan, packet, body, binding, path, saved = selected
    row = observe(api, body, saved)
    kind = (
        "start"
        if args.stage in ("plan-start", "start", "close-if-finished")
        else (
            "retire"
            if args.stage in ("plan-retire", "retire", "check-retired")
            else "create"
        )
    )
    uuid = pg.identity(row["uuid"]) if row else saved.get("uuid") if saved else None
    reviewed = effect(place, plan, packet, body, binding, kind, uuid)
    if args.stage in ("plan", "plan-start", "plan-retire"):
        if kind == "create":
            pg.require(
                saved is None and row is None and active(args, plan),
                "The preview already exists or its revision is closed.",
            )
        if kind == "start":
            pg.require(
                saved
                and saved["state"] == "created"
                and row
                and stopped(row)
                and active(args, plan),
                "Reconcile the stopped preview before starting.",
            )
        if kind == "retire":
            pg.require(
                saved and row and stopped(row) and not active(args, plan),
                "Retirement needs the exact stopped service after its PR revision ends.",
            )
            remote("unused", place, dict(packet, service_uuid=uuid))
        pg.gate.effect_sha(reviewed)
        print(reviewed["effect"])
        return
    if args.stage == "check":
        pg.require(
            saved and row and saved["state"] in ("starting", "running"),
            "The preview start remains unconfirmed.",
        )
        claim(place, binding, "start", uuid, "observe")
        remote("running", place, dict(packet, service_uuid=uuid))
        pg.require(
            runtime_service.tail_service(api, packet["profile"]["name"]).get("ports")
            == ["tcp:443"],
            "The private preview service route did not verify.",
        )
        pg.save(path, dict(saved, state="running"))
        print(
            "Verified the preview roles, isolated mounts and private route. Check the independent gate credential and the app’s own sign-in next."
        )
        return
    if args.stage == "reconcile":
        pg.require(saved is not None, "No uncertain preview operation exists.")
        if saved["state"] == "creating":
            claim(place, binding, "create", None, "observe")
            pg.require(
                row is not None and stopped(row),
                "The uncertain service creation has no unique stopped match.",
            )
            pg.save(path, dict(saved, state="created", uuid=uuid))
            return
        if saved["state"] == "stopping":
            pg.require(
                row is not None and stopped(row), "The stop is still unconfirmed."
            )
            pg.save(path, dict(saved, state="stopped"))
            return
        if saved["state"] == "deleting":
            pg.require(
                row is None, "The original service deletion is still unconfirmed."
            )
            claim(place, binding, "delete", uuid, "observe")
            pg.gate.match_effect(
                effect(place, plan, packet, body, binding, "retire", uuid),
                args.approval,
            )
            remote("clean", place, dict(packet, service_uuid=uuid))
            pg.save(path, dict(saved, state="retired"))
            return
        raise pg.Refused(
            "Use check for a pending start or check-retired for a completed removal."
        )
    if args.stage == "check-retired":
        pg.require(
            saved and saved["state"] == "retired" and row is None,
            "The preview service removal is not verified.",
        )
        remote("gone", place, dict(packet, service_uuid=uuid))
        print("Verified removal of the exact preview service and its runtime files.")
        return
    if args.stage == "close-if-finished":
        pg.require(saved and row, "The selected preview service is absent.")
        pg.gate.match_effect(
            effect(place, plan, packet, body, binding, "start", uuid), args.approval
        )
        if active(args, plan):
            print("The preview revision remains open.")
            return
        if saved["state"] == "stopping":
            pg.require(stopped(row), "The stop remains uncertain.")
            pg.save(path, dict(saved, state="stopped"))
            return
        if saved["state"] == "stopped":
            pg.require(stopped(row), "The recorded stopped preview is active again.")
            return
        pg.require(
            saved["state"] in ("starting", "running"),
            "The preview did not reach a started state.",
        )
        with pg.place_lock(place):
            pg.require(
                same_selection(selection(args), selected) and not active(args, plan),
                "The preview changed before its closure stop.",
            )
            pg.save(path, dict(saved, state="stopping"))
            claim(place, binding, "stop", uuid)
            api.coolify_write(
                "POST", "services/{uuid}/stop", {"docker_cleanup": False}, uuid
            )
        print("Requested the exact preview service stop. Reconcile before retirement.")
        return
    pg.require(
        args.stage in ("create", "start", "retire"),
        "Unsupported private preview operation.",
    )
    pg.gate.approve_effect(reviewed, args.approval)
    with pg.place_lock(place):
        pg.require(
            same_selection(selection(args), selected)
            and same_service(observe(api, body, saved), row),
            "The preview target changed during approval.",
        )
        pg.gate.match_effect(reviewed, args.approval)
        if args.stage == "create":
            pg.require(
                saved is None and row is None and active(args, plan),
                "Inspect the existing or closed preview before creating.",
            )
            pg.require(
                runtime_service.tail_service(api, packet["profile"]["name"]) is None,
                "The proposed tailnet route already exists.",
            )
            saved = dict(binding=binding, state="creating")
            pg.write_record(saved, path, lambda _: None)
            claim(place, binding, "create")
            uuid = pg.identity(api.create_service(body))
            pg.save(path, dict(saved, uuid=uuid))
            row = observe(api, body, dict(saved, uuid=uuid))
            pg.require(stopped(row), "Inspect the new preview service before starting.")
            pg.save(path, dict(saved, uuid=uuid, state="created"))
        elif args.stage == "start":
            pg.require(
                saved
                and saved["state"] == "created"
                and row
                and stopped(row)
                and active(args, plan),
                "The preview is not ready for its first start.",
            )
            pg.require(
                runtime_service.tail_service(api, packet["profile"]["name"]) is None,
                "The private route already exists.",
            )
            pg.save(path, dict(saved, state="starting"))
            claim(place, binding, "start", uuid)
            api.start_service(uuid)
        else:
            pg.require(
                saved and row and stopped(row) and not active(args, plan),
                "Retire only the exact stopped closed preview.",
            )
            remote("unused", place, dict(packet, service_uuid=uuid))
            token = pg.gate.secret(
                "COOLIFY_PREVIEW_SERVICE_RETIRE_TOKEN",
                "Delete token restricted to the selected preview service",
            )
            pg.require(
                token and token != api.coolify_token,
                "Use a separate service-scoped retirement token.",
            )
            pg.require(
                same_service(observe(api, body, saved), row) and not active(args, plan),
                "The preview changed while obtaining its retirement credential.",
            )
            pg.save(path, dict(saved, state="deleting"))
            claim(place, binding, "delete", uuid)
            api.retire_preview_service(uuid, token)
    print(
        "Recorded the private preview operation. Check or reconcile its result before continuing."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage",
        choices=(
            "plan",
            "create",
            "reconcile",
            "plan-start",
            "start",
            "check",
            "close-if-finished",
            "plan-retire",
            "retire",
            "check-retired",
        ),
    )
    prepared.add_args(parser)
    args = parser.parse_args()
    pg.require(
        args.stage not in ("create", "start", "retire", "close-if-finished")
        or bool(args.approval),
        "The selected write requires its approval file.",
    )
    execute(args)


if __name__ == "__main__":
    try:
        main()
    except (pg.Refused, pg.gate.GateRefused) as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit(
            "Private preview operation did not verify. Keep its receipts and inspect before retrying."
        )
