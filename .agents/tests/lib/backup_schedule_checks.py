"""Use the real schedule command and server marker with local transports and temporary state."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT/'.agents/skills'
sys.path.insert(0,str(skills/'change-live/scripts'))
import backup_schedule as app

body = app.settings('my_db', 'my-storage', 12, 7, 24)
assert body['frequency'] == '0 */12 * * *' and body['database_backup_retention_days_s3'] == 7
assert app.settings('my_db', 'my-storage', 12, 2147483647, 24)['database_backup_retention_days_s3'] == 2147483647
for period,retention in [(48,7),(12,0),(24,7),(12,2147483648)]:
    try:
        app.settings('my_db', 'my-storage', period, retention, 12)
    except app.pg.Refused:
        pass
    else:
        raise AssertionError('unsupported interval or retention')
binding = dict(database_uuid='my-db', body=body, region='fsn1', endpoint='https://fsn1.your-objectstorage.com')
place = {'infrastructure':{'server_id':12,'tailnet_ipv4':'100.75.0.1'}}
effect = dict(action='tool-schedule-backup', place_sha256='1'*64,plan_sha256=app.pg.fingerprint(binding),
              effect='Schedule the selected backup.')
assert app.pg.gate.effect_sha(effect)


class Api:
    def __init__(self):
        self.rows = []
        self.sent = 0
        self.coolify_token = 'fixture'

    def coolify_url(self, route):
        assert route == 'databases/my-db/backups'
        return route

    def request(self, method, route, token):
        assert method == 'GET' and token == self.coolify_token
        return self.rows

    def coolify_write(self, method, route, payload, uuid):
        assert (method,route,uuid) == ('POST','databases/{uuid}/backups','my-db') and payload == body
        self.sent += 1
        self.rows.append(dict(payload,uuid='my-schedule'))
        raise TimeoutError('response lost')


with tempfile.TemporaryDirectory() as temp:
    folder=Path(temp); api=Api()
    # Execute the shipped remote marker with isolated filesystem and metadata substitutes.
    # The remote storage layout, exclusive creation and digest comparison run unchanged.
    from remote_claim import MARKER
    code=MARKER.replace("Path('/var/lib/ai-host-kit-' + purpose + '-claims')",repr(str(folder/'remote')))
    code=code.replace("root = "+repr(str(folder/'remote')),"root = Path("+repr(str(folder/'remote'))+")")
    code=code.replace('response.read(64).decode().strip()',"'12'").replace(
        "with opener.open('http://169.254.169.254/hetzner/v1/metadata/instance-id', timeout=4) as response:",'if True:')
    code=code.replace('info.st_uid != 0','info.st_uid != os.getuid()')
    def marker(_, selected, action):
        subprocess.run([sys.executable,'-c',code,action,'12',selected['database_uuid'],app.pg.fingerprint(selected),'backup'],
                       check=True,capture_output=True,timeout=5)
    path=folder/'backup-schedule-my-db.json'
    selection=(place,api,binding,effect)
    def cli(stage,argv=()):
        with patch.object(app,'target',return_value=selection), patch.object(app,'marker',side_effect=marker), \
             patch.object(app.pg,'place_lock',return_value=contextlib.nullcontext()), \
             patch.object(sys,'argv',['schedule',stage,'--place',str(folder/'place.json'),'--handover','h',
                        '--database-receipt','db','--backup-key','r','--backup-bucket','b','--storage-uuid','my-storage',
                        '--interval-hours','12','--retention-days','7',*argv]),contextlib.redirect_stdout(io.StringIO()):
            app.main()
    cli('plan')
    assert api.sent == 0 and not path.exists()
    with patch.object(app.pg.gate,'approve_effect',side_effect=app.pg.gate.GateRefused('cancelled')):
        try:
            cli('create',['--approval',str(folder/'approval.json')])
        except app.pg.gate.GateRefused:
            pass
        else:
            raise AssertionError('cancelled approval created a schedule')
    assert not path.exists()
    with patch.object(app.pg.gate,'approve_effect'), patch.object(app.pg.gate,'match_effect'):
        try:
            cli('create',['--approval',str(folder/'approved')])
        except TimeoutError:
            pass
    assert api.sent == 1 and app.pg.host_fit.rv.read_json(path)['state']=='attempted'
    cli('reconcile')
    assert app.pg.host_fit.rv.read_json(path)['uuid']=='my-schedule'
    for change in [dict(s3_storage_uuids=['other']),dict(enabled=1),dict(frequency='0 0 * * *'),
                   dict(database_backup_retention_days_s3=1),dict(uuid='other')]:
        api.rows=[dict(body,uuid='my-schedule') | change]
        try:
            cli('reconcile')
        except app.pg.Refused:
            pass
        else:
            raise AssertionError(change)
    api.rows=[]
    with patch.object(app,'marker',side_effect=marker):
        try:
            app.create(place,api,binding,folder/'other-machine-attempt')
        except subprocess.CalledProcessError:
            pass
        else:
            raise AssertionError('a different checkout submitted a second backup')
    assert api.sent==1
print('Passed schedule planning, cancellation, lost response, exact reconciliation, changed settings and cross-checkout duplicate refusal.')
