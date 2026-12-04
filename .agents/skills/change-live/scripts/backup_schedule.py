"""Plan, create or reconcile the first Coolify S3 backup schedule for a verified private database."""
import argparse
import os
import shlex
from pathlib import Path
import subprocess
import sys
from urllib.error import URLError
from xml.etree import ElementTree

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'check-live/scripts'))
import backup_status as backups
from backup_status import pg


def settings(database, storage, interval, retention, recovery_window):
    pg.require(interval in (1, 6, 12, 24) and interval <= recovery_window,
               'Choose a supported backup interval within the declared data loss window.')
    pg.require(type(retention) is int and 1 <= retention <= 2147483647,
               'Choose a positive retention period that Coolify can store in its signed integer field.')
    cron = {1: '0 * * * *', 6: '0 */6 * * *', 12: '0 */12 * * *', 24: '0 0 * * *'}[interval]
    return dict(enabled=True, save_s3=True, dump_all=False, frequency=cron, databases_to_backup=database,
                s3_storage_uuids=[pg.identity(storage)], disable_local_backup=True,
                database_backup_retention_days_s3=retention, database_backup_retention_amount_s3=0,
                database_backup_retention_max_storage_s3=0)


def target(args):
    tool = pg.host_fit.handover(args.handover)
    place, api, db = pg.load_target(args, tool)
    record = pg.host_fit.rv.read_json(args.database_receipt)
    pg.require(record.get('state') == 'verified', 'Select a verified database receipt.')
    pg.verify(place, api, db, record)
    endpoint, region, key_set = backups.check_bucket(args, api, tool, for_schedule=True)
    body = settings(db['postgres_db'], args.storage_uuid, args.interval_hours, args.retention_days,
                    tool['recovery']['max_data_loss_hours'])
    binding = dict(database_uuid=pg.identity(record['uuid']), handover=pg.fingerprint(tool), bucket=args.backup_bucket,
                   place=pg.fingerprint(place), endpoint=endpoint, region=region, protected_key_set=key_set, body=body)
    effect = dict(action='tool-schedule-backup', place_sha256=binding['place'], plan_sha256=pg.fingerprint(binding),
                  effect=(f"Schedule recurring backups of database {db['postgres_db']} ({record['uuid']}) on "
                          f"{place['place']['name']} to {args.backup_bucket} in {region} through Coolify storage {args.storage_uuid}. "
                          f"Coolify runs {body['frequency']} in its scheduler time zone, sends the database contents "
                          f"to that bucket and applies {args.retention_days} days of remote retention. "
                          "Host Kit keeps a one-use marker on the recorded server to prevent duplicate creates. "
                          "Each backup can incur storage and transfer charges. Backup readers can read the stored data. "
                          "Coolify uses temporary local disk for each dump. Old remote backups can be deleted. "
                          "Versioned objects can continue to occupy space. Application files need separate backups."))
    return place, api, binding, effect


def inventory(api, binding):
    route = 'databases/' + binding['database_uuid'] + '/backups'
    rows = api.request('GET', api.coolify_url(route), api.coolify_token)
    pg.require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows),
               'The database backup schedule list could not be checked.')
    return rows


def observed(api, binding, expected_uuid):
    rows = inventory(api, binding)
    pg.require(len(rows) == 1, 'Expected one schedule on this database. Inspect Coolify before any further change.')
    row = rows[0]
    for name, value in binding['body'].items():
        actual = row.get(name)
        if isinstance(value, bool):
            matches = actual is value
        elif type(value) is int:
            matches = type(actual) in (int, float) and actual == value
        else:
            matches = actual == value
        pg.require(matches, 'The schedule settings differ from the approved configuration.')
    uuid = pg.identity(row.get('uuid'))
    pg.require(expected_uuid is None or uuid == expected_uuid, 'The observed schedule identity differs from the saved one.')
    return uuid


# An exclusive remote directory limits this database to one create across operators.
# Checking the instance in the same SSH invocation binds the marker to the selected server.
MARKER = r"""
import os, stat, sys, urllib.request
from pathlib import Path
stage, server_id, database, digest = sys.argv[1:]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open('http://169.254.169.254/hetzner/v1/metadata/instance-id', timeout=4) as response:
    if response.read(64).decode().strip() != server_id: sys.exit(1)
root = Path('/var/lib/ai-host-kit-backup-claims')
if stage == 'spend': root.mkdir(mode=0o700, exist_ok=True)
directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
info = os.fstat(directory)
if info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700: sys.exit(1)
if stage == 'spend':
    os.mkdir(database, 0o700, dir_fd=directory)
    os.fsync(directory)
db = os.open(database, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
if stage == 'spend':
    fd = os.open('effect', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=db)
    with os.fdopen(fd, 'w') as stream:
        stream.write(digest); stream.flush(); os.fsync(stream.fileno())
    os.fsync(db)
else:
    fd = os.open('effect', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=db)
    if not stat.S_ISREG(os.fstat(fd).st_mode) or os.read(fd, 65).decode() != digest: sys.exit(1)
"""


def claim_marker(place, slot, digest, stage):
    infra = place['infrastructure']
    args = ['python3', '-c', MARKER, stage, str(infra['server_id']), pg.identity(slot), digest]
    host = 'root@' + pg.tailnet_address(infra['tailnet_ipv4'])
    result = subprocess.run(['tailscale', 'ssh', host, shlex.join(args)], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=pg.tailscale_env(), timeout=20)
    pg.require(result.returncode == 0, 'Could not verify the one-use backup marker on this server. Inspect the attempt.')


def marker(place, binding, stage):
    claim_marker(place, binding['database_uuid'], pg.fingerprint(binding), stage)


def create(place, api, binding, path):
    pg.require(not os.path.lexists(path), 'A schedule attempt is recorded. Use reconcile before any further change.')
    pg.require(not inventory(api, binding), 'A schedule already exists. Inspect it with the backup status check.')
    receipt = dict(state='attempted', binding_sha256=pg.fingerprint(binding))
    pg.write_record(receipt, path, lambda _: None)
    marker(place, binding, 'spend')
    uid = api.coolify_write('POST', 'databases/{uuid}/backups', binding['body'], binding['database_uuid'])
    receipt.update(state='submitted', uuid=pg.identity(uid))
    pg.save(path, receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['plan','create','reconcile'])
    for name in ('place','handover','database-receipt','backup-key'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--application-files', type=Path, action='append', nargs=2, default=[], metavar=('FILE_PLAN', 'APP_KEY'))
    for name in ('storage-uuid','backup-bucket'):
        parser.add_argument('--'+name, required=True)
    parser.add_argument('--interval-hours', type=int, required=True, choices=[1,6,12,24])
    parser.add_argument('--retention-days', type=int, required=True)
    parser.add_argument('--approval', type=Path)
    parser.add_argument('--secrets', type=Path)
    args = parser.parse_args()
    if (args.stage == 'create') != bool(args.approval):
        parser.error('Only create takes a new approval path.')
    place, api, binding, effect = target(args)
    path = args.place.with_name('backup-schedule-' + binding['database_uuid'] + '.json')
    pg.gate.effect_sha(effect)
    if args.stage in ('plan', 'create'):
        pg.require(not os.path.lexists(path) and not inventory(api, binding),
                   'A schedule or local attempt exists. Inspect it before another change.')
    if args.stage == 'plan':
        print(effect['effect'])
        return
    if args.stage == 'create':
        pg.gate.approve_effect(effect, args.approval)
    with pg.place_lock(place):
        place, api, binding, current = target(args)
        pg.require(current == effect, 'The target or backup settings changed.')
        if args.stage == 'create':
            pg.gate.match_effect(current, args.approval)
            receipt = create(place, api, binding, path)
        else:
            receipt = pg.host_fit.rv.read_json(path)
        pg.require(receipt.get('state') in ('attempted','submitted','observed') and
                   receipt.get('binding_sha256') == pg.fingerprint(binding), 'The saved attempt belongs to a different target.')
        marker(place, binding, 'read')
        uuid = observed(api, binding, receipt.get('uuid'))
        pg.save(path, dict(receipt, state='observed', uuid=uuid))
    print('Observed the configured schedule. Check its first completed transfer and rehearse a restore.')


if __name__ == '__main__':
    try:
        main()
    except (pg.Refused, pg.gate.GateRefused) as exc:
        sys.exit(str(exc))
    except (ElementTree.ParseError, OSError, URLError, ValueError, KeyError, TypeError, AttributeError,
            RecursionError, subprocess.SubprocessError):
        sys.exit('Could not complete the schedule check. Inspect any recorded attempt before retrying.')
