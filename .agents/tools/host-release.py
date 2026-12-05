#!/usr/bin/env python3
"""Prepare, verify and promote Host releases without stamping development main.

Adapted from AI Build Kit's release workflow boundaries; see docs/SOURCES.md.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tarfile
import tempfile

import kit

ROOT = Path(__file__).resolve().parents[2]
REPOSITORY = 'gwpicard/ai-host-kit'
STABLE_VERSION = re.compile(r'v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')
COMMIT = re.compile(r'[0-9a-f]{40}')
MAINTAINER_IDENTITY = {'GIT_AUTHOR_NAME': 'Guillaume Picard', 'GIT_AUTHOR_EMAIL': 'gwpicard@gmail.com',
                       'GIT_COMMITTER_NAME': 'Guillaume Picard', 'GIT_COMMITTER_EMAIL': 'gwpicard@gmail.com'}


def require(value, message):
    if not value:
        raise ValueError(message)


def command(args, cwd=None, data=None):
    return subprocess.check_output([str(x) for x in args], cwd=cwd or ROOT, input=data)


def git(*args, data=None):
    return command(['git', *args], data=data).decode().strip()


def gh(*args, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    return command(['gh', *args], data=data)


def api(path, payload=None):
    args = ['api', 'repos/' + REPOSITORY + '/' + path]
    if payload is not None:
        args += ['--method', 'PATCH', '--input', '-']
    return json.loads(gh(*args, payload=payload))


def allowed_repository():
    require(os.environ.get('GITHUB_REPOSITORY', REPOSITORY) == REPOSITORY,
            'This release tool only writes AI Host Kit.')
    remote = git('remote', 'get-url', 'origin')
    require(remote in ('https://github.com/' + REPOSITORY,
                       'https://github.com/' + REPOSITORY + '.git',
                       'git@github.com:' + REPOSITORY + '.git'), 'Unexpected origin repository.')


def version(value):
    require(STABLE_VERSION.fullmatch(value), 'Published versions must be stable vMAJOR.MINOR.PATCH values.')
    return value


def maintainer_identity():
    require(all(os.environ.get(key) == value for key, value in MAINTAINER_IDENTITY.items()),
            'Set the explicit maintainer author and committer identity; guessed Git identity is not accepted.')


def remote_tag(tag, expected=None):
    version(tag)
    commit = api('commits/' + tag).get('sha')
    require(isinstance(commit, str) and COMMIT.fullmatch(commit)
            and (expected is None or commit == expected), 'The current remote tag differs from the verified release commit.')
    return commit


def refresh_refs(tag, expected):
    # A non-forcing fetch rejects a retargeted local tag rather than hiding it.
    command(['git', 'fetch', '--no-tags', 'origin',
             'refs/heads/main:refs/remotes/origin/main',
             'refs/heads/stable:refs/remotes/origin/stable',
             'refs/tags/' + tag + ':refs/tags/' + tag])
    require(git('rev-parse', tag + '^{commit}') == expected, 'The fetched tag changed after the remote read.')


def preparation_refs():
    """Read the actual release inputs without relying on cached tracking refs."""
    refs = {}
    rows = command(['git', 'ls-remote', '--refs', 'origin',
                    'refs/heads/main', 'refs/heads/stable', 'refs/tags/*']).decode().splitlines()
    for row in rows:
        parts = row.split('\t')
        require(len(parts) == 2 and COMMIT.fullmatch(parts[0])
                and (parts[1] in ('refs/heads/main', 'refs/heads/stable')
                     or parts[1].startswith('refs/tags/')) and parts[1] not in refs,
                'The remote release refs could not be read unambiguously.')
        refs[parts[1]] = parts[0]
    require('refs/heads/main' in refs, 'The actual remote main ref is unavailable.')
    return refs


def check_preparation_refs(expected):
    require(preparation_refs() == expected,
            'Remote main, stable or tags changed during preparation; inspect before using a new version.')
    require(not git('status', '--porcelain') and git('rev-parse', 'HEAD') == expected['refs/heads/main'],
            'Prepare only clean, current reviewed remote main.')
    if 'refs/heads/stable' not in expected:
        require(not git('for-each-ref', '--format=%(objectname)', 'refs/remotes/origin/stable'),
                'Cached stable exists but actual remote stable is absent; inspect before preparation.')
    for ref, commit in expected.items():
        local = ref.replace('refs/heads/', 'refs/remotes/origin/', 1) if ref.startswith('refs/heads/') else ref
        require(git('rev-parse', '--verify', local) == commit,
                'A fetched release ref differs from the actual remote ref.')


def refresh_preparation_refs():
    expected = preparation_refs()
    # No force refspecs: an existing tag cannot be silently replaced. All tags
    # matter to native version selection, including an unpublished held tag.
    selected = ['refs/heads/main:refs/remotes/origin/main']
    if 'refs/heads/stable' in expected:
        selected.append('refs/heads/stable:refs/remotes/origin/stable')
    command(['git', 'fetch', '--atomic', '--no-tags', 'origin', *selected, 'refs/tags/*:refs/tags/*'])
    check_preparation_refs(expected)
    return expected


def identity(tag, expected=None):
    """Prove this tag is exactly native stamping of reviewed main source."""
    version(tag)
    require(git('cat-file', '-t', 'refs/tags/' + tag) == 'tag', 'The release tag must be annotated.')
    commit = git('rev-parse', tag + '^{commit}')
    require(COMMIT.fullmatch(commit) and (expected is None or expected == commit), 'Released tag was retargeted.')
    parents = git('show', '-s', '--format=%P', commit).split()
    require(len(parents) in (1, 2), 'A Host release needs its reviewed source parent and optional prior stable parent.')
    source = parents[0]
    subprocess.run(['git', 'merge-base', '--is-ancestor', source, 'origin/main'], cwd=ROOT, check=True)
    stable = git('rev-parse', 'origin/stable^{commit}')
    if len(parents) == 2:
        require(stable in (parents[1], commit), 'The release does not retain the current prior stable parent.')
        previous = command(['git', 'show', parents[1] + ':.ai-host-kit-version']).decode().strip()
        version(previous)
        require(kit.version_key(tag[1:]) > kit.version_key(previous[1:]), 'The prior stable parent has a newer or equal version.')
    elif stable != commit:
        subprocess.run(['git', 'merge-base', '--is-ancestor', stable, source], cwd=ROOT, check=True)
    read = lambda name: command(['git', 'show', source + ':' + name]).decode()
    stamped = kit.stamp_versions(read, tag[1:])
    with tempfile.TemporaryDirectory(prefix='host-release-index-') as scratch:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(scratch) / 'index'))
        def indexed(*args, data=None):
            return subprocess.check_output(['git', *args], cwd=ROOT, env=env, input=data).decode().strip()
        indexed('read-tree', source)
        for name, text in stamped.items():
            mode = git('ls-tree', source, '--', name).split()[0]
            blob = indexed('hash-object', '-w', '--stdin', data=text.encode())
            indexed('update-index', '--cacheinfo', mode + ',' + blob + ',' + name)
        tree = indexed('write-tree')
    require(git('rev-parse', commit + '^{tree}') == tree, 'Release tree differs from native stamping of reviewed source.')
    markers = kit.read_versions(lambda name: command(['git', 'show', commit + ':' + name]).decode())
    require(set(markers.values()) == {tag[1:]}, 'Release version markers disagree.')
    return dict(schema=1, repository=REPOSITORY, version=tag, source_commit=source,
                release_commit=commit, source_tree=git('rev-parse', source + '^{tree}'),
                release_tree=tree, prior_stable_parent=parents[1] if len(parents) == 2 else None)


def release_metadata(tag, expected, event=None):
    row = api('releases/tags/' + tag)
    require(row.get('tag_name') == tag and row.get('draft') is False
            and row.get('prerelease') is False and row.get('published_at'), 'The release is not published stable.')
    require(row.get('target_commitish') == expected, 'The published draft target differs from the verified release commit.')
    limits = {'ai-host-kit-' + tag + '.tar.gz': 64 * 1024 * 1024,
              'ai-host-kit-' + tag + '.tar.gz.sha256': 256,
              'ai-host-kit-' + tag + '.provenance.json': 16 * 1024}
    assets = row.get('assets', [])
    for name, limit in limits.items():
        selected = [asset for asset in assets if asset.get('name') == name]
        require(len(selected) == 1 and selected[0].get('state') == 'uploaded'
                and isinstance(selected[0].get('size'), int) and 0 < selected[0]['size'] <= limit,
                'A required release asset is absent, incomplete or oversized.')
    if event is not None:
        original = event.get('release', {})
        require(event.get('repository', {}).get('full_name') == REPOSITORY
                and original.get('id') == row.get('id') and original.get('tag_name') == tag
                and original.get('target_commitish') == expected,
                'The publication event and current release differ.')
    return row


def package(commit, destination):
    """Validate and package a private detached checkout; never alter main."""
    with tempfile.TemporaryDirectory(prefix='host-release-source-') as scratch:
        checkout = Path(scratch) / 'source'
        command(['git', 'worktree', 'add', '--quiet', '--detach', checkout, commit])
        try:
            command(['sh', '.agents/tools/validate-kit.sh'], cwd=checkout)
            command([sys.executable, '-B', '.agents/tools/kit.py', 'build-release',
                     (checkout / '.ai-host-kit-version').read_text().strip(), destination], cwd=checkout)
        finally:
            command(['git', 'worktree', 'remove', '--force', checkout])


def files(folder):
    result = {}
    for path in folder.rglob('*'):
        require(not path.is_symlink(), 'Release payload must not contain links.')
        if path.is_file():
            result[path.relative_to(folder).as_posix()] = (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
    return result


def archive_matches(archive, folder):
    """Compare untrusted archive paths, bytes and modes without extracting it."""
    expected = files(folder)
    seen = set()
    require(archive.stat().st_size <= 64 * 1024 * 1024, 'Release archive exceeds its size bound.')
    with tarfile.open(archive, 'r:gz') as stream:
        total = 0
        for member in stream:
            raw = member.name
            name = raw[2:] if raw.startswith('./') else raw
            require(not PurePosixPath(name).is_absolute() and '..' not in PurePosixPath(name).parts
                    and '\\' not in name, 'Unsafe release archive path.')
            require(member.isfile() and name in expected and name not in seen, 'Unexpected, duplicate or linked archive member.')
            seen.add(name)
            data, mode = expected[name]
            total += member.size
            require(member.size == len(data) and total <= 128 * 1024 * 1024, 'Release archive size differs.')
            require(stream.extractfile(member).read() == data and member.mode == mode, 'Archive bytes or executable modes differ.')
    require(seen == set(expected), 'Release archive omits allowlisted files.')


def prepare(tag, output):
    allowed_repository()
    version(tag)
    maintainer_identity()
    require(not output.exists() and output.parent.is_dir(), 'Use a new asset folder outside the source.')
    require(ROOT != output and ROOT not in output.parents, 'Assets must be outside the maintainer source.')
    refs = refresh_preparation_refs()
    notes = ROOT / 'docs/release-notes' / (tag + '.md')
    require(notes.is_file() and not notes.is_symlink() and notes.read_text().strip(), 'Reviewed versioned release notes are required.')
    require(git('ls-files', '--', str(notes.relative_to(ROOT))) == str(notes.relative_to(ROOT)), 'Release notes must be tracked.')
    command([sys.executable, '-B', '.agents/tools/check-release-categories.py'])
    command([sys.executable, '-B', '.agents/tools/kit.py', 'prepare-stable', tag])
    provenance = identity(tag)
    tag_object = git('rev-parse', 'refs/tags/' + tag)
    output.mkdir()
    payload = output / 'payload'
    package(provenance['release_commit'], payload)
    archive = output / ('ai-host-kit-' + tag + '.tar.gz')
    with tarfile.open(archive, 'w:gz') as stream:
        for name in sorted(files(payload)):
            stream.add(payload / name, arcname=name, recursive=False)
    archive_matches(archive, payload)
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    checksum = output / (archive.name + '.sha256')
    checksum.write_text(sha + '  ' + archive.name + '\n')
    provenance.update(archive=archive.name, archive_sha256=sha)
    receipt = output / ('ai-host-kit-' + tag + '.provenance.json')
    receipt.write_text(json.dumps(provenance, indent=2) + '\n')
    check_preparation_refs(refs)
    require(git('rev-parse', 'refs/tags/' + tag) == tag_object, 'The prepared local tag changed.')
    # This uploads only the new annotated tag. Preparation never updates stable.
    command(['git', 'push', 'origin', 'refs/tags/' + tag])
    check_preparation_refs(dict(refs, **{'refs/tags/' + tag: tag_object}))
    gh('release', 'create', tag, '--repo', REPOSITORY, '--verify-tag', '--draft',
       '--target', provenance['release_commit'], '--title', 'AI Host Kit ' + tag,
       '--notes-file', notes, archive, checksum, receipt)
    print('Prepared draft ' + tag + '. Review its notes and three assets before publishing. Stable was not changed.')


def verify(tag, event=None, expected=None):
    allowed_repository()
    current_tag = remote_tag(tag, expected)
    refresh_refs(tag, current_tag)
    provenance = identity(tag, current_tag)
    metadata = release_metadata(tag, current_tag, event)
    with tempfile.TemporaryDirectory(prefix='host-release-verify-') as scratch:
        folder = Path(scratch)
        payload = folder / 'payload'
        package(provenance['release_commit'], payload)
        names = ['ai-host-kit-' + tag + suffix for suffix in ['.tar.gz', '.tar.gz.sha256', '.provenance.json']]
        for name in names:
            gh('release', 'download', tag, '--repo', REPOSITORY, '--pattern', name, '--dir', folder)
        archive, checksum, receipt = [folder / name for name in names]
        sha = hashlib.sha256(archive.read_bytes()).hexdigest()
        require(checksum.read_text() == sha + '  ' + archive.name + '\n', 'Published checksum differs from archive.')
        provenance.update(archive=archive.name, archive_sha256=sha)
        require(json.loads(receipt.read_text()) == provenance, 'Published release provenance differs from reviewed source.')
        archive_matches(archive, payload)
    # Bound the successful read to the still-current remote tag and asset identities.
    remote_tag(tag, current_tag)
    after = release_metadata(tag, current_tag, event)
    def assets(row):
        return sorted((item.get('name'), item.get('id'), item.get('size'), item.get('digest'), item.get('updated_at'))
                      for item in row['assets'])
    require(assets(after) == assets(metadata), 'Release assets changed during verification; inspect before retrying.')
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
            stream.write('commit=' + provenance['release_commit'] + '\n')
    print('Verified published archive, modes and native stamped-source provenance for ' + tag + '.')
    return provenance['release_commit']


def promote(tag, expected):
    allowed_repository()
    require(COMMIT.fullmatch(expected), 'Supply the exact verified commit.')
    # The earlier job is necessary, but its downloads must not be a stale write permit.
    require(verify(tag, expected=expected) == expected, 'Fresh publication verification differs from the earlier verified commit.')
    current = api('git/ref/heads/stable')['object']['sha']
    if current == expected:
        print('Stable already names this verified release.')
        return
    require(COMMIT.fullmatch(current), 'Stable identity is unavailable.')
    subprocess.run(['git', 'merge-base', '--is-ancestor', current, expected], cwd=ROOT, check=True)
    previous = command(['git', 'show', current + ':.ai-host-kit-version']).decode().strip()
    version(previous)
    require(kit.version_key(tag[1:]) > kit.version_key(previous[1:]), 'Stable promotion must increase the released version.')
    api('git/refs/heads/stable', dict(sha=expected, force=False))
    require(api('git/ref/heads/stable')['object']['sha'] == expected, 'Stable update result is uncertain; inspect it before any retry.')
    print('Stable now names the verified published ' + tag + '.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('prepare')
    p.add_argument('version')
    p.add_argument('output', type=Path)
    p = commands.add_parser('verify')
    p.add_argument('version')
    p.add_argument('--event', type=Path)
    p = commands.add_parser('promote')
    p.add_argument('version')
    p.add_argument('commit')
    args = parser.parse_args()
    if args.command == 'prepare':
        prepare(args.version, args.output.resolve())
    elif args.command == 'verify':
        verify(args.version, json.loads(args.event.read_text()) if args.event else None)
    else:
        promote(args.version, args.commit)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print('Release stopped: ' + str(error), file=sys.stderr)
        sys.exit(1)
