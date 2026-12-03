"""Compare a company sign-in registration export with the tool's declared callback."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import urlsplit

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'host-fit/scripts'))
import host_fit


class Refused(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def registration(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
                and 0 < info.st_size <= 1024 * 1024, 'Use an owner-only registration export under one MiB.')
        data = stream.read(info.st_size + 1)
        require(len(data) == info.st_size, 'The registration export changed during the read.')

    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), 'The export repeats a field.')
        return obj

    result = json.loads(data, object_pairs_hook=unique)
    require(isinstance(result, dict), 'Use the downloaded registration JSON object.')
    return result


def callback(sign_in, origin):
    staff = sign_in.get('staff')
    require(isinstance(staff, dict) and staff.get('provider') in ('google', 'entra'),
            'The handover must select Google Workspace or Microsoft Entra staff sign-in.')
    provider = 'google' if staff['provider'] == 'google' else 'microsoft'
    path = staff.get('redirect_path')
    callbacks = sign_in.get('host_setup', {}).get('callbacks', {})
    require(provider == sign_in.get('staff_provider') and path == callbacks.get(provider),
            'The handover must agree on the staff provider and its callback path.')
    require(isinstance(path, str) and re.fullmatch(r'/(?:[A-Za-z0-9._~-]+/)*[A-Za-z0-9._~-]+/?', path)
            and not {'.', '..'}.intersection(path.split('/')), 'Use an unambiguous callback path in the handover.')
    url = urlsplit(origin)
    require(url.scheme == 'https' and url.hostname and origin == 'https://' + url.netloc
            and re.fullmatch(r'[A-Za-z0-9.-]+(?::[0-9]+)?', url.netloc) and url.port != 0
            and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                    for label in url.hostname.split('.')),
            'Use the HTTPS application origin without a path, credentials, query or fragment.')
    return provider, origin + path


def verify(provider, expected, client, exported):
    if provider == 'google':
        web = exported.get('web')
        require(isinstance(web, dict) and web.get('client_id') == client and
                re.fullmatch(r'[a-z0-9-]+\.apps\.googleusercontent\.com', client),
                'The Google web registration must match the intended client ID.')
        redirects = web.get('redirect_uris')
    else:
        require(re.fullmatch(r'[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}', client)
                and str(exported.get('appId')).lower() == client.lower(),
                'The Entra application must match the intended client ID.')
        require(exported.get('signInAudience') == 'AzureADMyOrg', 'Select a single-tenant Entra registration.')
        claims = exported.get('optionalClaims', {}).get('idToken')
        require(isinstance(claims, list) and any(isinstance(c, dict) and c.get('name') == 'acct' for c in claims),
                'Request the acct optional claim in ID tokens for this application.')
        redirects = exported.get('web', {}).get('redirectUris')
    require(isinstance(redirects, list) and all(isinstance(item, str) for item in redirects) and expected in redirects,
            'The web registration must include the exact HTTPS callback declared by the tool.')
    return len(redirects)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--handover', required=True, type=Path)
    parser.add_argument('--origin', required=True)
    parser.add_argument('--client-id', required=True)
    parser.add_argument('--export', required=True, type=Path)
    args = parser.parse_args()
    try:
        provider, expected = callback(host_fit.handover(args.handover)['sign_in'], args.origin)
        count = verify(provider, expected, args.client_id, registration(args.export))
    except Refused as exc:
        print(str(exc))
        return 2
    except (OSError, ValueError, RecursionError, TypeError, KeyError, AttributeError):
        print('Could not read the handover, origin or protected registration export.')
        return 2
    print(f'Matched the intended client and callback in the {provider} export ({count} registered web callbacks).')
    print('Confirm the organisation, deployed settings, staff sign-in and outsider refusal separately.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
