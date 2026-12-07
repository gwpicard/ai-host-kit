"""Write a local host-record proposal after a tool-bound restore drill."""
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'host-fit/scripts'))
import host_fit


def write(draft, restore, output):
    value = host_fit.record_for_write(host_fit.rv.read_json(draft),
                                      host_fit.rv.read_json(restore) if restore else None)
    # Exclusive creation keeps an existing record for its own reviewed update flow.
    with output.open('x') as stream:
        stream.write(json.dumps(value, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--draft', required=True, type=Path)
    parser.add_argument('--restore-receipt', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        write(args.draft, args.restore_receipt, args.output)
    except (OSError, ValueError, TypeError, KeyError):
        sys.exit('Host record refused. A live address needs a passed restore drill for this tool and place; use a new output path.')
    print('Prepared the host record for review in a pull request.')


if __name__ == '__main__':
    main()
