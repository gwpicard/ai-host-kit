"""Bind a private deployment's selected inputs without storing credential hashes."""

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat


class BindingRefused(ValueError):
    pass


def canonical(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(',', ':'),
                          ensure_ascii=True, allow_nan=False).encode('ascii')
    except (ValueError, TypeError, RecursionError):
        raise BindingRefused('Deployment inputs are not finite JSON data.') from None


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def implementation_manifest(skills):
    """Hash the installed helpers actually available to the native consumer.

    Only the installed consumer dependencies are included. The supported partial
    Host install can retain another kit's setup-hosting skill. A symlink, changed
    file or unbounded helper is refused rather than silently omitted.
    """
    skills = Path(skills).absolute()
    if skills.is_symlink() or skills.resolve() != skills:
        raise BindingRefused('Use the real installed skills directory.')
    result = {}
    for relative in ('go-live/scripts', 'check-live/scripts',
                     'host-fit/scripts', 'host-fit/resources'):
        folder = skills / relative
        if not folder.is_dir() or folder.is_symlink():
            raise BindingRefused('An installed deployment dependency is missing.')
        for path in sorted(folder.rglob('*')):
            if path.is_symlink() or not path.resolve().is_relative_to(skills):
                raise BindingRefused('An installed dependency contains a redirected path.')
            if not path.is_file() or (path.suffix not in ('.py', '.json', '.sh', '.tf', '.hcl')
                                      and path.name != 'schema-requirements.txt'):
                continue
            try:
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as handle:
                    before = os.fstat(handle.fileno())
                    if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= 2097152:
                        raise BindingRefused('An installed dependency has an unsupported size or type.')
                    data = handle.read(2097153)
                    after = os.fstat(handle.fileno())
                current = path.stat()
            except OSError:
                raise BindingRefused('An installed dependency could not be read safely.') from None
            fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
            if (len(data) != before.st_size
                    or any(getattr(before, field) != getattr(after, field)
                           or getattr(before, field) != getattr(current, field) for field in fields)):
                raise BindingRefused('An installed dependency changed while it was inspected.')
            result[path.relative_to(skills).as_posix()] = hashlib.sha256(data).hexdigest()
    if not result:
        raise BindingRefused('No installed deployment helpers were found.')
    return result


def credential_commitment(values, key):
    if (not isinstance(key, bytes) or len(key) != 32 or not isinstance(values, dict)
            or not values or len(values) > 64
            or any(not isinstance(k, str) or not re.fullmatch('[A-Z][A-Z0-9_]{0,127}', k)
                   or not isinstance(v, str) or not 1 <= len(v) <= 4096
                   for k, v in values.items())):
        raise BindingRefused('A private binding key and validated runtime credentials are required.')
    return hmac.new(key, b'ai-host-kit/deploy-private-v1/credentials\0' + canonical(values),
                    hashlib.sha256).hexdigest()


def bindings(*, place, progress, source, profile, values, key, implementation,
             database_request, file_test):
    """Consume fresh selector results; do not copy commitments from an approved plan.

    Domain selectors retain responsibility for provider reads, image verification,
    protected input loading, migrations and profile validation. This pure function
    commits their complete results. Its result contains no raw runtime credential.
    """
    if (not isinstance(source, dict)
            or not re.fullmatch('[a-f0-9]{40}', str(source.get('commit', '')))
            or not re.fullmatch('sha256:[a-f0-9]{64}', str(source.get('image', '')))
            or not isinstance(implementation, dict) or not implementation
            or any(not isinstance(path, str) or not path or path.startswith('/')
                   or '..' in path.split('/')
                   or not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}', sha)
                   for path, sha in implementation.items())):
        raise BindingRefused('Select a full source commit, verified image and helper manifest.')
    if (not isinstance(place, dict) or place.get('phase') != 'place'
            or not isinstance(progress, dict) or progress.get('record') != place
            or not isinstance(profile, dict) or profile.get('staff') not in ('none', 'google', 'microsoft')
            or not isinstance(profile.get('origin'), str)
            or not re.fullmatch(r'https://[a-z0-9.-]+\.ts\.net', profile['origin'])
            or not isinstance(database_request, dict)
            or database_request.get('is_public') is not False
            or not isinstance(file_test, dict)):
        raise BindingRefused('Select the recorded private Place, profile and private database.')
    infrastructure = place.get('infrastructure', {})
    if type(infrastructure.get('server_id')) is not int or infrastructure['server_id'] <= 0:
        raise BindingRefused('The deployment needs the recorded server identity.')
    credentials = credential_commitment(values, key)
    # Complete snapshots are included so a newly introduced selector field is
    # not accidentally omitted from authority binding.
    return {
        'target': digest({'place': place, 'progress': progress,
                          'database': database_request}),
        'source': digest({'source': source, 'implementation': implementation}),
        'access': digest({'access': 'private', 'profile': profile}),
        'budget': digest({'new_cloud_servers': 0, 'new_public_ports': 0,
                          'database_volumes': 1, 'file_test': file_test}),
        'dataflow': digest({'profile': profile, 'source': source,
                            'database': database_request, 'file_test': file_test}),
        'credentials': credentials,
    }
