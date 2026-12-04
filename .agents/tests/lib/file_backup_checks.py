"""Drive one exact-version recovery through the real CLI with in-memory S3 transport."""

import contextlib
from email.utils import format_datetime
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import shutil
import stat
import sys
import tempfile
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / '.agents/skills'
sys.path.insert(0, str(skills / 'change-live/scripts'))
import file_backup as app

tool = {'tool': {'name': 'kit-test'}, 'residency': 'eu'}
place = {'place': {'name': 'test-place'}}
pairs = {role: (role + '-key', role + '-secret') for role in ('app', 'writer', 'reader')}
endpoint = 'https://fsn1.your-objectstorage.com'
clients = {role: app.files.S3(endpoint, 'fsn1', pair) for role, pair in pairs.items()}
state = app.files.S3(endpoint, 'fsn1', pairs['app'])
stamp = datetime.now(timezone.utc).replace(microsecond=0)
modified = format_datetime(stamp, usegmt=True)
source_key = 'private/sample.bin'
source_data = bytes(range(251)) * 38
etag = '"' + hashlib.md5(source_data).hexdigest() + '"'
target = {
    'declared': 'uploads',
    'bucket': 'app-bucket',
    'region': 'fsn1',
    'state': {'endpoint': endpoint, 'region': 'fsn1', 'bucket': 'state-bucket', 'key': 'state'},
}


class Transport:
    def __init__(self):
        self.data = source_data
        self.modified = modified
        self.files = {}
        self.puts = 0
        self.external_race = False
        self.lost = False
        self.deny = True
        self.uncertain = False
        self.source_public = False
        self.leak_source_to = set()
        self.leak_state = False
        self.leak_dest = False
        self.override_sha = False
        self.wrong_meta = False
        self.requests = []

    def send(self, req, limit=4096):
        route = urlsplit(req.full_url)
        bucket, _, key = route.path.removeprefix('/').partition('/')
        query = parse_qs(route.query, keep_blank_values=True)
        method = req.get_method()
        auth = req.get_header('Authorization', '')
        actors = [name for name, pair in pairs.items() if 'Credential=' + pair[0] + '/' in auth]
        actor = actors[0] if actors else None
        self.requests.append((actor, method, bucket, key, query))
        if bucket == 'state-bucket':
            assert actor == 'writer' and method == 'HEAD'
            return (200 if self.leak_state else 403), {}, b''
        if bucket == 'app-bucket':
            assert key == source_key
            if actor is None:
                return (200 if self.source_public else 403), {}, b''
            if actor != 'app':
                return (200 if actor in self.leak_source_to else 403), {}, b''
            if self.data is None:
                return 404, {}, b''
            headers = {'ETag': etag, 'Content-Length': str(len(self.data)), 'Last-Modified': self.modified}
            if method == 'HEAD':
                return 200, headers, b''
            assert method == 'GET' and req.get_header('If-match') == etag
            return 200, headers, self.data[: limit + 1]
        assert bucket == 'backup-bucket'
        if actor is None:
            return (403 if self.deny else 200), {}, b''
        if actor == 'app':
            return (200 if self.leak_dest else 403), {}, b''
        if not key and method == 'HEAD':
            assert actor == 'writer'
            return 200, {}, b''
        if not key:
            assert method == 'GET' and actor == 'reader' and query.get('max-keys') == ['2']
            prefix = query['prefix'][0]
            assert prefix.startswith('ai-host-kit-files/')
            root = ET.Element('ListVersionsResult')
            for tag, text in [('Name', bucket), ('Prefix', prefix), ('IsTruncated', 'false')]:
                ET.SubElement(root, tag).text = text
            for number, row in enumerate(self.files.get(prefix, [])):
                node = ET.SubElement(root, 'Version')
                for k, v in dict(
                    Key=prefix,
                    VersionId=row['id'],
                    IsLatest='true' if number == 0 else 'false',
                    Size=str(len(row['data'])),
                    LastModified=stamp.isoformat(),
                    ETag='"abc"',
                ).items():
                    ET.SubElement(node, k).text = v
            return 200, {}, ET.tostring(root)
        if method == 'PUT':
            assert actor == 'writer' and key.startswith('ai-host-kit-files/') and not query
            self.puts += 1
            if self.external_race:
                self.files[key] = [dict(data=b'prior file', id='prior-version', plan='independent')]
            if not self.uncertain:
                self.files.setdefault(key, []).insert(
                    0, dict(data=req.data, id='v-' + str(self.puts), plan=req.get_header('X-amz-meta-capture'))
                )
            if self.lost:
                raise TimeoutError('response lost')
            return 200, {'x-amz-version-id': 'v-' + str(self.puts)}, b''
        assert actor == 'reader' and method == 'GET'
        row = next((r for r in self.files.get(key, []) if r['id'] == query['versionId'][0]), None)
        if row is None:
            return 404, {}, b''
        headers = {
            'Content-Length': str(len(row['data'])),
            'x-amz-version-id': row['id'],
            'x-amz-meta-capture': 'other' if self.wrong_meta else row['plan'],
        }
        return 200, headers, b'corrupt' if self.override_sha else row['data'][: limit + 1]


def refused(action):
    try:
        action()
    except (app.pg.Refused, ValueError, OSError):
        return
    raise AssertionError('unsafe action passed')


with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    evidence = root / 'evidence'
    evidence.mkdir(0o700)
    app.store({'target': target}, root / 'app-plan')
    (root / 'file-key').write_text(source_key + '\n')
    (root / 'file-key').chmod(0o600)
    keypaths = {root / (name + '.env'): value for name, value in pairs.items()}

    class Coolify:
        def coolify_version(self):
            return app.pg.PINS['coolify']

    fixture = Transport()
    claims = {}

    def claim(place_arg, binding, mode):
        assert place_arg == place
        name = app.backup_key(binding)
        if mode == 'spend':
            app.pg.require(name not in claims, 'Already spent.')
            claims[name] = app.pg.fingerprint(binding)
        else:
            assert mode == 'check'
            app.pg.require(claims.get(name) == app.pg.fingerprint(binding), 'Claim mismatch.')

    def approve(effect, path):
        app.pg.gate.effect_sha(effect)
        app.store({'effect': effect}, path)

    def cli(stage, work=evidence, extra=()):
        argv = [
            'file_backup',
            stage,
            '--work',
            str(work),
            '--backup-key',
            str(root / 'reader.env'),
            '--place',
            'p',
            '--handover',
            'h',
            '--local-region',
            'eu',
        ]
        if stage in ('capture', 'plan'):
            argv += [
                '--writer-key',
                str(root / 'writer.env'),
                '--object-file',
                str(root / 'file-key'),
                '--backup-bucket',
                'backup-bucket',
                '--storage-uuid',
                'storage-id',
                '--declared',
                'uploads',
                '--application-files',
                str(root / 'app-plan'),
                str(root / 'app.env'),
            ]
        if stage in ('capture', 'export'):
            argv += ['--approval', str(work / (stage + '-approval'))]
        with patch.object(sys, 'argv', argv + list(extra)), contextlib.redirect_stdout(io.StringIO()):
            app.main()

    with contextlib.ExitStack() as stack:

        def mock(obj, name, **kwargs):
            return stack.enter_context(patch.object(obj, name, **kwargs))

        mock(app.pg.host_fit, 'handover', return_value=tool)
        mock(app.pg.host_fit, 'read', return_value=place)
        mock(app.pg, 'current_place', return_value=(place, {}))
        mock(app.pg, 'bootstrap')
        mock(app.pg.gate, 'configure_secrets')
        mock(app.pg, 'hidden_value', return_value='scoped-test-value')
        mock(app.pg, 'API', return_value=Coolify())
        keys = app.pg.fingerprint(sorted([pairs['reader'][0], pairs['writer'][0]]))
        mock(app.backups, 'check_bucket', return_value=(endpoint, 'fsn1', keys))
        mock(app.backups, 's3_pair', side_effect=lambda path: keypaths[path])
        mock(app.files, 'select', return_value=(place, target, clients['app'], state))
        mock(app.files, 'preflight')
        mock(app.files, 'send', side_effect=fixture.send)
        mock(app, 'claim', side_effect=claim)
        mock(app.pg.gate, 'approve_effect', side_effect=approve)
        mock(
            app.pg.gate,
            'match_effect',
            side_effect=lambda effect, path: app.pg.require(app.record(path)['effect'] == effect, 'mismatch'),
        )
        refused(lambda: cli('plan', extra=('--local-region', 'other')))
        assert not fixture.requests
        for field in ('source_public', 'leak_dest', 'leak_state'):
            setattr(fixture, field, True)
            refused(lambda: cli('plan'))
            setattr(fixture, field, False)
        for role in ('reader', 'writer'):
            fixture.leak_source_to = {role}
            refused(lambda: cli('plan'))
        fixture.leak_source_to = set()
        assert not list(evidence.iterdir()) and fixture.puts == 0
        cli('plan')
        plan = app.record(evidence / 'plan.json')
        assert (
            plan['source']['key'] == source_key
            and plan['source']['size'] == len(source_data)
            and fixture.puts == 0
        )
        refused(lambda: cli('capture', extra=('--local-region', 'other')))
        assert not (evidence / 'capture-approval').exists()
        duplicate = root / 'copied'
        duplicate.mkdir(0o700)
        shutil.copy2(evidence / 'plan.json', duplicate / 'plan.json')
        changed = root / 'changed'
        changed.mkdir(0o700)
        shutil.copy2(evidence / 'plan.json', changed / 'plan.json')
        fixture.modified = 'Mon, 01 Jan 2001 00:00:00 GMT'
        refused(lambda: cli('capture', changed))
        assert not (changed / 'attempt.json').exists()
        fixture.modified = modified
        with patch.object(app.pg.gate, 'approve_effect', side_effect=app.pg.gate.GateRefused('cancelled')):
            try:
                cli('capture')
            except app.pg.gate.GateRefused:
                pass
            else:
                raise AssertionError('cancelled capture proceeded')
        assert not claims and fixture.puts == 0
        fixture.lost = True
        refused(lambda: cli('capture'))
        assert (
            fixture.puts == 1 and (evidence / 'attempt.json').exists() and not (evidence / 'backup.json').exists()
        )
        before = len(fixture.requests)
        refused(lambda: cli('reconcile', extra=('--local-region', 'other')))
        assert len(fixture.requests) == before
        cli('reconcile')
        assert fixture.puts == 1
        refused(lambda: cli('capture', duplicate))
        assert fixture.puts == 1
        row = fixture.files[app.backup_key(plan)][0]
        fixture.files[app.backup_key(plan)].append(dict(row, id='extra'))
        refused(lambda: cli('reconcile'))
        fixture.files[app.backup_key(plan)].pop()
        fixture.data = None
        backup = app.record(evidence / 'backup.json')
        assert backup['sha256'] == app.digest(source_data) and backup['version'] == 'v-1'

        def read():
            app.read_version(clients['reader'], plan, backup['version'], backup)

        for field in ('wrong_meta', 'override_sha'):
            setattr(fixture, field, True)
            refused(read)
            setattr(fixture, field, False)
        fixture.deny = False
        refused(read)
        fixture.deny = True
        refused(lambda: app.read_version(clients['reader'], plan, 'missing', backup))
        fixture.requests.clear()
        with (
            patch.object(app, 'selection', side_effect=AssertionError('source used during recovery')),
            patch.object(app, 'claim', side_effect=AssertionError('source host required during recovery')),
        ):
            refused(lambda: cli('export', extra=('--local-region', 'other')))
            assert not (evidence / 'export-approval').exists() and not fixture.requests
            cli('export')
        assert (evidence / 'object.bin').read_bytes() == source_data and all(
            entry[2] == 'backup-bucket' for entry in fixture.requests
        )
        assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in evidence.iterdir())
        assert not any(path.read_bytes().find(pairs['app'][1].encode()) >= 0 for path in evidence.iterdir())
        exported = evidence / 'file-restore-receipt.json'
        proof = app.record(exported)
        for field in ('local_region', 'destination_sha256'):
            exported.write_text(json.dumps({key: value for key, value in proof.items() if key != field}))
            refused(lambda: app.export(evidence, plan, clients['reader'], backup, 'eu'))
        legacy = {key: value for key, value in proof.items() if key not in ('local_region', 'destination_sha256')}
        exported.write_text(json.dumps(legacy))
        app.export(evidence, plan, clients['reader'], backup, 'eu')
        assert app.record(exported) == legacy
        (evidence / 'object.bin').write_bytes(b'local edits')
        refused(lambda: app.export(evidence, plan, clients['reader'], backup, 'eu'))
        assert (evidence / 'object.bin').read_bytes() == b'local edits'
        fixture.lost = False
        fixture.data = source_data
        fresh = root / 'fresh'
        fresh.mkdir(0o700)
        cli('plan', fresh)
        cli('capture', fresh)
        assert fixture.puts == 2 and app.record(fresh / 'uploaded.json')['version'] == 'v-2'
        app.pg.save(
            fresh / 'uploaded.json',
            {'binding': app.pg.fingerprint(app.record(fresh / 'plan.json')), 'version': 'wrong'},
        )
        refused(lambda: cli('reconcile', fresh))
        race = root / 'race'
        race.mkdir(0o700)
        cli('plan', race)
        fixture.external_race = True
        refused(lambda: cli('capture', race))
        refused(lambda: cli('reconcile', race))
        versions = fixture.files[app.backup_key(app.record(race / 'plan.json'))]
        assert [row['data'] for row in versions] == [source_data, b'prior file'] and not (
            race / 'backup.json'
        ).exists()
        fixture.external_race = False
        empty = root / 'empty'
        empty.mkdir(0o700)
        fixture.data = b''
        cli('plan', empty)
        cli('capture', empty)
        cli('export', empty)
        assert (empty / 'object.bin').read_bytes() == b''
        fixture.data = source_data
        absent = root / 'absent'
        absent.mkdir(0o700)
        cli('plan', absent)
        fixture.lost = True
        fixture.uncertain = True
        refused(lambda: cli('capture', absent))
        refused(lambda: cli('reconcile', absent))
        assert not (absent / 'backup.json').exists()
    evidence.chmod(0o755)
    refused(lambda: app.private_folder(evidence))
    evidence.chmod(0o700)
    (evidence / '.git').touch()
    refused(lambda: app.private_folder(evidence))
    headers = {'ETag': etag, 'Last-Modified': modified, 'Content-Length': str(app.LIMIT)}
    assert app.revision(headers)['size'] == app.LIMIT
    refused(lambda: app.revision(dict(headers, **{'Content-Length': str(app.LIMIT + 1)})))
    refused(lambda: app.revision(dict(headers, **{'x-amz-version-id': 'unexpected-version'})))
    for name in ('../secret', 'dir//file', '/abs', 'a?target', 'a\nb'):
        refused(lambda: app.object_name(name))
print(
    'Passed approved capture, privacy and credential separation, uncertain writes, exact-version export without the source, and owner-only evidence.'
)
