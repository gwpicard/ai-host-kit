"""Confirm both private running roles are clients of the source PostgreSQL container on their shared Docker network."""

import ipaddress
import json
import subprocess
import sys
import time


def fields(command):
    return subprocess.check_output(command, stderr=subprocess.DEVNULL, timeout=5).decode().strip()


def connections(resource, service, image, database):
    fmt = "{{.Id}}|{{.Image}}|{{.State.Running}}|{{json .NetworkSettings.Networks}}"

    def inspect(name):
        identity, running_image, running, networks = fields(
            ["docker", "inspect", "--type", "container", "--format", fmt, name]
        ).split("|", 3)
        if running != "true":
            raise ValueError("container stopped")
        return (
            identity,
            running_image,
            {v["NetworkID"]: v["IPAddress"] for v in json.loads(networks).values()},
        )

    original = [inspect(name) for name in (resource, "web-" + service, "worker-" + service)]
    source, web, worker = original
    if web[1] != image or worker[1] != image or len({o[0] for o in original}) != 3:
        return False

    def addresses(row):
        return {
            str(ipaddress.IPv4Address(address))
            for net, address in row[2].items()
            if net and net in source[2] and source[2][net] and address
        }

    web_ips, worker_ips = addresses(web), addresses(worker)
    if not web_ips or not worker_ips or web_ips & worker_ips:
        return False
    query = (
        "SELECT DISTINCT host(client_addr) FROM pg_stat_activity WHERE datname=current_database() "
        "AND usename='tool_app' AND backend_type='client backend' AND client_addr IS NOT NULL"
    )
    peers = set(
        fields(
            ["docker", "exec", resource, "psql", "-X", "-w", "-U", "postgres", "-d", database, "-qAtc", query]
        ).splitlines()
    )
    return bool(peers & web_ips and peers & worker_ips) and original == [
        inspect(name) for name in (resource, "web-" + service, "worker-" + service)
    ]


def main():
    server, resource, service, image, database = sys.argv[1:]
    if (
        fields(
            [
                "curl",
                "--noproxy",
                "*",
                "-fsS",
                "--max-time",
                "3",
                "http://169.254.169.254/hetzner/v1/metadata/instance-id",
            ]
        )
        != server
    ):
        sys.exit(1)
    for attempt in range(5):
        if connections(resource, service, image, database):
            print("verified")
            return
        if attempt != 4:
            time.sleep(1)
    sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        sys.exit(1)
