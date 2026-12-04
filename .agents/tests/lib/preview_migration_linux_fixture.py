"""Trusted Linux fixture process. The host executes only this trial's approved Docker operations."""

import json
import os
from pathlib import Path
import queue
import sys
import threading
import uuid

sys.dont_write_bytecode = True
import migration_node as node
import preview_migration_node as confined

phase = "fixture startup"
answers = {}
lock = threading.Lock()


def reader():
    for line in sys.stdin:
        reply = json.loads(line)
        with lock:
            answers[reply["id"]].put(reply)


def ask(command, data=None, timeout=30, env=None):
    request = uuid.uuid4().hex
    answer = queue.Queue(1)
    with lock:
        answers[request] = answer
        print(
            json.dumps(
                {
                    "id": request,
                    "cmd": command,
                    "data": data,
                    "timeout": timeout,
                    "migration_url": env.get("MIGRATION_DATABASE_URL") if env else None,
                }
            ),
            flush=True,
        )
    reply = answer.get(timeout=timeout + 20)
    with lock:
        del answers[request]
    if not reply["ok"]:
        raise RuntimeError("The bounded fixture command failed.")
    return reply["output"].strip()


def main(packet):
    global phase
    target = packet["target"]
    # Mounted at the engine's Linux path so its real source directory is available for a readonly bind.
    base = Path(packet["root"])
    assert (
        base.is_absolute()
        and base.parent.name == packet["volume"]
        and base.name == "_data"
        and not list(base.iterdir())
    )
    db = confined.PreviewDatabase(target)
    name, label, _ = confined.layout(db)
    work = base / "w"  # Keep the Unix socket below Linux’s sockaddr_un path limit.
    confined.layout = lambda selected: (name, label, work)
    node.run = ask
    confined.subprocess.check_output = lambda cmd, *, env, stderr, text, timeout: ask(
        cmd, timeout=timeout, env=env
    )
    store = base / (".ai-host-kit-" + db.uuid + "-db")
    phase = "empty database check"
    db.empty()
    os.umask(0o077)
    phase = "database role setup"
    db.provision(store)
    phase = "application migration"
    db.migrate(store, target["attachment"]["network"], packet["address"])
    assert not work.exists()
    phase = "SQL, role and queue verification"
    counts = db.verify(store)
    roles = {"web": ["DATABASE_URL", "AUTH_DATABASE_URL"], "worker": ["DATABASE_URL"]}
    handoff = {"roles": roles, "attempt": "b" * 32}
    phase = "role settings handoff"
    observed = node.role_credentials("credentials-observe", db, store, handoff)
    assert observed["state"] == "absent"
    staged = node.role_credentials("credentials-write", db, store, dict(handoff, expected=observed))
    assert staged["state"] == "verified" and len(staged["present"]) == 4
    print(json.dumps({"complete": counts, "staged": True, "removed_socket": True}), flush=True)


if __name__ == "__main__":
    packet = json.loads(sys.stdin.readline())
    threading.Thread(target=reader, daemon=True).start()
    try:
        main(packet)
        os._exit(0)  # The independent stdin reader belongs to the test transport.
    except Exception as exc:
        # Redact SQL, command arguments, provider replies and credentials even on failure.
        import traceback

        frame = traceback.extract_tb(exc.__traceback__)[-1]
        print(
            json.dumps(
                {"fixture_error": [phase, type(exc).__name__, Path(frame.filename).name, frame.lineno]}
            ),
            flush=True,
        )
        os._exit(1)
