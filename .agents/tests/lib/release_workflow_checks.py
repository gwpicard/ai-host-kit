"""Offline release contracts with real Git stamping and synthetic GitHub replies."""
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / '.agents/tools'))
SPEC = importlib.util.spec_from_file_location('host_release', ROOT / '.agents/tools/host-release.py')
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='host-release-offline-')
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)
        self.payload = self.work / 'payload'
        self.payload.mkdir()
        (self.payload / 'entry.sh').write_bytes(b'#!/bin/sh\nexit 0\n')
        (self.payload / 'entry.sh').chmod(0o755)
        self.commit = 'a' * 40
        self.metadata = dict(id=17, tag_name='v1.0.1', draft=False, prerelease=False,
                             published_at='synthetic', target_commitish=self.commit)
        self.metadata['assets'] = [dict(name='ai-host-kit-v1.0.1' + suffix, state='uploaded', size=100)
                                   for suffix in ['.tar.gz', '.tar.gz.sha256', '.provenance.json']]
        self.event = dict(repository=dict(full_name=M.REPOSITORY), release=copy.deepcopy(self.metadata))

    def archive(self, name='entry.sh', data=b'#!/bin/sh\nexit 0\n', mode=0o755, kind=tarfile.REGTYPE, duplicate=False):
        path = self.work / 'archive.tar.gz'
        with tarfile.open(path, 'w:gz') as stream:
            row = tarfile.TarInfo(name)
            row.mode = mode
            row.type = kind
            row.size = len(data) if kind == tarfile.REGTYPE else 0
            for _ in range(2 if duplicate else 1): stream.addfile(row, io.BytesIO(data) if row.size else None)
        return path

    def test_exact_archive_accepts(self):
        M.archive_matches(self.archive(), self.payload)

    def test_wrong_bytes_or_modes_refuse(self):
        for kwargs in [dict(data=b'changed'), dict(mode=0o644)]:
            with self.assertRaises(ValueError): M.archive_matches(self.archive(**kwargs), self.payload)

    def test_path_traversal_absolute_or_extra_refuse(self):
        for name in ['../entry.sh', '/entry.sh', 'other.sh', 'bad\\entry.sh']:
            with self.assertRaises(ValueError): M.archive_matches(self.archive(name=name), self.payload)

    def test_duplicate_and_link_refuse(self):
        for kwargs in [dict(duplicate=True), dict(kind=tarfile.SYMTYPE), dict(kind=tarfile.LNKTYPE),
                       dict(name='.', kind=tarfile.DIRTYPE, mode=0)]:
            with self.assertRaises(ValueError): M.archive_matches(self.archive(**kwargs), self.payload)

    def test_missing_file_refuses(self):
        path = self.work / 'empty.tar.gz'
        with tarfile.open(path, 'w:gz'): pass
        with self.assertRaises(ValueError): M.archive_matches(path, self.payload)

    def test_stable_published_event_accepts(self):
        with patch.object(M, 'api', return_value=self.metadata):
            M.release_metadata('v1.0.1', self.commit, self.event)

    def test_draft_prerelease_unpublished_or_wrong_target_refuses(self):
        for key, value in [('draft', True), ('prerelease', True), ('published_at', None),
                           ('tag_name', 'v1.0.2'), ('target_commitish', 'main')]:
            row = dict(self.metadata, **{key: value})
            with patch.object(M, 'api', return_value=row):
                with self.assertRaises(ValueError): M.release_metadata('v1.0.1', self.commit, self.event)

    def test_event_retarget_or_foreign_repository_refuses(self):
        for where, key, value in [('release', 'id', 18), ('release', 'target_commitish', 'b' * 40),
                                  ('repository', 'full_name', 'example/other')]:
            event = copy.deepcopy(self.event)
            event[where][key] = value
            with patch.object(M, 'api', return_value=self.metadata):
                with self.assertRaises(ValueError): M.release_metadata('v1.0.1', self.commit, event)

    def test_missing_duplicate_or_oversized_asset_refuses_before_download(self):
        for kind in ['missing', 'duplicate', 'oversized']:
            row = copy.deepcopy(self.metadata)
            if kind == 'missing': row['assets'].pop()
            elif kind == 'duplicate': row['assets'].append(row['assets'][0])
            else: row['assets'][0]['size'] = 65 * 1024 * 1024
            with patch.object(M, 'api', return_value=row):
                with self.assertRaises(ValueError): M.release_metadata('v1.0.1', self.commit, self.event)

    def test_prerelease_and_command_shaped_versions_refuse(self):
        for version in ['v1.0.1-rc.1', 'v01.0.1', '1.0.1', 'v1.0.1;anything']:
            with self.assertRaises(ValueError): M.version(version)

    def test_fork_cannot_write(self):
        with patch.dict(os.environ, GITHUB_REPOSITORY='example/other'):
            with patch.object(M, 'git', side_effect=AssertionError('no read or write required')):
                with self.assertRaises(ValueError): M.allowed_repository()

    def test_exact_actions_checkout_origin_and_existing_forms_accept(self):
        with patch.dict(os.environ, GITHUB_REPOSITORY=M.REPOSITORY):
            for url in ['https://github.com/' + M.REPOSITORY,
                        'https://github.com/' + M.REPOSITORY + '.git',
                        'git@github.com:' + M.REPOSITORY + '.git']:
                with patch.object(M, 'git', return_value=url): M.allowed_repository()
            for url in ['https://github.com/' + M.REPOSITORY + '-other',
                        'https://github.com/example/ai-host-kit',
                        'https://github.com/' + M.REPOSITORY + '?ref=main',
                        'http://github.com/' + M.REPOSITORY,
                        'https://user@github.com/' + M.REPOSITORY]:
                with patch.object(M, 'git', return_value=url):
                    with self.assertRaises(ValueError): M.allowed_repository()

    def test_explicit_maintainer_identity_required(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError): M.maintainer_identity()
        with patch.dict(os.environ, M.MAINTAINER_IDENTITY, clear=True):
            M.maintainer_identity()
        with patch.dict(os.environ, dict(M.MAINTAINER_IDENTITY, GIT_AUTHOR_EMAIL='unknown@example.invalid'), clear=True):
            with self.assertRaises(ValueError): M.maintainer_identity()

    def promotion(self, previous='v1.0.0', ancestry=True, current=None):
        calls = []
        before = current or 'b' * 40
        def api(path, payload=None):
            calls.append((path, payload))
            return dict(object=dict(sha=before if len(calls) == 1 else self.commit))
        def ancestry_check(*args, **kwargs):
            if not ancestry: raise subprocess.CalledProcessError(1, args[0])
        with patch.object(M, 'allowed_repository'), patch.object(M, 'verify', return_value=self.commit), \
             patch.object(M, 'api', side_effect=api), patch.object(M, 'command', return_value=(previous+'\n').encode()), \
             patch.object(M.subprocess, 'run', side_effect=ancestry_check):
            M.promote('v1.0.1', self.commit)
        return calls

    def test_only_stable_patch_is_nonforcing(self):
        calls = self.promotion()
        self.assertEqual(calls, [('git/ref/heads/stable', None),
                                ('git/refs/heads/stable', dict(sha=self.commit, force=False)),
                                ('git/ref/heads/stable', None)])

    def test_equal_or_newer_version_cannot_promote(self):
        for previous in ['v1.0.1', 'v1.0.2', 'v2.0.0']:
            with self.assertRaises(ValueError): self.promotion(previous)

    def test_non_fast_forward_refuses(self):
        with self.assertRaises(subprocess.CalledProcessError): self.promotion(ancestry=False)

    def test_existing_exact_stable_is_noop(self):
        self.assertEqual(self.promotion(current=self.commit), [('git/ref/heads/stable', None)])

    def test_promotion_rechecks_current_remote_tag_and_downloaded_assets(self):
        archive = self.archive()
        server = self.work / 'server'
        server.mkdir()
        name = 'ai-host-kit-v1.0.1.tar.gz'
        provenance = dict(schema=1, release_commit=self.commit, source_commit='c' * 40)
        current_tag = [self.commit]
        calls = []
        def publish(data, override=None):
            (server / name).write_bytes(data)
            sha = hashlib.sha256(data).hexdigest()
            (server / (name + '.sha256')).write_text(sha + '  ' + name + '\n')
            row = dict(provenance, archive=name, archive_sha256=sha)
            if override: row.update(override)
            (server / 'ai-host-kit-v1.0.1.provenance.json').write_text(json.dumps(row))
        publish(archive.read_bytes())
        def api(path, payload=None):
            calls.append((path, payload))
            if path == 'commits/v1.0.1': return dict(sha=current_tag[0])
            if path == 'releases/tags/v1.0.1': return copy.deepcopy(self.metadata)
            if path == 'git/ref/heads/stable':
                patched = any(p == 'git/refs/heads/stable' for p, _ in calls)
                return dict(object=dict(sha=self.commit if patched else 'b' * 40))
            if path == 'git/refs/heads/stable': return {}
            raise AssertionError('unexpected API route')
        def download(*args, **kwargs):
            self.assertEqual(args[:2], ('release', 'download'))
            source = server / args[args.index('--pattern') + 1]
            destination = Path(args[args.index('--dir') + 1]) / source.name
            shutil.copyfile(source, destination)
        def package(commit, destination):
            self.assertEqual(commit, self.commit)
            shutil.copytree(self.payload, destination)
        with patch.object(M, 'allowed_repository'), patch.object(M, 'refresh_refs'), \
             patch.object(M, 'identity', return_value=provenance), patch.object(M, 'api', side_effect=api), \
             patch.object(M, 'gh', side_effect=download), patch.object(M, 'package', side_effect=package), \
             patch.object(M, 'command', return_value=b'v1.0.0\n'), patch.object(M.subprocess, 'run'):
            self.assertEqual(M.verify('v1.0.1'), self.commit)
            calls.clear()
            current_tag[0] = 'd' * 40
            with self.assertRaises(ValueError): M.promote('v1.0.1', self.commit)
            self.assertFalse(any(payload is not None for _, payload in calls))
            current_tag[0] = self.commit
            calls.clear()
            publish(archive.read_bytes(), dict(source_commit='e' * 40))
            with self.assertRaises(ValueError): M.promote('v1.0.1', self.commit)
            self.assertFalse(any(payload is not None for _, payload in calls))
            calls.clear()
            # Even consistent replacement checksum/provenance cannot permit changed modes.
            changed = self.archive(mode=0o644).read_bytes()
            publish(changed)
            with self.assertRaises(ValueError): M.promote('v1.0.1', self.commit)
            self.assertFalse(any(payload is not None for _, payload in calls))
            calls.clear()
            publish(self.archive().read_bytes())
            M.promote('v1.0.1', self.commit)
            writes = [(path, payload) for path, payload in calls if payload is not None]
            self.assertEqual(writes, [('git/refs/heads/stable', dict(sha=self.commit, force=False))])

    def test_fetch_is_nonforcing_and_binds_expected_tag(self):
        with patch.object(M, 'command') as command, patch.object(M, 'git', return_value=self.commit):
            M.refresh_refs('v1.0.1', self.commit)
            arguments = command.call_args.args[0]
            self.assertEqual(arguments[:4], ['git', 'fetch', '--no-tags', 'origin'])
            self.assertTrue(all(not str(value).startswith('+') for value in arguments))
            self.assertIn('refs/heads/main:refs/remotes/origin/main', arguments)
            self.assertIn('refs/heads/stable:refs/remotes/origin/stable', arguments)
        with patch.object(M, 'command'), patch.object(M, 'git', return_value='b' * 40):
            with self.assertRaises(ValueError): M.refresh_refs('v1.0.1', self.commit)

    def preparation_fixture(self):
        """Keep the checkout stale while a disposable bare remote advances."""
        remote, seed, clone = [self.work / name for name in ('prepare.git', 'seed', 'clone')]
        seed.mkdir()
        environment = dict(os.environ, **M.MAINTAINER_IDENTITY)
        environment.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                           PYTHONDONTWRITEBYTECODE='1')
        def git(folder, *args):
            return subprocess.check_output(['git', *args], cwd=folder, env=environment,
                                           stderr=subprocess.DEVNULL).decode().strip()
        git(self.work, 'init', '-q', '--bare', '-b', 'main', str(remote))
        git(seed, 'init', '-q', '-b', 'main')
        for name in [*M.kit.VERSION_FILES, 'README.md', 'docs/PHILOSOPHY.md',
                     'docs/PROMISES.md', 'docs/COMPATIBILITY.md', '.agents/tools/kit.py']:
            target = seed / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((ROOT / name).read_bytes())
        notes = seed / 'docs/release-notes'
        notes.mkdir()
        for tag in ('v1.1.0', 'v1.1.1'):
            (notes / (tag + '.md')).write_text('Synthetic reviewed release notes.\n')
        git(seed, 'add', '-A'); git(seed, 'commit', '-qm', 'Synthetic reviewed main')
        main = git(seed, 'rev-parse', 'HEAD')
        git(seed, 'remote', 'add', 'origin', str(remote))
        git(seed, 'update-ref', 'refs/remotes/origin/main', main)
        def stamp(tag):
            subprocess.check_output([sys.executable, '-B', '.agents/tools/kit.py', 'prepare-stable', tag],
                                    cwd=seed, env=environment, stderr=subprocess.DEVNULL)
            return git(seed, 'rev-parse', tag + '^{commit}')
        first = stamp('v1.0.0')
        git(seed, 'push', '-q', 'origin', 'main', first + ':refs/heads/stable', 'refs/tags/v1.0.0')
        git(self.work, 'clone', '-q', str(remote), str(clone))
        git(clone, 'update-ref', 'refs/remotes/origin/stable', first)
        git(seed, 'update-ref', 'refs/remotes/origin/stable', first)
        current = stamp('v1.0.1')
        git(seed, 'push', '-q', 'origin', current + ':refs/heads/stable', 'refs/tags/v1.0.1')
        git(seed, 'update-ref', 'refs/remotes/origin/stable', current)
        stamp('v1.1.0')
        git(seed, 'push', '-q', 'origin', 'refs/tags/v1.1.0')
        return dict(remote=remote, seed=seed, clone=clone, git=git, main=main,
                    first=first, current=current, environment=environment)

    def prepare_with_fixture(self, fixture, tag='v1.1.1', after_package=None, after_push=None):
        calls = []
        original_command = M.command
        def command(args, cwd=None, data=None):
            calls.append([str(value) for value in args])
            if str(args[-1]) == '.agents/tools/check-release-categories.py': return b''
            result = original_command(args, cwd=cwd, data=data)
            if args[:3] == ['git', 'push', 'origin'] and after_push: after_push()
            return result
        def package(commit, destination):
            shutil.copytree(self.payload, destination)
            if after_package: after_package()
        with patch.object(M, 'ROOT', fixture['clone']), patch.object(M, 'allowed_repository'), \
             patch.dict(os.environ, fixture['environment'], clear=True), \
             patch.object(M, 'command', side_effect=command), patch.object(M, 'package', side_effect=package), \
             patch.object(M, 'gh') as gh:
            try:
                M.prepare(tag, self.work / 'assets')
            finally:
                fixture['calls'], fixture['gh_calls'] = calls, list(gh.call_args_list)

    def test_prepare_refreshes_stale_stable_and_all_remote_tags(self):
        f = self.preparation_fixture()
        self.assertEqual(f['git'](f['clone'], 'rev-parse', 'origin/stable'), f['first'])
        self.assertNotIn('v1.1.0', f['git'](f['clone'], 'tag', '--list').split())
        self.prepare_with_fixture(f)
        provenance = json.loads((self.work / 'assets/ai-host-kit-v1.1.1.provenance.json').read_text())
        self.assertEqual(provenance['source_commit'], f['main'])
        self.assertEqual(provenance['prior_stable_parent'], f['current'])
        self.assertEqual(f['git'](f['remote'], 'rev-parse', 'stable'), f['current'])
        self.assertEqual(f['git'](f['remote'], 'rev-parse', 'v1.1.1^{commit}'), provenance['release_commit'])
        fetch = next(call for call in f['calls'] if call[:2] == ['git', 'fetch'])
        self.assertIn('refs/tags/*:refs/tags/*', fetch)
        self.assertTrue(all(not value.startswith('+') and value != '--force' for value in fetch))
        self.assertEqual(len(f['gh_calls']), 1)

    def test_prepare_remote_held_version_refuses_before_new_tag_or_push(self):
        f = self.preparation_fixture()
        with self.assertRaises(subprocess.CalledProcessError): self.prepare_with_fixture(f, tag='v1.1.0')
        self.assertFalse(any(call[:2] == ['git', 'push'] for call in f['calls']))
        self.assertEqual(f['gh_calls'], [])
        self.assertFalse((self.work / 'assets').exists())

    def test_prepare_fresh_main_drift_refuses_before_new_local_tag(self):
        f = self.preparation_fixture()
        (f['seed'] / 'new-reviewed-file').write_text('New reviewed main.\n')
        f['git'](f['seed'], 'add', '-A'); f['git'](f['seed'], 'commit', '-qm', 'Advance synthetic main')
        f['git'](f['seed'], 'push', '-q', 'origin', 'main')
        with self.assertRaisesRegex(ValueError, 'current reviewed remote main'): self.prepare_with_fixture(f)
        self.assertEqual(f['git'](f['clone'], 'tag', '--list', 'v1.1.1'), '')
        self.assertFalse(any(call[:2] == ['git', 'push'] for call in f['calls']))
        self.assertEqual(f['gh_calls'], [])

    def test_prepare_stable_main_or_tag_race_after_package_refuses_tag_push(self):
        for ref in ('stable', 'main', 'tag'):
            with self.subTest(ref=ref):
                work = self.work
                self.work = work / ref; self.work.mkdir()
                try:
                    f = self.preparation_fixture()
                    def race():
                        if ref == 'tag':
                            f['git'](f['remote'], 'tag', 'v1.1.2', f['main'])
                            return
                        parent = f['git'](f['remote'], 'rev-parse', ref)
                        tree = f['git'](f['remote'], 'rev-parse', parent + '^{tree}')
                        changed = f['git'](f['remote'], 'commit-tree', tree, '-p', parent, '-m', 'Synthetic racing ref')
                        f['git'](f['remote'], 'update-ref', 'refs/heads/' + ref, changed)
                    with self.assertRaisesRegex(ValueError, 'changed during preparation'):
                        self.prepare_with_fixture(f, after_package=race)
                    self.assertFalse(any(call[:2] == ['git', 'push'] for call in f['calls']))
                    self.assertEqual(f['git'](f['remote'], 'tag', '--list', 'v1.1.1'), '')
                    self.assertEqual(f['gh_calls'], [])
                finally:
                    self.work = work

    def test_prepare_fetch_cannot_replace_existing_tag(self):
        f = self.preparation_fixture()
        first = f['git'](f['remote'], 'rev-parse', 'v1.0.0^{commit}')
        f['git'](f['remote'], 'update-ref', 'refs/tags/v1.0.0', first)
        with self.assertRaises(subprocess.CalledProcessError): self.prepare_with_fixture(f)
        self.assertEqual(f['git'](f['clone'], 'cat-file', '-t', 'refs/tags/v1.0.0'), 'tag')
        self.assertEqual(f['git'](f['clone'], 'tag', '--list', 'v1.1.1'), '')
        self.assertFalse(any(call[:2] == ['git', 'push'] for call in f['calls']))
        self.assertEqual(f['gh_calls'], [])

    def test_prepare_race_after_tag_push_refuses_draft_and_preserves_tag(self):
        f = self.preparation_fixture()
        def race():
            f['git'](f['remote'], 'update-ref', 'refs/heads/stable', f['first'])
        with self.assertRaisesRegex(ValueError, 'changed during preparation'):
            self.prepare_with_fixture(f, after_push=race)
        self.assertTrue(f['git'](f['remote'], 'tag', '--list', 'v1.1.1'))
        self.assertEqual(f['gh_calls'], [])

    def test_prepare_missing_remote_stable_cannot_use_cached_stable(self):
        f = self.preparation_fixture()
        f['git'](f['remote'], 'update-ref', '-d', 'refs/heads/stable')
        with self.assertRaisesRegex(ValueError, 'Cached stable exists'):
            self.prepare_with_fixture(f)
        self.assertFalse(any(call[:2] == ['git', 'push'] for call in f['calls']))
        self.assertEqual(f['git'](f['clone'], 'tag', '--list', 'v1.1.1'), '')
        self.assertEqual(f['gh_calls'], [])

    def test_prepare_refresh_preserves_empty_stable_snapshot(self):
        f = self.preparation_fixture()
        f['git'](f['remote'], 'update-ref', '-d', 'refs/heads/stable')
        f['git'](f['clone'], 'update-ref', '-d', 'refs/remotes/origin/stable')
        with patch.object(M, 'ROOT', f['clone']):
            refs = M.refresh_preparation_refs()
        self.assertNotIn('refs/heads/stable', refs)
        self.assertEqual(refs['refs/heads/main'], f['main'])
        self.assertEqual(f['git'](f['clone'], 'for-each-ref', '--format=%(objectname)', 'refs/remotes/origin/stable'), '')

    def test_real_fetch_rejects_lightweight_replacement_to_same_commit(self):
        remote = self.work / 'synthetic-remote.git'
        seed = self.work / 'synthetic-seed'
        clone = self.work / 'synthetic-checkout'
        seed.mkdir()
        def git(folder, *args):
            return subprocess.check_output(['git', *args], cwd=folder, stderr=subprocess.DEVNULL).decode().strip()
        git(self.work, 'init', '-q', '--bare', '-b', 'main', str(remote))
        git(seed, 'init', '-q', '-b', 'main')
        git(seed, 'config', 'user.name', 'Guillaume Picard')
        git(seed, 'config', 'user.email', 'release-check@example.invalid')
        (seed / 'fixture').write_text('Synthetic local Git transport only.\n')
        git(seed, 'add', '-A'); git(seed, 'commit', '-qm', 'Synthetic source')
        commit = git(seed, 'rev-parse', 'HEAD')
        git(seed, 'tag', '-a', 'v1.0.1', '-m', 'Synthetic annotated tag')
        git(seed, 'remote', 'add', 'origin', str(remote))
        git(seed, 'push', '-q', 'origin', 'main', 'main:stable', 'refs/tags/v1.0.1')
        git(self.work, 'clone', '-q', str(remote), str(clone))
        with patch.object(M, 'ROOT', clone):
            M.refresh_refs('v1.0.1', commit)
            # Change only the disposable bare fixture, never a provider or public ref.
            git(remote, 'update-ref', 'refs/tags/v1.0.1', commit)
            with self.assertRaises(subprocess.CalledProcessError): M.refresh_refs('v1.0.1', commit)
            self.assertEqual(git(clone, 'cat-file', '-t', 'refs/tags/v1.0.1'), 'tag')

    def test_workflow_gates_and_permissions(self):
        prepare = (ROOT / '.github/workflows/prepare-release.yml').read_text()
        verify = (ROOT / '.github/workflows/verify-release.yml').read_text()
        self.assertIn('workflow_dispatch:', prepare)
        for key, value in M.MAINTAINER_IDENTITY.items(): self.assertIn(key + ': ' + value, prepare)
        self.assertNotIn('push:', prepare)
        self.assertIn('types: [published]', verify)
        self.assertIn('needs: verify', verify)
        self.assertIn('ref: ${{ needs.verify.outputs.commit }}', verify)
        self.assertEqual(verify.count('contents: write'), 1)
        self.assertIn('permissions:\n  contents: read', verify)
        self.assertIn("github.repository == 'gwpicard/ai-host-kit'", verify)
        self.assertNotIn('force: true', verify)
        code = (ROOT / '.agents/tools/host-release.py').read_text()
        self.assertIn("command(['git', 'push', 'origin', 'refs/tags/' + tag])", code)

    def test_real_native_stamped_tree_provenance(self):
        tree = self.work / 'source'
        tree.mkdir()
        names = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')
        for name in filter(None, names):
            path = tree / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, path)
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(('GIT_AUTHOR_', 'GIT_COMMITTER_'))}
        environment.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        def git(*args):
            return subprocess.check_output(['git', *args], cwd=tree, env=environment,
                                           stderr=subprocess.DEVNULL).decode().strip()
        git('init', '-q', '-b', 'main')
        git('config', 'user.name', 'Guillaume Picard')
        git('config', 'user.email', 'release-check@example.invalid')
        git('add', '-A'); git('commit', '-qm', 'Synthetic reviewed source')
        source = git('rev-parse', 'HEAD')
        git('remote', 'add', 'origin', 'https://github.com/' + M.REPOSITORY + '.git')
        git('update-ref', 'refs/remotes/origin/main', source)
        git('update-ref', 'refs/remotes/origin/stable', source)
        git('config', '--unset', 'user.email')
        git('config', '--unset', 'user.name')
        git('config', 'user.useConfigOnly', 'true')
        missing = subprocess.run([sys.executable, '-B', '.agents/tools/kit.py', 'prepare-stable', 'v1.0.1'],
                                 cwd=tree, env=environment, capture_output=True)
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(git('tag', '--list'), '')
        environment.update(M.MAINTAINER_IDENTITY)
        subprocess.check_output([sys.executable, '-B', '.agents/tools/kit.py', 'prepare-stable', 'v1.0.1'], cwd=tree, env=environment)
        self.assertEqual(git('show', '-s', '--format=%an <%ae> %cn <%ce>', 'v1.0.1^{commit}'),
                         'Guillaume Picard <gwpicard@gmail.com> Guillaume Picard <gwpicard@gmail.com>')
        first = git('rev-parse', 'v1.0.1^{commit}')
        with patch.object(M, 'ROOT', tree):
            self.assertEqual(M.identity('v1.0.1')['source_commit'], source)
            with self.assertRaises(ValueError): M.identity('v1.0.1', 'c' * 40)
            git('update-ref', 'refs/remotes/origin/stable', first)
            subprocess.check_output([sys.executable, '-B', '.agents/tools/kit.py', 'prepare-stable', 'v1.0.2'], cwd=tree, env=environment)
            second = M.identity('v1.0.2')
            self.assertEqual(second['prior_stable_parent'], first)
            git('tag', 'v1.0.3', source)
            with self.assertRaises(ValueError): M.identity('v1.0.3')
            # A release commit with the right version but an extra payload change is refused.
            git('checkout', '-q', '--detach', second['release_commit'])
            (tree / 'NOTICES').write_text('Synthetic unreviewed replacement.\n')
            git('add', 'NOTICES')
            bad_tree = git('write-tree')
            bad = git('commit-tree', bad_tree, '-p', source, '-p', first, '-m', 'Synthetic wrong release tree')
            git('tag', '-a', 'v1.0.4', bad, '-m', 'Synthetic tag')
            with self.assertRaises(ValueError): M.identity('v1.0.4')
            # An unstamped main tip cannot masquerade as a stamped release.
            git('tag', '-a', 'v1.0.5', source, '-m', 'Synthetic main tag')
            with self.assertRaises(ValueError): M.identity('v1.0.5')
            unreviewed = git('commit-tree', git('rev-parse', source + '^{tree}'),
                             '-p', source, '-m', 'Synthetic unreviewed source')
            bad = git('commit-tree', second['release_tree'], '-p', unreviewed,
                      '-p', first, '-m', 'Synthetic release outside main')
            git('tag', '-a', 'v1.0.6', bad, '-m', 'Synthetic tag')
            with self.assertRaises(subprocess.CalledProcessError): M.identity('v1.0.6')
            bad = git('commit-tree', second['release_tree'], '-p', source,
                      '-p', unreviewed, '-m', 'Synthetic wrong stable parent')
            git('tag', '-a', 'v1.0.7', bad, '-m', 'Synthetic tag')
            with self.assertRaisesRegex(ValueError, 'prior stable parent'): M.identity('v1.0.7')


if __name__ == '__main__': unittest.main()
