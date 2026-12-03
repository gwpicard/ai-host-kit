"""Pinned Coolify 4.7.5 returns execution history in each database schedule."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'.agents/skills/check-live/scripts'))
import backup_status as checks

now=datetime.now(timezone.utc)
stamp=(now-timedelta(hours=1)).isoformat()
run=dict(status='success',s3_uploaded=True,size=100,s3_storage_deleted=False,database_name='tool',created_at=stamp,finished_at=stamp)
config=dict(enabled=True,save_s3=True,dump_all=False,databases_to_backup='tool',frequency='0 4 * * *',
            s3_storage_uuids=['my-store'],executions=[run],updated_at=stamp)


def outcome(schedules,storage='my-store'):
    return checks.inspect(schedules,'tool',storage,24,now)[0]


assert outcome([config]) == 0
assert outcome([]) == outcome([config],None) == 2
for changed in [dict(enabled=False),dict(updated_at=now.isoformat()),dict(save_s3=False),dict(dump_all=True),dict(databases_to_backup='other'),
                dict(s3_storage_uuids=['other']),dict(s3_storage_uuids=['my-store','someone-else'])]:
    assert outcome([dict(config,**changed)]) == 2
for changes in [dict(status='failed'),dict(s3_uploaded=False),dict(s3_uploaded=None),dict(size=0),dict(s3_storage_deleted=True),
                dict(created_at=(now-timedelta(days=2)).isoformat()),dict(finished_at=(now+timedelta(days=1)).isoformat())]:
    assert outcome([dict(config,updated_at=(now-timedelta(days=3)).isoformat(),executions=[dict(run,**changes)])]) == 1
assert outcome([dict(config,executions=[dict(run,database_name='other')])])==2
later_failure=dict(run,created_at=now.isoformat(),s3_uploaded=False)
assert outcome([dict(config,executions=[run,later_failure])])==1
print('Passed verification of the database, destination, freshness and latest transfer outcome, including a failed upload with a successful local dump.')
