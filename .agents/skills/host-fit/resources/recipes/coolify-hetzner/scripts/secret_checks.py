"""Read-only checks of protected values. Reports public ID parts and HTTP statuses, never a value."""
import re
import urllib.error
from api import API
from place import OperationRefused, tailnet_address
from tailscale_reads import PREFLIGHT_SCOPES, bearer_reply, token_exchange

# The values a check can read from the protected file. A check never prompts:
# a value missing from the file is reported as not checked.
PASSED, FAILED, SKIPPED = 'passed', 'failed', 'not checked'
DOCKTAIL_REJECTED = ('The docktail credential in the protected file was rejected by Tailscale. '
                     'Nothing was sent to Coolify and no attempt was recorded. Replace TAILSCALE_OAUTH_CLIENT_ID '
                     'and TAILSCALE_OAUTH_CLIENT_SECRET with a current pair, then run this stage again.')
DOCKTAIL_UNREADABLE = ('Tailscale did not return a short-lived token for the docktail credential. '
                       'Nothing was sent to Coolify and no attempt was recorded.')
DOCKTAIL_UNREACHABLE = ('Tailscale could not be reached to test the docktail credential. '
                        'Nothing was sent to Coolify and no attempt was recorded. Retry later.')


# Only kit-owned names reach the display. An optional password-manager
# reference counts as set without resolving it or contacting any provider.
INPUT_USES = {
    'STATE_PASSPHRASE': 'init, plan, summary, approve, apply, plan-destroy, retire',
    'STORAGE_ACCESS_KEY': 'preflight and encrypted state commands',
    'STORAGE_SECRET_KEY': 'preflight and encrypted state commands',
    'HETZNER_PROJECT_TOKEN': 'preflight, plan, apply, plan-destroy, retire, lane',
    'TAILSCALE_AUTH_KEY': 'plan',
    'COOLIFY_TEAM_TOKEN': 'discover, Coolify stages, check, lane',
    'TAILSCALE_READ_CLIENT_ID': 'preflight, plan, registration and record reads',
    'TAILSCALE_READ_CLIENT_SECRET': 'preflight, plan, registration and record reads',
    'TAILSCALE_API_TOKEN': 'fallback for Tailscale reads',
    'TAILSCALE_OAUTH_CLIENT_ID': 'preflight and docktail OAuth stages',
    'TAILSCALE_OAUTH_CLIENT_SECRET': 'preflight and docktail OAuth stages',
}


def report_presence(gate):
    for name, uses in INPUT_USES.items():
        status = 'set' if gate.SECRET_VALUES.get(name) else 'blank'
        print(f'{name}: {status} ({uses})')


def stored(gate, key):
    """Return a value from the protected file, resolving op:// references, or None."""
    if not getattr(gate, 'SECRET_VALUES', {}).get(key): return None
    return gate.secret(key, key, shown=key.endswith('_ID'))


def client_id(value):
    """A Tailscale OAuth client ID is an identifier shown in the console; withhold anything else."""
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9]{4,64}', value) else 'withheld'


def auth_key_id(value):
    match = re.fullmatch(r'tskey-auth-([A-Za-z0-9]{4,40})-[A-Za-z0-9]{8,}', value or '')
    return match[1] if match else None


def coolify_token_id(value):
    # Coolify team tokens read <number>|<secret>; the number is the token's row ID.
    match = re.fullmatch(r'([0-9]{1,10})\|[A-Za-z0-9]{16,}', value or '')
    return match[1] if match else None


def status_of(call):
    """Run one read; return its HTTP status, or a fixed reason when there is none."""
    try:
        call()
        return 200
    except urllib.error.HTTPError as error:
        return int(error.code)
    except (OSError, TimeoutError):
        return 'unreachable'
    except (ValueError, KeyError, TypeError):
        return 'unreadable reply'


def exchange_status(client, private, scopes=None):
    def call():
        if not bearer_reply(token_exchange(client, private, scopes)):
            raise ValueError('no bearer token')
    return status_of(call)


def docktail_pair(client, private):
    """Exchange the docktail pair as docktail does; refuse before any Coolify write if it fails."""
    status = exchange_status(client, private)
    if status == 200: return
    if status == 'unreachable': raise OperationRefused(DOCKTAIL_UNREACHABLE)
    if status == 'unreadable reply': raise OperationRefused(DOCKTAIL_UNREADABLE)
    error = OperationRefused(DOCKTAIL_REJECTED)
    error.details = ('Tailscale token endpoint answered HTTP '+str(status)+' for client ID '+client_id(client)+'.',)
    raise error


def rows(gate, state):
    """Yield (value, public ID, result, note) for each protected value."""
    read_id, read_secret = stored(gate, 'TAILSCALE_READ_CLIENT_ID'), stored(gate, 'TAILSCALE_READ_CLIENT_SECRET')
    if read_id and read_secret:
        status = exchange_status(read_id, read_secret, PREFLIGHT_SCOPES)
        yield ('Tailscale read credential', 'client ID '+client_id(read_id), PASSED if status == 200 else FAILED,
               'token exchange for the read scopes answered '+str(status)+'.')
    else:
        yield ('Tailscale read credential', '', SKIPPED, 'TAILSCALE_READ_CLIENT_ID and TAILSCALE_READ_CLIENT_SECRET are not both in the file.')
    pair_id, pair_secret = stored(gate, 'TAILSCALE_OAUTH_CLIENT_ID'), stored(gate, 'TAILSCALE_OAUTH_CLIENT_SECRET')
    if pair_id and pair_secret:
        status = exchange_status(pair_id, pair_secret)
        yield ('docktail credential', 'client ID '+client_id(pair_id), PASSED if status == 200 else FAILED,
               'token exchange as docktail makes it, with the credential\'s own scopes, answered '+str(status)+'. The token is discarded; nothing is written.')
    else:
        yield ('docktail credential', '', SKIPPED, 'TAILSCALE_OAUTH_CLIENT_ID and TAILSCALE_OAUTH_CLIENT_SECRET are not both in the file.')
    key = stored(gate, 'TAILSCALE_AUTH_KEY')
    if key:
        identity = auth_key_id(key)
        note = ('An auth key cannot be tested without spending it. Compare this ID with the newest key under Settings > Keys.'
                if identity else 'It does not have the usual tskey-auth-<ID>-<secret> form.')
        if state.get('applied') or state.get('retired'):
            note += ' Progress records an earlier apply, so a key used then is spent.'
        yield ('Tailscale auth key', 'key ID '+identity if identity else 'ID not readable', PASSED if identity else FAILED, note)
    else:
        yield ('Tailscale auth key', '', SKIPPED, 'TAILSCALE_AUTH_KEY is not in the file.')
    token = stored(gate, 'COOLIFY_TEAM_TOKEN')
    address = (state.get('record') or {}).get('infrastructure', {}).get('tailnet_ipv4')
    if token and address:
        tailnet_address(address)
        api = API(state['record'], '', token)
        status = status_of(api.coolify_team)
        identity = coolify_token_id(token)
        yield ('Coolify team token', 'token ID '+identity if identity else '', PASSED if status == 200 else FAILED,
               'GET /api/v1/team over the tailnet answered '+str(status)+'.')
    else:
        yield ('Coolify team token', '', SKIPPED, 'Needs COOLIFY_TEAM_TOKEN in the file and a place that passed bootstrap.')
    project = stored(gate, 'HETZNER_PROJECT_TOKEN')
    if project:
        api = API({}, project)
        status = status_of(lambda: api.cloud('GET', 'locations?per_page=1'))
        yield ('Hetzner project token', '', PASSED if status == 200 else FAILED,
               'GET /v1/locations answered '+str(status)+'.')
    else:
        yield ('Hetzner project token', '', SKIPPED, 'HETZNER_PROJECT_TOKEN is not in the file.')


def report(gate, state):
    """Print one line per value and return the number of failed checks."""
    print('Checking the protected values that can be tested with reads. Values are never printed.')
    failed = 0
    for name, identity, result, note in rows(gate, state):
        failed += result == FAILED
        print(name+(' ('+identity+')' if identity else '')+': '+result+'. '+note, flush=True)
    return failed


def preflight_rows(gate, failure):
    """Run the checks that apply before planning; report failures through preflight."""
    pair_id, pair_secret = stored(gate, 'TAILSCALE_OAUTH_CLIENT_ID'), stored(gate, 'TAILSCALE_OAUTH_CLIENT_SECRET')
    if pair_id and pair_secret:
        status = exchange_status(pair_id, pair_secret)
        if status == 200: print('Preflight: the docktail credential (client ID '+client_id(pair_id)+') exchanged for a token; nothing was written.')
        else: failure('The docktail credential (client ID '+client_id(pair_id)+') failed its token exchange: '+str(status)+'. Replace it before the OAuth stages.', 'tailscale.docktail-credential')
    project = stored(gate, 'HETZNER_PROJECT_TOKEN')
    if project:
        api = API({}, project)
        status = status_of(lambda: api.cloud('GET', 'locations?per_page=1'))
        if status == 200: print('Preflight: the Hetzner project token answered a read.')
        else: failure('The Hetzner project token failed a read: '+str(status)+'. Check that it is current and belongs to the selected project.', 'hetzner.project-token')
