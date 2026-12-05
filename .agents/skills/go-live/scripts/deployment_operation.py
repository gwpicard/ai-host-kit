"""Guide the fixed first private deployment under one native parent approval.

Existing selectors, transports, one-use claims and independent checks remain in
force. Local fixture checks do not establish a live recipe or owner approval.
"""

import argparse
import copy
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import tempfile
import time
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import deployment_bindings
import runtime_settings
from runtime_settings import pg
import operation_plan
import operation_transport
import files
import runtime_service


class DeploymentContext:
    """Keep selected paths and a private HMAC key; recompute authority inputs."""

    def __init__(self, args, key, file_marker):
        self.args = copy.copy(args)
        self.key = key
        self.file_marker = file_marker

    def fresh(self):
        args = self.args
        pg.require(getattr(args, 'file_key', None) is not None,
                   'Select the dedicated application storage key file before preparing deployment.')
        tool, source = runtime_settings.db_stage.migrate.committed_inputs(args.repo, args.commit)
        runtime_settings.db_stage.runtime_plan.runtime_config(tool)
        place, api, database = pg.load_target(args, tool)
        _, journal = pg.current_place(args.place)
        profile = runtime_settings.profile.resolve(
            tool, place, journal, pg.host_fit.rv.read_json(args.config))
        values, _ = runtime_settings.profile.protected_inputs(args.runtime_key, profile)
        pg.require(profile['staff'] == 'none' and profile['shared']['SMTP_PORT'] == '587'
                   and profile['shared']['SMTP_SECURE'] == 'false',
                   'The native private deployment supports invited email and SMTP STARTTLS on port 587 only.')
        pg.gate.configure_secrets(args.file_key)
        file_values = dict(pg.gate.SECRET_VALUES)
        fields = {'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY'}
        pg.require(set(file_values) == fields and all(k in values
                   and hmac.compare_digest(file_values[k].encode(), values[k].encode()) for k in fields),
                   'Use the same dedicated application storage credentials for the file proof and runtime.')
        runtime_settings.profile.check_storage(profile, values)
        image_tag = 'ai-host-kit/' + tool['tool']['name'] + ':' + args.commit
        image = runtime_settings.db_stage.migrate.build_image.remote_image_id(
            place, runtime_settings.db_stage.migrate.build_image.REMOTE_INSPECT,
            [image_tag, source['context'], args.commit], subprocess.DEVNULL, 45)
        pg.require(image == args.image_id, 'The selected image differs from the verified committed image.')
        source = dict(source, image=image)
        lifetime = int(profile['shared']['FILES_LINK_SECONDS'])
        pg.require(lifetime == 60, 'This first native deployment requires the one-minute file proof. Use the existing workflow for other lifetimes.')
        pg.require(isinstance(self.file_marker, str) and len(self.file_marker) == 64
                   and all(c in '0123456789abcdef' for c in self.file_marker),
                   'Select the original synthetic file marker.')
        file_test = dict(bucket=profile['storage']['bucket'], region=profile['storage']['region'],
                         declared=profile['storage']['declared'], bytes=32,
                         lifetime_seconds=lifetime,
                         marker_sha256=hashlib.sha256(files.marker({'marker': self.file_marker})).hexdigest(),
                         object_key=files.object_key({'marker': self.file_marker}))
        manifest = deployment_bindings.implementation_manifest(Path(__file__).resolve().parents[2])
        commitments = deployment_bindings.bindings(
            place=place, progress=journal, source=source, profile=profile, values=values,
            key=self.key, implementation=manifest, database_request=database, file_test=file_test)
        return dict(tool=tool, source=source, place=place, profile=profile, database=database,
                    file_test=file_test, bindings=commitments)


def output(step, field, kind='identity'):
    return {'$output': {'step': step, 'field': field, 'type': kind}}


def make_plan(context, *, operation_id=None, created_at=None, expires_at=None):
    selected = context.fresh()
    source, profile, database = selected['source'], selected['profile'], selected['database']
    db = output('database', 'database_uuid')
    shared = dict(commit=source['commit'], image_id=source['image'],
                  source_sha256=deployment_bindings.digest(source))
    steps = [
        dict(id='database', inputs={'database': database}, outputs={'database_uuid': 'identity'}),
        dict(id='migrate', inputs=dict(shared, database_uuid=db), outputs={'migration_sha256': 'sha256'}),
        dict(id='files', inputs=selected['file_test'], outputs={'file_proof_sha256': 'sha256'}),
        dict(id='database-credentials', inputs=dict(shared, database_uuid=db,
             migration_sha256=output('migrate', 'migration_sha256', 'sha256')),
             outputs={'credentials_sha256': 'sha256'}),
        dict(id='settings', inputs=dict(shared, database_uuid=db,
             profile_sha256=deployment_bindings.digest(profile),
             credentials_sha256=output('database-credentials', 'credentials_sha256', 'sha256')),
             outputs={'settings_sha256': 'sha256'}),
        dict(id='create-service', inputs=dict(shared, database_uuid=db,
             profile_sha256=deployment_bindings.digest(profile),
             settings_sha256=output('settings', 'settings_sha256', 'sha256')),
             outputs={'service_uuid': 'identity'}),
        dict(id='start-service', inputs=dict(shared, database_uuid=db,
             service_uuid=output('create-service', 'service_uuid')),
             outputs={'healthy': 'boolean'}),
    ]
    review = dict(
        effect='Create the private database, run the committed migrations, check files, stage credentials, then create and start web and worker.',
        target=f"Tool {selected['tool']['tool']['name']} on {selected['place']['place']['name']}, server {selected['place']['infrastructure']['server_id']}, source {source['commit']}, image {source['image'][7:19]}.",
        cost='Use the existing server. A new database volume and storage test use disk and may incur storage and request charges.',
        access=f"Private origin {profile['origin']}. Existing tailnet policy controls reachability. Application sign-in uses {runtime_settings.profile.staff_scope(profile)}.",
        data=f"Web and worker receive application storage access to {profile['storage']['bucket']} in {profile['storage']['region']} "
             f"and mail credentials for {profile['shared']['SMTP_HOST']} on port {profile['shared']['SMTP_PORT']} using STARTTLS, "
             f"with sender domain {profile['shared']['MAIL_FROM'].split('@')[1]}. "
             f"The declared mail processing residency is {profile['mail_region']}"
             + (' (unrestricted).' if profile['mail_region'] == 'any' else '. This is a declared region, not independent residency verification.')
             + ' Both roles receive their restricted database credentials. Web also receives sign-in settings and a generated session secret. '
               'The values persist on the selected server, where server and Docker administrators can read them. '
               'The synthetic file link lasts one minute and matching test bytes are removed.',
        irreversible='Database migrations write to the new database. Startup can change data and send mail. Interrupted writes remain uncertain; this operation never blindly repeats them.')
    slot = operation_plan.fingerprint(dict(kind='deploy-private-v1',
            server_id=selected['place']['infrastructure']['server_id'],
            project_uuid=database['project_uuid'], database=database['name']))
    return operation_plan.make_plan('deploy-private-v1', bindings=selected['bindings'], steps=steps,
                                    review=review, resource_slot=slot, operation_id=operation_id,
                                    created_at=created_at, expires_at=expires_at)


def validate_selection(context, plan):
    """Derive review text and requests again; stored commitments alone are insufficient."""
    operation_plan.validate_plan(plan)
    expected = make_plan(context, operation_id=plan['operation_id'],
                         created_at=plan['created_at'], expires_at=plan['expires_at'])
    pg.require(expected == plan,
               'The saved operation differs from its selected target, fixed requests or review. Nothing new was sent.')


def require_authority(authority):
    pg.require(isinstance(authority, operation_plan.OperationAuthority)
               and authority.plan['kind'] == 'deploy-private-v1'
               and isinstance(authority.remote, operation_plan.RemoteClaims),
               'Use the native private deployment authority and instance-bound remote journal.')


def source_inputs(selected):
    source = selected['source']
    return dict(commit=source['commit'], image_id=source['image'],
                source_sha256=deployment_bindings.digest(source))


def run_database(context, authority):
    """Spend the parent step before the existing exclusive database attempt."""
    require_authority(authority)
    selected = context.fresh()
    authority.begin('database', {'database': selected['database']}, bindings=selected['bindings'])
    with pg.place_lock(selected['place']):
        current = context.fresh()
        place, api, body = pg.load_target(context.args, current['tool'])
        pg.require(place == current['place'] and body == current['database'],
                   'The database target changed during operation preparation.')
        path = context.args.place.with_name(body['name'] + '.json')
        pg.require(not path.exists() and not path.is_symlink() and not pg.inventory(api, body),
                   'An existing database or receipt needs inspection before another create.')
        authority.dispatched('database', {'database': body}, bindings=current['bindings'])
        receipt = pg.create(api, body, path, parent=_parent(authority))
        evidence = pg.verify(place, api, body, receipt)
        receipt = dict(receipt, state='verified', verification=evidence)
        pg.save(path, receipt)
        authority.complete('database', {'database_uuid': pg.identity(receipt['uuid'])},
                           evidence_sha256=operation_plan.fingerprint(receipt))


def run_migration(context, authority):
    """Run the selected committed SQL under the original operation authority."""
    require_authority(authority)
    migrate = runtime_settings.db_stage.migrate
    selected = context.fresh()
    place, target, path = migrate.select(context.args)
    _database_receipt(context, selected, authority)
    inputs = dict(source_inputs(selected), database_uuid=target['uuid'])
    pg.require(place == selected['place'], 'The migration Place differs from the selected operation.')
    authority.begin('migrate', inputs, bindings=selected['bindings'])
    with pg.place_lock(place):
        current = context.fresh()
        place, target, path = migrate.select(context.args)
        pg.require(not path.exists() and not path.is_symlink(),
                   'A migration attempt exists. Reconcile it before continuing.')
        migrate.remote('plan', place, target)
        inputs = dict(source_inputs(current), database_uuid=target['uuid'])
        authority.dispatched('migrate', inputs, bindings=current['bindings'])
        receipt = dict(state='attempted', target=target, **_parent(authority))
        pg.write_record(receipt, path, lambda _: None)
        migrate.remote('apply', place, target)
        # A separate read verifies the durable SQL ledger and restricted roles.
        evidence = migrate.remote('check', place, target)
        receipt = dict(receipt, state='verified', verification=evidence)
        pg.save(path, receipt)
        sha = operation_plan.fingerprint(receipt)
        authority.complete('migrate', {'migration_sha256': sha}, evidence_sha256=sha)


def _args(context, stage):
    args = copy.copy(context.args)
    args.stage = stage
    return args


def _parent(authority):
    return dict(operation_id=authority.plan['operation_id'], operation_sha256=operation_plan.fingerprint(authority.plan))


def require_parent(receipt, authority):
    pg.require(isinstance(receipt, dict) and all(receipt.get(k) == v for k, v in _parent(authority).items()),
               'The child receipt belongs to another operation. Keep it for inspection; no result was admitted.')
    return receipt


def _verified(path, authority):
    receipt = pg.host_fit.rv.read_json(path)
    require_parent(receipt, authority)
    pg.require(receipt.get('state') == 'verified', 'Verify the original child receipt before continuing this operation.')
    return receipt


def _database_receipt(context, selected, authority):
    path = context.args.database_receipt or context.args.place.with_name(selected['database']['name'] + '.json')
    receipt = _verified(path, authority)
    pg.require(receipt.get('target') == selected['database'], 'The parent database receipt selects another target.')
    return receipt


def _migration_receipt(context, target, authority):
    _, current, path = runtime_settings.db_stage.migrate.select(context.args)
    receipt = _verified(path, authority)
    pg.require(current == target and receipt.get('target') == target,
               'The migration receipt differs from the original database, image or source.')
    return receipt


def _file_selection(context, selected):
    # Reuse the complete existing storage selector against the committed handover,
    # not a potentially edited working-tree handover. This temporary file contains
    # declarations only; the protected application values are never written here.
    with tempfile.NamedTemporaryFile(mode='w+', suffix='.json') as handover:
        json.dump(selected['tool'], handover); handover.flush()
        test = selected['file_test']
        args = SimpleNamespace(handover=Path(handover.name), place=context.args.place,
                               declared=test['declared'], bucket=test['bucket'], region=test['region'],
                               file_key=context.args.file_key)
        place, target, app, state = files.select(args)
    values, _ = runtime_settings.profile.protected_inputs(context.args.runtime_key, selected['profile'])
    pg.require(deployment_bindings.credential_commitment(values, context.key) == selected['bindings']['credentials']
               and hmac.compare_digest(app.access.encode(), values['AWS_ACCESS_KEY_ID'].encode())
               and hmac.compare_digest(app.private.encode(), values['AWS_SECRET_ACCESS_KEY'].encode()),
               'The actual file transport credential differs from the approved application credential.')
    pg.require(place == selected['place'] and target['lifetime'] == 60,
               'The file proof differs from this selected private Place or one-minute lifetime.')
    files.preflight(target, app, state)
    return place, target, app, state


def _file_paths(context, authority):
    name = context.args.place.stem + '-files-' + authority.plan['operation_id']
    path = context.args.place.with_name(name + '.json')
    return path, path.with_name(path.name + '.attempt.json')


def _check_file_receipt(context, authority, selected):
    _, target, app, _ = _file_selection(context, selected)
    plan_path, path = _file_paths(context, authority)
    plan = pg.host_fit.rv.read_json(plan_path)
    receipt = _verified(path, authority)
    pg.require(plan == dict(target=target, marker=context.file_marker, **_parent(authority))
               and receipt.get('plan_sha256') == pg.fingerprint(plan)
               and all(receipt.get(k) is True for k in ('anonymous_denied', 'signed_bytes_verified', 'expired_denied', 'removed')),
               'The synthetic file proof has not completed every private, signed, expiry and cleanup check.')
    pg.require(files.send(app.request('HEAD', target['bucket'], files.object_key(plan)))[0] == 404,
               'The synthetic file object is not confirmed absent. Keep the operation uncertain.')
    return receipt


def run_files(context, authority):
    require_authority(authority)
    selected = context.fresh()
    place, target, app, _ = _file_selection(context, selected)
    plan_path, receipt_path = _file_paths(context, authority)
    pg.require(not os.path.lexists(plan_path) and not os.path.lexists(receipt_path),
               'An original file plan or attempt exists. Inspect it; no repeated upload is permitted.')
    # This private legacy plan retains the legacy credential binding for its
    # existing recovery CLI. Only the keyed parent commitment enters native data.
    plan = dict(target=target, marker=context.file_marker, **_parent(authority))
    with pg.place_lock(place):
        current = context.fresh()
        place, target, app, _ = _file_selection(context, current)
        pg.require(target == plan['target'], 'The application file target changed before its attempt.')
        authority.begin('files', current['file_test'], bindings=current['bindings'])
        pg.write_record(plan, plan_path, lambda _: None)
        authority.dispatched('files', current['file_test'], bindings=context.fresh()['bindings'])
        # Existing apply performs the conditional 32-byte PUT, private/signed
        # reads, actual one-minute expiry, matching conditional DELETE and HEAD.
        files.apply(app, target, plan, receipt_path, parent=_parent(authority))
        receipt = _check_file_receipt(context, authority, context.fresh())
        sha = operation_plan.fingerprint(receipt)
        authority.complete('files', {'file_proof_sha256': sha}, evidence_sha256=sha)


def _credential_inputs(context, selected, packet, authority):
    _database_receipt(context, selected, authority)
    migration = _migration_receipt(context, packet['migration'], authority)
    return dict(source_inputs(selected), database_uuid=packet['migration']['uuid'],
                migration_sha256=operation_plan.fingerprint(migration))


def run_database_credentials(context, authority):
    require_authority(authority)
    module = runtime_settings.db_stage
    selected = context.fresh()
    place, packet, binding, path, _, observed = module.inspect(_args(context, 'apply'))
    pg.require(place == selected['place'], 'Database credential staging selected another Place.')
    with pg.place_lock(place):
        current = context.fresh()
        place, packet, binding, path, _, observed = module.inspect(_args(context, 'apply'))
        inputs = _credential_inputs(context, current, packet, authority)
        authority.begin('database-credentials', inputs, bindings=current['bindings'])
        packet['attempt'] = secrets.token_hex(16)
        receipt = dict(state='attempted', attempt=packet['attempt'], binding=binding, **_parent(authority))
        pg.write_record(receipt, path, lambda _: None)
        packet['expected'] = observed
        authority.dispatched('database-credentials', inputs, bindings=context.fresh()['bindings'])
        result = module.migrate.remote('credentials-write', place, packet)
        pg.require(result == {'state': 'verified', 'present': ['web', 'web/settings', 'worker', 'worker/settings']},
                   'The credential write did not confirm both roles. Inspect the uncertain attempt.')
        _, _, _, _, retained, readback = module.inspect(_args(context, 'check'))
        require_parent(retained, authority)
        pg.require(readback['state'] == 'verified', 'The independent role credential read-back was incomplete.')
        receipt = dict(retained, state='verified')
        pg.save(path, receipt)
        sha = operation_plan.fingerprint(receipt)
        authority.complete('database-credentials', {'credentials_sha256': sha}, evidence_sha256=sha)


def _settings_inputs(context, selected, packet, authority):
    _, _, _, _, receipt, observed = runtime_settings.db_stage.inspect(_args(context, 'check'))
    require_parent(receipt, authority)
    pg.require(receipt['state'] == 'verified' and observed['state'] == 'verified',
               'The independently observed database credential receipt is not verified.')
    return dict(source_inputs(selected), database_uuid=packet['db_packet']['migration']['uuid'],
                profile_sha256=deployment_bindings.digest(selected['profile']),
                credentials_sha256=operation_plan.fingerprint(receipt))


def run_settings(context, authority):
    require_authority(authority)
    selected = context.fresh()
    place, _, _, _, _, _, _ = runtime_settings.selection(_args(context, 'apply'))
    pg.require(place == selected['place'], 'Application settings selected another Place.')
    with pg.place_lock(place):
        current = context.fresh()
        place, packet, stamps, path, _, observed, values = runtime_settings.selection(_args(context, 'apply'))
        pg.require(deployment_bindings.credential_commitment(values, context.key) == current['bindings']['credentials'],
                   'The selected application values differ from their approved protected commitment.')
        inputs = _settings_inputs(context, current, packet, authority)
        authority.begin('settings', inputs, bindings=current['bindings'])
        packet['attempt'] = secrets.token_hex(16)
        receipt = dict(state='attempted', attempt=packet['attempt'], binding=packet['binding'],
                       input_files=stamps, **_parent(authority))
        pg.write_record(receipt, path, lambda _: None)
        packet['expected'] = observed
        # fresh() recomputes the protected application HMAC before transfer.
        authority.dispatched('settings', inputs, bindings=context.fresh()['bindings'])
        pg.require(runtime_settings.exchange('write', place, packet, values)['state'] == 'verified',
                   'Application settings transfer was not confirmed. Inspect the uncertain attempt.')
        _, _, _, _, retained, readback, _ = runtime_settings.selection(_args(context, 'check'))
        require_parent(retained, authority)
        pg.require(readback['state'] == 'verified', 'The independent application settings read-back was incomplete.')
        receipt = dict(retained, state='verified')
        pg.save(path, receipt)
        sha = operation_plan.fingerprint(receipt)
        authority.complete('settings', {'settings_sha256': sha}, evidence_sha256=sha)


def _service_inputs(context, selected, packet, authority):
    _, _, _, _, receipt, observed, _ = runtime_settings.selection(_args(context, 'check'))
    require_parent(receipt, authority)
    pg.require(receipt['state'] == 'verified' and observed['state'] == 'verified',
               'Verify the original application settings before creating the service.')
    return dict(source_inputs(selected), database_uuid=packet['db_packet']['migration']['uuid'],
                profile_sha256=deployment_bindings.digest(selected['profile']),
                settings_sha256=operation_plan.fingerprint(receipt))


def run_create_service(context, authority):
    require_authority(authority)
    selected = context.fresh()
    _, place, _, _, _, _, _, _ = runtime_service.select(_args(context, 'create'))
    pg.require(place == selected['place'], 'Service creation selected another Place.')
    with pg.place_lock(place):
        current = context.fresh()
        api, place, body, binding, path, _, _, packet = runtime_service.select(_args(context, 'create'))
        inputs = _service_inputs(context, current, packet, authority)
        authority.begin('create-service', inputs, bindings=current['bindings'])
        receipt = dict(binding, state='creating', **_parent(authority))
        pg.write_record(receipt, path, lambda _: None)
        authority.dispatched('create-service', inputs, bindings=context.fresh()['bindings'])
        pg.require(runtime_service.claim(place, packet, binding, 'create', spend=True) == 'spent',
                   'Could not spend the original service create claim.')
        uuid = pg.identity(api.create_service(body))
        pg.save(path, dict(receipt, uuid=uuid))
        _, _, _, _, _, observed, returned, _ = runtime_service.select(_args(context, 'reconcile-create'))
        require_parent(observed, authority)
        pg.require(returned == uuid, 'The independent stopped-service read-back returned another resource.')
        receipt = dict(observed, state='created')
        pg.save(path, receipt)
        authority.complete('create-service', {'service_uuid': uuid}, evidence_sha256=operation_plan.fingerprint(receipt))


def _start_inputs(selected, packet, uuid):
    return dict(source_inputs(selected), database_uuid=packet['db_packet']['migration']['uuid'], service_uuid=uuid)


def _check_start(context, authority):
    _, place, _, _, path, receipt, uuid, _ = runtime_service.select(_args(context, 'check'))
    require_parent(receipt, authority)
    args = _args(context, 'check')
    args.deployment = path
    code, _ = runtime_service.runtime_check.inspect(args, allowed_states=('starting', 'start_requested', 'verified'))
    pg.require(code == 0, 'The selected role containers did not pass their independent runtime check.')
    code, _, observed = runtime_service.tool_health.observe({'health_address': receipt['origin'] + '/api/health'}, args.commit)
    pg.require(code == 0 and observed == args.commit,
               'The private HTTPS health endpoint did not verify this commit, database and worker.')
    checks = dict(receipt.get('checks', {}), health=dict(status='ok', commit=observed, database='ok', jobs='ok'))
    verified = dict(receipt, state='verified', checks=checks)
    if not receipt.get('verified_utc'):
        verified['verified_utc'] = datetime.now(timezone.utc).isoformat()
    pg.save(path, verified)
    return verified


def _wait_start(context, authority, limit=180, interval=5):
    deadline = time.monotonic() + limit
    while True:
        try:
            return _check_start(context, authority)
        except (pg.Refused, OSError):
            pg.require(time.monotonic() < deadline,
                       'The original start is still uncertain. Inspect or reconcile it; no repeated start was sent.')
            time.sleep(interval)


def run_start_service(context, authority):
    require_authority(authority)
    selected = context.fresh()
    _, place, _, _, _, _, _, _ = runtime_service.select(_args(context, 'start'))
    pg.require(place == selected['place'], 'Service start selected another Place.')
    with pg.place_lock(place):
        current = context.fresh()
        api, place, _, binding, path, receipt, uuid, packet = runtime_service.select(_args(context, 'start'))
        require_parent(receipt, authority)
        inputs = _start_inputs(current, packet, uuid)
        authority.begin('start-service', inputs, bindings=current['bindings'])
        pg.save(path, dict(receipt, state='starting'))
        authority.dispatched('start-service', inputs, bindings=context.fresh()['bindings'])
        pg.require(runtime_service.claim(place, packet, binding, 'start', uuid, spend=True) == 'spent',
                   'Could not spend the original service start claim.')
        api.start_service(uuid)
        pg.save(path, dict(receipt, state='start_requested'))
        verified = _wait_start(context, authority)
        authority.complete('start-service', {'healthy': True}, evidence_sha256=operation_plan.fingerprint(verified))


RUNNERS = {'database': run_database, 'migrate': run_migration, 'files': run_files,
           'database-credentials': run_database_credentials, 'settings': run_settings,
           'create-service': run_create_service, 'start-service': run_start_service}


def run(context, authority):
    require_authority(authority)
    validate_selection(context, authority.plan)
    while True:
        step = authority.next_step()
        if step is None:
            return authority.status()
        RUNNERS[step](context, authority)


def status(context, authority):
    require_authority(authority)
    operation_plan.match_approval(authority.plan, authority.approval)
    current = context.fresh()
    pg.require(current['bindings'] == authority.plan['bindings'], 'The recorded operation inputs changed. No write can continue.')
    rows = {r['step']: r for r in authority.status()}
    return [{'step': step, 'state': rows[step]['state'] if step in rows else 'pending'}
            for step in operation_plan.STEPS['deploy-private-v1']]


def _reconcile(context, authority, step=None):
    """Verify the original child result, then repair only receipt metadata."""
    require_authority(authority)
    validate_selection(context, authority.plan)
    selected = context.fresh()
    pg.require(selected['bindings'] == authority.plan['bindings'], 'Original operation inputs changed; reconcile cannot choose a replacement.')
    remote = authority.remote.snapshot(authority.plan['operation_id'])
    pg.require(remote and (step is None or step == remote[-1]['step']), 'Select the original last attempted operation step.')
    step = remote[-1]['step']
    if step == 'database':
        place, api, body = pg.load_target(context.args, selected['tool'])
        path = context.args.place.with_name(body['name'] + '.json')
        receipt = pg.host_fit.rv.read_json(path)
        require_parent(receipt, authority)
        pg.require(receipt.get('target') == body, 'The retained database attempt differs from this operation.')
        # A lost create UUID cannot be guessed from a name alone.
        pg.require(receipt.get('uuid'), 'The lost database identity needs explicit inspection before reconciliation.')
        evidence = pg.verify(place, api, body, receipt)
        receipt = dict(receipt, state='verified', verification=evidence)
        pg.save(path, receipt)
        out = {'database_uuid': pg.identity(receipt['uuid'])}
    elif step == 'migrate':
        migrate = runtime_settings.db_stage.migrate
        place, target, path = migrate.select(context.args)
        receipt = pg.host_fit.rv.read_json(path)
        require_parent(receipt, authority)
        pg.require(receipt.get('target') == target, 'Select the original migration attempt.')
        evidence = migrate.remote('check', place, target)
        receipt = dict(receipt, state='verified', verification=evidence)
        pg.save(path, receipt)
        out = {'migration_sha256': operation_plan.fingerprint(receipt)}
    elif step == 'files':
        receipt = _check_file_receipt(context, authority, selected)
        out = {'file_proof_sha256': operation_plan.fingerprint(receipt)}
    elif step == 'database-credentials':
        _, _, _, path, receipt, observed = runtime_settings.db_stage.inspect(_args(context, 'check'))
        require_parent(receipt, authority)
        pg.require(observed['state'] == 'verified', 'The credential staging is partial. Reconcile never resends credentials.')
        receipt = dict(receipt, state='verified'); pg.save(path, receipt)
        out = {'credentials_sha256': operation_plan.fingerprint(receipt)}
    elif step == 'settings':
        _, _, _, path, receipt, observed, _ = runtime_settings.selection(_args(context, 'check'))
        require_parent(receipt, authority)
        pg.require(observed['state'] == 'verified', 'The settings staging is partial. Reconcile never resends values.')
        receipt = dict(receipt, state='verified'); pg.save(path, receipt)
        out = {'settings_sha256': operation_plan.fingerprint(receipt)}
    elif step == 'create-service':
        _, _, _, _, path, receipt, uuid, _ = runtime_service.select(_args(context, 'reconcile-create'))
        require_parent(receipt, authority)
        receipt = dict(receipt, state='created'); pg.save(path, receipt)
        out = {'service_uuid': uuid}
    else:
        receipt = _check_start(context, authority)
        out = {'healthy': True}
    return authority.reconcile(step, out, evidence_sha256=operation_plan.fingerprint(receipt))


def reconcile(context, authority, step=None):
    require_authority(authority)
    selected = context.fresh()
    with pg.place_lock(selected['place']):
        return _reconcile(context, authority, step)


PROFILE_FIELDS = {'repo', 'commit', 'image_id', 'place', 'config', 'runtime_key', 'secrets', 'file_key'}
PROFILE_REQUIRED = PROFILE_FIELDS - {'secrets'}


class WithheldParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'The deployment command has missing or unsupported arguments. Use --help; argument values are withheld.\n')


def read_profile(path):
    """The guide profile contains paths and public choices, never commands/values."""
    path = Path(path).absolute()
    operation_plan._safe_ancestors(path)
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            info = os.fstat(stream.fileno())
            pg.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                       and not info.st_mode & 0o022 and 0 < info.st_size <= 65536,
                       'Use an owned, bounded non-secret guide profile without writable access for others.')
            value = operation_plan._json(stream.read(65537))
    except OSError:
        raise pg.Refused('The non-secret deployment profile could not be read safely.') from None
    pg.require(isinstance(value, dict) and PROFILE_REQUIRED <= set(value) <= PROFILE_FIELDS
               and all(isinstance(value[k], str) and value[k] for k in ('repo', 'commit', 'image_id', 'place', 'config', 'file_key'))
               and isinstance(value['runtime_key'], list) and 1 <= len(value['runtime_key']) <= 16
               and all(isinstance(p, str) and p for p in value['runtime_key'])
               and (value.get('secrets') is None or isinstance(value['secrets'], str) and value['secrets']),
               'The guide profile needs exactly its supported paths, source, image and runtime key references.')
    # These are typed path references, not prose. Entropy-scanning a whole
    # absolute path misclassifies ordinary temporary and account directories.
    # Their target files remain subject to the existing protected-input checks.
    pg.require(isinstance(value['commit'], str) and len(value['commit']) == 40
               and all(c in '0123456789abcdef' for c in value['commit'])
               and isinstance(value['image_id'], str) and value['image_id'].startswith('sha256:')
               and len(value['image_id']) == 71 and all(c in '0123456789abcdef' for c in value['image_id'][7:]),
               'The guide needs a full source commit and verified image ID.')
    for key in ('repo', 'place', 'config', 'file_key', 'secrets'):
        if value.get(key) is not None:
            pg.require(Path(value[key]).is_absolute() and not any(ord(c) < 32 for c in value[key])
                       and '://' not in value[key], 'Guide profile paths must be absolute references without control characters.')
            value[key] = Path(value[key])
    pg.require(all(Path(p).is_absolute() and not any(ord(c) < 32 for c in p) and '://' not in p
                   for p in value['runtime_key']), 'Runtime credential references must be absolute paths.')
    value['runtime_key'] = [Path(p) for p in value['runtime_key']]
    return value


def _public_context(args):
    value = {}
    for key in sorted(PROFILE_FIELDS):
        item = getattr(args, key, None)
        value[key] = [str(p) for p in item] if isinstance(item, list) else str(item) if isinstance(item, Path) else item
    value['database_receipt'] = str(args.database_receipt) if args.database_receipt else None
    return value


def _outside_git(path):
    pg.require(not any((p / '.git').exists() for p in (Path(path).absolute(), *Path(path).absolute().parents)),
               'Keep native operation evidence and its binding key outside every Git checkout.')


def _binding_key(path, *, create=False):
    path = Path(path).absolute()
    _outside_git(path.parent)
    operation_plan._private_directory(path.parent)
    if create and not os.path.lexists(path):
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(secrets.token_bytes(32)); stream.flush(); os.fsync(stream.fileno())
            operation_plan._sync_directory(path.parent)
        except OSError:
            raise pg.Refused('The private operation binding key could not be created exclusively.') from None
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            info = os.fstat(stream.fileno())
            pg.require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                       and stat.S_IMODE(info.st_mode) == 0o600 and info.st_size == 32,
                       'The operation binding key must be an owned mode-600 regular file of the expected size.')
            return stream.read(33)
    except OSError:
        raise pg.Refused('The private operation binding key could not be read safely.') from None


def _prepare_context(args, *, create=False):
    public = _public_context(args)
    if args.evidence is None:
        args.evidence = (Path.home() / '.local/share/ai-host-kit/operations'
                         / ('deploy-' + operation_plan.fingerprint(public)[:20]))
    args.evidence = Path(args.evidence).absolute()
    _outside_git(args.evidence)
    operation_plan._private_directory(args.evidence, create=create)
    args.operation = args.operation or args.evidence / 'operation.json'
    args.approval = args.approval or args.evidence / 'approval.json'
    args.journal = args.journal or args.evidence / 'receipts'
    args.binding_key = args.binding_key or args.evidence / 'binding.key'
    for path in (args.operation, args.approval, args.binding_key):
        _outside_git(Path(path).parent)
        operation_plan._private_directory(Path(path).parent)
    key = _binding_key(args.binding_key, create=create)
    sidecar = args.evidence / 'context.json'
    expected = operation_plan.fingerprint(public)
    if create and not os.path.lexists(sidecar):
        operation_plan._write_private(sidecar, dict(schema_version='1.0', context_sha256=expected,
            marker=secrets.token_hex(32)), exclusive=True)
    saved = operation_plan._read_private(sidecar)
    pg.require(isinstance(saved, dict) and set(saved) == {'schema_version', 'context_sha256', 'marker'}
               and saved.get('schema_version') == '1.0' and saved.get('context_sha256') == expected
               and isinstance(saved.get('marker'), str) and len(saved['marker']) == 64
               and all(c in '0123456789abcdef' for c in saved['marker']),
               'The original non-secret operation context changed. Keep its evidence and inspect before a new operation.')
    return DeploymentContext(args, key, saved['marker'])


def _authority(context, plan, approval):
    validate_selection(context, plan)
    current = context.fresh()
    remote = operation_plan.RemoteClaims(operation_transport.OperationSSH(
        current['place'], operation_plan.remote_helper(), pg.tailscale_env()))
    return operation_plan.OperationAuthority(plan, approval, context.args.journal, remote, bindings=current['bindings'])


def _show_status(rows):
    for row in rows:
        print(row['step'] + ': ' + row['state'])


def _confirm_resume(plan, approval):
    record = operation_plan.match_approval(plan, approval)
    with pg.gate.terminal() as tty:
        tty.write(operation_plan.render(plan))
        tty.write('Earlier operation approval: ' + record['approved_at']
                  + ('. Words: ' + record['words'] if record['words'] else '. No optional words.') + '\n')
        tty.flush()
        answer = pg.gate.typed(tty, 'Type continue to use only this unchanged approved operation (shown): ', expected='continue')
        pg.require(answer == 'continue', 'The existing operation was not continued. Nothing new was sent.')


def main(argv=None):
    preliminary = WithheldParser(add_help=False)
    preliminary.add_argument('--profile', type=Path)
    chosen, _ = preliminary.parse_known_args(argv)
    defaults = read_profile(chosen.profile) if chosen.profile else {}
    parser = WithheldParser(description='Review and guide the fixed first private deployment.')
    parser.add_argument('command', choices=('plan', 'review', 'run', 'guide', 'status', 'reconcile'))
    parser.add_argument('--profile', type=Path)
    runtime_settings.add_args(parser)
    for action in parser._actions:
        if action.dest in ('repo', 'commit', 'image_id', 'config'):
            action.required = False
    parser.add_argument('--runtime-key', type=Path, action='append', default=[])
    parser.add_argument('--file-key', type=Path)
    for name in ('evidence', 'operation', 'approval', 'journal', 'binding-key'):
        parser.add_argument('--' + name, type=Path)
    parser.add_argument('--step', choices=operation_plan.STEPS['deploy-private-v1'])
    parser.set_defaults(**defaults)
    args = parser.parse_args(argv)
    missing = [k for k in ('repo', 'commit', 'image_id', 'place', 'config', 'runtime_key', 'file_key') if not getattr(args, k, None)]
    pg.require(not missing, 'Missing deployment inputs: ' + ', '.join(missing) + '. Prepare the non-secret profile first.')
    pg.require(args.command != 'guide' or args.profile is not None, 'Use guide with one prepared non-secret --profile file.')
    pg.require(args.step is None or args.command == 'reconcile', '--step is supported only for read-back reconciliation.')
    if args.command == 'status':
        evidence = args.evidence or (Path.home() / '.local/share/ai-host-kit/operations'
                                    / ('deploy-' + operation_plan.fingerprint(_public_context(args))[:20]))
        expected = {'operation': args.operation or evidence / 'operation.json',
                    'approval': args.approval or evidence / 'approval.json',
                    'binding key': args.binding_key or evidence / 'binding.key', 'context': evidence / 'context.json'}
        missing_records = [name for name, path in expected.items() if not os.path.lexists(path)]
        if missing_records:
            for name in missing_records:
                print(name + ': missing')
            return 2
    # No plan compiler or status command requests an approval or provider write.
    context = _prepare_context(args, create=args.command in ('plan', 'guide'))
    if args.command == 'plan' or args.command == 'guide' and not os.path.lexists(args.operation):
        plan = make_plan(context)
        operation_plan._write_private(args.operation, plan, exclusive=True)
        if args.command == 'plan':
            print(operation_plan.render(plan)); return 0
    plan = operation_plan._read_private(args.operation)
    operation_plan.validate_plan(plan)
    pg.require(plan['kind'] == 'deploy-private-v1', 'Select a native private deployment operation.')
    validate_selection(context, plan)
    current = context.fresh()
    pg.require(current['bindings'] == plan['bindings'], 'Operation source, profile, credentials or target changed. Nothing new was sent.')
    if args.command == 'review':
        operation_plan.approve(plan, args.approval, pg.gate)
        pg.require(operation_plan.fingerprint(operation_plan._read_private(args.operation)) == operation_plan.fingerprint(plan),
                   'The saved operation changed during review. Keep its evidence and prepare it again.')
        return 0
    reviewed_now = False
    if args.command == 'guide' and not os.path.lexists(args.approval):
        operation_plan.approve(plan, args.approval, pg.gate)
        reviewed_now = True
    authority = _authority(context, plan, args.approval)
    if args.command == 'status':
        _show_status(status(context, authority)); return 0
    if args.command == 'reconcile':
        reconcile(context, authority, args.step)
        _show_status(status(context, authority)); return 0
    if args.command in ('guide', 'run') and authority.next_step() is not None and not reviewed_now:
        _confirm_resume(plan, args.approval)
    run(context, authority)
    _check_start(context, authority)
    _show_status(status(context, authority))
    print('The private deployment is verified. Exercise sign-in, a file, mail and a job, then complete recovery and host-record review.')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (pg.Refused, pg.gate.GateRefused, operation_plan.OperationRefused,
            deployment_bindings.BindingRefused, operation_transport.TransportRefused) as exc:
        sys.exit(str(exc))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError):
        sys.exit('The private deployment is incomplete. Inspect the original operation and receipts; values are withheld.')
