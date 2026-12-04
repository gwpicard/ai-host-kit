"""List the private S3 objects referenced by the installed starter's current database rows."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
import restore_pair as pair
from file_backup import pg, private_folder, read_private, record, require_local_region
from recovery_window import save_once

INVENTORY = "application-file-inventory.json"
LIMIT = 1000
# Bound both the SQL result and each returned field. Unknown, invalid and oversized inventories fail as a whole.
SQL = f"""BEGIN READ ONLY; SET LOCAL statement_timeout = '5s';
SELECT id::text || '|' || CASE WHEN storage_scope ~ '^[0-9a-f]{{64}}$' THEN storage_scope ELSE 'invalid' END
FROM public.files ORDER BY id LIMIT {LIMIT + 1}; COMMIT;"""


def buckets(tool, place, plans):
    spec = tool["files"]
    named = {b["name"] for b in spec["buckets"] if b["private"] is True}
    pg.require(
        spec["port"] == "s3" and named and len(named) == len(spec["buckets"]),
        "Select a starter with declared private S3 buckets.",
    )
    mapped = {}
    for plan in plans:
        t = plan["target"]
        pg.require(
            t["tool"] == tool["tool"]["name"]
            and t["place"] == place["place"]["name"]
            and t["handover_sha256"] == pg.fingerprint(tool)
            and t["place_sha256"] == pg.fingerprint(place)
            and t["declared"] in named
            and t["declared"] not in mapped.values(),
            "Each application file plan must match one declared bucket, place and handover.",
        )
        pg.require(
            re.fullmatch("[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", t["bucket"])
            and ".." not in t["bucket"]
            and t["bucket"] != t["state"]["bucket"],
            "Select a supported application bucket separate from state.",
        )
        scope = pair.storage_scope(t["region"], t["bucket"])
        pg.require(scope not in mapped, "Two file plans identify the same physical storage scope.")
        mapped[scope] = t["declared"]
    pg.require(
        set(mapped.values()) == named, "Supply a matching application file plan for every declared bucket."
    )
    return mapped


def rows(output, mapped):
    lines = output.decode("ascii").splitlines()
    pg.require(
        len(lines) <= LIMIT, "This inventory exceeds the bounded row count. No partial result was saved."
    )
    values = []
    previous = ""
    for line in lines:
        match = re.fullmatch("(" + pair.UUID + r")\|(" + pair.SHA + ")", line)
        pg.require(
            match and match[1] > previous and match[2] in mapped,
            "A file row is duplicated, out of order or has an unknown storage scope.",
        )
        values.append(dict(declared=mapped[match[2]], key="files/" + match[1]))
        previous = match[1]
    return values


def inspect(args, work):
    pg.require(not os.path.lexists(work / INVENTORY), "Use a fresh private directory for this observation.")
    tool = pg.host_fit.handover(args.handover)
    require_local_region(tool, args.local_region)
    place, api, target = pg.load_target(args, tool)
    mapped = buckets(tool, place, [record(p) for p in args.application_plan])
    db = pg.host_fit.rv.read_json(args.database_receipt)
    pg.require(db.get("state") == "verified", "Select a verified database receipt.")
    pg.verify(place, api, target, db)
    uuid = pg.identity(db["uuid"])
    before = datetime.now(timezone.utc).isoformat()
    selected = rows(pair.read_source_sql(place, uuid, target["postgres_db"], SQL), mapped)
    result = dict(
        scope="observed-starter-file-references",
        observed_after=before,
        observed_before=datetime.now(timezone.utc).isoformat(),
        handover_sha256=pg.fingerprint(tool),
        place_sha256=pg.fingerprint(place),
        database_uuid=uuid,
        local_region=args.local_region,
        files=selected,
    )
    save_once(work, INVENTORY, result)
    return len(selected)


def select(work, number):
    inventory = json.loads(read_private(work / INVENTORY, 1024 * 1024))
    values = inventory["files"]
    pg.require(
        inventory["scope"] == "observed-starter-file-references" and 1 <= number <= len(values) <= LIMIT,
        "Choose a file number from the private inventory.",
    )
    selected = values[number - 1]
    key = selected["key"]
    name = selected["declared"]
    pg.require(
        re.fullmatch("files/" + pair.UUID, key) and re.fullmatch("[a-z][a-z0-9]*(?:-[a-z0-9]+)*", name),
        "The selected inventory entry has an invalid key or bucket name.",
    )
    path = work / ("object-" + str(number) + ".key")
    expected = (key + "\n").encode()
    if not os.path.lexists(path):
        with tempfile.NamedTemporaryFile(dir=work) as out:
            out.write(expected)
            out.flush()
            os.fsync(out.fileno())
            try:
                os.link(out.name, path)
            except FileExistsError:
                pass
    pg.require(
        read_private(path, len(expected)) == expected, "The existing object key file differs from this entry."
    )
    return name, path.name


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="stage", required=True)
    observe = sub.add_parser("inspect")
    choose = sub.add_parser("select")
    for one in (observe, choose):
        one.add_argument("--work", type=Path, required=True)
    for name in ("handover", "place", "database-receipt"):
        observe.add_argument("--" + name, type=Path, required=True)
    observe.add_argument("--local-region", choices=("eu", "uk", "other"), required=True)
    observe.add_argument("--application-plan", type=Path, action="append", required=True)
    observe.add_argument("--secrets", type=Path)
    choose.add_argument("--number", type=int, required=True)
    args = p.parse_args()
    work = private_folder(args.work)
    if args.stage == "inspect":
        print(f"Saved {inspect(args, work)} application file references in the private inventory.")
    else:
        declared, name = select(work, args.number)
        print(f"Use {name} as the object file for the declared bucket {declared}.")


if __name__ == "__main__":
    try:
        main()
    except (
        pg.Refused,
        pair.drill.Refused,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
    ):
        sys.exit("Could not establish the file inventory. Private inputs withheld.")
