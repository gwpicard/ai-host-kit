"""Drive the export command against a simulated signed object-store response and a real private folder."""
from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timezone
from email.utils import format_datetime
from hashlib import sha256
import io
from pathlib import Path
import stat
import sys
import tempfile
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[3]
skills = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / '.agents/skills'
sys.path.insert(0, str(skills / 'change-live/scripts'))
import database_export as app

data = b'PGDMP' + b'synthetic row' * 200_000
tool = {'tool': {'name': 'demo'}, 'residency': 'eu'}
place = {'place': {'name': 'demo-place'}}
storage = {'region': 'fsn1'}
transfer = {'size': len(data), 'uuid': 'job-1'}
modified = datetime.now(timezone.utc).replace(microsecond=0)
transfer.update(created_at=modified.isoformat(), finished_at=modified.isoformat())
retained = dict(key='test-key', version='version-one', size=len(data),
                etag='"test-tag"', modified=modified.isoformat())
client = app.files.S3('https://fsn1.your-objectstorage.com', 'fsn1', ('example', 'synthetic'))


class Reply(io.BytesIO):
    status = 200

    def read(self, size=-1):
        assert 0 < size <= app.MIB
        return super().read(size)


class Store:
    def __init__(self):
        self.payload = data
        self.version = retained['version']
        self.etag = retained['etag']
        self.count = 0

    def open(self, request, timeout):
        parts = urlsplit(request.full_url)
        assert request.get_method() == 'GET' and request.get_header('Authorization')
        assert parts.netloc == 'fsn1.your-objectstorage.com' and parts.path == '/test-bucket/test-key'
        assert parse_qs(parts.query) == {'versionId': [retained['version']]}
        self.count += 1
        reply = Reply(self.payload)
        reply.headers = {'x-amz-version-id': self.version, 'ETag': self.etag, 'Content-Length': str(len(data)),
                         'Last-Modified': format_datetime(modified, usegmt=True)}
        return reply


def refused(operation):
    try:
        operation()
    except (app.pg.Refused, app.pg.gate.GateRefused, OSError, ValueError):
        return
    raise AssertionError('unsafe export succeeded')


def run_tests(work):
    service = Store()
    approval = work / 'confirmed.json'
    selection = (0, 'selected', transfer, tool, place, object(), {'postgres_db': 'demo_db'}, {'uuid': 'database-1'})
    approved = []

    def authorize(review, path):
        # The real terminal gate has its own test. This fixture records the effect it would show.
        app.pg.gate.effect_sha(review)
        approved.append(review)
        app.store({'fixture': True}, path)

    def cli(stage, location='eu', name=None):
        opts = ['export-script', stage, '--work', str(work), '--secrets', 'place.env', '--handover', 'handover.json',
                '--place', 'place-record.json', '--database-receipt', 'database-receipt.json',
                '--backup-key', 'reader.env', '--storage-uuid', 'storage-1', '--backup-bucket', 'test-bucket',
                '--local-region', location]
        if name:
            opts.extend(['--approval', str(name)])
        with patch.object(sys, 'argv', opts), redirect_stdout(io.StringIO()):
            app.main()

    with ExitStack() as stubs:
        stubs.enter_context(patch.object(app.backups, 'latest_transfer', return_value=selection))
        stubs.enter_context(patch.object(app.backups, 'check_bucket', return_value=(client, storage)))
        stubs.enter_context(patch.object(app.backups, 'retained_version', return_value=retained))
        stubs.enter_context(patch.object(app, 'unsigned_denied'))
        stubs.enter_context(patch.object(app.files, 'storage_opener', return_value=service))
        stubs.enter_context(patch.object(app.pg.gate, 'approve_effect', side_effect=authorize))
        def match(review, path):
            assert approved[-1] == review and app.record(path) == {'fixture': True}
        stubs.enter_context(patch.object(app.pg.gate, 'match_effect', side_effect=match))

        refused(lambda: cli('plan', 'other'))
        with patch.dict(transfer, size=app.LIMIT + 1):
            refused(lambda: cli('plan'))
        cli('plan')
        assert not approved and not service.count
        assert app.record(work / app.PLAN)['version'] == 'version-one'
        refused(lambda: cli('export', name=work / app.PLAN))
        with patch.dict(retained, version='different'):
            refused(lambda: cli('export', name=approval))
        with patch.object(app.pg.gate, 'approve_effect', side_effect=app.pg.Refused('cancelled')):
            refused(lambda: cli('export', name=approval))
        assert not service.count and not approval.exists()

        dest = work / app.DUMP
        for num, (field, wrong) in enumerate((
            ('version', 'different'), ('etag', '"wrong"'), ('payload', data[:-1]),
            ('payload', data + b'x'), ('payload', b'other' + data[5:]),
        )):
            with patch.object(service, field, wrong):
                refused(lambda: cli('export', name=work / f'review-{num}.json'))
            assert not dest.exists() and not (work / app.RECEIPT).exists()
            assert not list(work.glob('.database-export-*'))

        outside = work / 'kept'
        outside.write_bytes(b'preserve this')
        dest.symlink_to(outside)
        refused(lambda: cli('export', name=work / 'link-review.json'))
        assert outside.read_bytes() == b'preserve this'
        dest.unlink()
        dest.write_bytes(b'x' * len(data))
        dest.chmod(0o600)
        refused(lambda: cli('export', name=work / 'conflict-review.json'))
        assert dest.read_bytes() == b'x' * len(data)
        dest.unlink()
        cli('export', name=approval)
        assert dest.read_bytes() == data and stat.S_IMODE(dest.stat().st_mode) == 0o600
        receipt = app.record(work / app.RECEIPT)
        assert receipt['dump_sha256'] == sha256(data).hexdigest() and receipt['bytes'] == len(data)
        assert 'entire' in approved[-1]['effect'] and 'database.dump' in approved[-1]['effect']
        assert 'eu' in approved[-1]['effect'] and 'fsn1' in approved[-1]['effect']
        wrong = dict(receipt, selection_sha256='different')
        (work / app.RECEIPT).unlink()
        app.store(wrong, work / app.RECEIPT)
        dest.unlink()
        count = service.count
        refused(lambda: cli('export', name=work / 'stale-receipt.json'))
        assert service.count == count and not dest.exists()
        (work / app.RECEIPT).unlink()
        app.store(receipt, work / app.RECEIPT)
        cli('export', name=work / 'second-review.json')
        assert app.record(work / app.RECEIPT) == receipt
        (work / app.RECEIPT).unlink()
        cli('export', name=work / 'recover-review.json')
        assert app.record(work / app.RECEIPT)['dump_sha256'] == receipt['dump_sha256']


with tempfile.TemporaryDirectory() as folder:
    run_tests(Path(folder))
print('Database export verified exact-version reads, declared residency, approval, bounded bytes and private recovery.')
