"""Offline release contracts with real Git stamping and synthetic GitHub replies."""
import copy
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
        for kwargs in [dict(duplicate=True), dict(kind=tarfile.SYMTYPE), dict(kind=tarfile.LNKTYPE)]:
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

    def promotion(self, previous='v1.0.0', ancestry=True, current=None):
        calls = []
        before = current or 'b' * 40
        def api(path, payload=None):
            calls.append((path, payload))
            return dict(object=dict(sha=before if len(calls) == 1 else self.commit))
        def ancestry_check(*args, **kwargs):
            if not ancestry: raise subprocess.CalledProcessError(1, args[0])
        with patch.object(M, 'allowed_repository'), patch.object(M, 'identity'), patch.object(M, 'release_metadata'), \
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

    def test_workflow_gates_and_permissions(self):
        prepare = (ROOT / '.github/workflows/prepare-release.yml').read_text()
        verify = (ROOT / '.github/workflows/verify-release.yml').read_text()
        self.assertIn('workflow_dispatch:', prepare)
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
        def git(*args):
            return subprocess.check_output(['git', *args], cwd=tree, stderr=subprocess.DEVNULL).decode().strip()
        git('init', '-q', '-b', 'main')
        git('config', 'user.name', 'Guillaume Picard')
        git('config', 'user.email', 'release-check@example.invalid')
        git('add', '-A'); git('commit', '-qm', 'Synthetic reviewed source')
        source = git('rev-parse', 'HEAD')
        git('remote', 'add', 'origin', 'https://github.com/' + M.REPOSITORY + '.git')
        git('update-ref', 'refs/remotes/origin/main', source)
        git('update-ref', 'refs/remotes/origin/stable', source)
        subprocess.check_output([sys.executable, '-B', '.agents/tools/kit.py', 'prepare-stable', 'v1.0.1'], cwd=tree)
        first = git('rev-parse', 'v1.0.1^{commit}')
        with patch.object(M, 'ROOT', tree):
            self.assertEqual(M.identity('v1.0.1')['source_commit'], source)
            with self.assertRaises(ValueError): M.identity('v1.0.1', 'c' * 40)
            git('update-ref', 'refs/remotes/origin/stable', first)
            subprocess.check_output([sys.executable, '-B', '.agents/tools/kit.py', 'prepare-stable', 'v1.0.2'], cwd=tree)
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
