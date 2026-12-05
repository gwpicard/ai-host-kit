"""Fixed Place operation templates and independent, reduced read-backs.

This module supplies a consumer contract. It grants no authority and sends no
write. The native operation authority must validate receipts before passing
their outputs to these selectors.
"""
import copy
import hashlib
import hmac
import re
from urllib.parse import quote

from place import fingerprint, require, PINS, tailnet_address, token_scopes

STEPS = ('claim', 'project', 'docktail', 'oauth-id', 'oauth-secret',
         'start-docktail', 'register', 'start-register', 'record')
IDENTITY = re.compile(r'[A-Za-z0-9-]{1,64}')
SHA256 = re.compile(r'[0-9a-f]{64}')
LOOPBACK = ('localhost', '127.0.0.1', 'host.docker.internal')
OUTPUTS = {
    'claim': {'team_id': 'identity', 'server_uuid': 'identity', 'destination_uuid': 'identity',
              'credential_binding': 'sha256'},
    'project': {'project_uuid': 'identity', 'environment_uuid': 'identity', 'environment_id': 'identity'},
    'docktail': {'service_uuid': 'identity'}, 'register': {'service_uuid': 'identity'},
    'oauth-id': {'verified': 'boolean'}, 'oauth-secret': {'verified': 'boolean'},
    'start-docktail': {'verified': 'boolean'}, 'start-register': {'verified': 'boolean'},
    'record': {'verified': 'boolean'},
}


def identity(value):
    require(isinstance(value, str) and IDENTITY.fullmatch(value) is not None,
            'The operation returned no supported resource identity.')
    return value


def number_identity(value):
    require(type(value) is int and value >= 0, 'The operation returned no numeric owner identity.')
    return str(value)


def reference(step, field):
    require(step in OUTPUTS and field in OUTPUTS[step], 'The operation names an unsupported output.')
    return {'$output': {'step': step, 'field': field, 'type': OUTPUTS[step][field]}}


def credential_binding(key, values):
    """Commit an in-memory credential packet without a plain secret digest."""
    require(isinstance(key, bytes) and len(key) == 32 and isinstance(values, dict)
            and all(isinstance(k, str) and isinstance(v, str) and v for k, v in values.items()),
            'The protected operation credential binding is unavailable.')
    # The canonical representation stays in memory; neither it nor its values
    # belong in an operation plan or a diagnostic.
    import json
    return hmac.new(key, json.dumps(values, sort_keys=True, separators=(',', ':')).encode(), hashlib.sha256).hexdigest()


def initial_target(state):
    require(state.get('applied') is True and state.get('done') == [] and state.get('uncertain') is None,
            'Start this operation only after bootstrap and before the administrator claim.')
    record = state.get('record')
    require(isinstance(record, dict) and isinstance(record.get('infrastructure'), dict),
            'Bootstrap must record this exact server before operation review.')
    infra = record['infrastructure']
    require(all(type(infra.get(k)) is int and infra[k] > 0 for k in ('server_id', 'firewall_id', 'ssh_key_id'))
            and infra.get('versions') == PINS and 'plumbing' not in infra,
            'The initial Place identities or pinned versions differ.')
    tailnet_address(infra.get('tailnet_ipv4'))
    require(isinstance(state.get('tailnet_suffix'), str)
            and re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+ts\.net', state['tailnet_suffix']) is not None,
            'The native operation needs the checked Tailscale DNS suffix.')
    require(state.get('config', {}).get('place') == record.get('place'),
            'The setup settings and recorded Place identity differ.')
    token_scopes(state['config'].get('scopes'))
    require(not any(k in state for k in ('server_uuid', 'destination_uuid', 'project_uuid', 'docktail_uuid', 'register_uuid')),
            'The initial operation must not inherit generated Coolify identities.')
    return {'record_sha256': fingerprint(record), 'progress_sha256': fingerprint(state),
            'place': record['place']['name'], 'server_id': infra['server_id'],
            'firewall_id': infra['firewall_id'], 'ssh_key_id': infra['ssh_key_id'],
            'tailnet_ipv4': infra['tailnet_ipv4'], 'tailnet_suffix': state['tailnet_suffix'],
            'choice_sha256': state['choice_sha256'], 'journal': state['journal']}


def templates(flow, state, target):
    """Compile the nine fixed steps; UUIDs are typed producer outputs."""
    require(tuple(flow.STEPS) == STEPS, 'The recipe stage order differs from the native operation.')
    require(target == initial_target(state), 'The operation target differs from bootstrapped progress.')
    name = state['record']['place']['name']
    shared = {'team_id': reference('claim', 'team_id'),
              'credential_binding': reference('claim', 'credential_binding')}
    selection = {'server_uuid': reference('claim', 'server_uuid'),
                 'destination_uuid': reference('claim', 'destination_uuid'),
                 'project_uuid': reference('project', 'project_uuid')}
    packets = {'claim': {'action': 'claim-admin', 'target': target},
               'project': dict(shared, action='create-project', name=name + '-infrastructure')}
    for step in ('docktail', 'register'):
        packets[step] = dict(shared, action='create-service', arguments=dict(selection,
            name=name + '-' + step, environment_name='production', instant_deploy=False,
            docker_compose_raw=flow.DOCKTAIL if step == 'docktail' else flow.canary(state['config']['canary_name'])))
    for step in ('oauth-id', 'oauth-secret'):
        packets[step] = dict(shared, action='store-docktail-credential',
            service_uuid=reference('docktail', 'service_uuid'),
            key='TAILSCALE_OAUTH_CLIENT_' + ('ID' if step == 'oauth-id' else 'SECRET'),
            credential_source='reviewed-docktail-pair', methods=['POST', 'PATCH'])
    for step, producer in (('start-docktail', 'docktail'), ('start-register', 'register')):
        packets[step] = dict(shared, action='start-service', service_uuid=reference(producer, 'service_uuid'))
    packets['record'] = dict(shared, action='record-place', choice_sha256=state['choice_sha256'],
        project_uuid=reference('project', 'project_uuid'), docktail_uuid=reference('docktail', 'service_uuid'),
        register_uuid=reference('register', 'service_uuid'), canary=state['config']['canary_name'],
        origin='https://' + state['config']['canary_name'] + '.' + state['tailnet_suffix'])
    return [{'id': step, 'inputs': packets[step], 'outputs': copy.deepcopy(OUTPUTS[step])} for step in STEPS]


def build_plan(flow, core, state, bindings, **metadata):
    """Compile a native plan without resolving credentials or contacting a host.

    The CLI consumer must freshly select and commit the six binding packets.
    This compiler cannot turn a local draft or an old receipt into permission.
    """
    target = initial_target(state)
    require(isinstance(bindings, dict) and bindings.get('target') == fingerprint(target),
            'The native target commitment differs from bootstrapped progress.')
    name = state['record']['place']['name']
    origin = 'https://' + state['config']['canary_name'] + '.' + state['tailnet_suffix']
    review = {
        'effect': 'Finish private Place setup: restart Coolify once for the owner claim, create one infrastructure project, '
                  'two stopped service definitions, two docktail credential fields, start docktail and its canary, '
                  'then replace the unchanged local choice record. Save exact one-use operation receipts on this server.',
        'target': 'Place ' + name + ', Hetzner server ' + str(target['server_id']) + ', firewall '
                  + str(target['firewall_id']) + ', uploaded SSH key ' + str(target['ssh_key_id'])
                  + '. Coolify, docktail and the provider must retain their reviewed versions.',
        'cost': 'No new cloud resources are permitted. The existing server, storage, network and subscription charges continue. '
                'This operation cannot cap the provider invoice.',
        'access': 'Public inbound access stays closed. Existing tailnet policy decides who can reach ' + origin + '. '
                  'The owner creates and secures the first administrator and confirms the team. '
                  'The ordinary team token declares read, read:sensitive, write and deploy, never root or delete. '
                  'The API cannot establish its complete scope. No policy or credential grant is widened.',
        'data': 'The exact protected docktail OAuth pair goes only to docktail on this server. It can register Tailscale services '
                'and has Docker and Tailscale socket access. Docktail retains its disclosed outbound version check. '
                'The owner claim supplies a new Coolify token, bound to the owner-confirmed team before any project write. '
                'No application database, user data or email is part of this operation.',
        'irreversible': 'Credentials persist in the selected Coolify instance. Owner and server administrators can read them. '
                        'A lost response stops the operation for independent reconciliation; no write is automatically repeated. '
                        'Cloud destruction, access changes and leftover cleanup require separate approval.',
    }
    slot = resource_slot(state)
    if 'resource_slot' in metadata:
        require(metadata.pop('resource_slot') == slot, 'The operation resource slot differs from this Place.')
    return core.make_plan('finish-place-v1', bindings=bindings, steps=templates(flow, state, target),
                          review=review, resource_slot=slot, **metadata)


def resource_slot(state):
    """One fixed finish operation per actual infrastructure target, across IDs."""
    infrastructure = state['record']['infrastructure']
    require(all(type(infrastructure.get(key)) is int and infrastructure[key] > 0
                for key in ('server_id', 'firewall_id', 'ssh_key_id')),
            'The operation resource slot needs the three checked Place identities.')
    return fingerprint({'kind': 'finish-place-v1', 'server_id': infrastructure['server_id'],
        'firewall_id': infrastructure['firewall_id'], 'ssh_key_id': infrastructure['ssh_key_id']})


def actual_inputs(flow, state, step, completed, *, observed_team=None, observed_credential_binding=None):
    """Select final non-secret inputs from current state and checked producers.

    Current owner/token observations deliberately replace the expected output
    references. Native begin/dispatched must compare them with the approved
    producer, so a different token or team cannot inherit its authority.
    """
    require(step in STEPS and state.get('done') == list(STEPS[:STEPS.index(step)]),
            'The selected operation stage is not next in progress.')
    original = initial_state(state, completed)
    packet = templates(flow, original, initial_target(original))[STEPS.index(step)]['inputs']

    def resolve(value):
        if isinstance(value, dict):
            if '$output' in value:
                output = value['$output']
                require(output['step'] in completed, 'A required operation producer has not completed.')
                return checked_outputs(output['step'], completed[output['step']])[output['field']]
            return {k: resolve(v) for k, v in value.items()}
        if isinstance(value, list): return [resolve(v) for v in value]
        return value

    packet = resolve(packet)
    if step != 'claim':
        identity(observed_team)
        require(isinstance(observed_credential_binding, str) and SHA256.fullmatch(observed_credential_binding) is not None,
                'Observe the current protected Coolify credential before selecting a write.')
        packet['team_id'] = observed_team
        packet['credential_binding'] = observed_credential_binding
    return packet


def checked_outputs(step, value):
    require(step in OUTPUTS and isinstance(value, dict) and set(value) == set(OUTPUTS[step]),
            'The observed operation output fields differ.')
    for field, kind in OUTPUTS[step].items():
        item = value[field]
        if kind == 'identity': identity(item)
        elif kind == 'sha256':
            require(isinstance(item, str) and SHA256.fullmatch(item) is not None,
                    'The operation returned no credential binding.')
        else: require(item is True, 'A required operation check did not pass.')
    for field in ('team_id', 'environment_id'):
        if field in value:
            require(re.fullmatch(r'0|[1-9][0-9]*', value[field]) is not None,
                    'A numeric owner identity is not canonical.')
    return copy.deepcopy(value)


def state_outputs(state, completed):
    """Reject progress IDs not backed by completed, authority-checked outputs."""
    done = state.get('done')
    require(isinstance(done, list) and done == list(STEPS[:len(done)]) and set(completed) == set(done),
            'Progress and completed operation receipts differ.')
    require(state.get('uncertain') is None, 'An operation result is uncertain; reconcile it before continuing.')
    for step in done: checked_outputs(step, completed[step])
    expected = {}
    if 'claim' in done:
        expected.update(server_uuid=completed['claim']['server_uuid'], destination_uuid=completed['claim']['destination_uuid'])
    for step, key in (('project', 'project_uuid'), ('docktail', 'docktail_uuid'), ('register', 'register_uuid')):
        if step in done: expected[key] = completed[step]['project_uuid' if step == 'project' else 'service_uuid']
    for field in ('server_uuid', 'destination_uuid', 'project_uuid', 'docktail_uuid', 'register_uuid'):
        require((field not in state) if field not in expected else state.get(field) == expected[field],
                'A local generated identity has no matching completed operation receipt.')
    return expected


def initial_state(state, completed):
    """Reconstruct only the receipt-proved transitions to the approved start."""
    state_outputs(state, completed)
    original = copy.deepcopy(state)
    for field in ('server_uuid', 'destination_uuid', 'project_uuid', 'docktail_uuid', 'register_uuid'):
        original.pop(field, None)
    original['done'] = []
    if 'record' in completed:
        plumbing = original['record']['infrastructure'].pop('plumbing', None)
        require(plumbing == {'project_uuid': completed['project']['project_uuid'],
                'docktail_uuid': completed['docktail']['service_uuid'],
                'canary_uuid': completed['register']['service_uuid'],
                'tailnet_service_name': original['config']['canary_name']},
                'The recorded Place differs from its completed operation outputs.')
    initial_target(original)
    return original


def team(api, expected):
    current = api.coolify_team()
    require(isinstance(current, dict) and number_identity(current.get('id')) == expected,
            'The credential no longer identifies the owner-confirmed Coolify team.')
    require(api.registration_closed() and api.coolify_version() == PINS['coolify'],
            'The claimed instance or Coolify version differs.')


def read(api, path):
    return api.request('GET', api.coolify_url(path), api.coolify_token)


def oauth_commitment(api, uuid, names, key):
    """Reduce permitted sensitive reads to a keyed commitment inside the consumer.

    Masked, omitted, duplicate or differently scoped values cannot pass. Raw
    provider values never leave this function or enter a plan or receipt.
    """
    permitted = {'TAILSCALE_OAUTH_CLIENT_ID', 'TAILSCALE_OAUTH_CLIENT_SECRET'}
    require(isinstance(names, tuple) and names and set(names) <= permitted,
            'Select only the reviewed docktail credential fields.')
    rows = read(api, 'services/' + quote(identity(uuid), safe='') + '/envs')
    require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows),
            'The private credential read was inconclusive.')
    values = {}
    for name in names:
        selected = [row for row in rows if row.get('key') == name]
        require(len(selected) == 1 and selected[0].get('is_preview') is False
                and selected[0].get('is_runtime') is True
                and isinstance(selected[0].get('value'), str) and selected[0]['value'],
                'The stored credential value or its production scope could not be established.')
        values[name] = selected[0]['value']
    return credential_binding(key, values)


def localhost(api):
    rows = read(api, 'servers')
    require(isinstance(rows, list) and all(isinstance(r, dict) for r in rows),
            'Coolify returned no complete server list.')
    rows = [r for r in rows if r.get('name') == 'localhost' and r.get('ip') in LOOPBACK]
    require(len(rows) == 1, 'Select one checked localhost server before continuing.')
    server = identity(rows[0].get('uuid'))
    # Read the selected object independently; list membership alone is not a
    # receipt for a writable destination.
    observed = read(api, 'servers/' + quote(server, safe=''))
    require(isinstance(observed, dict) and observed.get('uuid') == server
            and observed.get('name') == 'localhost' and observed.get('ip') in LOOPBACK,
            'The selected localhost server differs from its list entry.')
    destinations = read(api, 'servers/' + quote(server, safe='') + '/destinations')
    require(isinstance(destinations, list) and len(destinations) == 1 and isinstance(destinations[0], dict),
            'The selected localhost server has no unique Docker destination.')
    dest = destinations[0]
    require(dest.get('name') == 'coolify' and dest.get('type') == 'standalone'
            and dest.get('server_uuid') == server and dest.get('network') == 'coolify',
            'The selected destination is not the recipe standalone Docker destination.')
    return {'server_uuid': server, 'destination_uuid': identity(dest.get('uuid'))}


def project(api, expected_team, name, uuid, *, services=()):
    team(api, expected_team)
    uuid = identity(uuid)
    observed = read(api, 'projects/' + quote(uuid, safe=''))
    require(isinstance(observed, dict) and observed.get('uuid') == uuid and observed.get('name') == name,
            'The generated project does not match the reviewed name and identity.')
    envs = observed.get('environments')
    require(isinstance(envs, list) and len(envs) == 1 and isinstance(envs[0], dict)
            and envs[0].get('name') == 'production',
            'The generated project must have one production environment.')
    env_uuid = identity(envs[0].get('uuid'))
    environment = read(api, 'projects/' + quote(uuid, safe='') + '/' + quote(env_uuid, safe=''))
    require(isinstance(environment, dict) and environment.get('uuid') == env_uuid
            and environment.get('name') == 'production' and isinstance(environment.get('services'), list),
            'The generated production environment could not be read independently.')
    collections = ('applications', 'postgresqls', 'redis', 'mongodbs', 'mysqls', 'mariadbs')
    require(all(environment.get(field) == [] for field in collections),
            'The infrastructure project contains an unexpected application or database.')
    actual = environment['services']
    require(all(isinstance(row, dict) and isinstance(row.get('name'), str) and isinstance(row.get('uuid'), str)
                for row in actual), 'The infrastructure service inventory is inconclusive.')
    actual = [{'name': row['name'], 'uuid': identity(row['uuid'])} for row in actual]
    require(sorted(actual, key=lambda row: (row['name'], row['uuid']))
            == sorted(list(services), key=lambda row: (row['name'], row['uuid'])),
            'The infrastructure project contains services outside its completed operation receipts.')
    return checked_outputs('project', {'project_uuid': uuid, 'environment_uuid': env_uuid,
        'environment_id': number_identity(environment.get('id'))})


def service(api, expected_team, body, project_output, uuid, container_observer, *, running):
    """Verify provider ownership/definition and a separate Docker observation."""
    team(api, expected_team)
    checked_outputs('project', project_output)
    uuid = identity(uuid)
    require(body.get('project_uuid') == project_output['project_uuid'] and body.get('instant_deploy') is False,
            'The service request differs from the completed project receipt.')
    environment = read(api, 'projects/' + quote(body['project_uuid'], safe='') + '/' + quote(project_output['environment_uuid'], safe=''))
    require(isinstance(environment, dict) and environment.get('uuid') == project_output['environment_uuid']
            and number_identity(environment.get('id')) == project_output['environment_id']
            and environment.get('name') == 'production' and isinstance(environment.get('services'), list),
            'The generated service environment differs.')
    rows = [r for r in environment['services'] if isinstance(r, dict) and r.get('name') == body['name']]
    require(len(rows) == 1 and rows[0].get('uuid') == uuid,
            'The reviewed service has no unique membership in its production environment.')
    data = read(api, 'services/' + quote(uuid, safe=''))
    require(isinstance(data, dict) and data.get('uuid') == uuid and data.get('name') == body['name']
            and isinstance(data.get('server'), dict) and data['server'].get('uuid') == body['server_uuid']
            and isinstance(data.get('destination'), dict) and data['destination'].get('uuid') == body['destination_uuid']
            and number_identity(data.get('environment_id')) == project_output['environment_id']
            and data.get('docker_compose_raw') == body['docker_compose_raw'],
            'The generated service owner, destination or complete Compose definition differs.')
    apps = data.get('applications')
    require(data.get('databases') == [] and isinstance(apps, list) and len(apps) == 1
            and isinstance(apps[0], dict) and apps[0].get('name') in ('docktail', 'canary')
            and not any(apps[0].get(k) for k in ('fqdn', 'ports', 'url', 'is_removed_from_compose')),
            'The generated service has unexpected processes, ports or addresses.')
    role = 'docktail' if body['name'].endswith('-docktail') else 'canary'
    image = 'ghcr.io/marvinvr/docktail:1.8.6' if role == 'docktail' else 'traefik/whoami:v1.11.0'
    require(apps[0].get('name') == role and apps[0].get('image') == image,
            'The generated service process or image differs.')
    # An API status can lag or omit containers. The production observer must
    # inspect only this role/UUID on the metadata-checked instance.
    fact = container_observer(uuid, role, image, running)
    require(fact == {'verified': True}, 'The independent service container check did not pass.')
    return {'service_uuid': uuid}
