"""Bound two fixed hosting operations to native approval and durable step claims.

Consumers own provider selection, request construction and independent read-back.
This module never executes plan input, opens SSH or reads a provider credential.
The local files and remote transport are trusted, not an external signer.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import copy
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys
import termios
import uuid

sys.dont_write_bytecode = True

STEPS = {
    'finish-place-v1': ('claim', 'project', 'docktail', 'oauth-id', 'oauth-secret',
                        'start-docktail', 'register', 'start-register', 'record'),
    'deploy-private-v1': ('database', 'migrate', 'files', 'database-credentials',
                         'settings', 'create-service', 'start-service'),
}
BINDINGS = ('target', 'source', 'access', 'budget', 'dataflow', 'credentials')
REVIEW = ('effect', 'target', 'cost', 'access', 'data', 'irreversible')
TYPES = ('identity', 'positive-integer', 'sha256', 'boolean')
OUTPUTS = {
    'claim': {'team_id': 'identity', 'server_uuid': 'identity', 'destination_uuid': 'identity',
              'credential_binding': 'sha256', 'verified': 'boolean'},
    'project': {'project_uuid': 'identity', 'environment_uuid': 'identity', 'environment_id': 'identity'},
    'docktail': {'service_uuid': 'identity'}, 'register': {'service_uuid': 'identity'},
    'oauth-id': {'verified': 'boolean'}, 'oauth-secret': {'verified': 'boolean'},
    'start-docktail': {'verified': 'boolean'}, 'start-register': {'verified': 'boolean'},
    'record': {'verified': 'boolean'},
    'database': {'database_uuid': 'identity'}, 'migrate': {'migration_sha256': 'sha256'},
    'files': {'file_proof_sha256': 'sha256'},
    'database-credentials': {'credentials_sha256': 'sha256'},
    'settings': {'settings_sha256': 'sha256'}, 'create-service': {'service_uuid': 'identity'},
    'start-service': {'healthy': 'boolean'},
}
MAX_BYTES = 512 * 1024
ZERO = '0' * 64
_RECORDS = None


class OperationRefused(ValueError):
    """Fixed text callers can report without disclosing rejected values."""


def require(condition, message):
    if not condition:
        raise OperationRefused(message)


def canonical(value):
    try:
        data = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError):
        raise OperationRefused('Operation data is not bounded JSON. Values are withheld.') from None
    require(len(data) <= MAX_BYTES, 'Operation data exceeds the supported size. Values are withheld.')
    return data


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def short_hash(sha):
    return '-'.join(sha[n:n + 4] for n in (0, 4, 8))


def _json(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, 'Operation JSON contains a duplicate field. Values are withheld.')
            result[key] = value
        return result
    try:
        return json.loads(data, object_pairs_hook=unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(OperationRefused('Non-finite JSON is refused.')))
    except (ValueError, UnicodeError, RecursionError):
        raise OperationRefused('Operation JSON could not be read. Values are withheld.') from None


def _records():
    global _RECORDS
    if _RECORDS is not None:
        return _RECORDS
    base = Path(__file__).resolve().parents[1]
    candidates = (base / 'resources/record_validation.py',)
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location('_operation_records', path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _RECORDS = module
            return _RECORDS
    raise OperationRefused('The operation record reader is missing.')


def _schema(name, value):
    base = Path(__file__).resolve().parents[1]
    # Installed skills share the application's filesystem. Application contracts
    # must never shadow the kit's own approval and operation schemas.
    paths = [base / ('resources/contracts/' + name + '.schema.json')]
    paths = [p for p in paths if p.is_file()]
    require(bool(paths), 'The operation schema is missing. Update the installed kit.')
    records = _records()
    loaded = records.dependencies()
    require(loaded is not None, 'Install the bundled schema requirements before using operations.')
    validator, formats = loaded
    try:
        schema = _json(paths[0].read_bytes())
        validator.check_schema(schema)
        require(not list(validator(schema, format_checker=formats).iter_errors(value)),
                'Operation record does not meet its closed schema. Values are withheld.')
    except (OSError, UnicodeError):
        raise OperationRefused('The operation schema could not be read.') from None


def _safe(value, key='', depth=0):
    require(depth <= 24, 'Operation data is nested too deeply.')
    records = _records()
    if isinstance(value, dict):
        for name, child in value.items():
            require(isinstance(name, str) and not list(records.secret_fields(name, field_name=True)),
                    'Operation data may contain a secret field name. Values are withheld.')
            _safe(child, name, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _safe(child, key, depth + 1)
    elif isinstance(value, str):
        digest = re.fullmatch(r'[0-9a-f]{64}', value)
        public_hash = digest and (key.endswith('sha256') or key.endswith('_binding') or key in BINDINGS
                                  or key == 'resource_slot')
        public_revision = key == 'commit' and re.fullmatch(r'[0-9a-f]{40}', value)
        public_image = key in ('image', 'image_id') and re.fullmatch(r'sha256:[0-9a-f]{64}', value)
        require(not any(ord(c) < 32 and c not in '\n\t' for c in value), 'Operation text has unsafe control characters.')
        require(not re.search(r'[A-Za-z][A-Za-z0-9+.-]*://[^\s]*[@?#%\\]', value),
                'Operation reference contains unsafe URL fields. Values are withheld.')
        require(public_hash or public_revision or public_image or not list(records.secret_fields(value)),
                'Operation data may contain a secret. Values are withheld.')
    else:
        require(value is None or type(value) in (bool, int), 'Operation literals must use supported JSON types.')


def _time(value):
    try:
        require(isinstance(value, str) and re.fullmatch(
            r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)', value),
            'Operation time must include a timezone.')
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        require(parsed.tzinfo is not None, 'Operation time must include a timezone.')
        return parsed
    except (ValueError, TypeError):
        raise OperationRefused('Operation time is malformed.') from None


def _now(now=None):
    result = now or datetime.now(timezone.utc)
    require(isinstance(result, datetime) and result.tzinfo is not None, 'Use an aware operation clock.')
    return result


def _binding_check(bindings):
    require(isinstance(bindings, dict) and set(bindings) == set(BINDINGS)
            and all(isinstance(v, str) and re.fullmatch(r'[0-9a-f]{64}', v) for v in bindings.values()),
            'Supply every current operation binding. Values are withheld.')


def _template(value, earlier, depth=0):
    require(depth <= 24, 'Operation input template is nested too deeply.')
    if isinstance(value, dict):
        if '$output' in value:
            ref = value.get('$output')
            require(set(value) == {'$output'} and isinstance(ref, dict)
                    and set(ref) == {'step', 'field', 'type'} and ref.get('step') in earlier
                    and earlier[ref['step']].get(ref.get('field')) == ref.get('type') and ref.get('type') in TYPES,
                    'An operation output reference is unknown, untyped or not from an earlier step.')
        else:
            require(all(isinstance(k, str) and not k.startswith('$') for k in value),
                    'Reserved operation input fields are refused.')
            for child in value.values():
                _template(child, earlier, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _template(child, earlier, depth + 1)
    else:
        require(value is None or type(value) in (str, bool, int), 'Unsupported operation input literal.')


def validate_plan(plan):
    canonical(plan)
    _schema('operation-plan', plan)
    _binding_check(plan['bindings'])
    require(tuple(s['id'] for s in plan['steps']) == STEPS[plan['kind']],
            'The operation must contain every supported step once in its fixed order.')
    created, expires = _time(plan['created_at']), _time(plan['expires_at'])
    require(timedelta(0) < expires - created <= timedelta(hours=24),
            'Operation validity must be positive and no longer than one day.')
    earlier = {}
    for step in plan['steps']:
        allowed = OUTPUTS[step['id']]
        require(bool(step['outputs']) and all(allowed.get(k) == v for k, v in step['outputs'].items()),
                'The step declares an unsupported output field or type.')
        _template(step['inputs'], earlier)
        earlier[step['id']] = step['outputs']
    _safe(plan)


def make_plan(kind, *, bindings, steps, review, resource_slot, operation_id=None, created_at=None, expires_at=None):
    created = _time(created_at) if created_at else _now()
    value = dict(schema_version='1.0', operation_id=operation_id or uuid.uuid4().hex, kind=kind,
                 created_at=created.isoformat(), expires_at=expires_at or (created + timedelta(hours=24)).isoformat(),
                 resource_slot=resource_slot, bindings=copy.deepcopy(bindings),
                 steps=copy.deepcopy(steps), review=copy.deepcopy(review))
    validate_plan(value)
    return value


def render(plan):
    validate_plan(plan)
    return ('\n'.join(plan['review'][k] for k in REVIEW)
            + '\nSteps: ' + ', '.join(STEPS[plan['kind']])
            + '\nValid until: ' + plan['expires_at']
            + '\nOperation checksum: ' + short_hash(fingerprint(plan)) + '\n')


def _approval(plan, approval):
    validate_plan(plan)
    value = _read_private(approval) if isinstance(approval, (str, Path)) else copy.deepcopy(approval)
    _schema('operation-approval', value)
    require(value['operation_id'] == plan['operation_id'] and value['kind'] == plan['kind']
            and value['plan_sha256'] == fingerprint(plan)
            and value['review_sha256'] == fingerprint(plan['review']) and value['expires_at'] == plan['expires_at']
            and value['confirmation'] == 'approve ' + short_hash(fingerprint(plan)),
            'Native approval differs from this operation.')
    _safe(value)
    approved = _time(value['approved_at'])
    require(_time(plan['created_at']) <= approved < _time(plan['expires_at']),
            'Native approval time is outside this operation.')
    return value


def match_approval(plan, approval, *, now=None):
    value = _approval(plan, approval)
    at = _now(now)
    require(_time(value['approved_at']) <= at < _time(plan['expires_at']),
            'Native approval is future-dated or expired. Review a new bounded operation.')
    return value


def approve(plan, destination, gate, *, now=None):
    original = copy.deepcopy(plan)
    validate_plan(original)
    at = _now(now)
    require(_time(original['created_at']) <= at < _time(original['expires_at']),
            'The operation is future-dated or expired. Prepare it again.')
    sha = fingerprint(original)
    with gate.terminal() as tty:
        tty.write(render(original))
        tty.flush()
        termios.tcflush(tty.fileno(), termios.TCIFLUSH)
        require(gate.checksum_input(tty, short_hash(sha)) == short_hash(sha), 'The native operation checksum did not match.')
        words = gate.typed(tty, 'Your words, optional; Enter skips (shown): ', optional=True)
        require(words == '' or gate.safe_words(words), 'Operation approval words are unsafe. Values are withheld.')
    require(fingerprint(plan) == sha, 'The operation changed during review. Prepare it again.')
    value = dict(schema_version='1.0', operation_id=original['operation_id'], kind=original['kind'],
                 plan_sha256=sha, review_sha256=fingerprint(original['review']), approved_at=at.isoformat(),
                 expires_at=original['expires_at'], method='foreground-operation', confirmation='approve ' + short_hash(sha), words=words)
    match_approval(original, value, now=_now(now))
    _write_private(destination, value, exclusive=True)
    return value


def _private_directory(path, *, create=False):
    path = Path(path).absolute()
    _safe_ancestors(path)
    try:
        if create:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = path.lstat()
    except OSError:
        raise OperationRefused('The private operation directory is missing or could not be inspected.') from None
    require(stat.S_ISDIR(info.st_mode) and not path.is_symlink() and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o700, 'Use a private owned operation directory with mode 700.')
    return path


def _safe_ancestors(path):
    # Refuse substituted parents. Callers may resolve an intentional system alias
    # before choosing the path; arbitrary symlink parents are never followed here.
    for parent in Path(path).absolute().parents:
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        require(stat.S_ISDIR(info.st_mode) and not parent.is_symlink()
                and info.st_uid in (0, os.getuid()), 'Operation records have an unsafe parent directory.')
        require(not info.st_mode & 0o022 or (info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)),
                'Operation records have a writable parent directory.')


def _read_private(path):
    try:
        _safe_ancestors(path)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size <= MAX_BYTES,
                    'Operation records must be owned regular files with mode 600.')
            return _json(stream.read(MAX_BYTES + 1))
    except OSError:
        raise OperationRefused('The private operation record could not be read.') from None


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_private(path, value, *, exclusive=False):
    path = Path(path)
    _private_directory(path.parent)
    data = canonical(value) + b'\n'
    require(not path.is_symlink(), 'An operation record must not be a symlink.')
    temporary = path if exclusive else path.with_name('.pending-' + uuid.uuid4().hex)
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if not exclusive:
            os.replace(temporary, path)
        _sync_directory(path.parent)
    except OSError:
        raise OperationRefused('The operation record could not be saved exclusively. Inspect the retained attempt.') from None
    finally:
        if not exclusive and temporary.exists():
            temporary.unlink()


RECEIPT_FIELDS = {'schema_version', 'operation_id', 'kind', 'resource_slot', 'plan_sha256', 'approval_sha256', 'step', 'index',
                  'inputs_sha256', 'parent_sha256', 'state', 'write_state', 'outputs', 'evidence_sha256',
                  'created_at', 'updated_at'}


def _receipt_check(receipt):
    require(isinstance(receipt, dict) and set(receipt) == RECEIPT_FIELDS
            and receipt.get('schema_version') == '1.0' and receipt.get('kind') in STEPS,
            'The operation receipt has unsupported fields.')
    require(isinstance(receipt['operation_id'], str) and re.fullmatch(r'[0-9a-f]{32}', receipt['operation_id'])
            and type(receipt['index']) is int and 0 <= receipt['index'] < len(STEPS[receipt['kind']])
            and STEPS[receipt['kind']][receipt['index']] == receipt['step'], 'The receipt identifies an unsupported step.')
    require(all(isinstance(receipt[k], str) and re.fullmatch(r'[0-9a-f]{64}', receipt[k])
                for k in ('resource_slot', 'plan_sha256', 'approval_sha256', 'inputs_sha256'))
            and (receipt['parent_sha256'] is None or isinstance(receipt['parent_sha256'], str)
                 and re.fullmatch(r'[0-9a-f]{64}', receipt['parent_sha256'])), 'The receipt binding is malformed.')
    require(receipt['state'] in ('uncertain', 'completed') and receipt['write_state'] in ('not-sent', 'dispatched')
            and isinstance(receipt['outputs'], dict), 'The receipt state is unsupported.')
    if receipt['state'] == 'uncertain':
        require(not receipt['outputs'] and receipt['evidence_sha256'] is None,
                'An uncertain receipt cannot expose completed outputs.')
    else:
        require(receipt['write_state'] == 'dispatched' and isinstance(receipt['evidence_sha256'], str)
                and re.fullmatch(r'[0-9a-f]{64}', receipt['evidence_sha256']), 'A completed receipt needs read-back evidence.')
        declarations = OUTPUTS[receipt['step']]
        require(bool(receipt['outputs']) and all(k in declarations and _typed(v, declarations[k])
                for k, v in receipt['outputs'].items()), 'The receipt has unknown or malformed typed outputs.')
    require(_time(receipt['updated_at']) >= _time(receipt['created_at']), 'The receipt times are inconsistent.')
    canonical(receipt)


def _immutable(receipt):
    return {k: v for k, v in receipt.items() if k not in ('state', 'write_state', 'outputs', 'evidence_sha256', 'updated_at')}


def _advance(before, after):
    _receipt_check(after)
    require(_immutable(before) == _immutable(after) and before['state'] == 'uncertain',
            'The receipt cannot replace an immutable or completed attempt.')
    require((before['write_state'] == 'not-sent' and after['write_state'] == 'dispatched'
             and after['state'] == 'uncertain') or
            (before['write_state'] == 'dispatched' and after['state'] == 'completed'),
            'Only dispatch or verified completion can advance an attempt.')


class DirectoryClaims:
    """Private durable store. A production remote uses RemoteClaims instead."""

    def __init__(self, path):
        self.path = Path(path).absolute()

    @contextmanager
    def _locked(self, operation_id, *, create=False):
        require(isinstance(operation_id, str) and re.fullmatch(r'[0-9a-f]{32}', operation_id),
                'Use the exact operation identity.')
        _safe_ancestors(self.path)
        if not create and not self.path.exists():
            yield None
            return
        root = _private_directory(self.path, create=create)
        folder = root / operation_id
        if not create and not folder.exists():
            yield None
            return
        _private_directory(folder, create=create)
        flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if create else 0)
        try:
            fd = os.open(folder / '.lock', flags, 0o600)
            with os.fdopen(fd, 'r+') as stream:
                info = os.fstat(stream.fileno())
                require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                        and stat.S_IMODE(info.st_mode) == 0o600, 'The operation lock is unsafe.')
                fcntl.flock(stream, fcntl.LOCK_EX)
                yield folder
        except OSError:
            raise OperationRefused('The operation claim lock could not be acquired.') from None

    def _load(self, folder):
        if folder is None:
            return []
        paths = sorted(folder.iterdir())
        require(all(p.name == '.lock' or re.fullmatch(r'[0-8][0-8]-[a-z-]+\.json', p.name) for p in paths),
                'The operation journal contains unexpected entries.')
        rows = [_read_private(p) for p in paths if p.name != '.lock']
        for index, row in enumerate(rows):
            _receipt_check(row)
            require(row['index'] == index and (index == 0 or rows[index - 1]['state'] == 'completed')
                    and row['parent_sha256'] == (fingerprint(rows[index - 1]) if index else None),
                    'The operation receipt sequence is incomplete or changed.')
            require(index == 0 or all(row[k] == rows[0][k]
                    for k in ('operation_id', 'kind', 'resource_slot', 'plan_sha256', 'approval_sha256')),
                    'The operation journal contains another authority.')
            self._slot(row, create=False)
        return rows

    def _slot(self, receipt, *, create):
        folder = self.path / '.slots'
        if create:
            _private_directory(folder, create=True)
        else:
            _private_directory(folder)
        path = folder / (receipt['resource_slot'] + '.json')
        expected = {k: receipt[k] for k in ('resource_slot', 'operation_id', 'kind', 'plan_sha256')}
        if create and not path.exists():
            # Competing operations have different operation locks. O_EXCL on
            # the stable slot is the shared boundary across both machines.
            try:
                _write_private(path, expected, exclusive=True)
            except OperationRefused:
                require(path.is_file() and not path.is_symlink() and _read_private(path) == expected,
                        'This resource slot is already claimed by another operation. Inspect it; no reset is supported.')
        require(_read_private(path) == expected,
                'This resource slot is already claimed by another operation. Inspect it; no reset is supported.')

    @staticmethod
    def _filename(receipt):
        return str(receipt['index']).zfill(2) + '-' + receipt['step'] + '.json'

    def snapshot(self, operation_id):
        with self._locked(operation_id) as folder:
            rows = self._load(folder)
            require(all(r['operation_id'] == operation_id for r in rows), 'The operation journal identity differs.')
            return copy.deepcopy(rows)

    def create(self, receipt):
        _receipt_check(receipt)
        with self._locked(receipt['operation_id'], create=True) as folder:
            rows = self._load(folder)
            require(receipt['index'] == len(rows)
                    and receipt['parent_sha256'] == (fingerprint(rows[-1]) if rows else None)
                    and (not rows or rows[-1]['state'] == 'completed'),
                    'An operation claim exists or its preceding step is incomplete.')
            self._slot(receipt, create=True)
            _write_private(folder / self._filename(receipt), receipt, exclusive=True)

    def replace(self, expected_sha256, receipt):
        _receipt_check(receipt)
        with self._locked(receipt['operation_id']) as folder:
            rows = self._load(folder)
            require(rows and rows[-1]['index'] == receipt['index'] and fingerprint(rows[-1]) == expected_sha256,
                    'The operation claim changed or its compare-and-swap failed.')
            _advance(rows[-1], receipt)
            _write_private(folder / self._filename(receipt), receipt)


class RemoteClaims:
    """Validate the fixed remote protocol; exchange owns the trusted SSH transport."""

    def __init__(self, exchange):
        require(callable(exchange), 'Supply the instance-bound remote operation transport.')
        self.exchange = exchange

    def snapshot(self, operation_id):
        result = self.exchange(dict(action='snapshot', operation_id=operation_id))
        require(isinstance(result, dict) and set(result) == {'receipts'} and isinstance(result['receipts'], list)
                and len(result['receipts']) <= 9, 'The remote operation journal reply was inconclusive.')
        for receipt in result['receipts']:
            _receipt_check(receipt)
            require(receipt['operation_id'] == operation_id, 'The remote journal returned another operation.')
        return copy.deepcopy(result['receipts'])

    def _write(self, action, receipt, expected_sha256=None):
        packet = dict(action=action, operation_id=receipt['operation_id'], receipt=receipt)
        if expected_sha256 is not None:
            packet['expected_sha256'] = expected_sha256
        result = self.exchange(packet)
        require(result == {'sha256': fingerprint(receipt)}, 'The remote operation claim was not confirmed.')
        rows = self.snapshot(receipt['operation_id'])
        require(rows and rows[-1] == receipt, 'The remote operation claim failed independent read-back.')

    def create(self, receipt):
        self._write('create', receipt)

    def replace(self, expected_sha256, receipt):
        self._write('replace', receipt, expected_sha256)


def _typed(value, kind):
    if kind == 'identity':
        return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9-]{1,64}', value) is not None
    if kind == 'positive-integer':
        return type(value) is int and value > 0
    if kind == 'sha256':
        return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None
    return kind == 'boolean' and type(value) is bool


class OperationAuthority:
    """One original approval; no child approval records and no write retries."""

    def __init__(self, plan, approval, journal, remote, *, bindings, now=None):
        validate_plan(plan)
        self.plan = copy.deepcopy(plan)
        self.approval = _approval(self.plan, approval)
        self.journal = journal if isinstance(journal, DirectoryClaims) else DirectoryClaims(journal)
        require(isinstance(remote, (RemoteClaims, DirectoryClaims)), 'A separate durable remote claim store is required.')
        require(remote is not self.journal and not (isinstance(remote, DirectoryClaims)
                and remote.path == self.journal.path), 'Local and remote operation stores must be distinct.')
        self.remote = remote
        self.clock = now
        self._bindings(bindings)
        # A previous interrupted mirror update must be inspectable/reconcilable.
        # Only begin/dispatched require agreement and can lead to another write.
        self._pair()

    def _bindings(self, bindings):
        _binding_check(bindings)
        require(bindings == self.plan['bindings'], 'Operation source, credential, target, access, cost or data flow changed.')

    def _validate_rows(self, rows):
        require(isinstance(rows, list) and len(rows) <= len(self.plan['steps']), 'The operation journal has too many steps.')
        for index, row in enumerate(rows):
            _receipt_check(row)
            require(row['index'] == index and row['step'] == self.plan['steps'][index]['id']
                    and row['kind'] == self.plan['kind'] and row['operation_id'] == self.plan['operation_id']
                    and row['resource_slot'] == self.plan['resource_slot']
                    and row['plan_sha256'] == fingerprint(self.plan) and row['approval_sha256'] == fingerprint(self.approval)
                    and row['parent_sha256'] == (fingerprint(rows[index - 1]) if index else None)
                    and (not index or rows[index - 1]['state'] == 'completed'),
                    'The operation journal no longer matches the original authority and step chain.')
            expected = self._resolve(self.plan['steps'][index]['inputs'], rows[:index])
            require(row['inputs_sha256'] == fingerprint(expected), 'The attempt inputs differ from their approved outputs.')
            if row['state'] == 'completed':
                self._outputs(row['step'], row['outputs'])

    def _pair(self):
        local = self.journal.snapshot(self.plan['operation_id'])
        remote = self.remote.snapshot(self.plan['operation_id'])
        self._validate_rows(local)
        self._validate_rows(remote)
        return local, remote

    def _consistent(self):
        local, remote = self._pair()
        require(local == remote, 'Local and remote operation journals differ. Reconcile the original attempt; do not retry.')
        return local

    def status(self):
        return copy.deepcopy(self._consistent())

    def next_step(self):
        rows = self._consistent()
        require(not rows or rows[-1]['state'] == 'completed', 'An operation write is uncertain. Reconcile it before continuing.')
        return self.plan['steps'][len(rows)]['id'] if len(rows) < len(self.plan['steps']) else None

    def _step(self, step_id):
        require(step_id in STEPS[self.plan['kind']], 'This operation cannot authorise the requested step.')
        return self.plan['steps'][STEPS[self.plan['kind']].index(step_id)]

    def _resolve(self, value, rows):
        if isinstance(value, dict):
            if '$output' in value:
                ref = value['$output']
                matches = [r for r in rows if r['step'] == ref['step'] and r['state'] == 'completed']
                require(len(matches) == 1 and ref['field'] in matches[0]['outputs']
                        and _typed(matches[0]['outputs'][ref['field']], ref['type']),
                        'The operation output has no unique verified producer receipt.')
                return matches[0]['outputs'][ref['field']]
            return {k: self._resolve(v, rows) for k, v in value.items()}
        if isinstance(value, list):
            return [self._resolve(v, rows) for v in value]
        return value

    def resolve(self, step_id):
        return copy.deepcopy(self._resolve(self._step(step_id)['inputs'], self._consistent()))

    def begin(self, step_id, inputs, *, bindings):
        self._bindings(bindings)
        match_approval(self.plan, self.approval, now=_now(self.clock))
        rows = self._consistent()
        require(len(rows) < len(self.plan['steps']) and self.plan['steps'][len(rows)]['id'] == step_id
                and (not rows or rows[-1]['state'] == 'completed'),
                'This step is spent, out of order or follows an uncertain attempt.')
        _safe(inputs)
        expected = self._resolve(self._step(step_id)['inputs'], rows)
        require(fingerprint(inputs) == fingerprint(expected), 'The final operation request differs from the approved step.')
        now = _now(self.clock).isoformat()
        receipt = dict(schema_version='1.0', operation_id=self.plan['operation_id'], kind=self.plan['kind'],
                       resource_slot=self.plan['resource_slot'],
                       plan_sha256=fingerprint(self.plan), approval_sha256=fingerprint(self.approval), step=step_id,
                       index=len(rows), inputs_sha256=fingerprint(inputs), parent_sha256=fingerprint(rows[-1]) if rows else None,
                       state='uncertain', write_state='not-sent', outputs={}, evidence_sha256=None,
                       created_at=now, updated_at=now)
        self.remote.create(receipt)
        self.journal.create(receipt)
        self._consistent()
        return copy.deepcopy(receipt)

    authorise_step = begin

    def dispatched(self, step_id, inputs, *, bindings):
        self._bindings(bindings)
        match_approval(self.plan, self.approval, now=_now(self.clock))
        rows = self._consistent()
        require(rows and rows[-1]['step'] == step_id and rows[-1]['state'] == 'uncertain'
                and rows[-1]['write_state'] == 'not-sent', 'This operation dispatch is already spent or has no prepared attempt.')
        before = rows[-1]
        require(fingerprint(inputs) == before['inputs_sha256']
                and fingerprint(inputs) == fingerprint(self._resolve(self._step(step_id)['inputs'], rows[:-1])),
                'The final operation request changed before dispatch.')
        after = dict(before, write_state='dispatched', updated_at=_now(self.clock).isoformat())
        self.remote.replace(fingerprint(before), after)
        self.journal.replace(fingerprint(before), after)
        self._consistent()

    def _outputs(self, step_id, outputs):
        declarations = self._step(step_id)['outputs']
        require(isinstance(outputs, dict) and set(outputs) == set(declarations)
                and all(_typed(outputs[k], kind) for k, kind in declarations.items()),
                'Operation completion outputs do not meet their declared types.')
        require(all(value is True for key, value in outputs.items() if key in ('verified', 'healthy')),
                'An unsuccessful check cannot complete an operation step.')

    def complete(self, step_id, outputs, *, evidence_sha256):
        self._outputs(step_id, outputs)
        require(isinstance(evidence_sha256, str) and re.fullmatch(r'[0-9a-f]{64}', evidence_sha256),
                'Operation completion needs a hash of independent read-back evidence.')
        rows = self._consistent()
        require(rows and rows[-1]['step'] == step_id and rows[-1]['state'] == 'uncertain'
                and rows[-1]['write_state'] == 'dispatched', 'Only the original dispatched attempt may be completed.')
        before = rows[-1]
        after = dict(before, state='completed', outputs=copy.deepcopy(outputs), evidence_sha256=evidence_sha256,
                     updated_at=_now(self.clock).isoformat())
        self.remote.replace(fingerprint(before), after)
        self.journal.replace(fingerprint(before), after)
        self._consistent()
        return copy.deepcopy(after)

    def reconcile(self, step_id, outputs, *, evidence_sha256):
        """Record independently observed results; never repeat a provider action."""
        self._outputs(step_id, outputs)
        local, remote = self._pair()
        require(remote and remote[-1]['step'] == step_id and remote[-1]['write_state'] == 'dispatched',
                'Reconciliation needs the original remote dispatched claim.')
        # Remote writes precede local writes. Only that bounded crash lag is repairable.
        if local != remote:
            if len(remote) == len(local) + 1 and local == remote[:-1]:
                # Remote create preceded a crash before local create. This only
                # restores that exact original claim after independent read-back.
                self.journal.create(remote[-1])
                local.append(copy.deepcopy(remote[-1]))
            require(len(remote) == len(local) and local[:-1] == remote[:-1]
                    and _immutable(local[-1]) == _immutable(remote[-1]),
                    'The journal mismatch is not a supported interrupted transition. Keep it for inspection.')
            if local[-1]['write_state'] == 'not-sent':
                intermediate = dict(local[-1], write_state='dispatched', updated_at=remote[-1]['updated_at'])
                self.journal.replace(fingerprint(local[-1]), intermediate)
                local[-1] = intermediate
            if remote[-1]['state'] == 'completed':
                require(remote[-1]['outputs'] == outputs and remote[-1]['evidence_sha256'] == evidence_sha256,
                        'Observed reconciliation results differ from the original completed receipt.')
                self.journal.replace(fingerprint(local[-1]), remote[-1])
                return copy.deepcopy(remote[-1])
            require(local == remote, 'The interrupted transition still differs. Inspect the original attempt.')
        if remote[-1]['state'] == 'completed':
            require(remote[-1]['outputs'] == outputs and remote[-1]['evidence_sha256'] == evidence_sha256,
                    'Observed reconciliation results differ from the original completed receipt.')
            return copy.deepcopy(remote[-1])
        return self.complete(step_id, outputs, evidence_sha256=evidence_sha256)


def remote_helper():
    """Standalone helper for an existing, instance-bound SSH transport."""
    return Path(__file__).read_text() + '\n_remote_main()\n'


def _remote_main():
    # This protocol is deliberately fixed. There is no supplied path or command.
    import urllib.request
    try:
        require(len(sys.argv) == 2 and re.fullmatch(r'[1-9][0-9]*', sys.argv[1]), 'A server identity is required.')
        require(os.getuid() == 0, 'Remote operation claims require the server administrator.')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open('http://169.254.169.254/hetzner/v1/metadata/instance-id', timeout=4) as response:
            require(response.read(64).decode().strip() == sys.argv[1], 'The remote server identity differs.')
        raw = sys.stdin.buffer.read(MAX_BYTES + 1)
        require(len(raw) <= MAX_BYTES, 'The remote operation packet is too large.')
        packet = _json(raw)
        require(isinstance(packet, dict) and packet.get('action') in ('snapshot', 'create', 'replace'),
                'The remote operation action is unsupported.')
        fields = {'action', 'operation_id'}
        if packet['action'] != 'snapshot':
            fields.add('receipt')
        if packet['action'] == 'replace':
            fields.add('expected_sha256')
        require(set(packet) == fields, 'The remote operation packet contains unsupported fields.')
        store = DirectoryClaims('/var/lib/ai-host-kit-operation-claims')
        if packet['action'] == 'snapshot':
            result = {'receipts': store.snapshot(packet['operation_id'])}
        else:
            require(packet['receipt']['operation_id'] == packet['operation_id'], 'The remote packet identity differs.')
            if packet['action'] == 'create':
                store.create(packet['receipt'])
            else:
                store.replace(packet['expected_sha256'], packet['receipt'])
            result = {'sha256': fingerprint(packet['receipt'])}
        print(json.dumps(result, separators=(',', ':')))
    except Exception:
        sys.exit('Remote operation claim refused. Inspect the original attempt; values are withheld.')
