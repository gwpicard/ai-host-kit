"""Validate record structure without reading a host or printing record values."""
import argparse
from collections import Counter
from datetime import datetime
import ipaddress
import json
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = {
    'recovery-review': 'contracts/recovery-review.schema.json',
    'plan-identity': 'contracts/plan-identity.schema.json',
    'approval-record': 'contracts/approval-record.schema.json',
    'capabilities': 'contracts/capabilities.schema.json',
    'handover': 'contracts/ai-build-kit/handover.schema.json',
    'host-record': 'contracts/host-record.schema.json',
    'place-record': 'contracts/place-record.schema.json',
}


def field_path(parts):
    result = ''
    for part in parts:
        if isinstance(part, int):
            result += f'[{part}]'
        else:
            # Unknown keys are input too. Do not print arbitrary strings as field names.
            safe = part if not list(secret_fields(part, field_name=True)) and (part in ('host-tick', 'in-app', '*') or re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', part) or re.fullmatch(r'[a-z][a-z0-9_]{0,63}(?:\.(?:[a-z][a-z0-9_]{0,63}|\*))*', part)) else '<unknown field>'
            result += ('.' if result else '') + safe
    return result or '$'


def read_json(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(field_path([key]) + ': duplicate field')
            result[key] = value
        return result
    def invalid_constant(value):
        raise ValueError('$: expected JSON; non-finite numbers are not allowed')
    try:
        return json.loads(Path(path).read_text(), object_pairs_hook=unique,
                          parse_constant=invalid_constant)
    except (OSError, UnicodeError):
        raise ValueError('$: could not read the JSON file') from None
    except json.JSONDecodeError as exc:
        raise ValueError(f'$: invalid JSON at line {exc.lineno}, column {exc.colno}') from None


def dependencies():
    try:
        from jsonschema import Draft202012Validator, FormatChecker
    except ImportError:
        print('could not check: install .agents/tools/schema-requirements.txt in the active Python environment')
        return None
    formats = FormatChecker()

    @formats.checks('date-time', raises=ValueError)
    def timestamp(value):
        if not isinstance(value, str):
            return True
        if not re.fullmatch(r'\d{4}-\d\d-\d\d[Tt]\d\d:\d\d:\d\d(?:\.\d+)?(?:[Zz]|[+-]\d\d:\d\d)', value):
            return False
        datetime.fromisoformat(value.upper().replace('Z', '+00:00'))
        return True

    @formats.checks('cidr', raises=ValueError)
    def cidr(value):
        if not isinstance(value, str):
            return True
        if '/' not in value:
            return False
        ipaddress.ip_network(value, strict=True)
        return True

    return Draft202012Validator, formats


def error_fields(error, value, schema):
    path = list(error.absolute_path)
    if error.schema is False and list(error.absolute_schema_path)[-1:] == ['patternProperties']:
        # jsonschema omits the key when a pattern maps to the false schema.
        parent = value
        for part in path:
            parent = parent[part]
        patterns = schema
        for part in error.absolute_schema_path:
            patterns = patterns[part]
        return [(path + [name], 'field is not allowed') for name in parent
                if any(rule is False and re.search(pattern, name) for pattern, rule in patterns.items())]
    if 'propertyNames' in error.absolute_schema_path and isinstance(error.instance, str):
        path.append(error.instance)
    if error.validator == 'required' and isinstance(error.instance, dict):
        return [(path + [name], 'required field is missing') for name in error.validator_value
                if name not in error.instance]
    if error.validator == 'additionalProperties' and isinstance(error.instance, dict):
        return [(path + [name], 'field is not allowed') for name in error.instance
                if name not in error.schema.get('properties', {})]
    if error.context:
        return [item for child in error.context for item in error_fields(child, value, schema)]
    reasons = {
        'type': 'has the wrong type', 'enum': 'choose a supported option',
        'const': 'does not meet the required rule', 'pattern': 'has the wrong form',
        'format': 'has the wrong form', 'minimum': 'is below the minimum',
        'exclusiveMinimum': 'must be above the minimum', 'maximum': 'is above the maximum',
        'minLength': 'must not be empty', 'minItems': 'needs at least one entry',
        'uniqueItems': 'must not contain duplicates',
    }
    return [(path, reasons.get(error.validator, 'does not meet the schema rule'))]


def unknown_fields(value, schema, path=()):
    if isinstance(value, dict):
        # Nullable object declarations use anyOf. Their object branch owns the fields.
        for branch in schema.get('anyOf', []):
            if branch.get('type') == 'object':
                yield from unknown_fields(value, branch, path)
                return
        properties = schema.get('properties', {})
        if not properties and isinstance(schema.get('additionalProperties'), dict) and '$ref' not in schema['additionalProperties']:
            return
        for name, child in value.items():
            current = path + (name,)
            if name not in properties:
                yield current
            elif isinstance(properties[name], dict):
                yield from unknown_fields(child, properties[name], current)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from unknown_fields(child, schema.get('items', {}), path + (index,))


def withheld_assignment(value):
    """Recognise complete redacted values from the plan summary renderer."""
    placeholder = r'(?:not set|value withheld|withheld \(sensitive or unknown\))'
    structural = r'structural change \(empty container added, removed or changed\); values withheld'
    network_note = re.escape(' Possibly affects who can reach the tool. Treat new or wider sources as possible internet access; unknown sources need review.')
    return re.fullmatch(r'\s*(?:' + placeholder + r'(?: -> ' + placeholder + r')?|' + structural + r')\.?(?:' + network_note + r')?', value) is not None


def secret_fields(value, path=(), *, field_name=False):
    """Find obvious secret content without returning or printing the content."""
    if isinstance(value, dict):
        for name, child in value.items():
            yield from secret_fields(child, path + (name,))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from secret_fields(child, path + (index,))
    elif isinstance(value, str):
        # Names are rendered separately from record validation. Recognisable
        # provider keys can be short and low entropy, even in synthetic probes.
        if field_name and re.search(r'(?:AKIA|ASIA)[A-Z0-9]{16}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}', value):
            yield path
            return
        if (len(path) == 4 and path[0] == 'bindings' and isinstance(path[1], int)
                and path[2:] == ('review', 'handover_sha256')
                and re.fullmatch(r'[0-9a-f]{64}', value)):
            return
        if (path == ('plan_sha256',) or (len(path) == 2 and path[0] == 'target' and
                path[1] in {'project_sha256', 'configuration_sha256', 'state_sha256'})) and re.fullmatch(r'[0-9a-f]{64}', value):
            return
        if (len(path) == 3 and path[0] == 'rollback_targets' and
                isinstance(path[1], int) and path[2] == 'image'):
            # The schema checks digest syntax; a digest is public image metadata.
            value = re.sub(r'@sha256:[0-9a-f]{64}$', '', value)
        assignments = re.finditer(r'(?i)(?:^|[^a-z0-9])(?:key|token|sig|password)\s*[:=]', value)
        if any(not withheld_assignment(value[match.end():]) for match in assignments) or re.search(r'-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----', value):
            yield path
            return
        for run in re.findall(r'[A-Za-z0-9+/_=-]{32,}', value):
            entropy = -sum((count / len(run)) * math.log2(count / len(run))
                           for count in Counter(run).values())
            threshold = 3.5 if re.fullmatch(r'[0-9a-fA-F]{40,}', run) else 4.0
            if entropy >= threshold:
                yield path
                return


def validate(kind, path):
    loaded = dependencies()
    if loaded is None:
        return 2
    validator_type, formats = loaded
    value = read_json(path)
    if isinstance(value, dict):
        version = value.get('schema_version')
        if isinstance(version, str) and re.fullmatch(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version):
            if version.split('.')[0] != '1':
                print('schema_version: this major version is not supported. Stop and update AI Host Kit to a version that supports this record.')
                return 1
    schema = read_json(ROOT / SCHEMAS[kind])
    validator_type.check_schema(schema)
    if kind == 'handover' and isinstance(value, dict) and value.get('outside_services') and 'outside_services' not in schema.get('properties', {}):
        print('outside_services: this handover needs a newer AI Host Kit with schema 1.2 support. Update Host Kit before continuing.')
        return 1
    errors = set()
    for error in validator_type(schema, format_checker=formats).iter_errors(value):
        for parts, reason in error_fields(error, value, schema):
            errors.add((field_path(parts), reason))
    if kind in ('host-record', 'place-record', 'capabilities', 'approval-record', 'plan-identity', 'recovery-review'):
        for parts in secret_fields(value):
            errors.add((field_path(parts), 'contains possible secret content; use a name or reference'))
    if kind == 'handover' and not errors:
        declarations = {entry['name']: entry for entry in value['config']}
        if value.get('outside_services'):
            for position, entry in enumerate(value['config']):
                name = entry['name'].upper()
                if ('SECRET' in name or 'SERVICE_ROLE' in name) and (entry['phase'] != 'runtime' or entry['kind'] != 'secret'):
                    errors.add((field_path(['config', position]), 'service secrets must be runtime secrets'))
        for index, service in enumerate(value.get('outside_services', [])):
            for name in service['config_names']:
                if sum(entry['name'] == name for entry in value['config']) > 1:
                    errors.add(('config', 'must not declare an outside-service name twice'))
                if name not in declarations:
                    errors.add((f'outside_services[{index}].config_names', 'each name must appear in config'))
                elif 'outsideServiceConfig' in schema.get('$defs', {}):
                    rule = {'$schema': schema['$schema'], '$defs': schema['$defs'],
                            '$ref': '#/$defs/outsideServiceConfig'}
                    for error in validator_type(rule, format_checker=formats).iter_errors(declarations[name]):
                        position = next(i for i, entry in enumerate(value['config']) if entry['name'] == name)
                        for parts, reason in error_fields(error, declarations[name], rule):
                            errors.add((field_path(['config', position, *parts]), reason))
    if errors:
        for name, reason in sorted(errors):
            print(f'{name}: {reason}')
        return 1
    if kind == 'handover':
        for parts in unknown_fields(value, schema):
            print(f'{field_path(parts)}: unknown optional field; ignored')
        print('valid: handover matches the vendored AI Build Kit schema; live behaviour is not checked')
    else:
        print(f'valid: {kind} structure; live behaviour is not checked')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kind', choices=SCHEMAS)
    parser.add_argument('file')
    args = parser.parse_args()
    try:
        return validate(args.kind, args.file)
    except ValueError as exc:
        print(str(exc))
        return 1


if __name__ == '__main__':
    sys.exit(main())
