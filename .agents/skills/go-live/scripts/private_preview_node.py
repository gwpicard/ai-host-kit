"""Read private preview containers and remove only their verified unused launcher files."""

import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.request
import migration_node as node
import runtime_node as runtime


def inspect_container(name):
    value = subprocess.run(
        ["docker", "inspect", "--type", "container", name],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if value.returncode:
        return None
    rows = json.loads(value.stdout)
    node.require(len(rows) == 1)
    return rows[0]


def execute(stage, packet, *, verify_files=True):
    target = packet["db_packet"]["migration"]
    node.require(os.geteuid() == 0)
    db = node.Database(target)
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
        "http://169.254.169.254/hetzner/v1/metadata/instance-id", timeout=5
    ) as response:
        node.require(response.read(64).decode().strip() == target["server"])
    root = Path("/root/.ai-host-kit-" + db.uuid + "-runtime-app")
    marker = (packet["binding"] + "\n" + packet["attempt"] + "\n").encode()
    rows = runtime.public_tree(packet["profile"])
    missing = not os.path.lexists(root)
    if not missing:
        pending = "smtp_amendment_pending" in packet
        node.require(
            not pending or stage in ("unused", "clean", "gone") or not verify_files
        )
        if pending:
            runtime.verify_smtp_amendment(root, packet, 1000, pending=True)
        elif verify_files:
            node.require(
                runtime.inspect(root, marker, rows, 1000)["state"] == "verified"
            )
            runtime.verify_smtp_amendment(root, packet, 1000)
    else:
        node.require(stage in ("clean", "gone"))
    service = packet["service_uuid"]
    names = {role: role + "-" + service for role in ("web", "worker", "gate")}

    def image_for(role):
        if role != "gate":
            return target["image"]
        gateway = json.loads(
            node.run(
                ["docker", "image", "inspect", packet["profile"]["preview"]["image"]]
            )
        )[0]
        return gateway["Id"]

    if stage == "running":
        attachment, _ = db.inspect()
        for role, name in names.items():
            value = inspect_container(name)
            node.require(
                value
                and value["State"]["Status"] == "running"
                and value["Image"] == image_for(role)
                and not value["HostConfig"]["PortBindings"]
                and not value["HostConfig"]["Privileged"]
                and value["Config"].get("User") == "1000:1000"
                and value["HostConfig"].get("CapDrop") == ["ALL"]
                and "no-new-privileges"
                in " ".join(value["HostConfig"].get("SecurityOpt") or [])
            )
            node.require(
                any(
                    n["NetworkID"] == attachment["network"]
                    for n in value["NetworkSettings"]["Networks"].values()
                )
            )
            expected = (
                {str(root / role): "/run/kit"}
                if role != "gate"
                else {str(root / "gate"): "/run/preview-gate"}
            )
            if role != "gate":
                expected["/root/.ai-host-kit-" + db.uuid + "-runtime-db/" + role] = (
                    "/run/kit-database"
                )
            mounts = {m["Source"]: m["Destination"] for m in value["Mounts"]}
            node.require(
                mounts == expected and all(not m["RW"] for m in value["Mounts"])
            )
        return {"running": True}
    node.require(stage in ("unused", "clean", "gone"))
    owned = []
    for role, name in names.items():
        value = inspect_container(name)
        if value is None:
            continue
        node.require(
            stage == "unused"
            and value["State"]["Status"] in ("exited", "created", "dead")
            and value["Image"] == image_for(role)
            and value["Config"]["Labels"]["com.docker.compose.service"] == role
        )
        expected = (
            {str(root / role): "/run/kit"}
            if role != "gate"
            else {str(root / "gate"): "/run/preview-gate"}
        )
        if role != "gate":
            expected["/root/.ai-host-kit-" + db.uuid + "-runtime-db/" + role] = (
                "/run/kit-database"
            )
        node.require(
            {m["Source"]: m["Destination"] for m in value["Mounts"]} == expected
            and all(not m["RW"] for m in value["Mounts"])
        )
        owned.append(value["Id"])
    ids = node.run(["docker", "ps", "-aq"]).split()
    if ids:
        containers = json.loads(node.run(["docker", "inspect", *ids]))
        node.require(
            not any(
                m["Source"] == str(root) or m["Source"].startswith(str(root) + "/")
                for c in containers
                if c["Id"] not in owned
                for m in c.get("Mounts", [])
            )
        )
    # The control-plane service name can persist. Its local route must be absent.
    route = json.loads(node.run(["tailscale", "serve", "status", "--json"]))
    node.require("svc:" + packet["profile"]["name"] not in json.dumps(route))
    if stage == "gone":
        node.require(missing)
        return {"gone": True}
    if stage == "clean" and not missing:
        if "smtp_amendment_pending" in packet or "smtp_amendment" in packet:
            marker_path = runtime.smtp_marker(root)
            for label in ("web", "worker", "complete"):
                temporary = marker_path.with_name(marker_path.name + "-" + label + "-pending")
                if os.path.lexists(temporary):
                    temporary.unlink()
        for role, files in rows.items():
            for name in files:
                (root / role / name).unlink()
            (root / role).rmdir()
        for name in ("attempt", "complete"):
            (root / name).unlink()
        root.rmdir()
    return {"unused": True} if stage == "unused" else {"gone": True}


if __name__ == "__main__":
    try:
        print(json.dumps(execute(sys.argv[-1], json.load(sys.stdin))))
    except Exception:
        sys.exit(1)
