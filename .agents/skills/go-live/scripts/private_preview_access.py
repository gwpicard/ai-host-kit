"""Read private preview password-gate decisions over verified tailnet HTTPS."""

import argparse
import base64
import http.client
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import stat
import sys

sys.dont_write_bytecode = True
import private_preview_service as service
import hosted_preview_access as public

pg = service.pg


def password(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r") as source:
        info = os.fstat(source.fileno())
        pg.require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_size <= 257,
            "Use an owner-only file containing one preview gate password.",
        )
        value = source.read(258).strip()
    pg.require(
        24 <= len(value) <= 256,
        "Use a dedicated preview gate password with at least 24 characters.",
    )
    return value


def tailnet_address(addresses):
    try:
        parsed = [ipaddress.ip_address(value) for value in addresses]
    except ValueError:
        raise pg.Refused(
            "The private preview must resolve only to Tailscale addresses."
        ) from None
    networks = (
        ipaddress.ip_network("100.64.0.0/10"),
        ipaddress.ip_network("fd7a:115c:a1e0::/48"),
    )
    pg.require(
        parsed
        and all(
            getattr(address, "scope_id", None) is None
            and any(
                address.version == network.version and address in network
                for network in networks
            )
            for address in parsed
        ),
        "The private preview must resolve only to Tailscale addresses.",
    )
    return str(min(parsed, key=lambda address: (address.version, int(address))))


def observe(host, address, secret=None):
    with socket.create_connection((address, 443), timeout=5) as raw:
        with ssl.create_default_context().wrap_socket(
            raw, server_hostname=host
        ) as secure:
            client = http.client.HTTPConnection(host, 443, timeout=5)
            client.sock = secure
            try:
                headers = {
                    "Host": host,
                    "Accept": "application/json",
                    "Cache-Control": "no-store",
                }
                if secret:
                    headers["Authorization"] = (
                        "Basic "
                        + base64.b64encode(("reviewer:" + secret).encode()).decode()
                    )
                client.request("GET", "/api/health", headers=headers)
                answer = client.getresponse()
                if answer.status != 200:
                    return answer.status, None
                data = answer.read(4097)
                pg.require(
                    len(data) <= 4096, "The preview health reply exceeded its bound."
                )
                return answer.status, json.loads(data)
            finally:
                client.close()


def execute(args):
    place, api, plan, packet, body, _, _, saved = service.selection(args)
    row = service.observe(api, body, saved)
    pg.require(
        saved and saved["state"] == "running" and row,
        "Verify the running private preview before checking its gate.",
    )
    service.remote("running", place, dict(packet, service_uuid=saved["uuid"]))
    origin = packet["profile"]["origin"]
    host = public.origin(origin)
    pg.require(
        host.endswith(".ts.net"),
        "The preview origin must use the recorded private tailnet name.",
    )
    addresses = {
        item[4][0]
        for item in socket.getaddrinfo(
            host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
        )
    }
    address = tailnet_address(addresses)
    reviewer = password(args.gate_password_file)
    outsider = password(args.outsider_password_file)
    pg.require(reviewer != outsider, "Supply a different outside test credential.")
    unsigned, _ = observe(host, address)
    allowed, healthy = observe(host, address, reviewer)
    outside, _ = observe(host, address, outsider)
    repeated, _ = observe(host, address)
    pg.require(
        unsigned == 401 and repeated == 401 and allowed == 200 and outside == 401,
        "The private preview password gate did not verify all access decisions.",
    )
    pg.require(
        healthy == dict(status="ok", commit=args.commit, database="ok", jobs="ok"),
        "The allowed preview reply did not identify this commit and healthy database and worker.",
    )
    receipt = dict(
        scope="private-tailnet",
        commit=args.commit,
        service=saved["uuid"],
        database=packet["db_packet"]["migration"]["uuid"],
        reservation_sha256=pg.fingerprint(plan),
        origin=origin,
        gate_authentication="HTTP Basic",
        reviewer_status=allowed,
        outsider_status=outside,
        signed_out_statuses=[unsigned, repeated],
        application_identity_verified=False,
        public_internet_tested=False,
        company_directory_tested=False,
    )
    pg.write_record(receipt, args.receipt, lambda _: None)
    print(
        "Verified the independent private preview password gate. Verify the app’s own invited sign-in separately."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    service.prepared.add_args(parser)
    parser.add_argument("--outsider-password-file", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    args.stage = "check"
    execute(args)


if __name__ == "__main__":
    try:
        main()
    except (pg.Refused, pg.gate.GateRefused) as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit(
            "Private preview access did not verify. Private credentials and replies were withheld."
        )
