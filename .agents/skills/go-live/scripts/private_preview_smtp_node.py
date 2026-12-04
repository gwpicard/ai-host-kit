"""Amend only verified private-preview SMTP port and TLS-mode settings."""

import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys

import migration_node as node
import runtime_node as runtime
import private_preview_node as preview


def changed(data):
    old = (b"export SMTP_PORT=465\n", b"export SMTP_SECURE=true\n")
    new = (b"export SMTP_PORT=587\n", b"export SMTP_SECURE=false\n")
    node.require(all(data.splitlines(keepends=True).count(line) == 1 for line in old))
    return data.replace(old[0], new[0]).replace(old[1], new[1])


def snapshot(root, packet, group):
    rows = runtime.public_tree(packet["profile"])
    marker = (packet["binding"] + "\n" + packet["attempt"] + "\n").encode()
    node.require(runtime.inspect(root, marker, rows, group)["state"] == "verified")
    before = json.loads(
        runtime.protected(root / "complete", root.stat().st_gid, 0o600, 8192)
    )
    after = dict(before)
    for role in ("web", "worker"):
        data = runtime.protected(root / role / "settings", group, 0o440, 65536)
        after[role + "/settings"] = hashlib.sha256(changed(data)).hexdigest()
    plan = dict(
        schema=1,
        binding=packet["binding"],
        settings_attempt=packet["attempt"],
        service_uuid=packet["service_uuid"],
        commit=packet["db_packet"]["migration"]["commit"],
        before=before,
        after=after,
    )
    plan["from"] = {"SMTP_PORT": "465", "SMTP_SECURE": "true"}
    plan["to"] = {"SMTP_PORT": "587", "SMTP_SECURE": "false"}
    runtime.validate_smtp_plan(plan, packet)
    return plan


def replace(path, data, group, mode):
    root = path.parent.parent if path.name == "settings" else path.parent
    marker = runtime.smtp_marker(root)
    label = path.parent.name if path.name == "settings" else "complete"
    temporary = marker.with_name(marker.name + "-" + label + "-pending")
    if os.path.lexists(temporary):
        node.require(runtime.smtp_temporary(root, label, group) == data)
    else:
        node.credential_file(temporary, data, root.stat().st_gid, 0o600, write=True)
    fd = os.open(temporary, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        os.fchown(fd, -1, group)
        os.fchmod(fd, mode)
        os.fsync(fd)
        os.replace(temporary, path)
    finally:
        os.close(fd)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def patch(root, plan, packet, group, *, resume=False):
    observed = runtime.smtp_observe(root, plan, packet, group)
    node.require(observed["state"] == ("partial" if resume else "absent"))
    marker = runtime.smtp_marker(root)
    claim = marker.with_name(marker.name + "-resume") if resume else marker
    node.credential_file(
        claim, runtime.manifest(plan), root.parent.stat().st_gid, 0o600, write=True
    )
    directory = os.open(claim.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    for role in ("web", "worker"):
        path = root / role / "settings"
        data = runtime.protected(path, group, 0o440, 65536)
        current = hashlib.sha256(data).hexdigest()
        name = role + "/settings"
        if current == plan["before"][name]:
            updated = changed(data)
            node.require(hashlib.sha256(updated).hexdigest() == plan["after"][name])
            replace(path, updated, group, 0o440)
        else:
            node.require(resume and current == plan["after"][name])
    replace(
        root / "complete", runtime.manifest(plan["after"]), root.stat().st_gid, 0o600
    )
    node.require(runtime.smtp_observe(root, plan, packet, group)["state"] == "verified")
    return {"state": "verified"}


PROCESS_CHECK = r"""
const fs=require('node:fs');let count=0,ok=true;
for(const pid of fs.readdirSync('/proc').filter(s=>/^\d+$/.test(s)&&s!==String(process.pid))){
 try{
  const executable=fs.readlinkSync('/proc/'+pid+'/exe');if(!executable.endsWith('/node'))continue;
  const env=Object.fromEntries(fs.readFileSync('/proc/'+pid+'/environ','utf8').split('\0').filter(Boolean).map(s=>{const i=s.indexOf('=');return[s.slice(0,i),s.slice(i+1)]}));
  if(env.SOURCE_COMMIT!==process.argv[1])continue;
  count++;ok=ok&&env.SMTP_PORT==='587'&&env.SMTP_SECURE==='false';
 }catch{ok=false}
}
process.stdout.write(JSON.stringify({processes:count>0,smtp:ok&&count>0}));
"""
HEALTH_CHECK = r"""
fetch('http://127.0.0.1:3000/api/health',{signal:AbortSignal.timeout(8000)}).then(async r=>{
 const h=await r.json();process.stdout.write(JSON.stringify({healthy:r.status===200&&h.status==='ok'&&h.commit===process.argv[1]&&h.database==='ok'&&h.jobs==='ok'}));
}).catch(()=>process.exit(1));
"""


def execute(stage, packet):
    target = packet["db_packet"]["migration"]
    root = Path("/root/.ai-host-kit-" + target["uuid"] + "-runtime-app")
    store = root.with_name(".ai-host-kit-" + target["uuid"] + "-db")
    node.require(os.geteuid() == 0)
    fd = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(
            fd, fcntl.LOCK_EX if stage in ("apply", "resume") else fcntl.LOCK_SH
        )
        preview.execute("running", packet, verify_files=stage in ("plan", "process"))
        if stage == "plan":
            node.require(not os.path.lexists(runtime.smtp_marker(root)))
            profile = copy.deepcopy(packet["profile"])
            profile["shared"].update(SMTP_PORT="587", SMTP_SECURE="false")
            runtime.smtp_preflight(profile)
            return snapshot(root, packet, 1000)
        plan = packet["smtp_plan"]
        runtime.validate_smtp_plan(plan, packet)
        if stage == "observe":
            return runtime.smtp_observe(root, plan, packet, 1000)
        if stage in ("apply", "resume"):
            profile = copy.deepcopy(packet["profile"])
            profile["shared"].update(plan["to"])
            runtime.smtp_preflight(profile)
            return patch(root, plan, packet, 1000, resume=stage == "resume")
        node.require(
            stage == "process"
            and runtime.smtp_observe(root, plan, packet, 1000)["state"] == "verified"
        )
        for role in ("web", "worker"):
            result = json.loads(
                node.run(
                    [
                        "docker",
                        "exec",
                        role + "-" + plan["service_uuid"],
                        "node",
                        "-e",
                        PROCESS_CHECK,
                        plan["commit"],
                    ]
                )
            )
            node.require(result == {"processes": True, "smtp": True})
        result = json.loads(
            node.run(
                [
                    "docker",
                    "exec",
                    "web-" + plan["service_uuid"],
                    "node",
                    "-e",
                    HEALTH_CHECK,
                    plan["commit"],
                ]
            )
        )
        node.require(result == {"healthy": True})
        return {"state": "verified"}
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        print(
            json.dumps(
                execute(sys.argv[-1], json.loads(sys.stdin.buffer.readline(256 * 1024)))
            ),
            flush=True,
        )
    except Exception:
        sys.exit(1)
