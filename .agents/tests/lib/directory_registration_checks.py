"""Run both registration routes through a shipped script, using local stand-ins."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
SKILLS = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / '.agents/skills'
TOOL = SKILLS / 'go-live/scripts/directory_registration.py'
ORIGIN = 'https://staff.example.org'
CANARY = 'hidden-export-value'
fixture = json.loads((ROOT / '.agents/tests/fixtures/contracts/handover/valid.json').read_text())
google_id = '123-sample.apps.googleusercontent.com'
entra_id = '11111111-2222-3333-4444-555555555555'


def handover(provider):
    tool = copy.deepcopy(fixture)
    sign = tool['sign_in']
    sign['staff']['provider'] = 'entra' if provider == 'microsoft' else provider
    sign['staff']['redirect_path'] = sign['host_setup']['callbacks'][provider]
    sign['staff_provider'] = provider
    if provider == 'google':
        sign['staff']['directory'] = 'workspace-domain'
        sign['configuration']['GOOGLE_WORKSPACE_DOMAIN'] = 'Company Workspace domain'
        tool['config'].append(dict(name='GOOGLE_WORKSPACE_DOMAIN', phase='runtime', kind='setting', source='host'))
    return tool


def run(folder, provider, exported, status, message, origin=ORIGIN, mode=0o600, tool=None):
    if tool is None:
        tool = handover(provider)
    inputs = folder / 'handover.json'
    inputs.write_text(json.dumps(tool))
    private = folder / 'export.json'
    private.write_text(exported if isinstance(exported, str) else json.dumps(exported))
    private.chmod(mode)
    client = google_id if provider == 'google' else entra_id
    process = subprocess.run([sys.executable, str(TOOL), '--handover', str(inputs), '--origin', origin,
                              '--client-id', client, '--export', str(private)], capture_output=True, text=True)
    assert process.returncode == status and message in process.stdout, (process.returncode, process.stdout)
    assert CANARY not in process.stdout + process.stderr and not process.stderr


with tempfile.TemporaryDirectory() as name:
    folder = Path(name)
    for provider in ('google', 'microsoft'):
        tool = handover(provider)
        url = ORIGIN + tool['sign_in']['staff']['redirect_path']
        if provider == 'google':
            web = dict(client_id=google_id, client_secret=CANARY, redirect_uris=[url])
            good = dict(web=web)
            run(folder, provider, dict(installed=web), 2, 'web registration')
            run(folder, provider, dict(web=dict(web, client_id='other')), 2, 'intended client')
            run(folder, provider, dict(web=dict(web, redirect_uris=[url + '/'])), 2, 'exact HTTPS callback')
            run(folder, provider, '{"web": {}, "web": {}}', 2, 'repeats a field')
        else:
            good = dict(appId=entra_id, signInAudience='AzureADMyOrg', web=dict(redirectUris=[url]),
                        optionalClaims=dict(idToken=[dict(name='acct')]), passwordCredentials=[dict(hint=CANARY)])
            run(folder, provider, dict(good, signInAudience='AzureADMultipleOrgs'), 2, 'single-tenant')
            run(folder, provider, dict(good, optionalClaims={'accessToken': [{'name': 'acct'}]}), 2, 'ID tokens')
            run(folder, provider, dict(good, web={}, spa=dict(redirectUris=[url])), 2, 'exact HTTPS callback')
            run(folder, provider, dict(good, appId=google_id), 2, 'intended client')
        run(folder, provider, good, 0, '1 registered web callbacks')
        run(folder, provider, good, 2, 'owner-only', mode=0o644)
        run(folder, provider, good, 2, 'HTTPS application origin', origin=ORIGIN + '/other')
        tool['sign_in']['staff']['redirect_path'] = '/different'
        run(folder, provider, good, 2, 'agree on', tool=tool)
print('Passed both local registration exports, exact web callbacks, member claim, file protection and withheld values.')
