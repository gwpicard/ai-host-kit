"""Save one S3 credential pair through hidden foreground prompts."""
import argparse
import os
from pathlib import Path
import re
import secrets
import stat
import sys

sys.dont_write_bytecode = True
import approval_gate as gate


def save(path, values):
    path = Path(path).expanduser().absolute()
    real = path.parent.resolve(strict=True) / path.name
    directory = os.open(real.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = '.host-kit-key-' + secrets.token_hex(16)
    created = False
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022:
            raise gate.InputRefused('Choose a credential directory you own that other users cannot write to.')
        gate.secrets_directory_safe(directory, real)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=directory)
        created = True
        with os.fdopen(descriptor, 'w') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write('AWS_ACCESS_KEY_ID=' + values[0] + '\nAWS_SECRET_ACCESS_KEY=' + values[1] + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        gate.secrets_directory_safe(directory, real)
        os.link(temporary, real.name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        os.fsync(directory)
    finally:
        if created:
            os.unlink(temporary, dir_fd=directory)
        os.close(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        if os.path.lexists(args.output.expanduser()):
            raise gate.InputRefused('The credential file already exists. Inspect it before changing it.')
        print('Paste each key separately and press Return. Input stays hidden. A confirmation follows each value.', flush=True)
        with gate.terminal() as terminal:
            pair = (gate.typed(terminal, 'Access key (hidden): '),
                    gate.typed(terminal, 'Secret key (hidden): '))
        if pair[0] == pair[1] or not all(re.fullmatch(r'[A-Za-z0-9/+=_-]{8,256}', value) for value in pair):
            raise gate.InputRefused('The S3 key pair was incomplete or invalid. No credential file was saved.')
        save(args.output, pair)
        print('S3 credential file saved with owner-only permissions.')
        return 0
    except (gate.GateRefused, FileExistsError, OSError, KeyboardInterrupt) as error:
        message = str(error) if isinstance(error, gate.GateRefused) else 'The key could not be saved. Check the directory and existing file before retrying.'
        print(message, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
