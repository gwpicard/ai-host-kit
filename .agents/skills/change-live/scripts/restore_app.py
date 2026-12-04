"""Verify recovered file access through a selected application revision on an isolated local target."""

import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

sys.dont_write_bytecode = True
import restore_pair as pair
from file_backup import pg, private_folder, record
from restore_drill import (
    Scratch,
    LocalServices,
    Refused,
    POSTGRES,
    RUSTFS,
    require,
    inputs,
    save,
    verify_restores,
    wait_ready,
)
import restore_reader


def isolated_access(services, selected, original, manifest):
    # The original row was compared in both restores. Relocate one scratch copy
    # because the application's storage scope deliberately binds it to its original bucket.
    scratch = services.scratch
    mark = secrets.token_hex(12)
    owner_email, other_email, no_invite = [
        name + "-" + mark + "@example.invalid" for name in ("owner", "other", "absent")
    ]
    password = secrets.token_hex(24)
    auth_password = secrets.token_hex(24)
    owner, row_id = original["owner_id"], manifest["row_id"]
    require(
        re.fullmatch(pair.UUID, owner)
        and re.fullmatch(pair.UUID, row_id)
        and re.fullmatch(pair.SHA, original["storage_scope"]),
        "The observed file owner or storage scope is invalid.",
    )
    endpoint, region, bucket = "http://127.0.0.1:9000", "us-east-1", "recovered-copy"
    scope = pg.fingerprint(["s3", endpoint, region, bucket])
    services.sql(
        "postgres",
        f"ALTER ROLE tool_app LOGIN PASSWORD '{password}'; ALTER ROLE tool_auth LOGIN PASSWORD '{auth_password}';",
    )
    # Keep the original file owner UUID. Use new fixture invitations and email
    # addresses in scratch so no real session, password or mail account is needed.
    result = services.sql(
        "recovered",
        f"""
BEGIN;
UPDATE public.files SET storage_scope='{scope}' WHERE id='{row_id}'::uuid AND storage_scope='{original["storage_scope"]}';
INSERT INTO sign_in."user"(id,name,email,role,kind) VALUES ('{owner}'::uuid, 'Scratch file owner', '{owner_email}', 'viewer','outsider')
  ON CONFLICT (id) DO UPDATE SET email=EXCLUDED.email, role='viewer', kind='outsider';
INSERT INTO sign_in.invitations(email,"expiresAt") VALUES ('{owner_email}',now()+interval '1 hour'),('{other_email}',now()+interval '1 hour');
SELECT count(*) FROM public.files WHERE id='{row_id}'::uuid AND owner_id='{owner}'::uuid AND storage_scope='{scope}';
COMMIT;""",
    )
    require(result == b"1", "Could not relocate the selected owner’s row to the isolated recovery bucket.")
    request = dict(
        ownerEmail=owner_email,
        otherEmail=other_email,
        uninvitedEmail=no_invite,
        ownerId=owner,
        rowId=row_id,
        sha256=manifest["file_sha256"],
    )
    with runner(services, selected, "recovered", bucket, password, auth_password) as reader:
        output = scratch.docker(
            "exec", "-i", reader, "node", "/app/reader.mjs", data=json.dumps(request).encode()
        )
        require(
            output.strip() == b"owner-read other-user-refused uninvited-refused",
            "The application did not establish all three access outcomes.",
        )


@contextmanager
def runner(services, selected, database, bucket, password, auth_password):
    scratch = services.scratch
    endpoint, region = "http://127.0.0.1:9000", "us-east-1"
    # The probe gets only restricted scratch DB accounts and the disposable object store's credentials.
    scratch.env.update(
        DATABASE_URL=f"postgresql://tool_app:{password}@127.0.0.1:5432/{database}",
        AUTH_DATABASE_URL=f"postgresql://tool_auth:{auth_password}@127.0.0.1:5432/{database}",
        FILES_S3_ENDPOINT=endpoint,
        FILES_S3_BUCKET=bucket,
        FILES_S3_REGION=region,
        FILES_ADAPTER="s3",
        FILES_S3_FORCE_PATH_STYLE="true",
        AWS_ACCESS_KEY_ID=scratch.env["RUSTFS_ACCESS_KEY"],
        AWS_SECRET_ACCESS_KEY=scratch.env["RUSTFS_SECRET_KEY"],
    )
    env_names = (
        "DATABASE_URL",
        "AUTH_DATABASE_URL",
        "FILES_S3_ENDPOINT",
        "FILES_S3_BUCKET",
        "FILES_S3_REGION",
        "FILES_ADAPTER",
        "FILES_S3_FORCE_PATH_STYLE",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
    )
    opts = ["--entrypoint", "node", "--read-only", "--cap-drop", "ALL", "--tmpfs", "/tmp:size=8m"]
    for name in env_names:
        opts.extend(["-e", name])
    with scratch.container(
        "app", opts, selected["image"], "-e", "setInterval(() => {}, 60000)", join=services.pg
    ) as reader:
        yield reader


@contextmanager
def cluster(scratch):
    key, password = secrets.token_hex(20), secrets.token_hex(32)
    scratch.env.update(
        RUSTFS_ACCESS_KEY=key,
        RUSTFS_SECRET_KEY=password,
        POSTGRES_PASSWORD=secrets.token_hex(24),
        POSTGRES_INITDB_ARGS="--auth-host=scram-sha-256 --auth-local=trust",
    )
    with ExitStack() as stack:
        pg_id = stack.enter_context(
            scratch.container(
                "database",
                [
                    "--tmpfs",
                    "/var/lib/postgresql/data:size=400m",
                    "-e",
                    "POSTGRES_PASSWORD",
                    "-e",
                    "POSTGRES_INITDB_ARGS",
                ],
                POSTGRES,
            )
        )
        s3 = stack.enter_context(
            scratch.container(
                "objects",
                [
                    "--tmpfs",
                    "/data:size=64m,uid=10001,gid=10001",
                    "--tmpfs",
                    "/logs:size=8m,uid=10001,gid=10001",
                    "-e",
                    "RUSTFS_ACCESS_KEY",
                    "-e",
                    "RUSTFS_SECRET_KEY",
                    "-e",
                    "RUSTFS_CONSOLE_ENABLE=false",
                ],
                RUSTFS,
                "/data",
                join=pg_id,
            )
        )
        services = LocalServices(scratch, pg_id, s3, (key, password))
        wait_ready(services)
        rules = services.sql(
            "postgres",
            """SELECT count(*) FROM pg_hba_file_rules
            WHERE error IS NOT NULL OR (type LIKE 'host%' AND auth_method NOT IN ('scram-sha-256','reject'));""",
        )
        require(
            rules == b"0", "Scratch TCP connections must require passwords before the application can run."
        )
        services.sql("postgres", "CREATE ROLE tool_app; CREATE ROLE tool_owner; CREATE ROLE tool_auth;")
        yield services


def exercise(scratch, selected, original, manifest, dump, obj):
    with cluster(scratch) as services:
        verify_restores(services, manifest, dump, obj)
        isolated_access(services, selected, original, manifest)


def execute(work, local_region, reader_receipt, deployment_receipt, approval, destination):
    binding = pair.verified_inputs(work, local_region)
    manifest = binding["manifest"]
    require(manifest == record(work / "restore.json"), "Prepare the matching restore manifest first.")
    require(
        not os.path.lexists(destination)
        and destination.parent.resolve() == work
        and approval.parent.resolve() == work
        and not os.path.lexists(approval)
        and approval != destination,
        "Choose two different new file paths in the private restore folder.",
    )
    for path in (approval, destination):
        require(
            path.name not in ("object.bin", "database.dump", "restore.json"),
            "Choose new approval and result filenames.",
        )
    scratch = Scratch()
    selected = restore_reader.verified(scratch, reader_receipt)
    original, db = binding["source"], binding["database_plan"]
    deployed = pg.host_fit.rv.read_json(deployment_receipt)
    health = deployed.get("checks", {}).get("health", {})
    require(
        deployed.get("state") == "verified"
        and deployed.get("commit") == selected["source_commit"]
        and selected["handover_sha256"] == db["handover_sha256"]
        and deployed.get("access") == "private"
        and (
            deployed.get("database_uuid") == db["database_uuid"]
            if "database_uuid" in deployed
            else original.get("legacy_deployment_sha256") == pg.fingerprint(deployed)
        )
        and deployed.get("service") == manifest["tool"]
        and deployed.get("place") == manifest["place"]
        and re.fullmatch("sha256:[0-9a-f]{64}", deployed.get("image_id", ""))
        and all(
            health.get(k) == v
            for k, v in dict(status="ok", commit=selected["source_commit"], database="ok", jobs="ok").items()
        ),
        "The reader must match the verified deployment revision, place, tool and exported handover.",
    )
    review = dict(
        action="tool-run-restore-reader",
        place_sha256=db["place_sha256"],
        receipt_sha256=pg.fingerprint([binding, selected, deployed, str(work), local_region]),
        effect=f"Restore the entire {db['database']} backup for {manifest['tool']} on {manifest['place']} "
        f"and one private file to isolated local containers in the declared location {local_region}. "
        f"Run the application reader built from source revision {selected['source_commit'][:12]} on the recovered "
        "database. The application code can read data allowed to the scratch app and sign-in accounts. "
        "It uses fresh local credentials. Delete the selected row and object in the first scratch restore, "
        "restore them again, and test the file owner and two outside identities. Remove all scratch containers when finished.",
    )
    pg.gate.approve_effect(review, approval)
    pg.gate.match_effect(review, approval)
    m, dump, obj = inputs(work)
    require(
        m == manifest and pair.verified_inputs(work, local_region) == binding,
        "Recovery inputs changed during review.",
    )
    start = time.monotonic()
    exercise(scratch, selected, original, manifest, dump, obj)
    save(
        destination,
        dict(
            scope="isolated-starter-application-file",
            tool=manifest["tool"],
            place=manifest["place"],
            source_commit=selected["source_commit"],
            image=selected["image"],
            handover_sha256=db["handover_sha256"],
            reader_receipt=pg.fingerprint(selected),
            deployment_receipt=pg.fingerprint(deployed),
            database_export=binding["database_export"],
            file_export=binding["file_export"],
            row_observation=pg.fingerprint(original),
            location=local_region,
            at=datetime.now(timezone.utc).isoformat(),
            duration_seconds=round(time.monotonic() - start, 3),
            selected_row_and_file_restored=True,
            scratch_owner_read=True,
            scratch_other_viewer_refused=True,
            scratch_uninvited_refused=True,
            point_in_time_snapshot_verified=False,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("work", "reader-receipt", "deployment-receipt", "approval", "receipt"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--local-region", required=True, choices=("eu", "uk", "other"))
    args = parser.parse_args()
    try:
        execute(
            private_folder(args.work),
            args.local_region,
            args.reader_receipt,
            args.deployment_receipt,
            args.approval,
            args.receipt,
        )
    except (pg.Refused, pg.gate.GateRefused, Refused) as exc:
        sys.exit(str(exc))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
        sys.exit("Could not complete the isolated application check. Output was withheld.")
    print(
        "The restored file owner could read the bytes. A different signed-in viewer was refused. An uninvited address received no link."
    )
