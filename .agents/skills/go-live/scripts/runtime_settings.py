"""Plan, stage and check private launcher settings for the PostgreSQL template."""

import argparse
import copy
import hmac
import json
import os
from pathlib import Path
import re
import selectors
import secrets
import shlex
import subprocess
import sys
import tarfile
import time
from xml.etree.ElementTree import ParseError

sys.dont_write_bytecode = True
import runtime_credentials as db_stage
import runtime_profile as profile
import runtime_node
from runtime_credentials import pg


def reply_line(proc, limit, timeout):
    data = bytearray()
    end = time.monotonic() + timeout
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        while len(data) <= limit:
            pg.require(
                selector.select(max(0, end - time.monotonic())), "Runtime staging did not finish in time."
            )
            byte = os.read(proc.stdout.fileno(), 1)
            if byte == b"\n":
                return bytes(data)
            pg.require(byte, "Runtime staging stopped before returning a status.")
            data.extend(byte)
    raise pg.Refused("Unexpected runtime inspection reply.")


def send_line(proc, payload):
    data = memoryview(payload + b"\n")
    end = time.monotonic() + 30
    os.set_blocking(proc.stdin.fileno(), False)
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdin, selectors.EVENT_WRITE)
        while data:
            pg.require(
                selector.select(max(0, end - time.monotonic())), "Timed out sending the runtime request."
            )
            try:
                written = os.write(proc.stdin.fileno(), data[:4096])
            except BlockingIOError:
                continue
            data = data[written:]


def exchange(mode, place, packet, values=None):
    if (mode == "write") != (values is not None):
        raise pg.Refused("Only an approved write can transfer runtime credentials.")
    # The remote half imports the exact migration reader from this installation.
    base = Path(__file__).parent
    loader = (
        "import sys,types; m=types.ModuleType('migration_node'); sys.modules[m.__name__]=m; "
        "exec(compile(sys.argv[1],'migration_node.py','exec'),m.__dict__); "
        "exec(compile(sys.argv[2],'runtime_node.py','exec'))"
    )
    preview = "preview_reservation_sha256" in packet.get("db_packet", {}).get("migration", {})
    if preview:
        loader = (
            "import sys,types; m=types.ModuleType('migration_node'); sys.modules[m.__name__]=m; "
            "exec(compile(sys.argv[1],'migration_node.py','exec'),m.__dict__); "
            "p=types.ModuleType('preview_migration_node'); "
            "exec(compile(sys.argv[3],'preview_migration_node.py','exec'),p.__dict__); "
            "m.preview_execute=p.execute; "
            "exec(compile(sys.argv[2],'runtime_node.py','exec'))"
        )
    command = shlex.join(
        [
            "python3",
            "-I",
            "-c",
            loader,
            (base / "migration_node.py").read_text(),
            (base / "runtime_node.py").read_text(),
            *([(base / "preview_migration_node.py").read_text()] if preview else []),
            mode,
        ]
    )
    address = pg.tailnet_address(place["infrastructure"]["tailnet_ipv4"])
    with subprocess.Popen(
        ["tailscale", "ssh", "root@" + address, command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=pg.tailscale_env(),
    ) as proc:
        try:
            header = json.dumps(packet, separators=(",", ":")).encode()
            pg.require(len(header) < 256 * 1024 - 1, "The runtime target is too large to inspect.")
            send_line(proc, header)
            if mode == "write":
                pg.require(
                    reply_line(proc, 12, 120) == b"ready",
                    "Credential transfer refused before a matching host preflight.",
                )
                protected = json.dumps(values, separators=(",", ":"), ensure_ascii=False).encode()
                pg.require(
                    len(protected) < 65535, "The dedicated runtime credentials exceed the transport limit."
                )
                send_line(proc, protected)
            proc.stdin.close()
            result = json.loads(reply_line(proc, 2048, 120))
            pg.require(proc.wait(timeout=10) == 0, "The runtime operation did not return a confirmed result.")
        finally:
            if proc.poll() is None:
                proc.kill()
    if mode in ("claim-observe", "claim-spend"):
        pg.require(result in ({"claim": "unspent"}, {"claim": "spent"}), "Unexpected service claim reply.")
        return result
    tree = runtime_node.public_tree(packet["profile"])
    allowed = {role + "/" + name for role, names in tree.items() for name in names}
    allowed.update(tree)
    pg.require(
        isinstance(result, dict)
        and set(result) == {"state", "present"}
        and result["state"] in ("absent", "partial", "verified")
        and isinstance(result["present"], list)
        and all(isinstance(s, str) and s in allowed for s in result["present"])
        and result["present"] == sorted(set(result["present"]))
        and (result["state"] != "verified" or set(result["present"]) == allowed),
        "Unexpected runtime inspection reply.",
    )
    return result


def selection(args):
    as_read = copy.copy(args)
    as_read.stage = "check"
    place, db_packet, db_binding, _, db_receipt, db_obs = db_stage.inspect(as_read)
    pg.require(
        db_receipt["state"] == "verified" and db_obs["state"] == "verified",
        "Verify or reconcile the role database credentials before staging the launcher.",
    )
    tool, _ = db_stage.migrate.committed_inputs(args.repo, args.commit)
    _, journal = pg.current_place(args.place)
    resolved = profile.resolve(tool, place, journal, pg.host_fit.rv.read_json(args.config))
    path = args.place.with_name(db_packet["migration"]["database_target"]["name"] + "-runtime-settings.json")
    fresh = args.stage in ("plan", "apply")
    receipt = None if fresh else pg.host_fit.rv.read_json(path)
    if fresh:
        pg.require(not os.path.lexists(path), "A settings attempt exists. Check or reconcile it first.")
    writes = args.stage in ("plan", "apply", "resume")
    values = None
    if writes:
        values, stamps = profile.protected_inputs(args.runtime_key, resolved)
        profile.check_storage(resolved, values)
    else:
        stamps = receipt["input_files"]
    binding = pg.fingerprint([db_binding, db_packet["attempt"], resolved, stamps])
    if receipt is not None:
        pg.require(
            receipt["binding"] == binding
            and receipt["state"] in ("verified", "attempted")
            and isinstance(receipt["attempt"], str)
            and re.fullmatch("[a-f0-9]{32}", receipt["attempt"]),
            "Use the exact original profile, inputs and runtime target.",
        )
    packet = dict(
        profile={k: v for k, v in resolved.items() if k != "state"},
        db_packet=db_packet,
        binding=binding,
        attempt=receipt["attempt"] if receipt else None,
    )
    observed = exchange("observe", place, packet)
    if fresh:
        pg.require(
            observed["state"] == "absent", "Inspect the existing server directory before replacing anything."
        )
    if args.stage == "resume":
        pg.require(
            receipt["state"] == "attempted" and observed["state"] in ("absent", "partial"),
            "Resume requires an incomplete, matching attempt. Reconcile a completed write.",
        )
    return place, packet, stamps, path, receipt, observed, values


def effect(place, packet, observed, resume):
    public = packet["profile"]
    target = packet["db_packet"]["migration"]
    who = "Prepare" if not resume else "Resume preparing"
    summary = (
        f"{who} the private web and worker launchers for commit {target['commit'][:12]} on "
        f"{place['place']['name']} (server {target['server']}, image {target['image'][7:19]}). "
        f"Both roles receive application storage access to {public['storage']['bucket']} in {public['storage']['region']} "
        f"and credentials for mail through {public['shared']['SMTP_HOST']} on port {public['shared']['SMTP_PORT']} "
        f"using the sender domain {public['shared']['MAIL_FROM'].split('@')[1]}. Staff sign-in selection: "
        f"{profile.staff_scope(public)}. The SMTP processing region "
        f"is declared as {public['mail_region']}. Web also receives a generated session secret, sign-in mail settings "
        f"and any required {public['staff']} directory credential. Server and Docker administrators can read the stored "
        "values. The approved transfer uses the tailnet after a fresh server and database identity check. "
        "The files persist on disk. Existing containers and network access stay as they are."
    )
    return dict(
        action="tool-resume-runtime-settings" if resume else "tool-stage-runtime-settings",
        place_sha256=pg.fingerprint(place),
        plan_sha256=pg.fingerprint([packet["binding"], packet["attempt"], observed]),
        effect=summary,
    )


def add_args(parser):
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--place", type=Path, default=Path("hosting/place-record.json"))
    parser.add_argument("--secrets", type=Path)
    parser.add_argument("--database-receipt", type=Path)
    parser.add_argument("--config", type=Path, required=True)


def main(repair_work=None):
    repair_work = [False] if repair_work is None else repair_work
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "stage", nargs="?", default="plan", choices=["plan", "apply", "resume", "check", "reconcile"]
    )
    add_args(parser)
    parser.add_argument("--runtime-key", type=Path, action="append", default=[])
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--repair", action="store_true", help="use a stage command for reviewed repair")
    args = parser.parse_args()
    pg.gate.repair_stage(parser, args, warn=False)
    if (args.stage in ("apply", "resume")) != bool(args.approval):
        parser.error("apply and resume each require a new --approval file")
    place, packet, stamps, path, receipt, observed, values = selection(args)
    if args.stage in ("check", "reconcile"):
        pg.require(
            observed["state"] == "verified", "Runtime settings are incomplete. Inspect the saved attempt."
        )
        if args.stage == "reconcile" and receipt["state"] == "attempted":
            with pg.place_lock(place):
                _, _, _, _, receipt, observed, _ = selection(args)
                pg.require(observed["state"] == "verified", "Runtime settings changed during inspection.")
                pg.save(path, dict(receipt, state="verified"))
        print("Verified both protected role launchers and their configuration files.")
        repair_work[0] = True
        return
    resume = args.stage == "resume"
    reviewed = effect(place, packet, observed, resume)
    pg.gate.effect_sha(reviewed)
    if args.stage == "plan":
        print(reviewed["effect"])
        repair_work[0] = True
        return
    pg.gate.approve_effect(reviewed, args.approval)
    with pg.place_lock(place):
        place, packet, stamps, path, receipt, observed, current_values = selection(args)
        pg.gate.match_effect(effect(place, packet, observed, resume), args.approval)
        pg.require(
            set(values) == set(current_values)
            and all(hmac.compare_digest(values[k].encode(), current_values[k].encode()) for k in values),
            "Runtime inputs changed during review.",
        )
        if not resume:
            packet["attempt"] = secrets.token_hex(16)
            receipt = dict(
                state="attempted", attempt=packet["attempt"], binding=packet["binding"], input_files=stamps
            )
            pg.write_record(receipt, path, lambda _: None)
            repair_work[0] = True
        packet["expected"] = observed
        repair_work[0] = True
        pg.require(
            exchange("write", place, packet, values)["state"] == "verified",
            "Inspect the uncertain settings attempt before retrying.",
        )
        pg.save(path, dict(receipt, state="verified"))
    print("Staged and verified the private role launchers and configuration.")


def cli():
    repair_work = [False]
    try:
        main(repair_work)
    except (pg.Refused, pg.gate.GateRefused, db_stage.migrate.build_image.BuildRefused) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OSError, tarfile.TarError, ParseError, subprocess.SubprocessError):
        print('Could not complete the runtime settings stage. Inspect the original attempt before retrying.', file=sys.stderr)
        sys.exit(1)
    finally:
        if repair_work[0]:
            pg.gate.repair_warning()


if __name__ == "__main__":
    cli()
