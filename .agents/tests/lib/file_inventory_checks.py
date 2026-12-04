"""Exercise the bounded live inventory without a database, storage or Docker service."""

import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

root = Path(__file__).resolve().parents[3]
skills = Path(os.environ.get("HOST_KIT_TEST_SKILLS", root / ".agents/skills"))
sys.path.insert(0, str(skills / "change-live/scripts"))
import file_inventory as f


def refused(fn):
    try:
        fn()
    except (ValueError, f.pg.Refused, OSError):
        return
    raise AssertionError("Expected the inventory to refuse the input.")


def check(work):
    tool = dict(
        tool=dict(name="app"),
        residency="eu",
        files=dict(port="s3", buckets=[dict(name="alpha", private=True), dict(name="beta", private=True)]),
    )
    place = dict(place=dict(name="trial"), infrastructure=dict(server_id=1, tailnet_ipv4="100.90.10.11"))
    make = lambda name: dict(
        target=dict(
            tool="app",
            place="trial",
            place_sha256=f.pg.fingerprint(place),
            handover_sha256=f.pg.fingerprint(tool),
            region="fsn1",
            bucket="bucket-" + name,
            state=dict(bucket="state"),
            declared=name,
        )
    )
    plans = [make("alpha"), make("beta")]
    scopes = f.buckets(tool, place, plans)
    a, b = list(scopes)
    ident = lambda n: "00000000-0000-4000-8000-" + f"{n:012x}"
    payload = lambda n, scope: (ident(n) + "|" + scope + "\n").encode()
    assert f.rows(b"", scopes) == []
    assert len(f.rows(b"".join(payload(i, a) for i in range(f.LIMIT)), scopes)) == f.LIMIT
    for bad in (
        b"bad\n",
        payload(1, "f" * 64),
        payload(2, b) + payload(1, a),
        payload(1, a) * 2,
        b"".join(payload(i, a) for i in range(f.LIMIT + 1)),
    ):
        refused(lambda: f.rows(bad, scopes))
    for wrong in (
        plans[:1],
        plans[:1] * 2,
        [plans[0], dict(target=dict(plans[1]["target"], bucket="bucket-alpha"))],
        [plans[0], dict(target=dict(plans[1]["target"], place="other"))],
    ):
        refused(lambda: f.buckets(tool, place, wrong))
    paths = []
    for i, plan in enumerate(plans):
        p = work / f"plan-{i}.json"
        p.write_text(json.dumps(plan))
        p.chmod(0o600)
        paths.append(p)
    args = SimpleNamespace(
        application_plan=paths,
        local_region="uk",
        handover=work / "handover.json",
        database_receipt=work / "db.json",
    )
    receipt = dict(state="verified", uuid="resource1")
    with (
        patch.object(f.pg.host_fit, "handover", return_value=tool),
        patch.object(
            f.pg, "load_target", return_value=(place, "provider", dict(postgres_db="appdb"))
        ) as load,
        patch.object(f.pg.host_fit.rv, "read_json", return_value=receipt),
        patch.object(f.pg, "verify") as checked,
        patch.object(f.pair.subprocess, "run") as ssh,
    ):
        refused(lambda: f.inspect(args, work))
        assert not load.called
        args.local_region = "eu"
        ssh.return_value = SimpleNamespace(returncode=1, stdout=b"")
        refused(lambda: f.inspect(args, work))
        ssh.return_value = SimpleNamespace(returncode=0, stdout=payload(1, a) + payload(2, b))
        assert f.inspect(args, work) == 2
        command = ssh.call_args.args[0][-1]
        assert "BEGIN READ ONLY" in command and "ORDER BY id LIMIT 1001" in command
        assert (
            not any(word in command for word in ("title", "owner_id", "SELECT *")) and checked.call_count == 2
        )
        refused(lambda: f.inspect(args, work))
    report = work / f.INVENTORY
    assert report.stat().st_mode & 0o077 == 0
    data = json.loads(report.read_bytes())
    assert data["files"] == [
        dict(declared="alpha", key="files/" + ident(1)),
        dict(declared="beta", key="files/" + ident(2)),
    ]
    assert "backup_verified" not in data and "bucket-alpha" not in report.read_text()
    assert f.select(work, 2) == ("beta", "object-2.key") and f.select(work, 2) == ("beta", "object-2.key")
    key = work / "object-2.key"
    assert key.read_bytes() == ("files/" + ident(2) + "\n").encode() and key.stat().st_mode & 0o077 == 0
    key.write_bytes(b"changed")
    refused(lambda: f.select(work, 2))
    refused(lambda: f.select(work, 0))
    refused(lambda: f.select(work, 3))


with tempfile.TemporaryDirectory() as work:
    check(Path(work))
print(
    "Verified bounded read-only discovery, multiple buckets, empty and oversized inventories, strict scope matching and private capture key selection."
)
