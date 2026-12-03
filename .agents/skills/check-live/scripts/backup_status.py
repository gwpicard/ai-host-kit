"""Read the PostgreSQL backup schedule and its latest transfer status in the recorded Coolify place."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys
import subprocess
from urllib.error import URLError

sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'go-live/scripts'))
import postgres as pg


def timestamp(value):
    stamp = datetime.fromisoformat(value.replace('Z','+00:00'))
    pg.require(stamp.tzinfo is not None, 'The execution has an unreadable timestamp.')
    return stamp


def inspect(schedules, database, storage, max_hours, now):
    pg.require(isinstance(schedules,list) and all(isinstance(s,dict) for s in schedules),
               'Coolify returned an unreadable backup schedule list.')
    if not schedules:
        return 2,'No Coolify backup schedule exists for this database.'
    if storage is None:
        return 2,f'Coolify returned {len(schedules)} schedule(s). Select the intended Coolify storage UUID to verify the transfer.'
    pg.identity(storage)
    matches = [s for s in schedules if s.get('enabled') is True and s.get('save_s3') is True
               and s.get('dump_all') is False and s.get('databases_to_backup') in (None,'',database,[database])
               and s.get('s3_storage_uuids') == [storage]]
    if len(matches) != 1:
        return 2,'Expected one enabled single-database schedule writing to the selected storage destination.'
    schedule=matches[0]
    pg.require(isinstance(schedule.get('frequency'),str) and schedule['frequency'].strip(),
               'The selected schedule has no recorded frequency.')
    executions=schedule.get('executions')
    pg.require(isinstance(executions,list) and all(isinstance(e,dict) for e in executions),
               'The schedule execution history could not be read.')
    candidates=[e for e in executions if e.get('database_name') == database]
    if not candidates:
        return 2,'The selected schedule has no recorded execution for this database.'
    latest=max(candidates,key=lambda e:timestamp(e['created_at']))
    started=timestamp(latest['created_at'])
    if sum(timestamp(e['created_at']) == started for e in candidates) != 1 or timestamp(schedule['updated_at']) > started:
        return 2,'The latest transfer cannot be matched to the current schedule settings.'
    if (latest.get('status') != 'success' or latest.get('s3_uploaded') is not True
            or latest.get('s3_storage_deleted') is not False or type(latest.get('size')) is not int or latest['size'] <= 0):
        return 1,'The latest database execution lacks a successful transfer to the selected storage destination.'
    finished=timestamp(latest['finished_at'])
    if not started <= finished <= now or (now-started).total_seconds() > max_hours*3600:
        return 1,'The latest database transfer is outside the declared recovery window.'
    return 0,'Coolify reports a successful database transfer within the recovery window. Object versioning, file backups and restoration remain unverified.'


def check(args):
    tool=pg.host_fit.handover(args.handover)
    place,api,body=pg.load_target(args,tool)
    receipt=pg.host_fit.rv.read_json(args.database_receipt)
    pg.require(receipt.get('state') == 'verified','Use a verified private database receipt.')
    pg.verify(place,api,body,receipt)
    route='databases/'+pg.identity(receipt['uuid'])+'/backups'
    schedules=api.request('GET',api.coolify_url(route),api.coolify_token)
    return inspect(schedules,body['postgres_db'],args.storage_uuid,tool['recovery']['max_data_loss_hours'],datetime.now(timezone.utc))


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('handover','place','database-receipt'):
        parser.add_argument('--'+name,required=True,type=Path)
    parser.add_argument('--storage-uuid')
    parser.add_argument('--secrets',type=Path)
    try:
        code,message=check(parser.parse_args())
    except pg.Refused as exc:
        code,message=2,str(exc)
    except (ValueError,TypeError,KeyError,AttributeError,OSError,RecursionError,URLError,subprocess.SubprocessError):
        code,message=2,'Could not verify the selected database and its Coolify backup schedule.'
    print(message)
    sys.exit(code)
