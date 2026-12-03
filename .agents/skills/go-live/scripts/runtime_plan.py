"""Read the prerequisites for a private web and worker deployment."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tarfile

sys.dont_write_bytecode = True
import migrate


def runtime_config(handover):
    processes = handover['processes']
    migrate.pg.require(handover['access'] == 'private'
                       and set(processes) == {'web', 'worker', 'migrate'}
                       and processes['web']['command'] == 'web'
                       and (processes['worker'] or {}).get('command') == 'worker'
                       and processes['migrate']['command'] == 'migrate'
                       and processes['migrate']['when'] == 'before-release',
                       'Select a private tool with the template web, worker and before-release migration.')
    names = set()
    declarations = []
    for entry in handover['config']:
        name = entry['name']
        migrate.pg.require(name not in names, 'A configuration name is declared more than once.')
        names.add(name)
        if entry['phase'] == 'runtime':
            declarations.append({key: entry[key] for key in ('name', 'kind', 'source')})
    return sorted(declarations, key=lambda row: row['name'])


def verified_target(args):
    tool, source = migrate.committed_inputs(args.repo, args.commit)
    config = runtime_config(tool)
    place, target, receipt_path = migrate.select_target(args, tool, source)
    receipt = migrate.pg.host_fit.rv.read_json(receipt_path)
    migrate.pg.require(receipt.get('state') == 'verified' and receipt.get('target') == target,
                       'A verified first migration for this exact source, image, database and place is required.')
    evidence = migrate.remote('check', place, target)
    return tool, config, place, target, evidence


def inspect(args):
    tool, config, place, target, evidence = verified_target(args)
    return {
        'scope': 'first deployment preparation',
        'tool': tool['tool']['name'],
        'place': place['place']['name'],
        'server': target['server'],
        'commit': args.commit,
        'image_id': target['image'],
        'database_uuid': target['uuid'],
        'migration_check': evidence,
        'web': {'command': 'web', 'container_port': tool['processes']['web']['port']},
        'worker': {'command': 'worker'},
        'migration_only_config': [row for row in config if row['name'] == 'MIGRATION_DATABASE_URL'],
        'runtime_config_declarations': [row for row in config if row['name'] != 'MIGRATION_DATABASE_URL'],
        'pending': ['role-specific protected configuration', 'web and worker start', 'live health check'],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', required=True, type=Path)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--image-id', required=True)
    parser.add_argument('--place', type=Path, default=Path('hosting/place-record.json'))
    parser.add_argument('--database-receipt', type=Path)
    parser.add_argument('--secrets', type=Path)
    args = parser.parse_args()
    print(json.dumps(inspect(args), indent=2))


if __name__ == '__main__':
    try:
        main()
    except (migrate.pg.Refused, migrate.build_image.BuildRefused, migrate.pg.gate.GateRefused) as exc:
        sys.exit(str(exc))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OSError,
            tarfile.TarError, subprocess.SubprocessError):
        sys.exit('Could not read the committed source, migration receipt or selected deployment target.')
