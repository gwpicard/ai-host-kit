"""Plan, create, start or reconcile a reviewed private Coolify service."""

import argparse
import copy
from datetime import datetime, timezone
import sys
import tarfile
import subprocess
from pathlib import Path
from urllib.error import HTTPError

sys.dont_write_bytecode = True
import runtime_check
import runtime_settings as settings
from runtime_settings import pg
from tailscale_reads import read_token
import tool_health


def compose(packet, tag, *, legacy_root=None, launcher_root=None):
    target = packet["db_packet"]["migration"]
    public = packet["profile"]
    base = "/root/.ai-host-kit-" + target["uuid"] + "-runtime-"
    lines = ["services:"]
    for role in ("web", "worker"):
        lines.extend(
            [
                f"  {role}:",
                f"    image: {tag}",
                "    pull_policy: never",
                "    restart: unless-stopped",
                '    entrypoint: ["/bin/sh", "/run/kit/start"]',
                f'    command: ["{role}"]',
                "    volumes:",
                *([f"      - {legacy_root}/{role}:/run/kit:ro"] if legacy_root else [
                    f"      - {base}app/{role}:/run/kit:ro",
                    f"      - {base}db/{role}:/run/kit-database:ro"]),
                *([f"      - {launcher_root}/{role}/start:/run/kit/start:ro"] if launcher_root else []),
                "    labels:",
                '      traefik.enable: "false"',
            ]
        )
        if role == "web":
            lines.extend(
                [
                    '      docktail.service.enable: "true"',
                    f'      docktail.service.name: "{public["name"]}"',
                    f'      docktail.service.port: "{public["web"]["PORT"]}"',
                    '      docktail.service.service-port: "443"',
                    '      docktail.service.protocol: "http"',
                ]
            )
    return "\n".join(lines) + "\n"


def tail_service(api, name):
    try:
        return api.request(
            "GET", "https://api.tailscale.com/api/v2/tailnet/-/services/svc:" + name, read_token(pg.gate)
        )
    except HTTPError as exc:
        if exc.code != 404:
            raise
        return None


def require_private_server(api, place):
    infra = place["infrastructure"]
    api.hcloud_token = pg.hidden_value(pg.gate, "Hetzner project token")
    server = api.cloud("GET", "servers/" + str(infra["server_id"]))["server"]
    firewalls = server["public_net"]["firewalls"]
    pg.require(
        server["id"] == infra["server_id"]
        and len(firewalls) == 1
        and firewalls[0].get("id") == infra["firewall_id"]
        and firewalls[0].get("status") == "applied"
        and api.firewall_rules(infra["firewall_id"]) == [],
        "Require the single recorded firewall applied to the selected server with no inbound rules.",
    )


def environment(api, body):
    data = api.request(
        "GET", api.coolify_url("projects/" + body["project_uuid"] + "/production"), api.coolify_token
    )
    pg.require(
        data["uuid"] == body["environment_uuid"]
        and data["name"] == "production"
        and type(data.get("id")) is int
        and isinstance(data["services"], list)
        and all(isinstance(s.get("name"), str) and isinstance(s.get("uuid"), str) for s in data["services"]),
        "Coolify did not identify the selected production environment and its services.",
    )
    return data


def matches_service(api, env, body, uuid, tag, *, alternate_tag=None):
    rows = [row for row in env["services"] if row["name"] == body["name"]]
    pg.require(
        len(rows) == 1 and rows[0]["uuid"] == uuid,
        "Select the unique service in the reviewed production environment.",
    )
    path = "services/" + pg.identity(uuid)
    data = api.request("GET", api.coolify_url(path), api.coolify_token)
    pg.require(
        data["uuid"] == uuid
        and data["name"] == body["name"]
        and data["description"] == body["description"]
        and data["server"]["uuid"] == body["server_uuid"]
        and data["destination"]["uuid"] == body["destination_uuid"]
        and data["environment_id"] == env["id"]
        and data["docker_compose_raw"] == body["docker_compose_raw"]
        and data["connect_to_docker_network"] is True
        and data["redact_all_env_values_in_logs"] is True,
        "Coolify service ownership, target, settings or Compose content differs from the reviewed definition.",
    )
    apps = data["applications"]
    pg.require(
        data["databases"] == []
        and len(apps) == 2
        and {a["name"] for a in apps} == {"web", "worker"}
        and all(
            (a["image"] == tag or (alternate_tag is not None and a["image"] == alternate_tag))
            and not any(a.get(k) for k in ("fqdn", "ports", "url", "is_removed_from_compose"))
            for a in apps
        )
        and api.request("GET", api.coolify_url(path + "/envs"), api.coolify_token) == [],
        "Unexpected service roles, image, ports, addresses or environment overrides.",
    )
    return data


def claim(place, packet, binding, kind, uuid=None, spend=False):
    operation = dict(kind=kind, definition=binding["definition_sha256"], uuid=uuid)
    return settings.exchange(
        "claim-spend" if spend else "claim-observe", place, dict(packet, operation=operation)
    )["claim"]


def select(args):
    as_read = copy.copy(args)
    as_read.stage = "check"
    place, packet, _, _, staged, observed, _ = settings.selection(as_read)
    pg.require(
        staged["state"] == "verified" and observed["state"] == "verified",
        "Reconcile the verified protected runtime settings first.",
    )
    tool, _ = settings.db_stage.migrate.committed_inputs(args.repo, args.commit)
    health = tool.get("health", {})
    pg.require(
        health.get("path") == "/api/health"
        and health.get("commit_env") == "SOURCE_COMMIT"
        and set(health.get("checks", [])) == {"database", "worker"},
        "The private template must declare its commit, database and worker health endpoint.",
    )
    _, api, db_body = pg.load_target(args, tool)
    require_private_server(api, place)
    target = packet["db_packet"]["migration"]
    pg.require(
        db_body == target["database_target"],
        "The selected database target changed during runtime inspection.",
    )
    public = packet["profile"]
    body = {k: db_body[k] for k in ("server_uuid", "project_uuid", "environment_uuid", "destination_uuid")}
    body.update(
        name=tool["tool"]["name"],
        description="AI Host Kit private release " + staged["attempt"],
        instant_deploy=False,
        connect_to_docker_network=True,
        redact_all_env_values_in_logs=True,
        docker_compose_raw=compose(packet, target["tag"]),
    )
    binding = dict(
        place=place["place"]["name"],
        service=body["name"],
        image_id=target["image"],
        commit=target["commit"],
        access="private",
        staff_provider=public["staff"],
        staff_scope=settings.profile.staff_scope(public),
        origin=public["origin"],
        settings_binding=packet["binding"],
        database_uuid=target["uuid"],
        definition_sha256=pg.fingerprint(body),
    )
    path = args.place.with_name(body["name"] + "-deployment.json")
    env = environment(api, body)
    peers = [row for row in env["services"] if row["name"] == body["name"]]
    tail = tail_service(api, public["name"])
    create_claim = claim(place, packet, binding, "create")
    if args.stage in ("plan", "create"):
        pg.require(
            create_claim == "unspent",
            "A create was already claimed on this server. Inspect its result before retrying.",
        )
        pg.require(
            not path.exists() and not path.is_symlink() and not peers and tail is None,
            "A receipt, service or tailnet route already exists. Inspect it before another creation.",
        )
        return api, place, body, binding, path, None, None, packet
    pg.require(create_claim == "spent", "The reviewed create has no matching claim on the server.")
    receipt = pg.host_fit.rv.read_json(path)
    pg.require(
        all(receipt.get(k) == v for k, v in binding.items()),
        "This deployment receipt belongs to a different definition or target.",
    )
    if args.stage == "reconcile-create":
        pg.require(
            receipt["state"] in ("creating", "created") and len(peers) == 1,
            "The uncertain create has no unique matching resource yet. Inspect it before any retry.",
        )
        uuid = pg.identity(peers[0]["uuid"])
        pg.require(receipt.get("uuid", uuid) == uuid, "The service identity changed.")
    else:
        pg.require(
            receipt["state"] in ("created", "starting", "start_requested", "verified")
            and receipt.get("uuid"),
            "Reconcile the service creation before attempting a start.",
        )
        uuid = pg.identity(receipt["uuid"])
    observed = matches_service(api, env, body, uuid, target["tag"])
    start_claim = claim(place, packet, binding, "start", uuid)
    if args.stage in ("plan-start", "start", "reconcile-create"):
        pg.require(
            start_claim == "unspent",
            "A start was already claimed on this server. Inspect it before retrying.",
        )
        pg.require(
            tail is None
            and observed["status"].split(":", 1)[0] in ("exited", "stopped", "created")
            and all(
                (r.get("status") or "exited").split(":", 1)[0] in ("exited", "stopped", "created")
                for r in observed["applications"]
            ),
            "The service is active, incomplete or its tailnet route already exists.",
        )
        if args.stage != "reconcile-create":
            pg.require(
                receipt["state"] == "created",
                "A start was already attempted. Inspect and verify it before any retry.",
            )
    else:
        pg.require(
            start_claim == "spent"
            and receipt["state"] in ("starting", "start_requested", "verified")
            and tail is not None
            and tail.get("ports") == ["tcp:443"]
            and observed["status"].split(":", 1)[0] == "running",
            "The start remains uncertain. Wait for the selected service and tailnet route, then check again.",
        )
    return api, place, body, binding, path, receipt, uuid, packet


def effect(place, body, binding, start):
    target = place["infrastructure"]["server_id"]
    raw = f"Compose SHA-256 {binding['definition_sha256'][:16]}"
    detail = (
        f"Start web and worker and register {binding['origin']} for tailnet HTTPS. "
        f"Application sign-in uses {binding['staff_scope']}. Existing tailnet policy decides "
        "who can reach the app. Both roles can use staged storage, mail and their database credentials. "
        "Web can also use its sign-in credentials. Startup executes application code and can send mail or change data."
        if start
        else "Create a stopped service with the reviewed web and worker definition. Its launcher paths and "
        "image tag are visible to Coolify administrators. No application values enter the Compose definition."
    )
    summary = (
        f"{detail} Tool {binding['service']}, place {binding['place']}, server {target}, source {binding['commit'][:12]}, "
        f"image {binding['image_id'][7:19]}, {raw}. The server records a one-use claim before the request. The service publishes no host port."
    )
    return dict(
        action="tool-start-runtime-service" if start else "tool-create-runtime-service",
        place_sha256=pg.fingerprint(place),
        plan_sha256=pg.fingerprint([body, binding, start]),
        effect=summary,
    )


def main(repair_work=None):
    repair_work = [False] if repair_work is None else repair_work
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage",
        nargs="?",
        default="plan",
        choices=["plan", "create", "reconcile-create", "plan-start", "start", "check"],
    )
    settings.add_args(parser)
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--repair", action="store_true", help="use a stage command for reviewed repair")
    args = parser.parse_args()
    pg.gate.repair_stage(parser, args, warn=False)
    if (args.stage in ("create", "start")) != bool(args.approval):
        parser.error("create and start each require a new --approval file")
    api, place, body, binding, path, receipt, uuid, packet = select(args)
    if args.stage == "reconcile-create":
        with pg.place_lock(place):
            _, _, _, _, _, receipt, uuid, _ = select(args)
            pg.save(path, dict(receipt, state="created", uuid=uuid))
            repair_work[0] = True
        print("Reconciled the stopped service after matching its target and complete definition.")
        return
    if args.stage == "check":
        with pg.place_lock(place):
            _, _, _, _, _, receipt, _, _ = select(args)
            args.deployment = path
            code, _ = runtime_check.inspect(args, allowed_states=("starting", "start_requested", "verified"))
            pg.require(code == 0, "The selected role containers did not pass their read-only runtime check.")
            code, _, observed = tool_health.observe(
                {"health_address": receipt["origin"] + "/api/health"}, args.commit
            )
            pg.require(
                code == 0 and observed == args.commit,
                "The private HTTPS health endpoint did not verify the selected commit, database and worker.",
            )
            health = dict(status="ok", commit=observed, database="ok", jobs="ok")
            if (
                receipt["state"] != "verified"
                or receipt.get("checks", {}).get("health") != health
                or not receipt.get("verified_utc")
            ):
                checks = dict(receipt.get("checks", {}), health=health)
                pg.save(
                    path,
                    dict(
                        receipt,
                        state="verified",
                        checks=checks,
                        verified_utc=datetime.now(timezone.utc).isoformat(),
                    ),
                )
        repair_work[0] = True
        print(
            "Verified the reviewed service, role containers, private route and HTTPS health for this commit, database and worker."
        )
        return
    start = args.stage in ("plan-start", "start")
    reviewed = effect(place, body, binding, start)
    pg.gate.effect_sha(reviewed)
    print(body["docker_compose_raw"])
    if args.stage in ("plan", "plan-start"):
        print(reviewed["effect"])
        repair_work[0] = True
        return
    pg.gate.approve_effect(reviewed, args.approval)
    with pg.place_lock(place):
        api, place, body, binding, path, receipt, uuid, packet = select(args)
        pg.gate.match_effect(effect(place, body, binding, start), args.approval)
        if start:
            pg.save(path, dict(receipt, state="starting"))
            repair_work[0] = True
            pg.require(
                claim(place, packet, binding, "start", uuid, spend=True) == "spent",
                "Could not record the start claim.",
            )
            api.start_service(uuid)
            pg.save(path, dict(receipt, state="start_requested"))
        else:
            receipt = dict(binding, state="creating")
            pg.write_record(receipt, path, lambda _: None)
            repair_work[0] = True
            pg.require(
                claim(place, packet, binding, "create", spend=True) == "spent",
                "Could not record the create claim.",
            )
            uuid = pg.identity(api.create_service(body))
            # Persist the returned ID before the independent stopped-state read.
            pg.save(path, dict(receipt, uuid=uuid))
            as_read = copy.copy(args)
            as_read.stage = "reconcile-create"
            _, _, _, _, _, created, _, _ = select(as_read)
            pg.save(path, dict(created, state="created"))
    print(
        "Coolify accepted the start request. Run check."
        if start
        else "Created and checked the stopped private service."
    )


def cli():
    repair_work = [False]
    try:
        main(repair_work)
    except (pg.Refused, pg.gate.GateRefused, settings.db_stage.migrate.build_image.BuildRefused) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OSError, tarfile.TarError, subprocess.SubprocessError):
        print('Could not complete the service operation. Inspect its receipt before any retry.', file=sys.stderr)
        sys.exit(1)
    finally:
        if repair_work[0]:
            pg.gate.repair_warning()


if __name__ == "__main__":
    cli()
