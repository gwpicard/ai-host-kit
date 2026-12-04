"""Observe the owner-selected public HTTPS preview gate at one PR revision and after its closure."""

import argparse
from datetime import datetime, timezone
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import subprocess
import sys
import tarfile
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
import hosted_preview_migrate as migration
from hosted_preview_migrate import pg, runtime

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "check-live/scripts"))
import tool_health

HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
DENIED = {401, 403}


def origin(value):
    url = urlsplit(value)
    pg.require(
        url.scheme == "https"
        and isinstance(url.hostname, str)
        and len(url.hostname) <= 253
        and HOST.fullmatch(url.hostname)
        and value == "https://" + url.hostname
        and not url.hostname.endswith((".localhost", ".local", ".internal")),
        "Supply a dedicated public HTTPS preview origin with a DNS name and no port, path or credentials.",
    )
    return url.hostname


def public_address(host):
    addresses = [
        ipaddress.ip_address(row[4][0])
        for row in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    ]
    pg.require(
        addresses and all(address.is_global and not address.is_multicast for address in addresses),
        "The preview origin must resolve only to public unicast addresses.",
    )
    return str(addresses[0])


def session(path, expected_origin):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        pg.require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1
            and 0 < info.st_size <= 8192,
            "Use a private, owner-only session file for the preview origin.",
        )
        data = json.loads(source.read(8193), object_pairs_hook=tool_health.unique)
    pg.require(
        isinstance(data, dict)
        and set(data) == {"origin", "cookie"}
        and data["origin"] == expected_origin
        and isinstance(data["cookie"], str)
        and re.fullmatch(
            r"[a-zA-Z0-9_.-]+=[!#-+\--:<-\[\]-~]+(?:; [a-zA-Z0-9_.-]+=[!#-+\--:<-\[\]-~]+)*", data["cookie"]
        ),
        "Use only gate cookies from the selected preview origin.",
    )
    return data["cookie"]


def observe(host, address, cookie=None):
    # Connect to the previously checked address; TLS validates the original host and sends its SNI.
    with socket.create_connection((address, 443), timeout=5) as raw:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as secure:
            client = http.client.HTTPConnection(host, 443, timeout=5)
            client.sock = secure
            try:
                headers = {"Host": host, "Accept": "application/json", "Cache-Control": "no-cache, no-store"}
                if cookie:
                    headers["Cookie"] = cookie
                client.request("GET", "/api/health", headers=headers)
                answer = client.getresponse()
                # Never consume or persist private login/error page content. Redirects are never followed.
                if answer.status != 200:
                    return answer.status, b""
                body = answer.read(tool_health.MAX_BYTES + 1)
                pg.require(len(body) <= tool_health.MAX_BYTES, "The preview health reply exceeded its bound.")
                return answer.status, body
            finally:
                client.close()


def read_ownership(args):
    # The migration receipt is beside the reservation plan. Closure can be inspected after server teardown.
    pg.require(args.migration.name.endswith(".migration.json"), "Select the preview migration receipt.")
    stem = args.migration.name.removesuffix(".migration.json")
    plan = pg.host_fit.rv.read_json(args.migration.with_name(stem + ".plan.json"))
    attempt = pg.host_fit.rv.read_json(args.migration)
    reservation = pg.host_fit.rv.read_json(args.migration.with_name(stem + ".reservation.json"))
    binding = plan["binding"]
    target = attempt["target"]
    digest = pg.fingerprint(plan)
    repository, pull = runtime.reservation.pull_state(args.repo, binding["pull"])
    pg.require(
        repository == binding["repository"]
        and pull["id"] == binding["pull_id"]
        and pull["number"] == binding["pull"]
        and re.fullmatch("[a-f0-9]{40}", binding["commit"])
        and attempt["state"] == "verified"
        and attempt["mounts"] == migration.handoff(target, attempt["roles"])
        and target["preview_reservation_sha256"] == digest == reservation["plan_sha256"]
        and reservation["state"] == "reserved"
        and target["uuid"] == reservation["uuid"] != binding["live_uuid"]
        and target["commit"] == binding["commit"]
        and target["server"] == str(binding["preview_server"])
        and target["place_sha256"] == binding["place_sha256"]
        and target["database"] == binding["body"]["postgres_db"],
        "Require the matched PR, reservation and verified database handoff.",
    )
    tool, source = migration.migrate.committed_inputs(args.repo, target["commit"])
    roles = migration.credentials.database_roles(tool, migration.runtime_plan.runtime_config(tool), target)
    expected_counts = attempt["verification"]
    pg.require(
        all(target.get(key) == value for key, value in source.items())
        and target["commit"] == source["commit"]
        and attempt["roles"] == roles
        and re.fullmatch("sha256:[0-9a-f]{64}", target["image"])
        and target["tag"] == "ai-host-kit/" + tool["tool"]["name"] + ":" + target["commit"]
        and expected_counts["migrations"] == len(source["hashes"])
        and expected_counts["roles"] == 2 + int(source["auth"])
        and type(expected_counts["queues"]) is int
        and expected_counts["queues"] >= len(source["schedules"] or []),
        "The prepared image, SQL and role mounts must match this tool’s committed source.",
    )
    pg.require(
        tool["health"]["path"] == "/api/health"
        and tool["health"]["commit_env"] == "SOURCE_COMMIT"
        and set(tool["health"]["checks"]) == {"database", "worker"},
        "Require the starter’s declared health checks.",
    )
    ownership = dict(
        repository=repository,
        pull=pull["number"],
        pull_id=pull["id"],
        commit=target["commit"],
        preview_database_uuid=target["uuid"],
        prepared_database_sha256=pg.fingerprint(attempt),
    )
    return ownership, pull["state"] == "OPEN" and pull["headRefOid"] == target["commit"]


def execute(args):
    opening = args.stage == "check"
    host = origin(args.origin)
    ownership, active = read_ownership(args)
    pg.require(
        active == opening,
        "The selected revision must be current for access checks and superseded or closed for a closure check.",
    )
    # Keep both observations even when retries choose new output paths. Exclusive writes preserve earlier evidence.
    pg.require(not os.path.lexists(args.receipt), "Choose a new private observation receipt.")
    bound = dict(ownership, origin=args.origin)
    if opening:
        reviewer = session(args.reviewer_session, args.origin)
        outsider = session(args.outsider_session, args.origin)
        pg.require(reviewer != outsider, "Supply separate reviewer and outside gate sessions.")
        address = public_address(host)
        anonymous, _ = observe(host, address)
        pg.require(
            anonymous in DENIED, "Anonymous access must receive an explicit HTTP 401 or 403 from the gate."
        )
        denied, _ = observe(host, address, outsider)
        pg.require(denied == 403, "Require a forbidden response for the supplied signed-in outsider session.")
        status, body = observe(host, address, reviewer)
        pg.require(
            tool_health.inspect_observation(status, body, ownership["commit"])[0] == 0,
            "The reviewer must receive healthy database, worker and revision evidence at this origin.",
        )
        repeated, _ = observe(host, address)
        pg.require(repeated in DENIED, "Anonymous access after the reviewer must still be denied.")
        result = dict(
            kind="preview-gate-observation",
            **bound,
            reviewer_health="passed",
            outsider_http=denied,
            anonymous_http=[anonymous, repeated],
            scope="HTTP observations with operator-selected sessions; database attachment and gate configuration require provider verification",
        )
    else:
        access = pg.host_fit.rv.read_json(args.access_receipt)
        pg.require(
            access.get("kind") == "preview-gate-observation"
            and all(access.get(k) == v for k, v in bound.items())
            and access.get("reviewer_health") == "passed"
            and access.get("outsider_http") == 403
            and len(access.get("anonymous_http", [])) == 2
            and all(s in DENIED for s in access["anonymous_http"]),
            "Select the successful access observation for this origin, PR revision and prepared database.",
        )
        status, _ = observe(host, public_address(host))
        pg.require(
            status in (404, 410),
            "The old preview health route must now return HTTP 404 or 410. Connection failures are inconclusive.",
        )
        result = dict(
            kind="preview-closure-observation",
            **bound,
            previous_observation_sha256=pg.fingerprint(access),
            anonymous_http=status,
            scope="The prior health route returned not found or gone; provider resource removal is a separate check",
        )
    pg.require(
        read_ownership(args) == (ownership, active),
        "The prepared database handoff or pull request changed during the checks.",
    )
    pg.write_record(
        dict(result, observed_utc=datetime.now(timezone.utc).isoformat()), args.receipt, lambda _: None
    )
    print(
        "Recorded preview access observations."
        if opening
        else "Recorded the old preview health route’s closure response."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("check", "check-closed"))
    for name in ("repo", "migration", "receipt"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--origin", required=True)
    for name in ("reviewer-session", "outsider-session", "access-receipt"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    if args.stage == "check" and (
        not args.reviewer_session or not args.outsider_session or args.access_receipt
    ):
        parser.error("check takes both protected gate session files.")
    if args.stage == "check-closed" and (
        not args.access_receipt or args.reviewer_session or args.outsider_session
    ):
        parser.error("check-closed takes the earlier access receipt alone.")
    try:
        execute(args)
    except pg.Refused as exc:
        sys.exit(str(exc))
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        RecursionError,
        tarfile.TarError,
        subprocess.SubprocessError,
        http.client.HTTPException,
    ):
        sys.exit(
            "Could not verify the selected public preview. Session values and provider responses were withheld."
        )
