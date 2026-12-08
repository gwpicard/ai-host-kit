"""Write a local host-record proposal after checking its recovery evidence or service gap."""
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'host-fit/scripts'))
import host_fit


def write(draft, restore, output, handover=None):
    reviews = host_fit.read_recovery_reviews(draft)
    value = host_fit.record_for_write(host_fit.rv.read_json(draft),
                                      host_fit.rv.read_json(restore) if restore else None,
                                      handover=host_fit.handover(handover) if handover else None,
                                      recovery_reviews=reviews)
    if output.exists() or host_fit.recovery_review_path(output).exists():
        raise ValueError('Use a new output and recovery review path.')
    host_fit.save_recovery_reviews(output, reviews)
    # Exclusive creation keeps an existing record for its own reviewed update flow.
    with output.open('x') as stream:
        stream.write(json.dumps(value, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--draft', required=True, type=Path)
    parser.add_argument('--restore-receipt', type=Path)
    parser.add_argument('--handover', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        write(args.draft, args.restore_receipt, args.output, args.handover)
    except host_fit.RecoveryReviewMismatch as exc:
        sys.exit('Host record refused. ' + str(exc))
    except (OSError, ValueError, TypeError, KeyError):
        sys.exit('Host record refused. A live address needs a passed restore drill or the handover and its accepted service recovery gap; use a new output path.')
    print('Prepared the host record for review in a pull request.')


if __name__ == '__main__':
    main()
