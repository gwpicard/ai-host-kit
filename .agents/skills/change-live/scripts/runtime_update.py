"""Release or roll back an unchanged private data contract on the same Coolify Compose service."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile

sys.dont_write_bytecode = True
import rollback_readiness as rollback
from rollback_readiness import pg, committed_inputs
import runtime_service as service
import runtime_check
import runtime_plan
import tool_health
from logs_probe import bounded, Unavailable


def server_read(stage, place, packet):
    scripts = Path(service.__file__).parent
    loader = (
        "import types,sys; m=types.ModuleType('migration_node'); sys.modules[m.__name__]=m; "
        "exec(compile(sys.argv[1],'migration_node.py','exec'),m.__dict__); "
        "r=types.ModuleType('runtime_node'); sys.modules[r.__name__]=r; "
        "exec(compile(sys.argv[2],'runtime_node.py','exec'),r.__dict__); "
        "exec(compile(sys.argv[3],'update_node.py','exec'))"
    )
    command = shlex.join(
        [
            "python3",
            "-I",
            "-c",
            loader,
            (scripts / "migration_node.py").read_text(),
            (scripts / "runtime_node.py").read_text(),
            Path(__file__).with_name("update_node.py").read_text(),
            stage,
        ]
    )
    address = pg.tailnet_address(place["infrastructure"]["tailnet_ipv4"])
    with tempfile.TemporaryFile() as public:
        public.write(json.dumps(packet).encode())
        public.seek(0)
        data = bounded(
            ["tailscale", "ssh", "root@" + address, command],
            512,
            120,
            input_file=public,
            env=pg.tailscale_env(),
        )
    result = json.loads(data)
    pg.require(
        isinstance(result, dict)
        and set(result) == {"definition", "restart"}
        and all(type(v) is bool for v in result.values()),
        "The server returned an unexpected release claim status.",
    )
    return result


def pin(tool, target, commit, image, overlay):
    pg.require(
        re.fullmatch(r"[a-f0-9]{40}", commit)
        and re.fullmatch(r"sha256:[a-f0-9]{64}", image)
        and type(overlay) is bool,
        "Select full source and Docker image identities.",
    )
    return dict(
        commit=commit,
        image=image,
        context=target["context"],
        tag="ai-host-kit/" + tool["tool"]["name"] + ":" + commit,
        overlay=overlay,
    )


def eligible(repo, old, new, current_tool, target_tool, source, target, backwards):
    first, last = (new, old) if backwards else (old, new)
    pg.require(
        new != old
        and subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", first, last],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).returncode
        == 0,
        "The releases must be distinct and share the required Git ancestry.",
    )
    pg.require(
        current_tool == target_tool
        and source["hashes"] == target["hashes"]
        and source["schedules"] == target["schedules"]
        and subprocess.run(
            ["git", "-C", str(repo), "diff", "--quiet", old, new, "--", "scripts/entrypoint.sh"], timeout=15
        ).returncode
        == 0,
        "The runtime handover, SQL migrations, job declarations and role entry point must be compatible and unchanged.",
    )


def role_target(current, source, legacy, db_uuid):
    data = dict(
        current,
        commit=source["commit"],
        image_id=source["image"],
        version_launcher=source["overlay"],
        database_uuid=db_uuid,
    )
    if legacy:
        data["legacy_runtime_root"] = legacy
    return data


def source_generation(receipt):
    if "generation" in receipt or "parent_generation" in receipt:
        gen, parent = receipt["generation"], receipt["parent_generation"]
        pg.require(
            all(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for v in (gen, parent)),
            "The verified deployment receipt has an invalid release generation.",
        )
        return gen, parent
    return pg.fingerprint(
        [receipt[k] for k in ("place", "service", "uuid", "origin", "commit", "image_id", "verified_utc")]
    ), None


def select(args):
    place, journal = pg.current_place(args.place)
    host = pg.host_fit.read("host-record", args.record)
    current, at = rollback.receipt(args.current, place, host)
    pg.require(
        current.get("access") == "private" and host["health_address"] == current["origin"] + "/api/health",
        "The verified private host and its HTTPS health endpoint must match.",
    )
    tool, source = committed_inputs(args.repo, current["commit"])
    runtime_plan.runtime_config(tool)
    pg.require(
        tool["tool"]["name"] == current["service"]
        and tool["access"] == "private"
        and tool["health"]["path"] == "/api/health"
        and tool["health"].get("commit_env") == "SOURCE_COMMIT"
        and set(tool["health"].get("checks", [])) == {"database", "worker"},
        "The source snapshot must declare this private tool and health route.",
    )
    base = pin(tool, source, current["commit"], current["image_id"], current.get("version_launcher", False))
    forward = args.direction == "release"
    if args.stage == "candidate":
        pg.require(
            forward and args.commit and args.image_id,
            "Candidate capture needs a forward source commit and image ID.",
        )
        revision, image, overlay = args.commit, args.image_id, True
        provided = None
    elif forward:
        provided = pg.host_fit.rv.read_json(args.target)
        pg.require(
            provided["kind"] == "verified-application-image"
            and provided["current_receipt_sha256"] == pg.fingerprint(current)
            and provided["uuid"] == current["uuid"]
            and provided["place"] == host["place"],
            "Select the candidate image receipt prepared for this exact current release and service.",
        )
        revision, image, overlay = provided["commit"], provided["image_id"], True
    else:
        provided, previous_time = rollback.receipt(args.target, place, host)
        pg.require(
            previous_time < at
            and provided["uuid"] == current["uuid"]
            and provided.get("access") == "private",
            "Rollback requires an earlier verified deployment of the same private service.",
        )
        revision, image, overlay = (
            provided["commit"],
            provided["image_id"],
            provided.get("version_launcher", False),
        )
    target_tool, target_source = committed_inputs(args.repo, revision)
    eligible(args.repo, base["commit"], revision, tool, target_tool, source, target_source, not forward)
    dest = pin(tool, target_source, revision, image, overlay)
    pg.require(dest["image"] != base["image"], "The two images must be distinct.")
    if forward and provided:
        pg.require(
            provided["context_sha256"] == dest["context"] and provided["origin"] == host["address"],
            "The candidate Git archive or private origin changed.",
        )

    selected_place, api, db_body = pg.load_target(args, tool)
    pg.require(selected_place == place, "The selected place changed during inspection.")
    db_receipt = pg.host_fit.rv.read_json(args.database_receipt)
    pg.require(db_receipt["state"] == "verified", "A verified receipt for the active database is required.")
    pg.verify(place, api, db_body, db_receipt)
    db_uuid = pg.identity(db_receipt["uuid"])
    if "database_uuid" in current:
        pg.require(current["database_uuid"] == db_uuid, "The selected database differs from the deployment.")
    service.require_private_server(api, place)
    env = service.environment(api, db_body)
    uuid = pg.identity(current["uuid"])
    detail = api.request("GET", api.coolify_url("services/" + uuid), api.coolify_token)
    raw = detail["docker_compose_raw"]
    pg.require(
        isinstance(raw, str) and len(raw) <= 16384, "The service has no bounded readable Compose definition."
    )
    legacy = None
    if "settings_binding" not in current:
        roots = re.findall(
            r"^      - (/opt/[a-z0-9][a-z0-9-]{0,80})/(?:web|worker):/run/kit:ro$", raw, re.MULTILINE
        )
        pg.require(
            len(roots) == 2 and roots[0] == roots[1] and detail["description"] in (None, ""),
            "The existing private trial must use its recorded role directories and baseline definition.",
        )
        legacy = roots[0]
    else:
        pg.require(
            re.fullmatch(r"AI Host Kit private release [0-9a-f]{32}", detail["description"]),
            "The existing private service lacks its ownership marker.",
        )
    suffix = journal["tailnet_suffix"]
    name = current["origin"].removeprefix("https://").removesuffix("." + suffix)
    pg.require(
        current["origin"] == "https://" + name + "." + suffix
        and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name)
        and re.fullmatch(r"[a-z0-9-]+\.ts\.net", suffix),
        "The private origin differs from the recorded tailnet.",
    )
    tail = service.tail_service(api, name)
    pg.require(
        tail and tail.get("ports") == ["tcp:443"],
        "The active tailnet service must have only the expected HTTPS port.",
    )
    template = dict(
        db_packet={"migration": {"uuid": db_uuid}},
        profile={"name": name, "web": {"PORT": str(tool["processes"]["web"]["port"])}},
    )

    def definition(p):
        launcher = (
            "/root/.ai-host-kit-" + uuid + "-updates/launchers/" + p["commit"] if p["overlay"] else None
        )
        return service.compose(template, p["tag"], legacy_root=legacy, launcher_root=launcher)

    before, after = definition(base), definition(dest)
    origin_stages = ("candidate", "plan", "define")
    want_old = args.stage in origin_stages
    expected = before if want_old else after
    body = {k: db_body[k] for k in ("server_uuid", "project_uuid", "environment_uuid", "destination_uuid")}
    body.update(name=current["service"], description=detail["description"], docker_compose_raw=expected)
    observed = service.matches_service(
        api,
        env,
        body,
        uuid,
        base["tag"] if want_old else dest["tag"],
        alternate_tag=base["tag"]
        if args.stage in ("reconcile-definition", "plan-restart", "restart")
        else None,
    )
    pg.require(observed["status"].split(":", 1)[0] == "running", "The selected service is not running.")

    def check_receipt_definition(receipt, raw):
        if "database_uuid" in receipt:
            pg.require(receipt["database_uuid"] == db_uuid, "The receipt selects a different database.")
        pg.require(
            receipt.get("settings_binding") == current.get("settings_binding")
            and receipt.get("legacy_runtime_root", legacy) == legacy,
            "The verified releases must use the same protected role settings.",
        )
        if "compose_sha256" in receipt:
            pg.require(
                receipt["compose_sha256"] == pg.fingerprint(raw), "The recorded Compose content differs."
            )
        elif "settings_binding" in receipt:
            first = dict(
                body,
                docker_compose_raw=raw,
                instant_deploy=False,
                connect_to_docker_network=True,
                redact_all_env_values_in_logs=True,
            )
            pg.require(
                receipt["definition_sha256"] == pg.fingerprint(first),
                "The first-deployment definition differs from its receipt.",
            )

    check_receipt_definition(current, before)
    if not forward:
        check_receipt_definition(provided, after)

    src_gen, parent_gen = source_generation(current)
    operation = pg.fingerprint(
        [args.direction, src_gen, uuid, db_uuid, db_body, base, dest, before, after, host["address"]]
    )
    next_gen = pg.fingerprint([src_gen, operation])
    active = "to" if args.stage == "verify" else "from"
    act = dest if active == "to" else base
    observed_roles = role_target(current, act, legacy, db_uuid)
    code, _ = runtime_check.observe_roles(tool, place, observed_roles, act["commit"], act["image"])
    pg.require(
        code == 0,
        "The observed web and worker roles, bindings or image differ from the expected active release.",
    )
    code, _, health_commit = tool_health.observe(host, act["commit"])
    pg.require(
        code == 0 and health_commit == act["commit"],
        "The HTTPS health check did not confirm the expected active commit, database and worker.",
    )
    db = dict(
        source,
        uuid=db_uuid,
        database=db_body["postgres_db"],
        server=str(place["infrastructure"]["server_id"]),
        image=base["image"],
        tag=base["tag"],
    )
    packet = {
        "db": db,
        "service": uuid,
        "active": active,
        "legacy": legacy,
        "from": base,
        "to": dest,
        "operation": operation,
        "source_generation": src_gen,
        "parent_generation": parent_gen,
        "next_generation": next_gen,
    }
    claims = server_read("observe", place, packet)
    if want_old:
        pg.require(
            not any(claims.values()),
            "The server has a prior operation from this release. Reconcile it before any retry.",
        )
    elif args.stage == "verify":
        pg.require(all(claims.values()), "The target release has no matching definition and restart claims.")
    else:
        pg.require(
            claims == {"definition": True, "restart": False},
            "Inspect the existing definition or restart attempt.",
        )
    return dict(
        place=place,
        host=host,
        current=current,
        api=api,
        packet=packet,
        before=before,
        after=after,
        context=dest["context"],
        binding=pg.fingerprint(
            [operation, pg.fingerprint(current), pg.fingerprint(provided) if provided else None]
        ),
    )


def review(ctx, restart):
    p = ctx["packet"]
    old, new = p["from"], p["to"]
    what = (
        "Restart the existing web and worker on the saved target definition. Requests and jobs may be interrupted. "
        "The target code can change data, use files and send mail with the existing service credentials."
        if restart
        else "Save the target Compose definition on the existing service. Stage its non-secret version launcher when required. "
        "The running containers keep their previous release until the separately approved restart."
    )
    summary = (
        f"{what} Tool {ctx['current']['service']} at {ctx['host']['address']}, place {ctx['host']['place']}, "
        f"server {p['db']['server']}, service {p['service']}. Move from source {old['commit'][:12]} and image {old['image'][7:19]} "
        f"to source {new['commit'][:12]} and image {new['image'][7:19]}. Existing private access and database settings are preserved. "
        "The server spends one claim before sending this request. A missing result requires inspection."
    )
    return dict(place_sha256=pg.fingerprint(ctx["place"]), plan_sha256=ctx["binding"], effect=summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("direction", choices=("release", "rollback"))
    parser.add_argument(
        "stage",
        choices=("candidate", "plan", "define", "reconcile-definition", "plan-restart", "restart", "verify"),
    )
    for key in ("repo", "place", "record", "current", "database-receipt"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--target", type=Path)
    parser.add_argument("--candidate-out", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--image-id")
    parser.add_argument("--secrets", type=Path)
    parser.add_argument("--approval", type=Path)
    args = parser.parse_args()
    if args.stage == "candidate":
        if args.direction != "release" or args.target or not (args.commit and args.image_id):
            parser.error("candidate requires release, --commit and --image-id")
    elif args.commit or args.image_id or args.candidate_out or not args.target:
        parser.error("select the target receipt with --target")
    if (args.stage in ("define", "restart")) != bool(args.approval):
        parser.error("define and restart each require a new --approval file")
    ctx = select(args)
    initial_binding = ctx["binding"]
    p = ctx["packet"]
    prefix = ctx["current"]["service"] + "-update-" + p["operation"]
    attempt = args.place.with_name(prefix + ".json")
    result = args.place.with_name(prefix + "-deployment.json")
    if args.stage == "candidate":
        candidate = dict(
            kind="verified-application-image",
            place=ctx["host"]["place"],
            uuid=p["service"],
            origin=ctx["host"]["address"],
            current_receipt_sha256=pg.fingerprint(ctx["current"]),
            commit=p["to"]["commit"],
            image_id=p["to"]["image"],
            context_sha256=p["to"]["context"],
            verified_utc=datetime.now(timezone.utc).isoformat(),
        )
        if args.candidate_out:
            pg.write_record(candidate, args.candidate_out, lambda _: None)
        print(json.dumps(candidate, indent=2))
        return

    def journal():
        record = pg.host_fit.rv.read_json(attempt)
        pg.require(record.get("binding") == ctx["binding"], "Use the original operation and exact receipts.")
        return record

    if args.stage in ("verify", "reconcile-definition"):
        with pg.place_lock(ctx["place"]):
            ctx = select(args)
            pg.require(ctx["binding"] == initial_binding, "The selected receipts changed before recording.")
            local = journal() if os.path.lexists(attempt) else dict(binding=ctx["binding"])
            if args.stage == "verify":
                target = role_target(ctx["current"], p["to"], p["legacy"], p["db"]["uuid"])
                facts = {
                    k: target[k]
                    for k in (
                        "place",
                        "service",
                        "uuid",
                        "origin",
                        "access",
                        "commit",
                        "image_id",
                        "version_launcher",
                    )
                }
                for k in (
                    "settings_binding",
                    "database_uuid",
                    "legacy_runtime_root",
                    "staff_provider",
                    "staff_scope",
                ):
                    if k in target:
                        facts[k] = target[k]
                facts.update(
                    state="verified",
                    generation=p["next_generation"],
                    parent_generation=p["source_generation"],
                    compose_sha256=pg.fingerprint(ctx["after"]),
                    checks={"health": dict(status="ok", commit=p["to"]["commit"], database="ok", jobs="ok")},
                )
                if os.path.lexists(result):
                    found, _ = rollback.receipt(result, ctx["place"], ctx["host"])
                    pg.require(
                        all(found.get(k) == v for k, v in facts.items()),
                        "The destination receipt already describes a different release.",
                    )
                else:
                    pg.write_record(
                        dict(facts, verified_utc=datetime.now(timezone.utc).isoformat()),
                        result,
                        lambda _: None,
                    )
            state = "verified" if args.stage == "verify" else "definition-set"
            if local.get("state") != state:
                if os.path.lexists(attempt):
                    pg.save(attempt, dict(local, state=state))
                else:
                    pg.write_record(dict(local, state=state), attempt, lambda _: None)
        print(
            "Verified release receipt: " + str(result)
            if args.stage == "verify"
            else "Verified the saved target definition and the still-running original release."
        )
        return
    restart = args.stage in ("plan-restart", "restart")

    def approved_effect():
        return dict(
            review(ctx, restart), action="tool-" + args.direction + ("-restart" if restart else "-definition")
        )

    effect = approved_effect()
    pg.gate.effect_sha(effect)
    print(ctx["after"])
    if args.stage in ("plan", "plan-restart"):
        print(effect["effect"])
        return
    if restart:
        pg.require(
            journal()["state"] == "definition-set", "Reconcile the definition before requesting the restart."
        )
    else:
        pg.require(
            not os.path.lexists(attempt), "A local operation attempt exists. Inspect it before retrying."
        )
    pg.gate.approve_effect(effect, args.approval)
    with pg.place_lock(ctx["place"]):
        ctx = select(args)
        pg.require(ctx["binding"] == initial_binding, "The selected receipts changed after review.")
        pg.gate.match_effect(approved_effect(), args.approval)
        if restart:
            pg.require(journal()["state"] == "definition-set", "A restart attempt already exists.")
            pg.save(attempt, dict(binding=ctx["binding"], state="restart-attempted"))
        else:
            pg.write_record(
                dict(binding=ctx["binding"], state="definition-attempted"), attempt, lambda _: None
            )
        stage = "restart" if restart else "definition"
        claims = server_read("spend-" + stage, ctx["place"], ctx["packet"])
        pg.require(
            claims == {"definition": True, "restart": restart},
            "The server could not record this exact one-use operation.",
        )
        if restart:
            ctx["api"].coolify_write("POST", "services/{uuid}/restart", None, p["service"])
            pg.save(attempt, dict(binding=ctx["binding"], state="restart-queued"))
        else:
            ctx["api"].coolify_write(
                "PATCH", "services/{uuid}", {"docker_compose_raw": ctx["after"]}, p["service"]
            )
    print(
        "Restart requested. Run verify."
        if restart
        else "Definition submitted. Run reconcile-definition before restarting."
    )


if __name__ == "__main__":
    try:
        main()
    except (pg.Refused, pg.gate.GateRefused) as exc:
        sys.exit(str(exc))
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OSError,
        RecursionError,
        tarfile.TarError,
        Unavailable,
        subprocess.SubprocessError,
    ):
        sys.exit(
            "Could not verify or complete the release operation. Inspect the original receipts and server claim."
        )
