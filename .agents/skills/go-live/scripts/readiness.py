"""Read local declarations before preparing a first release. No provider is contacted."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'host-fit' / 'scripts'))
import host_fit


def local_state(place):
    journal = place.with_name('place-progress.json')
    if not journal.exists():
        return 'no local journal'
    progress = host_fit.rv.read_json(journal)
    if not isinstance(progress, dict) or not isinstance(progress.get('choice_path'), str):
        return 'journal cannot be matched to the selected place'
    if Path(progress['choice_path']).resolve() != place.resolve():
        return 'journal belongs to a different place record'
    if progress.get('uncertain'):
        return 'journal records an uncertain operation'
    if progress.get('applied') is False and isinstance(progress.get('retired'), list):
        if any(isinstance(item, dict) and item.get('mode') == 'full' for item in progress['retired']):
            return 'journal records a full retirement and no current apply'
    if progress.get('applied') is True:
        return 'apply recorded locally; current provider state unverified'
    return 'no current apply recorded'


def inspect(handover_path, place_path):
    handover = host_fit.handover(handover_path)
    place = host_fit.read('place-record', place_path)
    host = host_fit.existing_host(place)
    recipe = host_fit.RECIPES / host if host in host_fit.HOSTS else None
    if recipe is not None and not recipe.is_dir():
        recipe = None
    rows = host_fit.fit(handover, recipe)
    counts = dict(sorted(Counter(row['status'] for row in rows).items()))
    return {
        'scope': 'local declarations only',
        'place_state': local_state(place_path),
        'infrastructure_in_record': bool(place.get('infrastructure')),
        'recipe_proof': 'complete in installed recipe' if recipe and not host_fit.proof_errors(recipe) else 'missing or incomplete',
        'declared_fit': counts,
        'process_roles': [name for name in ('migrate', 'web', 'worker') if handover['processes'].get(name)],
        'live_release': 'unavailable; deployment, protected configuration, restore proof and operator approval are pending',
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--handover', type=Path, default=Path('hosting/handover.json'))
    parser.add_argument('--place', type=Path, default=Path('hosting/place-record.json'))
    args = parser.parse_args()
    try:
        report = inspect(args.handover, args.place)
    except (ValueError, RecursionError, OSError):
        print('could not check: the handover, place, journal or installed contracts could not be read and validated')
        sys.exit(2)
    print(json.dumps(report, indent=2))
