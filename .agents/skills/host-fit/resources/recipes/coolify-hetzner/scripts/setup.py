"""Create an empty place in explicit, separately approved stages."""
# Launch order and the person-led admin claim adapted from coolify-launchpad.
import argparse
from contextlib import ExitStack, contextmanager
import copy
import fcntl
import json
import importlib.util
import os
import re
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
from api import API, approval_gate, hidden_value as prompt
from check import load_reader
from node import bootstrap_address, bootstrap, read_node, wait_bootstrap, BootstrapFailed, reopen_claim
from place import OperationRefused, Refused, PINS, SCOPES, fingerprint, require, token_scopes, tailnet_address, write_record, start_attempt, finish_attempt, mark_dispatch, partial_record, journal_identity, place_lock
from place import JOURNAL_MESSAGE
from console_pages import configure as configure_console, show as console_page, claim_pages
from tailscale_reads import read_token
import preflight
import toolchain
from secret_checks import docktail_pair, report as report_secrets, report_presence

STEPS = ['claim', 'project', 'docktail', 'oauth-id', 'oauth-secret', 'start-docktail',
         'register', 'start-register', 'record']
DOCKTAIL = '''services:
  docktail:
    image: ghcr.io/marvinvr/docktail:1.8.6
    restart: unless-stopped
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
      - /var/run/tailscale:/var/run/tailscale
    environment:
      - TAILSCALE_OAUTH_CLIENT_ID=${TAILSCALE_OAUTH_CLIENT_ID}
      - TAILSCALE_OAUTH_CLIENT_SECRET=${TAILSCALE_OAUTH_CLIENT_SECRET}
      - LOG_LEVEL=info
'''


def canary(name):
    require(name.isascii() and name.replace('-', '').isalnum(), 'Use a plain service name.')
    return '''services:
  canary:
    image: traefik/whoami:v1.11.0
    restart: unless-stopped
    labels:
      docktail.service.enable: "true"
      docktail.service.name: "'''+name+'''"
      docktail.service.port: "80"
      docktail.service.service-port: "443"
      docktail.service.protocol: "http"
'''


def compose_keys(text):
    """Map each service to its keys in the plain block Compose the kit writes."""
    # Any other layout returns None, so callers keep the stricter rule.
    lines=[line for line in text.splitlines() if line.strip()]
    if not lines or lines[0]!='services:': return None
    services={}; current=None
    for line in lines[1:]:
        service=re.fullmatch(r'  ([a-z0-9][a-z0-9_.-]*):',line)
        key=re.fullmatch(r'    ([a-z_][a-z0-9_]*):.*',line)
        if service and service[1] not in services: current=services[service[1]]=set()
        elif key and current is not None: current.add(key[1])
        elif line.startswith('      ') and current: continue
        else: return None
    return services or None


def build_time_applies(compose):
    """Build-time variables matter unless every service only pulls an image."""
    services=compose_keys(compose)
    return services is None or not all('image' in keys and 'build' not in keys for keys in services.values())


def oauth_shortfall(rows, key, compose=DOCKTAIL):
    """Name the first failed read-back condition for one service variable; never its value."""
    # Coolify 4.7.5 ignores build-time flags on service variables and keeps
    # the build time it set while parsing Compose. It matters only for builds.
    if not isinstance(rows,list) or len(rows)!=1 or not isinstance(rows[0],dict):
        return 'Coolify returned '+(str(len(rows)) if isinstance(rows,list) else 'no list of')+' production rows for '+key+'; exactly one is required.'
    row=rows[0]
    if row.get('is_preview') is not False: return 'Coolify reports '+key+' as a preview variable.'
    if row.get('is_set') is not True: return 'Coolify reports '+key+' as unset.'
    if row.get('is_runtime') is not True: return 'Coolify reports '+key+' with runtime off.'
    if build_time_applies(compose) and row.get('is_buildtime') is not False:
        return 'Coolify reports '+key+' with build time on, and the docktail definition can build an image.'
    return None


def save(path, value):
    path=Path(path)
    require(not path.is_symlink(), 'A progress path must not be a symlink.')
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name=tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor,'w') as out:
            json.dump(value,out,indent=2); out.write('\n')
        os.replace(name,path)
    finally:
        if os.path.exists(name): os.unlink(name)


def validate_record(reader, record):
    loaded=reader.dependencies()
    require(loaded is not None, 'Install the schema requirements.')
    validator, formats=loaded
    errors=list(validator(reader.read_json(reader.ROOT/'contracts/place-record.schema.json'),
                          format_checker=formats).iter_errors(record))
    require(not errors and not list(reader.secret_fields(record)), 'The place record failed validation; values withheld.')


def initialise_s3(gate, settings):
    # Reuse the storage wrapper, including its inherited-override refusals.
    source=Path(gate.__file__).resolve().parent/'init-s3.py'
    spec=importlib.util.spec_from_file_location('place_init_s3',source)
    module=importlib.util.module_from_spec(spec)
    previous=sys.modules.get('approval_gate')
    arguments=sys.argv
    try:
        sys.modules['approval_gate']=gate
        spec.loader.exec_module(module)
        sys.argv=['init-s3',str(settings)]
        require(module.main()==0, 'Storage initialisation refused; no later stage ran.')
    finally:
        sys.argv=arguments
        if previous is None: sys.modules.pop('approval_gate',None)
        else: sys.modules['approval_gate']=previous


def prepare_root(config, choice_path, directory, progress_path, reader, gate):
    choice=reader.read_json(choice_path)
    validate_record(reader,choice)
    require(choice.get('choice',{}).get('host')=='coolify-hetzner' and 'infrastructure' not in choice,
            'Record the Coolify on Hetzner choice before creating a fresh place.')
    require(set(config)-{'secrets'}=={'place','encrypted_state','backend','inputs','scopes','canary_name'},
            'Use the recipe setup template; extra fields are refused.')
    token_scopes(config['scopes'])
    backend=gate.s3_settings(config['backend'])
    require(config['encrypted_state']['location']=='s3://'+backend['bucket']+'/'+backend['key'],
            'The recorded state location must match the backend bucket and key.')
    require(config['place']['provider']=='Hetzner' and config['place']['kind']=='server' and
            config['place']['region']==config['inputs']['location'] and
            config['place']['name']==config['inputs']['place_name'], 'Place details differ from module inputs.')
    inputs=config['inputs']
    require(set(inputs)=={'place_name','location','server_type','ssh_public_key','tailnet_key_settings'},
            'Only non-secret module inputs belong in setup settings.')
    settings=inputs['tailnet_key_settings']
    require(set(settings)=={'reusable','ephemeral','preauthorised','tags','expiry_seconds','shortest_available'} and
            settings['reusable'] is False and settings['ephemeral'] is False and settings['preauthorised'] is True
            and settings['tags']==['tag:server'] and type(settings['expiry_seconds']) is int
            and settings['expiry_seconds']>0 and settings['shortest_available'] is True,
            'Use a one-off, pre-approved, non-ephemeral server key with the shortest available expiry.')
    canary(config['canary_name'])
    config=copy.deepcopy(config)
    config.setdefault('secrets',str(Path.home()/'.config/ai-host-kit/places'/(config['place']['name']+'.env')))
    require(isinstance(config['secrets'],str) and bool(config['secrets']), 'Supply a non-secret secrets file path.')
    config['secrets']=str(Path(config['secrets']).expanduser().absolute())
    require(not Path(directory).exists() and not Path(progress_path).exists(), 'Choose new root and progress paths.')
    # Validate the assembled non-secret declaration before making a root.
    candidate=dict(schema_version='1.0',phase='place',place=config['place'],choice=choice['choice'],
                   network=dict(cidrs=['100.64.0.0/10'],private_access='Tailscale'),
                   firewall=dict(default_inbound='deny',rules=[]),tools=[],encrypted_state=config['encrypted_state'],
                   infrastructure=dict(server_id=1,firewall_id=1,ssh_key_id=1,public_ipv4='192.0.2.1',
                                       tailnet_ipv4='100.64.0.1',versions=PINS))
    validate_record(reader,candidate)
    directory=Path(directory).resolve(); directory.mkdir(parents=True)
    recipe=Path(__file__).resolve().parent.parent
    shutil.copytree(recipe/'tofu/hetzner-server',directory/'module',
                    ignore=shutil.ignore_patterns('.terraform','*.tfstate*'))
    # Root provider lock, plus the shared encryption fragment, are kept verbatim.
    shutil.copyfile(recipe/'tofu/hetzner-server/.terraform.lock.hcl',directory/'.terraform.lock.hcl')
    fragment=Path(gate.__file__).resolve().parent.parent/'resources/encryption.tf'
    shutil.copyfile(fragment,directory/'encryption.tf')
    root=dict(terraform={'required_version':'= 1.13.2','required_providers':{'hcloud':{
        'source':'hetznercloud/hcloud','version':'= 1.70.2'}},'backend':{'s3':{}}},
        variable={'hcloud_token':{'type':'string','sensitive':True,'ephemeral':True},
                  'tailnet_auth_key':{'type':'string','sensitive':True}},
        provider={'hcloud':{'token':'${var.hcloud_token}'}},
        module={'place':dict(source='./module',tailnet_auth_key='${var.tailnet_auth_key}',**inputs)},
        output={name:{'value':'${module.place.'+name+'}'} for name in ('server_id','firewall_id','ssh_key_id','ipv4_address')})
    save(directory/'main.tf.json',root); save(directory/'backend.json',config['backend'])
    save(progress_path,dict(config=config,choice_path=str(Path(choice_path).resolve()),
        choice_sha256=fingerprint(choice),root=str(directory),done=[],uncertain=None, journal=journal_identity(Path(choice_path).resolve().parent/'place-attempts')))
    print('Prepared the local root. No provider was contacted. Review it before initialising or planning.')


# Requests named in each Coolify write effect. The person approves the route,
# not a client tool, and the stage sends exactly that request.
REQUESTS = {'project':'POST /api/v1/projects','docktail':'POST /api/v1/services','register':'POST /api/v1/services',
            'oauth-id':'PATCH /api/v1/services/{uuid}/envs, or POST when the key is absent',
            'oauth-secret':'PATCH /api/v1/services/{uuid}/envs, or POST when the key is absent',
            'start-docktail':'POST /api/v1/services/{uuid}/start','start-register':'POST /api/v1/services/{uuid}/start'}
OLDER_EFFECT=('This effect was prepared by an older kit, whose effects named Coolify MCP package tools. '
              'Prepare this stage again and approve the new effect. Nothing was sent.')


def effect_for(state, step, legacy=False):
    """Return the stage effect. legacy=True rebuilds the form an older kit prepared."""
    # Older kits named an MCP tool and its arguments. Recovery still accepts
    # their uncertain receipts; a run refuses them so the person re-approves.
    require(state.get('uncertain') is None, 'A previous write has an uncertain result. Inspect it before any retry; use the retained state to retire.')
    require(step in STEPS and state.get('done',[])==STEPS[:STEPS.index(step)], 'Complete the preceding setup stage first.')
    require('record' in state, 'Apply and pass the bootstrap reads before preparing a write.')
    require(step=='claim' or all(key in state for key in ('server_uuid','destination_uuid')),
            'Read and select the localhost server and destination before preparing a Coolify write.')
    record=state['record']; config=state['config']; name=record['place']['name']
    common=dict(journal=state['journal'],action='place-'+step,progress_sha256=fingerprint(state),place_sha256=fingerprint(record))
    args={}; tool=None
    request=REQUESTS.get(step)
    if step=='claim':
        description='Restart the coolify container over Tailscale SSH and wait for health to reopen its ten-minute setup window. Let the person create the first Coolify administrator for '+name+' over the tailnet. That account owns this Coolify instance. No public ports open. The person supplies their password in Coolify and confirms the claim here.'
    elif step=='project':
        tool='projects'; args=dict(name=name+'-infrastructure')
        if legacy: args=dict(action='create',**args)
        description='Create the private Coolify infrastructure project for '+name+'. No tool or public address is created.'
    elif step in ('docktail','register'):
        tool='service'
        compose=DOCKTAIL if step=='docktail' else canary(config['canary_name'])
        args=dict(name=name+'-'+step,server_uuid=state['server_uuid'],project_uuid=state['project_uuid'],
                  environment_name='production',destination_uuid=state['destination_uuid'],
                  instant_deploy=False,docker_compose_raw=compose)
        if legacy: args=dict(action='create',**args)
        description=('Create the unmodified docktail 1.8.6 container definition with access to the Docker and Tailscale sockets. Its default update_check=true makes an outbound version check; retain it until an off switch is verified. '
                     'It can register labelled services using the supplied OAuth identity. No published ports.' if step=='docktail' else
                     'Create the pinned whoami canary with docktail labels for '+config['canary_name']+
                     ', tailnet TCP 443 to container port 80. It becomes reachable by the people allowed by the existing tailnet policy when started. No public ports.')
    elif step in ('oauth-id','oauth-secret'):
        tool='env_vars'; key='TAILSCALE_OAUTH_CLIENT_'+('ID' if step=='oauth-id' else 'SECRET')
        args=dict(uuid=state['docktail_uuid'],key=key)
        if legacy: args=dict(resource='service',action='set',uuid=state['docktail_uuid'],key=key,
                             is_buildtime=False,is_runtime=True,is_preview=False)
        description='Store the person-supplied '+key+' in the docktail Coolify runtime environment. The approved value comes from the protected file or prompt; the kit saves no local copy. Docktail will gain the abilities of that OAuth client.'
    elif step in ('start-docktail','start-register'):
        tool='control'; args=dict(uuid=state['docktail_uuid' if step=='start-docktail' else 'register_uuid'])
        if legacy: args=dict(resource='service',action='start',**args)
        description=('Start docktail 1.8.6 with its recorded default update_check=true outbound version check. It watches Docker labels and can change Tailscale service registrations using its OAuth client.' if step=='start-docktail' else
                     'Start the canary and let docktail register '+config['canary_name']+' for tailnet TCP 443. Existing tailnet policy decides who gains access. No public ports open.')
    else:
        description='Replace the unchanged local hosting/place-record.json choice draft with the created empty place record. This records infrastructure and versions, with no backup, alert or tool claim.'
    if legacy: return dict(**common,effect=description,tool=tool,arguments=args)
    return dict(**common,effect=description,request=request,arguments=args)


# These fields stay valid after the place's server is destroyed. Every other
# field belongs to that server and moves into the retirement entry.
KEPT_AFTER_RETIREMENT=('config','choice_path','choice_sha256','root','journal','provider_plans','retired','retirement_incomplete')
OWNED_INVENTORY=(('server','servers'),('firewall','firewalls'),('ssh_key','ssh_keys'))


def record_retirement(state, record, remaining, plan_sha256, partial, now=None):
    """Return True when progress now records a completed retirement."""
    # Receipts and the journal are separate files; this changes progress only.
    entry=dict(retired_at=now or time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),
               mode='partial' if partial else 'full',plan_sha256=plan_sha256,
               inventory={kind:'unchecked' if items is None else [item['id'] for item in items]
                          for kind,items in remaining.items()})
    infra=record['infrastructure']
    listed=[kind for kind,plural in OWNED_INVENTORY if kind+'_id' in infra and
            str(infra[kind+'_id']) in {str(item['id']) for item in remaining.get(plural) or []}]
    if listed or any(items is None for items in remaining.values()):
        entry['reason']='owned resources still listed' if listed else 'inventory unchecked'
        state.setdefault('retirement_incomplete',[]).append(entry)
        return False
    entry['previous']={key:value for key,value in state.items() if key not in KEPT_AFTER_RETIREMENT}
    kept={key:state[key] for key in KEPT_AFTER_RETIREMENT if key in state}
    state.clear(); state.update(kept)
    state.setdefault('retired',[]).append(entry)
    state.update(done=[],uncertain=None,applied=False)
    return True


def restore_choice(state, record, retired_at):
    """Put the recorded choice draft back after a full retirement, keeping the retired record."""
    # The record stage replaced the draft with the created record, which keeps
    # the original choice. Restore only a draft whose fingerprint is the one
    # progress was prepared with, from this retired place's own record.
    path=Path(state['choice_path'])
    try: current=json.loads(path.read_text())
    except (OSError,ValueError):
        print('The choice file could not be read, so it was left as it is. Restore the recorded choice before planning again.')
        return
    if fingerprint(current)==state.get('choice_sha256'): return
    infra=current.get('infrastructure') if isinstance(current,dict) else None
    draft=dict(schema_version=current.get('schema_version'),choice=current.get('choice')) if isinstance(current,dict) else None
    if (not isinstance(infra,dict) or str(infra.get('server_id'))!=str(record['infrastructure'].get('server_id'))
            or fingerprint(draft)!=state.get('choice_sha256')):
        print('The choice file does not hold this retired place\'s record with the recorded choice, so both files were left as they are. Restore the recorded choice yourself, or prepare a new root, before planning again.')
        return
    stem=path.stem+'.retired-'+retired_at[:10]
    kept=path.with_name(stem+path.suffix); number=1
    while kept.exists() or kept.is_symlink():
        number+=1; kept=path.with_name(stem+'-'+str(number)+path.suffix)
    try:
        write_record(current,kept,lambda value:None)
        save(path,draft)
    except (OSError,ValueError):
        print('The choice draft could not be restored. Check '+path.name+' and '+kept.name+' before planning again.')
        return
    print('Restored the choice draft in '+path.name+', so the same place can be planned again. The retired record is kept as '+kept.name+'.')


def retirement_reported(state, progress, record, remaining, plan_sha256, partial):
    complete=record_retirement(state,record,remaining,plan_sha256,partial)
    try: save(progress,state)
    except OSError:
        print('Destruction completed, but the progress file could not be saved. Keep it unchanged and inspect it before planning again.',file=sys.stderr)
        return
    if complete:
        print('Progress records this retirement and no longer counts the place as applied. Its outputs and completed stages moved into the retirement entry; receipts and the journal are unchanged. A new create starts again at plan.')
        restore_choice(state,record,state['retired'][-1]['retired_at'])
    else:
        print('Progress still counts the place as applied, because an owned resource is still listed or an inventory category could not be read. The attempt is noted in progress. Review the Hetzner console; a new create cannot be planned from this progress.')


APPLIED_MESSAGE=('Progress records this place as applied and not retired; do not apply a place twice. '
                 'A new create needs a completed retirement first: plan-destroy, summary, approve and retire, with --partial if bootstrap never passed. '
                 'If an older kit already retired it, see "Progress after an older retirement" in setup.md.')
INCOMPLETE_MESSAGE=('Progress records an incomplete retirement: destruction ran, but an owned resource was still listed or an inventory category could not be read. '
                    'The place still counts as applied, so a new create cannot be planned from this progress. Review the Hetzner console first.')


def require_unapplied(state):
    if state.get('applied'):
        raise OperationRefused(INCOMPLETE_MESSAGE if state.get('retirement_incomplete') else APPLIED_MESSAGE)


def read_require(condition, message):
    if not condition: raise OperationRefused(message)


def claim_label(name):
    """Quote the exact confirmation, so it is not read as the place name alone."""
    return 'After creating your own account, type exactly "claimed '+name+'"'


def check_claim(record, api, confirm):
    read_require(api.firewall_rules(record['infrastructure']['firewall_id'])==[], 'Keep all inbound rules closed until the claim is confirmed.')
    read_require(confirm(record['place']['name'])=='claimed '+record['place']['name'], 'The person must confirm their own administrator claim.')
    read_require(api.registration_closed() and api.coolify_team() is not None, 'Registration must redirect to login and the person\'s team token must work.')


def run_stage(state, step, approval, gate, api, confirm, service_definition, reachable, oauth_value=None, dispatch=lambda:None):
    effect=effect_for(state,step)
    gate.match_effect(effect,approval)
    return execute_stage(state,step,effect,gate,api,confirm,service_definition,reachable,oauth_value,dispatch)


def execute_stage(state, step, effect, gate, api, confirm, service_definition, reachable, oauth_value, dispatch):
    """Execute a resolved stage after its caller has checked its explicit authority.

    This is an internal executor, not an approval entry point. The legacy
    caller checks match_effect; the operation consumer must check its native
    authority before entering here. Neither CLI accepts an approval bypass.
    """
    require(effect==effect_for(state,step), 'The authorised stage differs from current progress.')
    record=state['record']
    if step=='claim':
        check_claim(record,api,confirm)
        return {}
    require(api.registration_closed(), 'Coolify registration is open or unreadable; no write is allowed.')
    if step=='record':
        definition=service_definition(state['config']['canary_name'])
        require(isinstance(definition,dict) and definition.get('ports')==['tcp:443'] and reachable(),
                'The registered canary must declare TCP 443 and answer over HTTPS before recording.')
        return {}
    if step in ('register','start-register'):
        before=service_definition(state['config']['canary_name'])
        require(before is None or before.get('ports')==['tcp:443'], 'Refused different write-once service ports; repair needs separate approval.')
    args=copy.deepcopy(effect['arguments'])
    if step in ('oauth-id','oauth-secret'):
        rows=api.service_env_rows(args['uuid'],args['key'])
        read_require(isinstance(rows,list), 'Coolify environment read returned no list; no value was sent.')
        # Coolify 4.7.5 service variable routes find a row by key alone,
        # whatever its scope: POST answers 409 for any row with the key and
        # PATCH changes the first one. Write only with no row or one production row.
        read_require(len(rows)<=1 and all(row.get('is_preview') is False for row in rows),
                'Coolify environment scope is ambiguous; no value was sent.')
        method='PATCH' if rows else 'POST'
        value=oauth_value if oauth_value is not None else prompt(gate,args['key'])
    dispatch()
    try:
        if step=='project': identity=api.create_project(args['name'])
        elif step in ('docktail','register'): identity=api.create_service(args)
        elif step in ('oauth-id','oauth-secret'): api.set_service_variable(method,args['uuid'],args['key'],value)
        else: api.start_service(args['uuid'])
    except urllib.error.HTTPError as error:
        if step in ('oauth-id','oauth-secret'):
            raise OperationRefused('Coolify refused the environment write with HTTP '+str(int(error.code))+'. Inspect the key and scope for a conflict; no fallback write was sent.') from None
        raise
    if step in ('oauth-id','oauth-secret'):
        reason=oauth_shortfall(api.service_env_state(args['uuid'],args['key']),args['key'])
        read_require(reason is None, 'Coolify did not confirm the stored value. '+str(reason)+' Inspect the uncertain stage.')
    if step in ('project','docktail','register'):
        return {step+'_uuid':identity}
    return {}


def record_candidate(state, reader):
    require(fingerprint(reader.read_json(state['choice_path']))==state['choice_sha256'],
            'The choice changed during the reads; do not overwrite it.')
    record=copy.deepcopy(state['record'])
    record['infrastructure']['plumbing']=dict(project_uuid=state['project_uuid'],docktail_uuid=state['docktail_uuid'],
        canary_uuid=state['register_uuid'],tailnet_service_name=state['config']['canary_name'])
    validate_record(reader,record)
    return record


def record_created(state, reader):
    record=record_candidate(state,reader)
    save(state['choice_path'],record)
    return record


CANARY_ABSENT_HINT=('Docktail creates the canary definition, so docktail may lack a working Tailscale credential. '
    'Run setup.py check-secrets with this progress file to test the docktail pair with a token exchange, and read '
    'docktail\'s logs in Coolify for HTTP 401 or 403 from Tailscale: run setup.py console --page coolify.docktail-logs '
    'with --address and --config. Both are read-only.')


def wait_canary(definition, reachable, name, limit=300, interval=5):
    deadline=time.monotonic()+limit
    reason='The canary definition is absent.'
    while True:
        try:
            observed=definition(name)
        except urllib.error.HTTPError as error:
            raise OperationRefused('Canary definition read failed with HTTP '+str(error.code)+'.') from None
        if observed is not None:
            if not isinstance(observed,dict) or observed.get('ports')!=['tcp:443']:
                raise OperationRefused('The canary declares different ports; separate repair approval is required.')
            try:
                if reachable(): return
                reason='The canary HTTPS response is not 200.'
            except (OSError,TimeoutError):
                reason='The canary HTTPS connection or certificate is not ready.'
        remaining=deadline-time.monotonic()
        if remaining<=0:
            error=OperationRefused('Canary readiness timed out. '+reason+' No record attempt was made.')
            if observed is None: error.details=(CANARY_ABSENT_HINT,)
            raise error
        print('Waiting for the canary definition and HTTPS certificate. '+reason,flush=True)
        time.sleep(min(interval,remaining))


def replaceable_effect(path, journal, gate):
    """Return True when an existing effect file may be replaced; refuse when it is evidence."""
    # A refused or cancelled approval writes no approval file, so the stage can
    # be prepared again at the same path. An attempt receipt, kept under the
    # effect's fingerprint in the journal, means the effect was spent: it is
    # recovery evidence. An approval record for it in the same folder means the
    # person approved it, so it is kept for them to run or review.
    path=Path(path)
    if not path.exists() and not path.is_symlink(): return False
    read_require(path.is_file() and not path.is_symlink(), 'The effect path exists and is not a regular file. Choose a new --effect path.')
    try: existing=json.loads(path.read_text())
    except (OSError,ValueError): existing=None
    read_require(isinstance(existing,dict) and isinstance(existing.get('effect'),str),
                 'The file at the effect path is not a kit effect, so it was not replaced. Keep it, and choose a new --effect path.')
    read_require(not (Path(journal)/(fingerprint(existing)+'.json')).exists(),
                 'An attempt receipt exists for the effect at this path, so it was not replaced. Keep it as evidence for recovery, and choose a new --effect path.')
    try: checksum=gate.effect_sha(existing)
    except ValueError: return True  # approve-effect refuses such an effect, so no approval can exist.
    for candidate in path.parent.iterdir():
        if candidate==path or candidate.suffix!='.json' or candidate.is_symlink() or not candidate.is_file(): continue
        try:
            if candidate.stat().st_size>1024*1024: continue
            approval=json.loads(candidate.read_text())
        except (OSError,ValueError): continue
        read_require(not (isinstance(approval,dict) and approval.get('effect_sha256')==checksum),
                     'An approval is recorded for the effect at this path, so it was not replaced. Run the stage with that approval, or move both files aside first.')
    return True


def replace_effect(effect, path):
    """Replace an unapproved, unspent effect file atomically with owner-only access."""
    path=Path(path)
    descriptor,name=tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor,'w') as out:
            json.dump(effect,out,indent=2); out.write('\n'); out.flush(); os.fsync(out.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name): os.unlink(name)


def recovery_context(state, step, original, reader):
    read_require(step in STEPS and state.get('uncertain') in (None,step),
            'Recovery must name the current uncertain stage.')
    effect=reader.read_json(original)
    current=dict(state,uncertain=None)
    # An uncertain attempt from an older kit keeps its MCP-shaped effect. Its
    # recovery reads go through the Coolify API, so the same proofs apply.
    read_require(effect in (effect_for(current,step),effect_for(current,step,legacy=True)),
                 'The original attempt effect differs from this progress.')
    journal=Path(state['choice_path']).parent/'place-attempts'
    require(state['journal']==journal_identity(journal,create=False), JOURNAL_MESSAGE)
    receipt=journal/(fingerprint(effect)+'.json')
    require(not receipt.is_symlink(), 'The attempt receipt must not be a symlink.')
    saved=reader.read_json(receipt)
    read_require(saved.get('effect_sha256')==fingerprint(effect) and saved.get('status')=='uncertain',
            'Recovery needs the matching uncertain receipt; a closed receipt cannot be reused.')
    return effect,receipt,saved


def recovery_effect(state, step, original, reader, abandon):
    effect,receipt,saved=recovery_context(state,step,original,reader)
    require(abandon or step in ('claim','oauth-id','oauth-secret'),
            'Only the administrator claim and the OAuth variable stages can be completed by this recovery.')
    if abandon:
        action='place-abandon'
        text='Record the '+step+' attempt as abandoned only with proof that no write occurred. Keep its spent receipt marked not-written. A new attempt needs a new effect and approval. No host or access changes.'
    elif step=='claim':
        action='place-recover-claim'
        text='Repeat the administrator claim checks and typed confirmation. Complete only this uncertain claim and its receipt if every check passes. No host or access changes.'
    else:
        action='place-recover-oauth'
        text=('Read '+effect['arguments']['key']+' on the docktail service through the Coolify API in the team recorded at the attempt, reduced to set or unset and deployment flags. '
              'Complete only this uncertain '+step+' stage and its receipt if exactly one production row is set, runtime and not preview'+
              (', with build time off.' if build_time_applies(DOCKTAIL) else '. Build time is not checked: the kit\'s docktail definition pulls an image and has no build step.')+
              ' Sends no value and changes nothing in Coolify.')
    return dict(action=action,journal=state['journal'],
        progress_sha256=fingerprint(state),place_sha256=fingerprint(state['record']),
        receipt_sha256=fingerprint(saved),attempt_sha256=fingerprint(effect),step=step,effect=text)


def abandon_reason(state, step, effect, receipt, api):
    if step!='claim' and receipt.get('write_state')=='not-sent':
        return 'The runner recorded that no write was dispatched.'
    if step in ('project','docktail','register'):
        team=api.coolify_team()
        read_require(receipt.get('coolify_team_id') is not None and isinstance(team,dict)
                     and team.get('id')==receipt['coolify_team_id'],
                     'An absence read needs the same Coolify team recorded at the attempt; the stage stays uncertain.')
        kind='projects' if step=='project' else 'services'
        rows=api.coolify_resources(kind)
        read_require(isinstance(rows,list) and all(isinstance(row,dict) and isinstance(row.get('name'),str) for row in rows),
                'The resource inventory could not prove absence; the attempt stays uncertain.')
        read_require(not any(row['name']==effect['arguments']['name'] for row in rows),
                'The named resource exists; the attempt stays uncertain.')
        return 'A complete Coolify inventory contains no resource with the approved name.'
    raise OperationRefused('No retained evidence proves that this write was not sent. The attempt stays uncertain.')


def bind_provider(state, plan, token, gate, remember=False):
    checksum=gate.digest(Path(plan).read_bytes())
    expected=fingerprint(token)
    if remember:
        state.setdefault('provider_plans',{})[checksum]=expected
    else:
        require(state.get('provider_plans',{}).get(checksum)==expected,
                'The project token differs from the one used for this saved plan. Save and approve a new plan.')


@contextmanager
def progress_lock(progress):
    """Keep setup reads and writes of one progress file in the same order."""
    try:
        descriptor=os.open(str(progress)+'.lock',os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,0o600)
    except OSError:
        raise OperationRefused('The progress lock could not be opened. Check its path before retrying.') from None
    try:
        info=os.fstat(descriptor)
        read_require(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid(),
                     'The progress lock must be a regular file owned by you.')
        try: fcntl.flock(descriptor,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise OperationRefused('Another setup command is using this progress file. Wait for it to finish.') from None
        yield
    finally: os.close(descriptor)


def owner_name(uid):
    try:
        import pwd
        return pwd.getpwuid(uid).pw_name
    except (ImportError, KeyError):
        return 'user '+str(uid)


@contextmanager
def plan_folder(gate, name):
    """Serialise numbered paths in an owner-only folder outside repositories."""
    read_require(isinstance(name,str) and re.fullmatch(r'[a-z][a-z0-9-]{0,61}[a-z0-9]',name),
            'Use a plain approved place name for saved plans.')
    folder=Path.home()/'.local/share/ai-host-kit/plans'/name
    for part in reversed([folder,*folder.parents]):
        read_require(not part.is_symlink(), 'The saved-plan folder must not use symlinks.')
    folder.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    for part in (folder.parent,folder):
        # Check the kit folder before creating the place folder inside it.
        part.mkdir(exist_ok=True,mode=0o700)
        info=part.stat()
        if info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o700:
            # Name the folder and the fix; never change a mode automatically.
            error=OperationRefused('The kit plans folder and place folder must belong to you with mode 700. Nothing was read or sent.')
            error.details=('Saved-plan folder: '+str(part)+'; owner: '+owner_name(info.st_uid)+'; mode: '+format(stat.S_IMODE(info.st_mode),'o')+'.',
                ('Fix it with: chmod 700 '+shlex.quote(str(part))) if info.st_uid==os.getuid() else
                'It belongs to another user, so chmod alone cannot fix it. Check its contents, move it aside, then plan again.',
                'An older plans folder can hold saved plans with spent auth keys. Review them before you keep or delete them.')
            raise error
    descriptor=os.open(folder,os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    reason='Keep the kit plans folder outside every Git repository.'
    try:
        gate.secrets_directory_safe(descriptor,folder/'unused',reason=reason)
        lock=os.open('.lock',os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,0o600,dir_fd=descriptor)
        try:
            read_require(stat.S_ISREG(os.fstat(lock).st_mode) and os.fstat(lock).st_uid==os.getuid(),
                    'The plan lock must be a regular file owned by you.')
            try: fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError: raise OperationRefused('Another plan command is running for this place. Wait for it to finish.') from None
            gate.secrets_directory_safe(descriptor,folder/'unused',reason=reason)
            yield folder
        finally: os.close(lock)
    finally: os.close(descriptor)


AUTH_KEY_ORDER=('The one-day Tailscale auth key is the last value, asked for after preflight has passed and just before planning. '
                'Create it only now: its day starts when it is created, it works once, and the saved plan embeds it.')


def auth_key_ready(gate, context):
    """Refuse before any prompt or plan when the auth key cannot be supplied."""
    print(AUTH_KEY_ORDER)
    if getattr(gate,'SECRET_VALUES',{}).get('TAILSCALE_AUTH_KEY'): return
    try:
        with gate.terminal(): pass
    except gate.InputRefused:
        console_page('tailscale.auth-key',context)
        raise OperationRefused('Plan needs the one-day Tailscale auth key, and it is not in the protected secrets file. Create it now and save it as TAILSCALE_AUTH_KEY, or run plan yourself in your terminal to type it. Nothing was planned.') from None


def auth_key_identity(key):
    """Print only the public key ID, so a stale key can be caught before apply."""
    # Tailscale auth keys read tskey-auth-<ID>-<secret>. The ID is listed in
    # the console and is not secret; the rest is never printed.
    match=re.fullmatch(r'tskey-auth-([A-Za-z0-9]{4,40})-[A-Za-z0-9]{8,}',key)
    if match:
        print('Auth key ID: '+match[1]+'. Compare it with the newest key under Settings > Keys in the Tailscale console. A different ID means an older key is in use; replace it before approval.')
    else:
        print('The auth key does not have the usual tskey-auth-<ID>-<secret> form, so its ID cannot be shown. Check that TAILSCALE_AUTH_KEY holds the new one-day key before approval.')


def numbered_path(folder, stem, suffix):
    numbers=[]
    pattern=re.compile(re.escape(stem)+r'-([1-9][0-9]*)'+re.escape(suffix)+r'(?:\.identity\.json)?')
    for path in folder.iterdir():
        match=pattern.fullmatch(path.name)
        if match: numbers.append(int(match[1]))
    return str(folder/(stem+'-'+str(max(numbers,default=0)+1)+suffix))


def superseded_plans(folder, current):
    current=Path(current)
    match=re.fullmatch(r'(create|destroy)-([1-9][0-9]*)\.plan',current.name)
    if current.parent!=folder or not match: return []
    candidates=[]
    for path in folder.iterdir():
        old=re.fullmatch(match[1]+r'-([1-9][0-9]*)\.plan',path.name)
        if old and int(old[1])<int(match[2]) and path.is_file() and not path.is_symlink():
            candidates.append(path)
    return sorted(candidates,key=lambda path:int(path.stem.rsplit('-',1)[1]))


def prune_plans(gate, folder, current):
    read_require(Path(current).is_file() and not Path(current).is_symlink(),
                 'The newer saved plan is missing or is a symlink. Keep the older plans until a newer plan can be reviewed.')
    paths=superseded_plans(folder,current)
    if not paths:
        print('No superseded plans for this place and operation.'); return
    with gate.terminal() as tty:
        tty.write('Superseded plans for this place and operation:\n'+''.join(str(path)+'\n' for path in paths))
        tty.write('A plan can hold a spent key. Deleting these plans and their identity sidecars cannot be undone. Approval records and receipts are kept.\n')
        answer=gate.typed(tty,'Type delete to remove these plans, or Enter to keep them (shown): ',optional=True,expected='delete')
        read_require(answer in ('','delete'), 'Use delete or Enter. No plans were removed.')
        if not answer:
            print('Kept the superseded plans.'); return
        for path in paths:
            identity=gate.identity_path(path)
            read_require(not path.is_symlink() and not identity.is_symlink(), 'A plan path changed. No further plans were removed.')
            path.unlink()
            identity.unlink(missing_ok=True)
        print('Deleted the listed superseded plans and identity sidecars. Approval records and receipts were kept.')


GUIDE_TERMINAL=('The guide needs your foreground terminal, because you approve each stage by typing its checksum. '
                'Run it yourself in your terminal, without a pipe or redirected input or output. Nothing was prepared or sent.')
GUIDE_BOOTSTRAP='The guide starts after bootstrap. Run init, plan, approve, apply and bootstrap first. Nothing was prepared or sent.'
GUIDE_APPLY=('Progress records an uncertain apply. Inspect the Hetzner console before anything else; see "If a stage fails" in setup.md. '
             'Nothing was prepared or sent.')
GUIDE_SERVERS=('Coolify does not list exactly one server named localhost with a loopback address or host.docker.internal. '
               'Read the server and destination in Coolify, then run guide again with --server-uuid and --destination-uuid. Nothing was recorded.')
GUIDE_DESTINATIONS=('Coolify does not list exactly one destination on the localhost server, a standalone Docker destination named coolify. '
                    'Read it in Coolify, then run guide again with --server-uuid and --destination-uuid. Nothing was recorded.')
LOOPBACK=('127.0.0.1','localhost','host.docker.internal')
IDENTITY=re.compile(r'[A-Za-z0-9-]{1,64}')


def stage_paths(folder, step):
    """Yield numbered effect and approval paths for one stage, oldest first."""
    for number in range(1,1000):
        stem=step if number==1 else step+'-'+str(number)
        yield folder/(stem+'-effect.json'), folder/(stem+'-approval.json')


def guide_paths(folder, step, state, journal, gate):
    """Choose where this stage's effect and approval go; True when an unused approval exists."""
    # Paths holding evidence are skipped, never replaced: an effect with a
    # receipt, or an approval for some other effect. An unused approval for
    # the current effect is offered to the person, who must confirm it again.
    try: current=effect_for(state,step)
    except ValueError: current=None
    for effect,approval in stage_paths(folder,step):
        has_effect=effect.exists() or effect.is_symlink(); has_approval=approval.exists() or approval.is_symlink()
        if not has_effect and not has_approval: return effect,approval,False
        if not has_effect: continue
        try: existing=json.loads(effect.read_text())
        except (OSError,ValueError): continue
        if (journal/(fingerprint(existing)+'.json')).exists(): continue
        if not has_approval: return effect,approval,False
        if current is not None and existing==current:
            try: gate.match_effect(current,approval)
            except ValueError: continue
            return effect,approval,True
    raise OperationRefused('No free numbered path is left for this stage. Choose another --stage-files folder.')


def uncertain_effect(folder, step, journal):
    """Find the effect whose receipt is still uncertain for this stage."""
    for effect,approval in stage_paths(folder,step):
        if not effect.is_file(): 
            if not approval.exists(): return None
            continue
        try: receipt=json.loads((journal/(fingerprint(json.loads(effect.read_text()))+'.json')).read_text())
        except (OSError,ValueError): continue
        if isinstance(receipt,dict) and receipt.get('status')=='uncertain': return effect
    return None


def recovery_commands(step, effect, folder, common, gate):
    """Print the reviewed recovery commands for an uncertain stage, without running them."""
    setup=shlex.quote(str(Path(__file__).resolve())); approve=shlex.quote(str(Path(gate.__file__).resolve()))
    abandon=step not in ('claim','oauth-id','oauth-secret')
    recovery=folder/(step+'-recovery.json'); number=1
    while recovery.exists():
        number+=1; recovery=folder/(step+'-recovery-'+str(number)+'.json')
    approval=recovery.with_name(recovery.stem+'-approval.json')
    original=shlex.quote(str(effect)) if effect else '<the effect file of the uncertain attempt>'
    flags=' --repair'+(' --abandon' if abandon else '')+' '+' '.join(shlex.quote(str(part)) for part in common if part!='--repair')+' --step '+step
    print('python3 '+setup+' prepare-recovery'+flags+' --attempt-effect '+original+' --effect '+shlex.quote(str(recovery)))
    print('python3 '+approve+' approve-effect '+shlex.quote(str(recovery))+' '+shlex.quote(str(approval)))
    print('python3 '+setup+' recover'+flags+' --attempt-effect '+original+' --effect '+shlex.quote(str(recovery))+' --approval '+shlex.quote(str(approval)))
    if abandon:
        print('Abandonment needs proof that no write happened. Without it, recovery refuses and the stage stays uncertain; see "Reviewed stage recovery" in setup.md.')


def guide_discover(args, state, gate, common, repair_work):
    """Select the localhost server and its destination, reading Coolify only, then record them."""
    server,destination=args.server_uuid,args.destination_uuid
    if not (server and destination):
        gate.configure_secrets(args.secrets or state['config'].get('secrets'),state['config']['place']['name'])
        token=prompt(gate,'Coolify scoped token')
        api=API(state['record'],'',token)
        servers=api.request('GET',api.coolify_url('servers'),token)
        local=[item for item in servers if isinstance(item,dict) and item.get('name')=='localhost' and item.get('ip') in LOOPBACK
               and isinstance(item.get('uuid'),str) and IDENTITY.fullmatch(item['uuid'])] if isinstance(servers,list) else []
        if len(local)!=1: raise OperationRefused(GUIDE_SERVERS)
        server=local[0]['uuid']
        from urllib.parse import quote
        destinations=api.request('GET',api.coolify_url('servers/'+quote(server,safe='')+'/destinations'),token)
        if not (isinstance(destinations,list) and len(destinations)==1 and isinstance(destinations[0],dict)
                and destinations[0].get('name')=='coolify' and destinations[0].get('type')=='standalone'
                and isinstance(destinations[0].get('uuid'),str)
                and IDENTITY.fullmatch(destinations[0]['uuid'])): raise OperationRefused(GUIDE_DESTINATIONS)
        destination=destinations[0]['uuid']
        print('Coolify lists one localhost server, '+server+', with one destination named coolify, '+destination+'.')
    return main(['discover','--server-uuid',server,'--destination-uuid',destination,*common], _repair_work=repair_work)


def guide(args, reader, gate, repair_work):
    """Run the remaining place stages in order. The person approves each one in this terminal."""
    # Each stage runs through the same prepare, approve-effect and run steps
    # as the manual commands, with every check and receipt. The guide never
    # approves: approve_effect reads the checksum the person types, and an
    # earlier approval is used only after confirm_approval reads it again. It stops at
    # the first refusal, failure or uncertain result and never retries a write.
    from api import report_refusal
    progress=Path(args.progress).resolve()
    folder=Path(args.stage_files or Path.cwd()).resolve()
    common=['--repair','--progress',str(progress)]+(['--secrets',args.secrets] if args.secrets else [])
    try:
        try:
            with gate.terminal(): pass
        except gate.InputRefused: raise OperationRefused(GUIDE_TERMINAL) from None
        state=reader.read_json(progress)
        journal=Path(state['choice_path']).parent/'place-attempts'
        if state.get('uncertain')=='apply': raise OperationRefused(GUIDE_APPLY)
        if state.get('uncertain') in STEPS:
            step=state['uncertain']
            print('Stopped before any stage: '+step+' has an uncertain result. Do not run it again. Inspect it, then use reviewed recovery:')
            recovery_commands(step,uncertain_effect(folder,step,journal),folder,common,gate)
            return 1
        read_require(state.get('applied') is True and state.get('record') is not None, GUIDE_BOOTSTRAP)
        remaining=[step for step in STEPS if step not in state['done']]
        if not remaining:
            print('Every place stage is complete. Run check.py next to read the place.'); return 0
        print('Remaining stages: '+', '.join(remaining)+'. Each one shows its effect; you approve it by typing its checksum, or press Enter alone to stop.')
        print('Effect and approval files go in '+str(folder)+'.')
        for index,step in enumerate(remaining,1):
            state=reader.read_json(progress)
            if step!='claim' and not ('server_uuid' in state and 'destination_uuid' in state):
                print('\nReading the localhost server and its Docker destination in Coolify.')
                if guide_discover(args,state,gate,common,repair_work)!=0:
                    print('Guide stopped at server discovery. Nothing was written to Coolify. Fix the reason above, then run guide again.'); return 1
                state=reader.read_json(progress)
            effect,approval,unused=guide_paths(folder,step,state,journal,gate)
            print('\nStage '+str(index)+' of '+str(len(remaining))+': '+step+'.')
            if unused:
                print('An earlier approval in '+approval.name+' matches this effect, and no attempt has used it.')
                try:
                    gate.confirm_approval(reader.read_json(effect),str(approval))
                except gate.GateRefused as error:
                    print(str(error))
                    print('Guide stopped before '+step+'. Nothing was sent. If you did not make that approval, move '
                          +effect.name+' and '+approval.name+' out of this folder and keep them for review; the next run prepares a fresh effect.')
                    return 1
            else:
                if main(['prepare','--step',step,'--effect',str(effect),*common], _repair_work=repair_work)!=0:
                    print('Guide stopped before approval. Nothing was sent. Fix the reason above, then run guide again.'); return 1
                try:
                    gate.approve_effect(reader.read_json(effect),str(approval))
                except gate.GateRefused as error:
                    print(str(error))
                    print('Guide stopped before '+step+'. No approval was recorded and nothing was sent. Run guide again to continue.')
                    return 1
            status=main(['run','--step',step,'--effect',str(effect),'--approval',str(approval),*common], _repair_work=repair_work)
            state=reader.read_json(progress)
            if status==0 and step in state['done'] and not state.get('uncertain'): continue
            if state.get('uncertain'):
                print('Guide stopped: '+state['uncertain']+' has an uncertain result. Do not run it again. Inspect it, then use reviewed recovery:')
                recovery_commands(state['uncertain'],effect,folder,common,gate)
            elif (journal/(fingerprint(reader.read_json(effect))+'.json')).exists():
                print('Guide stopped at '+step+'. Its approval was used; the reason is above. Run guide again to prepare a fresh effect and approve it.')
            else:
                print('Guide stopped at '+step+' before any attempt was recorded, so your approval is unused. Fix the reason above, then run guide again; it asks you to confirm that approval.')
            return 1
        print('\nEvery place stage is complete. Run check.py next to read the place.')
        return 0
    except (OSError,ValueError,KeyError,TypeError) as error:
        report_refusal(error,gate)
        print('Guide stopped. Any stage it ran printed its own result above; run guide again after fixing the reason.',file=sys.stderr)
        return 1


def main(argv=None, *, _repair_work=None):
    # Internal guide calls share activity, but only the outer command prints
    # the warning, after its result and any refusal. Input-only refusals stay quiet.
    outer_repair = _repair_work is None
    repair_work = [False] if outer_repair else _repair_work
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['root','init','plan','summary','approve','apply','bootstrap','prepare','run','candidate','discover','plan-destroy','retire','prepare-recovery','recover','prune-plans','preflight','install-tools','console','guide','check-secrets','secrets-status','operation-plan','operation-review','operation-run','operation-status','operation-reconcile'])
    parser.add_argument('--page'); parser.add_argument('--tools-home')
    parser.add_argument('--no-open', action='store_true', help='print console guidance without opening a browser')
    parser.add_argument('--repair',action='store_true',help='use legacy stage approvals for reviewed repair')
    parser.add_argument('--partial',action='store_true')
    parser.add_argument('--abandon',action='store_true')
    parser.add_argument('--attempt-effect')
    parser.add_argument('--config'); parser.add_argument('--choice',default='hosting/place-record.json')
    parser.add_argument('--secrets')
    parser.add_argument('--directory',default='hosting/tofu'); parser.add_argument('--progress',default='hosting/place-progress.json')
    parser.add_argument('--plan'); parser.add_argument('--approval'); parser.add_argument('--effect')
    parser.add_argument('--step',choices=STEPS); parser.add_argument('--address')
    parser.add_argument('--server-uuid'); parser.add_argument('--destination-uuid'); parser.add_argument('--canary-url')
    parser.add_argument('--stage-files')
    parser.add_argument('--operation', nargs='?', const='auto', help='use a native operation; omit its path for private automatic storage')
    args=parser.parse_args(argv); locks=ExitStack(); state=None; gate=None; previous_directory=Path.cwd()
    if args.secrets: args.secrets=str(Path(args.secrets).expanduser().absolute())
    for field in ('plan','approval','effect','choice','attempt_effect'):
        value=getattr(args,field)
        if value: setattr(args,field,str(Path(value).resolve()))
    try:
        reader=load_reader(); gate=approval_gate()
        if args.command in ('prepare', 'run', 'prepare-recovery', 'recover') or (args.command == 'guide' and args.operation is None):
            gate.repair_stage(parser, args, warn=False)
        if args.command=='install-tools':
            toolchain.install(gate,args.tools_home); return 0
        if args.command=='console':
            read_require(bool(args.page), 'Name a provider.entry from console-pages.json with --page.')
            context={}
            if args.address: context['address']=tailnet_address(args.address)
            if args.config:
                config=reader.read_json(args.config)
                context.update(place=config['place']['name'],canary=config['canary_name'])
            console_page(args.page,context,launch=not args.no_open); return 0
        if args.command=='secrets-status':
            if args.secrets:
                gate.configure_secrets(args.secrets)
            else:
                if args.config:
                    settings = reader.read_json(args.config)
                else:
                    settings = reader.read_json(args.progress)['config']
                gate.configure_secrets(settings.get('secrets'), settings['place']['name'])
            report_presence(gate)
            return 0
        if args.command=='root':
            require(args.config is not None, 'Supply the non-secret setup settings.')
            config=reader.read_json(args.config)
            if args.secrets: config['secrets']=args.secrets
            prepare_root(config,args.choice,args.directory,args.progress,reader,gate); return 0
        if args.command.startswith('operation-') or (args.command=='guide' and args.operation is not None):
            import place_operation_runtime
            return place_operation_runtime.command(args,reader,gate,sys.modules[__name__])
        if args.command=='guide':
            # Each stage takes its own locks; the guide only reads progress.
            return guide(args,reader,gate,repair_work)
        progress=Path(args.progress).resolve()
        locks.enter_context(progress_lock(progress))
        state=reader.read_json(progress)
        planning=args.command in ('plan','plan-destroy')
        plan_command=args.command in ('summary','approve','apply','retire','prune-plans')
        folder=None
        if ((planning or plan_command) and not args.plan) or (args.command=='approve' and not args.approval) or args.command=='prune-plans':
            folder=locks.enter_context(plan_folder(gate,state['config']['place']['name']))
            state=reader.read_json(progress)
            read_require(state['config']['place']['name']==folder.name, 'The place name changed while taking the plan lock. Inspect the progress file before retrying.')
        gate.configure_secrets(args.secrets or state['config'].get('secrets'),state['config']['place']['name'])
        root=Path(state['root']); record=state.get('record')
        console_context=configure_console(gate,record,state['config'])
        if args.command=='check-secrets':
            # Reads only. No stage, receipt or progress changes.
            return 1 if report_secrets(gate,state) else 0
        if args.command=='plan':
            require_unapplied(state)
            read_require(not state['done'] and not state.get('uncertain'), 'Provisioning has already progressed or has an uncertain write.')
            if 'choice_sha256' in state:
                read_require(fingerprint(reader.read_json(state['choice_path']))==state['choice_sha256'],
                             'The choice file differs from the one this progress was prepared with, so bootstrap would refuse the new place. Restore the recorded choice or prepare a new root.')
        if args.command in ('preflight','plan'):
            preflight.run(state['config'],gate)
            if args.command=='preflight': return 0
            auth_key_ready(gate,console_context)
        if planning and not args.plan:
            args.plan=numbered_path(folder,'destroy' if args.command=='plan-destroy' else 'create','.plan')
        if plan_command and not args.plan:
            args.plan=state.get('saved_plan')
            require(args.plan, 'Save a plan for this place before reviewing, approving or applying it.')
        if args.command=='approve' and not args.approval:
            args.approval=numbered_path(folder,'approval','.json')
        elif args.command in ('apply','retire') and not args.approval:
            args.approval=state.get('saved_approval')
        if args.command=='prune-plans':
            prune_plans(gate,folder,args.plan); return 0

        if args.command in ('run','prepare-recovery','recover','discover'):
            # A retired place has no record; never lock or act on old identities.
            require(record is not None, 'Bootstrap must pass before this stage.')
            locks.enter_context(place_lock(record))
            state=reader.read_json(progress); record=state.get('record')
            require(state['journal']==journal_identity(Path(state['choice_path']).parent/'place-attempts',create=False),
                    'Receipt journal is missing or replaced. Inspect the live state and approve afresh.')
        if args.command in ('prepare-recovery','recover'):
            validate_record(reader,record)
            require(args.step and args.attempt_effect and args.effect, 'Name the stage, original attempt effect and recovery effect path.')
            recovery=recovery_effect(state,args.step,args.attempt_effect,reader,args.abandon)
            if args.command=='prepare-recovery':
                write_record(recovery,args.effect,lambda value:None); repair_work[0]=True
                print('Prepared recovery. Run approve-effect to review it and decide.'); return 0
            require(args.approval and reader.read_json(args.effect)==recovery, 'The recovery effect differs from current progress or receipt.')
            gate.match_effect(recovery,args.approval)
            original,receipt,saved=recovery_context(state,args.step,args.attempt_effect,reader)
            if args.abandon:
                token=prompt(gate,'Coolify scoped token')
                api=API(record,'',token)
                reason=abandon_reason(state,args.step,original,saved,api)
                saved['status']='not-written'; saved['reason']=reason
                # Close first. A crash here blocks another recovery rather than
                # allowing the consumed approval to become usable again.
                save(receipt,saved)
                repair_work[0]=True
                state.setdefault('abandoned_attempts',[]).append(dict(step=args.step,receipt=receipt.name,reason=reason))
                state['uncertain']=None; save(progress,state)
                print('Recorded the abandoned attempt. Prepare a new effect and obtain fresh approval.'); return 0
            if args.step in ('oauth-id','oauth-secret'):
                # Reads only: the team identity and the reduced variable flags.
                api=API(record,'',prompt(gate,'Coolify scoped token'))
                team=api.coolify_team()
                read_require(saved.get('coolify_team_id') is not None and isinstance(team,dict) and team.get('id')==saved['coolify_team_id'],
                             'Completion needs the same Coolify team recorded at the attempt; the stage stays uncertain.')
                key=original['arguments']['key']
                reason=oauth_shortfall(api.service_env_state(original['arguments']['uuid'],key),key)
                if reason: raise OperationRefused(reason+' The stage stays uncertain.')
                state['done'].append(args.step); state['uncertain']=None; save(progress,state)
                repair_work[0]=True
                finish_attempt(receipt)
                print('Completed the checked '+args.step+' stage and its receipt. No value was sent.'); return 0
            print('The Hetzner project token reads the firewall to confirm that inbound access is closed.')
            hcloud=prompt(gate,'Hetzner project token')
            token=prompt(gate,'Coolify scoped token')
            api=API(record,hcloud,token)
            observed=api.token_abilities()
            if observed is not None:
                try: token_scopes(observed)
                except ValueError: raise OperationRefused('Coolify reports token abilities outside the required team scopes; the claim stays uncertain.') from None
            else: print('Coolify reports no current-token abilities; check the declared scopes in Coolify.')
            claim_pages(console_context)
            answer=prompt(gate,claim_label(record['place']['name']))
            check_claim(record,api,lambda name:answer)
            state['done'].append('claim'); state['uncertain']=None; save(progress,state)
            repair_work[0]=True
            finish_attempt(receipt)
            print('Completed the checked administrator claim and its receipt.'); return 0
        if args.command=='prepare':
            require(args.step and args.effect, 'Name the stage and new effect path.')
            effect=effect_for(state,args.step)
            if replaceable_effect(args.effect,Path(state['choice_path']).parent/'place-attempts',gate):
                replace_effect(effect,args.effect)
                print('Replaced the earlier effect at this path. It had no recorded approval beside it and no attempt receipt.')
            else: write_record(effect,args.effect,lambda value:None)
            repair_work[0]=True
            print('Prepared the effect. Run approve-effect to review it and decide.')
            if args.step=='claim': print('After approval, run this stage. It records the attempt before restarting Coolify, then guides you through the claim.')
            return 0
        if args.command=='retire':
            require(args.plan and args.approval, 'Supply the saved destroy plan and its approval.')
            os.chdir(root)
            os.environ['TF_VAR_host_state_passphrase']=prompt(gate,'State passphrase')
            os.environ['TF_VAR_hcloud_token']=prompt(gate,'Hetzner project token')
            bind_provider(state,args.plan,os.environ['TF_VAR_hcloud_token'],gate)
            plan_sha256=gate.digest(Path(args.plan).read_bytes())
            def retired(record,remaining):
                retirement_reported(state,progress,record,remaining,plan_sha256,args.partial)
            import retire
            previous=sys.argv
            try:
                sys.argv=['retire','--record',str(Path(args.choice).resolve()),'--plan',args.plan,'--approval',args.approval]
                if args.partial: sys.argv += ['--partial-progress',str(progress)]
                return retire.main(gate=gate, token=os.environ['TF_VAR_hcloud_token'],console_context=console_context,retired=retired)
            finally: sys.argv=previous
        if args.command in ('init','plan','plan-destroy','summary','approve','apply'):

            if args.command in ('init','plan','apply'):
                require(not state['done'] and not state.get('uncertain'), 'Provisioning has already progressed or has an uncertain write.')
            os.chdir(root)
            os.environ['TF_VAR_host_state_passphrase']=prompt(gate,'State passphrase')
            if args.command=='init':
                initialise_s3(gate,root/'backend.json')
            elif args.command=='plan':
                require(args.plan, 'Supply a new saved-plan path.')
                os.environ['TF_VAR_hcloud_token']=prompt(gate,'Hetzner project token')
                os.environ['TF_VAR_tailnet_auth_key']=prompt(gate,'Single-use pre-approved non-ephemeral tag:server Tailscale key, shortest available expiry (one day, Tailscale\'s shortest option)')
                auth_key_identity(os.environ['TF_VAR_tailnet_auth_key'])
                gate.plan(args.plan)
                bind_provider(state,args.plan,os.environ['TF_VAR_hcloud_token'],gate,remember=True)
                state['saved_plan']=args.plan; state['saved_plan_kind']='create'; state.pop('saved_approval',None); save(progress,state)
                print('Saved plan: '+args.plan)
                if folder and superseded_plans(folder,args.plan):
                    print('Older plans remain and can hold a spent key. Run prune-plans with this progress file to review them and choose whether to delete them.')
            elif args.command=='plan-destroy':
                require(args.plan, 'Supply a new destroy-plan path.')
                os.environ['TF_VAR_hcloud_token']=prompt(gate,'Hetzner project token')
                # Destroy does not enrol a node. Satisfy the required input with
                # an inert synthetic marker rather than request the spent key.
                os.environ['TF_VAR_tailnet_auth_key']='tskey-auth-unused-destroy-only'
                if args.partial:
                    shown=gate.tofu('show','-json')
                    require(shown.returncode==0, 'Read the encrypted partial state before recovery.')
                    state['recovery_record']=partial_record(state,json.loads(shown.stdout)['values'])
                gate.plan(args.plan,destroy=True)
                bind_provider(state,args.plan,os.environ['TF_VAR_hcloud_token'],gate,remember=True)
                state['saved_plan']=args.plan; state['saved_plan_kind']='destroy'; state.pop('saved_approval',None); save(progress,state)
                print('Saved plan: '+args.plan)
                if folder and superseded_plans(folder,args.plan):
                    print('Older plans remain and can hold a spent key. Run prune-plans with this progress file to review them and choose whether to delete them.')
            elif args.command=='summary':
                require(args.plan, 'Supply the saved-plan path.')
                with gate.saved_plan(args.plan) as (snapshot,sha):
                    target=gate.planned_identity(args.plan,sha)
                    print(gate.render(sha,gate.read_plan(snapshot),target))
            elif args.command=='approve':
                require(args.plan and args.approval, 'Supply plan and new approval paths.')
                # Older progress has no plan kind; the numbered create name stands in.
                kind=state.get('saved_plan_kind') if args.plan==state.get('saved_plan') else None
                if kind=='create' or (kind is None and re.fullmatch(r'create-[1-9][0-9]*\.plan',Path(args.plan).name)):
                    require_unapplied(state)
                gate.approve(args.plan,args.approval)
                state['saved_plan']=args.plan; state['saved_approval']=args.approval; save(progress,state)
                print('Saved approval: '+args.approval)
            else:
                require_unapplied(state)
                require(args.plan and args.approval, 'Supply the approved plan.')
                os.environ['TF_VAR_hcloud_token']=prompt(gate,'Hetzner project token')
                bind_provider(state,args.plan,os.environ['TF_VAR_hcloud_token'],gate)
                # Check approval before recording uncertainty, and let apply check again.
                with gate.saved_plan(args.plan) as (snapshot,sha):
                    approved=gate.validate_record(args.approval)
                    gate.match_record(approved,sha,gate.read_plan(snapshot))
                    gate.match_target(approved,gate.planned_identity(args.plan,sha))
                state['uncertain']='apply'; save(progress,state)
                gate.apply(args.plan,args.approval)
                result=gate.tofu('output','-json')
                require(result.returncode==0,'Read the created resource identities before continuing.')
                outputs=json.loads(result.stdout)
                state['outputs']={key:outputs[key]['value'] for key in ('server_id','firewall_id','ssh_key_id','ipv4_address')}
                state['applied']=True; state['uncertain']=None; save(progress,state)
                print('Applied the approved plan. Three resources exist. Cloud-init takes several minutes; bootstrap waits for it to finish. Run bootstrap with this progress file next, then prepare the administrator claim. Keep the encrypted state for retirement.')
            return 0
        if args.command=='bootstrap':
            require(state.get('applied') and not state['done'],
                    'Apply first, then run bootstrap before the administrator claim.')
            if not args.address:
                args.address=bootstrap_address(state['config']['place']['name'])
            outputs=state['outputs']; config=state['config']; choice=reader.read_json(state['choice_path'])
            require(fingerprint(choice)==state['choice_sha256'],'The saved choice changed; inspect it before continuing.')
            record=dict(schema_version='1.0',phase='place',place=config['place'],choice=choice['choice'],
                network=dict(cidrs=['100.64.0.0/10'],private_access='Tailscale'),firewall=dict(default_inbound='deny',rules=[]),
                tools=[],encrypted_state=config['encrypted_state'],infrastructure=dict(
                    server_id=int(outputs['server_id']),firewall_id=int(outputs['firewall_id']),ssh_key_id=int(outputs['ssh_key_id']),
                    journal=state['journal'],public_ipv4=outputs['ipv4_address'],tailnet_ipv4=tailnet_address(args.address),versions=PINS))
            validate_record(reader,record)
            try:
                facts=wait_bootstrap(record,read_node)
            except BootstrapFailed as error:
                print(str(error),file=sys.stderr)
                return 1
            suffix=facts.get('status',{}).get('MagicDNSSuffix','')
            require(re.fullmatch(r'[a-z0-9-]+\.ts\.net',suffix), 'Read a supported MagicDNS suffix from the joined server.')
            state['tailnet_suffix']=suffix
            state.update(record=record)
            save(progress,state); print('Bootstrap reads passed. No public ports open. Prepare the administrator claim next.'); return 0
        require(record is not None, 'Bootstrap must pass before this stage.')
        validate_record(reader,record)
        if args.command=='candidate':
            require(args.config, 'Use --config for a new candidate record path.')
            write_record(record,args.config,lambda value:validate_record(reader,value)); return 0
        if args.command=='discover':
            require(state['done']==['claim'] and args.server_uuid and args.destination_uuid,
                    'Claim first, then select the localhost server and its Docker destination in Coolify.')
            token=prompt(gate,'Coolify scoped token')
            api=API(record,'',token)
            address=record['infrastructure']['tailnet_ipv4']
            server=api.request('GET','http://'+address+':8000/api/v1/servers/'+args.server_uuid,token)
            read_require(server.get('ip') in ('127.0.0.1','localhost','host.docker.internal') and server.get('name')=='localhost',
                    "Coolify's built-in server must be named localhost and use a loopback address or host.docker.internal; remote servers are refused.")
            destinations=api.request('GET','http://'+address+':8000/api/v1/servers/'+args.server_uuid+'/destinations',token)
            require(any(item.get('uuid')==args.destination_uuid for item in destinations), 'The destination does not belong to the selected server.')
            state.update(server_uuid=args.server_uuid,destination_uuid=args.destination_uuid); save(progress,state)
            if not outer_repair: repair_work[0]=True
            print('Recorded the read-back localhost server and Docker destination.'); return 0
        require(args.step and args.approval and args.effect,'Name the stage, prepared effect and approval.')
        effect=effect_for(state,args.step)
        prepared=reader.read_json(args.effect)
        if prepared!=effect and prepared==effect_for(state,args.step,legacy=True): raise OperationRefused(OLDER_EFFECT)
        require(prepared==effect,'The prepared effect differs from the current stage.')
        gate.match_effect(effect,args.approval)
        state_before=copy.deepcopy(state)
        claim_answer=None; claim_token=None; hcloud=''; receipt=None
        if args.step=='claim':
            print('The Hetzner project token reads the firewall to confirm that inbound access is closed.')
            hcloud=prompt(gate,'Hetzner project token')
            if getattr(gate,'SECRET_VALUES',{}).get('COOLIFY_TEAM_TOKEN'):
                claim_token=prompt(gate,'Coolify token with read, read:sensitive, write and deploy, never root or delete')
            api=API(record,hcloud)
            read_require(api.firewall_rules(record['infrastructure']['firewall_id'])==[], 'Keep all inbound rules closed until the claim is confirmed.')
            read_require(api.registration_state() != 'claimed', 'Coolify already has an administrator. Inspect the existing claim; no restart was sent.')
            # The person must be able to confirm the claim before its effect is spent.
            with gate.terminal(): pass
            receipt=start_attempt(effect,args.approval,Path(state['choice_path']).parent/'place-attempts')
            repair_work[0]=True
            state['uncertain']='claim'; save(progress,state)
            reopen_claim(record['infrastructure']['tailnet_ipv4'])
            def check_window():
                if api.registration_state() == 'window-closed':
                    # The page proves that first-account registration is closed,
                    # not that an administrator exists. Retain the spent effect.
                    reason='Coolify setup window closed. The restart completed, but no administrator was claimed. Prepare a new claim effect and obtain fresh approval to reopen the ten-minute window.'
                    saved=json.loads(receipt.read_text()); saved.update(status='not-claimed',reason=reason)
                    save(receipt,saved)
                    state.setdefault('unclaimed_attempts',[]).append(dict(receipt=receipt.name,reason=reason))
                    state['uncertain']=None; save(progress,state)
                    raise OperationRefused(reason)
            check_window()
            claim_pages(console_context)
            claim_answer=prompt(gate,claim_label(record['place']['name']))
            check_window()
            read_require(claim_answer=='claimed '+record['place']['name'], 'The person must confirm their own administrator claim.')
        token=claim_token or prompt(gate,'Coolify token with read, read:sensitive, write and deploy, never root or delete')
        service_key=read_token(gate,fallback=lambda:prompt(gate,'Tailscale API access token for service definitions (full-permission fallback)')) if args.step in ('register','start-register','record') else None
        oauth_value=None
        if args.step in ('oauth-id','oauth-secret'):
            # Both stages test the whole pair as docktail will use it, before
            # any Coolify read or write and before an attempt is recorded.
            pair=dict(ID=prompt(gate,'TAILSCALE_OAUTH_CLIENT_ID'),SECRET=prompt(gate,'TAILSCALE_OAUTH_CLIENT_SECRET'))
            oauth_value=pair['ID' if args.step=='oauth-id' else 'SECRET']
            docktail_pair(pair['ID'],pair['SECRET'])
            print('Tailscale accepted the docktail credential in a token exchange; the token was discarded.')
        api=API(record,hcloud,token)
        observed=api.token_abilities()
        if observed is not None: token_scopes(observed)
        else: print('Coolify does not expose current-token abilities here. The scope setting remains a declaration; check it in Coolify before proceeding.')
        team=api.coolify_team()
        read_require(isinstance(team,dict) and type(team.get('id')) is int and team['id']>=0,
                     'Coolify must return a team identity before completing the claim or recording a later write attempt.')
        if args.step not in ('claim','record'):
            token_scopes(state['config']['scopes'])
            # Request shapes are checked against Coolify 4.7.5 only.
            read_require(api.coolify_version()==PINS['coolify'],
                         'Coolify reports a version other than the pinned one. The kit sends Coolify writes only to the pinned version; nothing was sent.')
        def confirm(name):
            return claim_answer
        def definition(name):
            import urllib.error
            try: return api.request('GET','https://api.tailscale.com/api/v2/tailnet/-/services/svc:'+name,service_key)
            except urllib.error.HTTPError as error:
                if error.code==404: return None
                raise
        def reachable():
            import urllib.request
            from urllib.parse import urlparse
            expected='https://'+state['config']['canary_name']+'.'+state['tailnet_suffix']
            url=urlparse(args.canary_url or expected)
            require(url.geturl().rstrip('/')==expected, 'The canary address must match this joined tailnet.')
            require(url.scheme=='https' and url.hostname and url.hostname.startswith(state['config']['canary_name']+'.') and url.hostname.endswith('.ts.net')
                    and not url.username and not url.password and not url.query and not url.fragment and url.port is None and url.path in ('','/'),
                    'Supply the canary HTTPS address in this tailnet.')
            with api.opener.open(url.geturl(),timeout=45) as response: return response.status==200
        if args.step=='record':
            require(fingerprint(reader.read_json(state['choice_path']))==state['choice_sha256'],'The choice changed; do not overwrite it.')
            wait_canary(definition,reachable,state['config']['canary_name'])
            run_stage(state,args.step,args.approval,gate,api,confirm,definition,reachable)
            candidate=record_candidate(state,reader)
        # Writes are not retried automatically if the process or read-back fails.
        if receipt is None: receipt=start_attempt(effect,args.approval,Path(state['choice_path']).parent/'place-attempts',not_sent=args.step!='claim',coolify_team_id=team['id'])
        repair_work[0]=True
        state['uncertain']=args.step; save(progress,state)
        if args.step=='record':
            mark_dispatch(receipt)
            save(state['choice_path'],candidate); state['record']=candidate; update={}
        else:
            update=run_stage(state_before,args.step,args.approval,gate,api,confirm,definition,reachable,oauth_value,lambda:mark_dispatch(receipt))
        state.update(update); state['done'].append(args.step); state['uncertain']=None; save(progress,state)
        finish_attempt(receipt)
        print('Completed '+args.step+'. The place remains empty; use /check-live to read it.')
        return 0
    except (OSError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired) as error:
        from api import report_refusal
        report_refusal(error, locals().get('gate'))
        if args.command in ('recover','prepare-recovery','discover') and type(error) in (ValueError,Refused): print('Recovery or discovery checks failed; the stage and receipt were not completed.',file=sys.stderr)
        if args.command=='install-tools': return 1
        if isinstance(state,dict):
            infra=state.get('record',{}).get('infrastructure',{})
            if all(type(infra.get(key)) is int and infra[key]>0 for key in ('server_id','firewall_id','ssh_key_id')):
                print('Recorded resources: server '+str(infra['server_id'])+', firewall '+str(infra['firewall_id'])+', SSH key '+str(infra['ssh_key_id'])+'. This failed setup command has not retired them.',file=sys.stderr)
            done=[step for step in state.get('done',[]) if step in STEPS]
            if done: print('Completed setup stages: '+', '.join(done)+'.',file=sys.stderr)
            uncertain=state.get('uncertain')
            if uncertain in STEPS+['apply']:
                print('Uncertain result: '+uncertain+'. Its change may exist. Inspect it before any retry.',file=sys.stderr)
            if any(step in done for step in ('project','docktail','register')) or uncertain in ('project','docktail','register','start-register'):
                print('Coolify plumbing may exist on the server. Retirement removes its disk and containers; a Tailscale service definition can remain for separate review.',file=sys.stderr)
        attempted=not isinstance(state,dict) or any(state.get(key) for key in ('applied','outputs','record','retirement_incomplete')) or state.get('uncertain')=='apply'
        if not attempted:
            print('Stopped: setup inputs, approval or transport failed; values withheld. Progress shows no applied or attempted create for this place, so no provider resources are expected from it. Fix the reason above, then run the command again.',file=sys.stderr)
            return 1
        print('Stopped: setup inputs, approval or transport failed; values withheld. Before apply, no provider resources are expected. After an attempted apply, the server, firewall and SSH key may exist. Keep the progress file and encrypted state. Export a candidate record if bootstrap passed, then use retire.py with an approved destroy plan. For a partial apply, use plan-destroy --partial and retire --partial with a fresh saved-plan approval. Do not retry an uncertain write or remove console leftovers without separate approval.',file=sys.stderr)
        return 1
    finally:
        locks.close()
        os.chdir(previous_directory)
        for key in ('TF_VAR_host_state_passphrase','TF_VAR_hcloud_token','TF_VAR_tailnet_auth_key'):
            os.environ.pop(key,None)
        if outer_repair and repair_work[0]:
            gate.repair_warning()


if __name__=='__main__': sys.exit(main())
