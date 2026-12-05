"""Native Place operation selection, protected bindings and fixed observations."""
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import time

from api import API, hidden_value
from node import tailscale_env
from place import fingerprint, ownership, require, token_scopes
import place_operation as contract
from tailscale_reads import PREFLIGHT_SCOPES, token_exchange, bearer_reply

INITIAL_CREDENTIALS = ('HETZNER_PROJECT_TOKEN', 'TAILSCALE_OAUTH_CLIENT_ID', 'TAILSCALE_OAUTH_CLIENT_SECRET',
                       'TAILSCALE_READ_CLIENT_ID', 'TAILSCALE_READ_CLIENT_SECRET')


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    loaded = importlib.util.module_from_spec(spec)
    sys.modules[name] = loaded
    spec.loader.exec_module(loaded)
    return loaded


def modules(gate):
    folder = Path(gate.__file__).resolve().parent
    return (module(folder / 'operation_plan.py', 'host_place_native_core'),
            module(folder / 'operation_transport.py', 'host_place_native_transport'))


def key_file(path, gate, *, create=False, material=None):
    """Use the same owner/no-symlink/outside-Git boundary as protected values."""
    path = Path(path).absolute()
    require(not any(parent.is_symlink() for parent in (path.parent, *path.parent.parents)),
            'Use an operation key path without symlinked directories.')
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        directory_info = os.fstat(descriptor)
        require(directory_info.st_uid == os.getuid() and stat.S_IMODE(directory_info.st_mode) == 0o700,
                'Keep the operation binding key in an owner-only directory with mode 700.')
        gate.secrets_directory_safe(descriptor, path,
            reason='Keep the operation binding key in a private folder outside every Git repository.')
        if create:
            require(material is None or (isinstance(material, bytes) and len(material) == 32),
                    'The operation binding key material is invalid.')
            fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=descriptor)
            with os.fdopen(fd, 'wb') as output:
                output.write(material if material is not None else os.urandom(32)); output.flush(); os.fsync(output.fileno())
            os.fsync(descriptor)
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
        try:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size == 32,
                    'The operation binding key is unavailable or has unsafe ownership or permissions.')
            value = os.read(fd, 33)
            require(len(value) == 32, 'The operation binding key changed while reading.')
            return value
        finally: os.close(fd)
    finally: os.close(descriptor)


def credentials(gate):
    # Native operations deliberately require the recommended read OAuth route.
    # Legacy fallback tokens keep their existing separate command behaviour.
    return {name: gate.secret(name, 'Protected ' + name,
            shown=name.endswith('_CLIENT_ID')) for name in INITIAL_CREDENTIALS}


def implementation(gate):
    recipe = Path(__file__).resolve().parent.parent
    gate_folder = Path(gate.__file__).resolve().parent
    files = []
    resources = gate_folder.parent / 'resources'
    for label, folder, recursive in (('recipe', recipe, True), ('gate', gate_folder, False),
                                     ('resources', resources, True)):
        require(folder.is_dir() and not folder.is_symlink(), 'An installed Place dependency directory is redirected or missing.')
        paths = folder.rglob('*') if recursive else folder.glob('*')
        for path in paths:
            require(not path.is_symlink() and path.resolve().is_relative_to(folder),
                    'An installed Place dependency contains a redirected path.')
            if not path.is_file() or '__pycache__' in path.parts or path.suffix not in ('.py', '.json', '.txt', '.tf', '.sh', '.hcl'):
                continue
            files.append((label + '/' + str(path.relative_to(folder)), path))
    return {label: dependency_digest(path) for label, path in sorted(files)}


def dependency_digest(path):
    """Hash bounded regular bytes and refuse replacement during inspection."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as handle:
        before = os.fstat(handle.fileno())
        require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= 2097152,
                'An installed Place dependency has an unsupported type or size.')
        data = handle.read(2097153)
        after = os.fstat(handle.fileno())
    current = path.stat(follow_symlinks=False)
    fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
    require(len(data) == before.st_size and all(getattr(before, field) == getattr(after, field)
                and getattr(before, field) == getattr(current, field) for field in fields),
            'An installed Place dependency changed during inspection.')
    return hashlib.sha256(data).hexdigest()


def bindings(flow, gate, state, completed, key, values):
    original = contract.initial_state(state, completed)
    target = contract.initial_target(original)
    access = {'network': original['record']['network'], 'firewall': original['record']['firewall'],
              'canary': original['config']['canary_name'], 'tailnet_suffix': original['tailnet_suffix']}
    api = API(original['record'], values['HETZNER_PROJECT_TOKEN'])
    ownership(original['record'], api.owned_resources())
    require(api.firewall_rules(target['firewall_id']) == [],
            'The native Place operation requires all public inbound rules to remain closed.')
    exchanged = token_exchange(values['TAILSCALE_READ_CLIENT_ID'], values['TAILSCALE_READ_CLIENT_SECRET'], PREFLIGHT_SCOPES)
    require(bearer_reply(exchanged), 'The protected read identity returned no supported short-lived token.')
    access['policy'] = api.request('GET', 'https://api.tailscale.com/api/v2/tailnet/-/acl', exchanged['access_token'])
    return {'target': fingerprint(target), 'source': fingerprint(implementation(gate)), 'access': fingerprint(access),
            'budget': fingerprint({'new_cloud_resources': 0, 'existing_charges_continue': True}),
            'dataflow': fingerprint({'docktail': flow.DOCKTAIL, 'canary': flow.canary(original['config']['canary_name']),
                'late_credential': {'producer': 'claim', 'destination': 'selected-coolify-team', 'scope': sorted(flow.SCOPES)},
                'initial_credentials': list(INITIAL_CREDENTIALS), 'credential_profile': values['_profile_reference']}),
            'credentials': contract.credential_binding(key, values)}


CONTAINER_OBSERVER = r'''
import json, os, subprocess, sys, urllib.request
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args): return None
def need(value):
    if not value: raise ValueError()
try:
    import re
    server = sys.argv[1]
    request = json.load(sys.stdin)
    need(set(request) == {'action', 'service_uuid', 'role', 'image', 'running', 'service_name'})
    need(request['action'] == 'snapshot' and re.fullmatch(r'[A-Za-z0-9-]{1,64}', request['service_uuid']))
    need(request['role'] in ('docktail', 'canary') and type(request['running']) is bool)
    need(isinstance(request['service_name'], str) and re.fullmatch(r'[A-Za-z0-9-]{1,64}', request['service_name']))
    expected_image = 'ghcr.io/marvinvr/docktail:1.8.6' if request['role'] == 'docktail' else 'traefik/whoami:v1.11.0'
    need(request['image'] == expected_image)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open('http://169.254.169.254/hetzner/v1/metadata/instance-id', timeout=4) as response:
        need(response.read(64).decode().strip() == server)
    name = request['role'] + '-' + request['service_uuid']
    result = subprocess.run(['docker', 'container', 'inspect', name], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if not request['running']:
        # A non-zero inspect alone could be a daemon outage. Require a successful
        # full ID listing, then prove this exact name is absent from it.
        listing = subprocess.run(['docker', 'container', 'ls', '-a', '--format', '{{.Names}}'],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        need(listing.returncode == 0 and result.returncode != 0 and name not in listing.stdout.decode().splitlines())
    else:
        need(result.returncode == 0)
        rows = json.loads(result.stdout)
        need(len(rows) == 1)
        row = rows[0]
        need(row['State']['Running'] is True and row['Config']['Image'] == expected_image)
        need(row['HostConfig']['NetworkMode'] == request['service_uuid']
             and row['HostConfig']['PublishAllPorts'] is False)
        need(row['HostConfig']['PortBindings'] in ({}, None))
        need(all(not values for values in (row['NetworkSettings'].get('Ports') or {}).values()))
        networks = row['NetworkSettings']['Networks']
        need(isinstance(networks, dict) and set(networks) == {request['service_uuid']})
        network = subprocess.run(['docker', 'network', 'inspect', request['service_uuid']],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        need(network.returncode == 0)
        observed_network = json.loads(network.stdout)
        need(len(observed_network) == 1 and observed_network[0]['Name'] == request['service_uuid']
             and observed_network[0]['Driver'] == 'bridge'
             and observed_network[0]['Id'] == networks[request['service_uuid']]['NetworkID'])
        mounts = row['Mounts']
        if request['role'] == 'docktail':
            need(len(mounts) == 2)
            selected = {mount['Destination']: mount for mount in mounts}
            for path, writable in [('/var/run/docker.sock', False), ('/var/run/tailscale', True)]:
                need(path in selected and selected[path]['Type'] == 'bind'
                     and selected[path]['Source'] == path and selected[path]['RW'] is writable)
        else:
            need(mounts == [])
            labels = row['Config']['Labels']
            need(labels.get('docktail.service.enable') == 'true'
                 and labels.get('docktail.service.name') == request['service_name']
                 and labels.get('docktail.service.port') == '80'
                 and labels.get('docktail.service.service-port') == '443'
                 and labels.get('docktail.service.protocol') == 'http')
    print(json.dumps({'verified': True}))
except Exception:
    sys.exit(1)
'''


def container_observer(transport, record, service_name):
    exchange = transport.OperationSSH(record, CONTAINER_OBSERVER, tailscale_env())
    def observe(uuid, role, image, running):
        return exchange({'action': 'snapshot', 'service_uuid': contract.identity(uuid),
                         'role': role, 'image': image, 'running': running, 'service_name': service_name})
    return observe


def baseline(state, rows):
    """Use journal outputs only to reconstruct a target, never to send a write."""
    normal = copy.deepcopy(state)
    done = normal.get('done')
    require(isinstance(done, list) and done == list(contract.STEPS[:len(done)]) and len(rows) >= len(done),
            'Progress has no matching operation receipt prefix.')
    completed = {}
    for step, row in zip(done, rows):
        require(row.get('step') == step and row.get('state') == 'completed',
                'Progress references an incomplete operation receipt.')
        completed[step] = contract.checked_outputs(step, row['outputs'])
    if normal.get('uncertain') is not None:
        require(len(rows) == len(done) + 1 and rows[-1].get('step') == normal['uncertain'],
                'The uncertain progress has no original operation claim.')
        # This is an in-memory selector projection. The durable marker remains
        # untouched until independent verification completes the original step.
        normal['uncertain'] = None
    original = contract.initial_state(normal, completed)
    return normal, completed, original


class Session:
    """A production consumer of native authority, with no legacy child approvals."""
    def __init__(self, flow, reader, gate, args):
        self.flow, self.reader, self.gate, self.args = flow, reader, gate, args
        self.core, self.transport = modules(gate)
        self.progress = Path(args.progress).resolve()
        if args.operation == 'auto':
            folder = Path.home() / '.local/share/ai-host-kit/operations'
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                info = os.fstat(descriptor)
                require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
                        'Keep automatic operation storage owner-only with mode 700.')
                gate.secrets_directory_safe(descriptor, folder / 'plan.json')
            finally: os.close(descriptor)
            folder = folder / contract.resource_slot(self.state())
            folder.mkdir(mode=0o700, exist_ok=True)
            self.path = folder / 'plan.json'
        else: self.path = Path(args.operation).expanduser().absolute()
        self.approval_path = Path(args.approval or self.path.with_name(self.path.stem + '-approval.json')).absolute()
        installation = (Path(__file__).resolve().parent.parent, Path(gate.__file__).resolve().parent.parent)
        require(not any(path.resolve().is_relative_to(folder) for path in (self.path, self.approval_path)
                        for folder in installation),
                'Keep operation evidence outside the installed recipe and approval helpers.')
        self.key_path = self.path.with_name(self.path.name + '.key')
        self.journal = self.path.with_name(self.path.name + '.journal')
        self.token = None
        self.reviewed_in_process = False

    def state(self): return self.reader.read_json(self.progress)

    def configure(self, state):
        source = self.args.secrets or state['config'].get('secrets')
        self.gate.configure_secrets(source, state['config']['place']['name'])
        values = credentials(self.gate)
        values['_profile_reference'] = str(Path(source).expanduser().resolve())
        return values

    def plan(self):
        state = self.state()
        self.flow.validate_record(self.reader, state['record'])
        contract.initial_target(state)
        require(fingerprint(self.reader.read_json(state['choice_path'])) == state['choice_sha256'],
                'The original choice changed before operation planning.')
        require(not self.path.exists() and not self.key_path.exists() and not self.journal.exists(),
                'Choose a new private operation path; keep earlier plans and receipts.')
        values = self.configure(state)
        self.key = os.urandom(32)
        selected = bindings(self.flow, self.gate, state, {}, self.key, values)
        plan = contract.build_plan(self.flow, self.core, state, selected)
        key_file(self.key_path, self.gate, create=True, material=self.key)
        self.core._write_private(self.path, plan, exclusive=True)
        print(self.core.render(plan))
        return plan

    def select(self, rows):
        state, completed, original = baseline(self.state(), rows)
        self.key = key_file(self.key_path, self.gate)
        # Reject another local target before any provider read with its keys.
        require(fingerprint(contract.initial_target(original)) == self.plan_record['bindings']['target'],
                'The selected progress no longer identifies the reviewed Place.')
        choice = self.reader.read_json(state['choice_path'])
        if 'record' in completed:
            require(choice == state['record'], 'The completed Place record changed outside this operation.')
        elif fingerprint(choice) != original['choice_sha256']:
            tail = rows[-1] if rows else {}
            require(tail.get('step') == 'record' and tail.get('write_state') == 'dispatched'
                    and choice == self.final_record(state, completed),
                    'The unchanged choice draft no longer matches this operation.')
        values = self.configure(state)
        selected = bindings(self.flow, self.gate, state, completed, self.key, values)
        expected = contract.build_plan(self.flow, self.core, original, selected,
            operation_id=self.plan_record['operation_id'], created_at=self.plan_record['created_at'],
            expires_at=self.plan_record['expires_at'])
        require(expected == self.plan_record, 'The native Place operation no longer matches its selectors or fixed templates.')
        return state, completed, values, selected

    def open(self, *, reviewing=False):
        self.plan_record = self.core._read_private(self.path)
        self.core.validate_plan(self.plan_record)
        require(self.plan_record['kind'] == 'finish-place-v1', 'Select a native finish-Place operation.')
        local = self.core.DirectoryClaims(self.journal)
        rows = local.snapshot(self.plan_record['operation_id'])
        state, _, _, selected = self.select(rows)
        require(self.plan_record['resource_slot'] == contract.resource_slot(state),
                'The operation resource slot differs from this Place.')
        if reviewing:
            require(not rows, 'An attempted operation cannot be reviewed as a fresh operation.')
            self.core.approve(self.plan_record, self.approval_path, self.gate)
            self.reviewed_in_process = True
            return
        # Historical authority can still be inspected/reconciled after expiry.
        # Native begin/dispatched independently enforce current freshness for
        # every request that could lead to another write.
        self.core._approval(self.plan_record, self.approval_path)
        self.remote = self.core.RemoteClaims(self.transport.OperationSSH(state['record'], self.core.remote_helper(), tailscale_env()))
        self.authority = self.core.OperationAuthority(self.plan_record, self.approval_path,
            local, self.remote, bindings=selected)

    def late_token(self):
        if self.gate.SECRET_VALUES.get('COOLIFY_TEAM_TOKEN'):
            self.token = hidden_value(self.gate, 'Coolify scoped token')
        elif self.token is None:
            self.token = hidden_value(self.gate, 'Coolify scoped token')
        return self.token

    def api(self, state, values, *, claimed):
        return API(state['record'], values['HETZNER_PROJECT_TOKEN'], self.late_token() if claimed else None)

    def selection(self, step):
        rows = self.authority.status()
        state, completed, values, selected = self.select(rows)
        api = self.api(state, values, claimed=step != 'claim')
        team_id = token_binding = None
        if step != 'claim':
            current = api.coolify_team()
            require(isinstance(current, dict), 'The current Coolify credential returned no team.')
            team_id = contract.number_identity(current.get('id'))
            contract.team(api, team_id)
            token_binding = contract.credential_binding(self.key, {'COOLIFY_TEAM_TOKEN': self.token})
            require(contract.localhost(api) == {'server_uuid': completed['claim']['server_uuid'],
                    'destination_uuid': completed['claim']['destination_uuid']},
                    'The localhost selection differs from the completed owner claim.')
        inputs = contract.actual_inputs(self.flow, state, step, completed,
            observed_team=team_id, observed_credential_binding=token_binding)
        return state, completed, api, selected, inputs, values

    def claim(self, state, values, *, confirm):
        if confirm:
            answer = hidden_value(self.gate, self.flow.claim_label(state['record']['place']['name']))
            require(answer == 'claimed ' + state['record']['place']['name'], 'Confirm the administrator account you created.')
        # The owner may have saved the new token while creating the account.
        # Reload only through the protected-value reader, never print its file.
        self.configure(state)
        api = self.api(state, values, claimed=True)
        current = api.coolify_team()
        require(isinstance(current, dict), 'The owner claim returned no Coolify team.')
        team_id = contract.number_identity(current.get('id'))
        abilities = api.token_abilities()
        if abilities is not None: token_scopes(abilities)
        else: print('Coolify cannot report the full token scope. Check its selected abilities and team in Coolify.')
        if confirm:
            name = current.get('name')
            require(isinstance(name, str) and 0 < len(name) <= 80 and self.gate.safe_words(name),
                    'Coolify returned no safe team name the owner can compare with their instance.')
            with self.gate.terminal() as tty:
                expected = 'team ' + name
                answer = self.gate.typed(tty,
                    'Check the selected team in your own Coolify instance, then type exactly "' + expected + '" (shown): ', expected=expected)
                require(answer == expected, 'The owner did not confirm the selected Coolify team.')
            confirmed = api.coolify_team()
            require(isinstance(confirmed, dict) and confirmed.get('id') == current.get('id') and confirmed.get('name') == name,
                    'The Coolify team changed during the owner confirmation.')
        contract.team(api, team_id)
        require(api.firewall_rules(state['record']['infrastructure']['firewall_id']) == [],
                'The owner claim requires public inbound access to remain closed.')
        return contract.checked_outputs('claim', dict(contract.localhost(api), team_id=team_id,
            credential_binding=contract.credential_binding(self.key, {'COOLIFY_TEAM_TOKEN': self.token})))

    def service_body(self, producer):
        if hasattr(self, '_reconcile_rows'):
            state, completed, original = baseline(self.state(), self._reconcile_rows)
            template = contract.templates(self.flow, original, contract.initial_target(original))[contract.STEPS.index(producer)]
            return self.authority._resolve(template['inputs'], self._reconcile_rows)['arguments']
        return self.authority.resolve(producer)['arguments']

    def pending_path(self, step):
        require(step in ('project', 'docktail', 'register'), 'Only created identities have pending-result receipts.')
        return self.path.with_name(self.path.name + '.' + step + '.returned.json')

    def returned_identity(self, step, returned=None):
        rows = self._reconcile_rows if hasattr(self, '_reconcile_rows') else self.authority.status()
        row = rows[-1]
        require(row['step'] == step and row['write_state'] == 'dispatched',
                'The returned identity has no original dispatched operation claim.')
        if row['state'] == 'completed':
            return row['outputs']['project_uuid' if step == 'project' else 'service_uuid']
        binding = {'schema_version': '1.0', 'operation_id': self.plan_record['operation_id'],
            'plan_sha256': fingerprint(self.plan_record), 'step': step, 'inputs_sha256': row['inputs_sha256']}
        if returned is not None:
            field = step + '_uuid'
            require(isinstance(returned, dict) and set(returned) == {field},
                    'The provider reply did not supply exactly the expected created identity.')
            payload = dict(binding, uuid=contract.identity(returned[field]))
            saved = dict(payload, result_binding=contract.credential_binding(self.key, payload))
            self.core._write_private(self.pending_path(step), saved, exclusive=True)
        path = self.pending_path(step)
        require(path.is_file() and not path.is_symlink(),
                'The create reply supplied no retained identity. Hold the original attempt for reviewed recovery; never adopt by name.')
        saved = self.core._read_private(path)
        require(isinstance(saved, dict) and set(saved) == set(binding) | {'uuid', 'result_binding'}
                and all(saved[field] == value for field, value in binding.items()),
                'The pending created identity belongs to another operation or request.')
        payload = {field: value for field, value in saved.items() if field != 'result_binding'}
        require(saved['result_binding'] == contract.credential_binding(self.key, payload),
                'The pending created identity changed after the provider reply.')
        return contract.identity(saved['uuid'])

    def canary(self, state, values):
        exchange = token_exchange(values['TAILSCALE_READ_CLIENT_ID'], values['TAILSCALE_READ_CLIENT_SECRET'], ['services:read'])
        require(bearer_reply(exchange), 'The read identity returned no supported service-read token.')
        api = self.api(state, values, claimed=True)
        def definition(name):
            import urllib.error
            try: return api.request('GET', 'https://api.tailscale.com/api/v2/tailnet/-/services/svc:' + name, exchange['access_token'])
            except urllib.error.HTTPError as error:
                if error.code == 404: return None
                raise
        def reachable():
            origin = 'https://' + state['config']['canary_name'] + '.' + state['tailnet_suffix']
            with api.opener.open(origin, timeout=45) as response: return response.status == 200
        return definition, reachable

    def verify(self, step, state, completed, api, values, returned=None, *, reconcile=False):
        if step == 'claim': return self.claim(state, values, confirm=reconcile)
        expected_team = completed['claim']['team_id']
        if step == 'project':
            uuid = self.returned_identity(step)
            return contract.project(api, expected_team, state['record']['place']['name'] + '-infrastructure', uuid)
        if step in ('docktail', 'register', 'start-docktail', 'start-register'):
            producer = 'docktail' if step in ('docktail', 'start-docktail') else 'register'
            body = self.service_body(producer)
            uuid = (completed.get(producer) or {}).get('service_uuid')
            if uuid is None: uuid = self.returned_identity(producer)
            running = step.startswith('start-')
            observer = container_observer(self.transport, state['record'], state['config']['canary_name'])
            if running:
                original_observer = observer
                def observer(*arguments):
                    until = time.monotonic() + 180
                    while True:
                        try: return original_observer(*arguments)
                        except self.transport.TransportRefused:
                            require(time.monotonic() < until,
                                    'The selected service container did not become ready; keep its original attempt.')
                            print('Waiting for the selected service container; reads only.', flush=True)
                            time.sleep(5)
            observed = contract.service(api, expected_team, body, completed['project'], uuid,
                observer, running=running)
            return {'verified': True} if running else observed
        if step in ('oauth-id', 'oauth-secret'):
            key = 'TAILSCALE_OAUTH_CLIENT_' + ('ID' if step == 'oauth-id' else 'SECRET')
            reason = self.flow.oauth_shortfall(api.service_env_state(completed['docktail']['service_uuid'], key), key)
            require(reason is None, 'The docktail credential write did not pass its reduced read-back.')
            require(contract.oauth_commitment(api, completed['docktail']['service_uuid'], (key,), self.key)
                    == contract.credential_binding(self.key, {key: values[key]}),
                    'The stored docktail credential differs or is masked; keep the original attempt held.')
            return {'verified': True}
        require(step == 'record', 'The native operation has no verifier for this step.')
        definition, reachable = self.canary(state, values)
        self.flow.wait_canary(definition, reachable, state['config']['canary_name'])
        candidate = self.final_record(state, completed)
        require(self.reader.read_json(state['choice_path']) == candidate,
                'The local Place record does not match the independently verified operation result.')
        return {'verified': True}

    def final_record(self, state, completed):
        record = copy.deepcopy(state['record'])
        record['infrastructure']['plumbing'] = {'project_uuid': completed['project']['project_uuid'],
            'docktail_uuid': completed['docktail']['service_uuid'], 'canary_uuid': completed['register']['service_uuid'],
            'tailnet_service_name': state['config']['canary_name']}
        self.flow.validate_record(self.reader, record)
        return record

    def advance(self, step, output):
        state = self.state()
        require(state == self._expected_progress
                and state.get('done') == list(contract.STEPS[:contract.STEPS.index(step)])
                and state.get('uncertain') == step, 'The original operation progress changed before completion.')
        require(self.reader.read_json(state['choice_path']) == self._expected_choice,
                'The original choice or created Place record changed before completion.')
        if step == 'claim': state.update(server_uuid=output['server_uuid'], destination_uuid=output['destination_uuid'])
        elif step == 'project': state['project_uuid'] = output['project_uuid']
        elif step in ('docktail', 'register'): state[step + '_uuid'] = output['service_uuid']
        elif step == 'record': state['record'] = copy.deepcopy(self._expected_choice)
        state['done'].append(step); state['uncertain'] = None
        self.flow.save(self.progress, state)

    def completion_check(self, step, expected):
        require(self.state() == expected, 'The original operation progress changed during independent read-back.')
        _, _, _, selected, actual, _ = self.selection(step)
        require(selected == self.plan_record['bindings']
                and fingerprint(actual) == self.authority.status()[-1]['inputs_sha256'],
                'The operation selectors changed during independent read-back.')
        require(self.state() == expected, 'The original operation progress changed during final selection.')

    def preflight_step(self, step, state, completed, api, inputs, values):
        """Repeat target-specific selectors immediately before dispatch."""
        if step == 'claim':
            require(api.registration_state() != 'claimed', 'The administrator claim changed before restart.')
            return
        expected_team = completed['claim']['team_id']
        contract.team(api, expected_team)
        if step == 'project':
            projects = contract.read(api, 'projects')
            require(isinstance(projects, list) and len(projects) <= 1000 and all(isinstance(p, dict) for p in projects)
                    and not any(p.get('name') == inputs['name'] for p in projects),
                    'The project name already exists or its inventory is inconclusive.')
            return
        project = completed['project']
        known_services = [{'name': state['record']['place']['name'] + '-' + producer,
                           'uuid': completed[producer]['service_uuid']} for producer in ('docktail', 'register')
                          if producer in completed]
        observed_project = contract.project(api, expected_team, state['record']['place']['name'] + '-infrastructure',
                                            project['project_uuid'], services=known_services)
        require(observed_project == project, 'The completed project output changed before dispatch.')
        if step in ('docktail', 'register'):
            environment = contract.read(api, 'projects/' + project['project_uuid'] + '/' + project['environment_uuid'])
            require(isinstance(environment, dict) and isinstance(environment.get('services'), list)
                    and not any(isinstance(row, dict) and row.get('name') == inputs['arguments']['name']
                                for row in environment['services']),
                    'The target service already exists or its inventory is inconclusive.')
            return
        if step in ('oauth-id', 'oauth-secret', 'start-docktail', 'start-register'):
            producer = 'register' if step == 'start-register' else 'docktail'
            contract.service(api, expected_team, self.service_body(producer), project,
                completed[producer]['service_uuid'],
                container_observer(self.transport, state['record'], state['config']['canary_name']), running=False)
            if step == 'start-docktail':
                names = ('TAILSCALE_OAUTH_CLIENT_ID', 'TAILSCALE_OAUTH_CLIENT_SECRET')
                require(contract.oauth_commitment(api, completed['docktail']['service_uuid'], names, self.key)
                        == contract.credential_binding(self.key, {name: values[name] for name in names}),
                        'Docktail no longer has the reviewed credential pair; no start was sent.')
            if step in ('oauth-id', 'oauth-secret'):
                rows = api.service_env_rows(inputs['service_uuid'], inputs['key'])
                require(isinstance(rows, list) and len(rows) <= 1
                        and all(row.get('is_preview') is False for row in rows),
                        'The target credential scope is ambiguous; no value was sent.')
            return
        require(step == 'record', 'The native operation has no pre-dispatch selector for this step.')
        require(fingerprint(self.reader.read_json(state['choice_path'])) == state['choice_sha256'],
                'The local choice changed before recording the Place.')

    def run_step(self, step):
        state, completed, api, selected, inputs, values = self.selection(step)
        effect = self.flow.effect_for(state, step)
        definition, reachable = self.canary(state, values) if step in ('register', 'start-register', 'record') else (lambda _: None, lambda: False)
        oauth = None
        if step == 'claim':
            require(api.registration_state() != 'claimed', 'An administrator already exists; inspect the original claim instead of restarting.')
            with self.gate.terminal(): pass
        elif step == 'project':
            projects = contract.read(api, 'projects')
            require(isinstance(projects, list) and len(projects) <= 1000 and all(isinstance(p, dict) for p in projects),
                    'The project inventory is inconclusive; no creation is allowed.')
            require(not any(p.get('name') == inputs['name'] for p in projects),
                    'A project with the reviewed name already exists; inspect it before creation.')
        elif step in ('docktail', 'register'):
            project = completed['project']
            environment = contract.read(api, 'projects/' + project['project_uuid'] + '/' + project['environment_uuid'])
            require(isinstance(environment, dict) and isinstance(environment.get('services'), list)
                    and not any(isinstance(row, dict) and row.get('name') == inputs['arguments']['name']
                                for row in environment['services']),
                    'The target service already exists or its inventory is inconclusive.')
        if step in ('oauth-id', 'oauth-secret'):
            from secret_checks import docktail_pair
            docktail_pair(values['TAILSCALE_OAUTH_CLIENT_ID'], values['TAILSCALE_OAUTH_CLIENT_SECRET'])
            oauth = values['TAILSCALE_OAUTH_CLIENT_ID' if step == 'oauth-id' else 'TAILSCALE_OAUTH_CLIENT_SECRET']
        candidate = None
        if step in ('project', 'docktail', 'register'):
            require(not self.pending_path(step).exists() and not self.pending_path(step).is_symlink(),
                    'A pending created-identity receipt already exists; inspect the original operation.')
        if step == 'record':
            self.flow.wait_canary(definition, reachable, state['config']['canary_name'])
            candidate = self.flow.record_candidate(state, self.reader)
        self.preflight_step(step, state, completed, api, inputs, values)
        self.authority.begin(step, inputs, bindings=selected)
        durable = self.state()
        require(durable == state, 'Progress changed after authority preparation; retain the original claim.')
        durable['uncertain'] = step; self.flow.save(self.progress, durable)
        self._expected_progress = copy.deepcopy(durable)
        self._expected_choice = self.reader.read_json(state['choice_path'])
        def dispatch():
            fresh_state, fresh_completed, fresh_api, fresh_bindings, fresh_inputs, fresh_values = self.selection(step)
            require(self.flow.effect_for(fresh_state, step) == effect,
                    'The concrete Place request changed before dispatch.')
            self.preflight_step(step, fresh_state, fresh_completed, fresh_api, fresh_inputs, fresh_values)
            self.authority.dispatched(step, fresh_inputs, bindings=fresh_bindings)
        returned = None
        if step == 'claim':
            dispatch()
            self.flow.reopen_claim(state['record']['infrastructure']['tailnet_ipv4'])
            from console_pages import configure, claim_pages
            claim_pages(configure(self.gate, state['record'], state['config']))
            output = self.claim(state, values, confirm=True)
        elif step == 'record':
            dispatch(); self.flow.save(state['choice_path'], candidate)
            self._expected_choice = copy.deepcopy(candidate)
            output = self.verify(step, state, completed, api, values)
        else:
            returned = self.flow.execute_stage(state, step, effect, self.gate, api,
                lambda _: None, definition, reachable, oauth, dispatch)
            if step in ('project', 'docktail', 'register'):
                self.returned_identity(step, returned)
            output = self.verify(step, state, completed, api, values, returned)
        self.completion_check(step, self._expected_progress)
        self.authority.complete(step, output, evidence_sha256=fingerprint(output))
        self.advance(step, output)
        print('Completed native Place step ' + step + '.')

    def run(self):
        rows = self.authority.status()
        if len(rows) > len(self.state()['done']) and rows[-1]['state'] == 'completed':
            self.reconcile()
            rows = self.authority.status()
        if rows:
            require(rows[-1]['state'] == 'completed', 'The original operation is uncertain. Reconcile it before continuing.')
        if len(rows) < len(contract.STEPS):
            self.core.match_approval(self.plan_record, self.approval_path,
                                     now=self.core._now(self.authority.clock))
        if len(rows) < len(contract.STEPS) and not self.reviewed_in_process:
            approved = self.core._approval(self.plan_record, self.approval_path)
            require(approved['words'] == '' or self.gate.safe_words(approved['words']),
                    'The earlier operation approval words are unsafe; inspect the original record.')
            print(self.core.render(self.plan_record))
            print('Earlier approval time: ' + approved['approved_at'] + '. Words: ' + (approved['words'] or '(none)'))
            print('Continue only if you made this approval and still want the remaining effects.')
            with self.gate.terminal() as tty:
                answer = self.gate.typed(tty, 'Type exactly "continue" to continue this approved operation (shown): ', expected='continue')
                require(answer == 'continue', 'Operation continuation cancelled.')
        self.reviewed_in_process = False
        while True:
            step = self.authority.next_step()
            if step is None: break
            self.run_step(step)
        self.select(self.authority.status())
        print('The native Place operation completed. Run /check-live to read the Place.')

    def reconcile(self):
        # Inspect the original validated pair even when a mirror write was
        # interrupted. No dispatch method is reachable from reconciliation.
        local, remote = self.authority._pair()
        require(remote, 'There is no original remote operation attempt to reconcile.')
        tail = remote[-1]
        require(tail['write_state'] == 'dispatched',
                'The original dispatch is unconfirmed. Keep the operation held; do not retry its write.')
        step = tail['step']
        expected_progress = self.state()
        expected_choice = self.reader.read_json(expected_progress['choice_path'])
        if len(self.state()['done']) == len(remote):
            require(tail['state'] == 'completed' and local == remote,
                    'Completed progress differs from the original operation journals.')
            return
        state, completed, values, selected = self.select(remote)
        require(selected == self.plan_record['bindings'], 'Operation bindings changed before read-only reconciliation.')
        api = self.api(state, values, claimed=step != 'claim')
        team_id = token_binding = None
        if step != 'claim':
            team_id = contract.number_identity(api.coolify_team().get('id'))
            token_binding = contract.credential_binding(self.key, {'COOLIFY_TEAM_TOKEN': self.token})
        actual = contract.actual_inputs(self.flow, state, step, completed,
            observed_team=team_id, observed_credential_binding=token_binding)
        require(fingerprint(actual) == tail['inputs_sha256'],
                'The current request or credential differs from the original uncertain attempt.')
        self._reconcile_rows = remote
        try:
            returned = None
            if tail['state'] == 'completed':
                output = tail['outputs']
                if step == 'project': returned = {'project_uuid': output['project_uuid']}
                elif step in ('docktail', 'register'): returned = {step + '_uuid': output['service_uuid']}
            observed = self.verify(step, state, completed, api, values, returned,
                reconcile=tail['state'] != 'completed')
            if tail['state'] == 'completed':
                require(observed == tail['outputs'], 'The original completed output no longer passes independent checks.')
            require(self.state() == expected_progress,
                    'The original progress changed during independent reconciliation reads.')
            require(self.reader.read_json(expected_progress['choice_path']) == expected_choice,
                    'The original choice changed during independent reconciliation reads.')
            # Refresh all global commitments after potentially long reads.
            self.select(remote)
            durable = self.state()
            require(durable == expected_progress
                    and durable.get('done') == list(contract.STEPS[:contract.STEPS.index(step)])
                    and durable.get('uncertain') in (None, step), 'The original progress changed during reconciliation.')
            durable['uncertain'] = step; self.flow.save(self.progress, durable)
            self._expected_progress = copy.deepcopy(durable)
            self._expected_choice = copy.deepcopy(expected_choice)
            self.authority.reconcile(step, observed, evidence_sha256=fingerprint(observed))
            self.advance(step, observed)
            print('Reconciled the original native Place step ' + step + '; no provider write was sent.')
        finally:
            del self._reconcile_rows


def command(args, reader, gate, flow):
    require(args.operation is not None, 'Supply a private operation plan path with --operation.')
    if args.command == 'guide':
        with gate.terminal(): pass
    session = Session(flow, reader, gate, args)
    with flow.progress_lock(session.progress):
        state = session.state()
        with flow.place_lock(state['record']):
            if args.command == 'guide':
                if not session.path.exists(): session.plan()
                if not session.approval_path.exists(): session.open(reviewing=True)
                session.open(); session.run(); return 0
            if args.command == 'operation-plan': session.plan(); return 0
            if args.command == 'operation-review': session.open(reviewing=True); return 0
            session.open()
            if args.command == 'operation-status':
                for row in session.authority.status(): print(row['step'] + ': ' + row['state'])
                try: session.core.match_approval(session.plan_record, session.approval_path)
                except session.core.OperationRefused:
                    print('The approval is not currently valid for another dispatch. Read-only inspection and reconciliation remain available.')
                return 0
            if args.command == 'operation-reconcile': session.reconcile(); return 0
            require(args.command == 'operation-run', 'Select a supported native Place operation command.')
            session.run()
            return 0
