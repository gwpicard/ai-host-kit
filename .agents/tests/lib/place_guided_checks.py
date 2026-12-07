"""The guided stage command, effect replacement, stored-value checks and quiet console pages."""
# Every transport is the loopback stand-in from place_stage_checks. Synthetic
# approvals stand in for the person's typed checksum; they are test machinery,
# not evidence of a person's approval.
from contextlib import contextmanager
import argparse
import json
import os
import re
from pathlib import Path
import shlex
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from checks import ROOT
import place_stage_checks as stages
from place_stage_checks import Services, standins, CLOUD, COOLIFY, OAUTH, TAILSCALE

flow = stages.flow
import console_pages
import tailscale_reads
from place import fingerprint, journal_identity

READ_ID = 'fixtureReadClient1'
READ_SECRET = 'synthetic-read-only'
AUTH_KEY = 'tskey-auth-kFixture42-syntheticAuthPart'
REPAIR_WARNING = 'Repair warning: restoring an earlier local journal can revive a used approval. Inspect the original attempt before continuing.'


def repair_warning(text, count):
    assert text.count(REPAIR_WARNING) == count, text
    if count:
        assert text.splitlines()[-1] == REPAIR_WARNING, text


def recovery_commands(text, abandon):
    commands = [shlex.split(line) for line in text.splitlines() if line.startswith('python3 ')]
    assert len(commands) == 3, text
    assert [command[2] for command in commands] == ['prepare-recovery', 'approve-effect', 'recover'], text
    for command in (commands[0], commands[2]):
        assert command.count('--repair') == 1 and command[3] == '--repair', command
        assert command.count('--abandon') == int(abandon), command
        if abandon:
            assert command[4] == '--abandon', command


class Place:
    """A bootstrapped place whose remaining stages start at the given step."""
    def __init__(self, work, step='claim', discovered=True):
        self.work = work; work.mkdir(parents=True)
        self.files = work/'stage-files'; self.files.mkdir()
        self.choice = work/'hosting/place-record.json'; self.choice.parent.mkdir()
        choice = dict(schema_version='1.0', choice=dict(host='coolify-hetzner', proven=False, answers={}, accepted_shortfalls=[]))
        self.choice.write_text(json.dumps(choice))
        self.journal = work/'hosting/place-attempts'
        self.progress = work/'hosting/place-progress.json'
        record = json.loads((ROOT/'.agents/tests/fixtures/place/place-record.json').read_text())
        state = dict(root=str(work), record=record, done=flow.STEPS[:flow.STEPS.index(step)], uncertain=None, applied=True,
                     choice_path=str(self.choice), choice_sha256=fingerprint(choice), journal=journal_identity(self.journal),
                     config=dict(place=record['place'], secrets=str(work/'absent.env'), canary_name='place-canary', scopes=sorted(flow.SCOPES),
                                 backend=json.loads((stages.RECIPE/'tofu/backend.example.json').read_text())),
                     tailnet_suffix='fixture.ts.net')
        done = state['done']
        if 'project' in done: state['project_uuid'] = 'project-one'
        if 'docktail' in done: state['docktail_uuid'] = 'docktail-one'
        if 'register' in done: state['register_uuid'] = 'register-one'
        if discovered and step != 'claim': state.update(server_uuid='server-one', destination_uuid='destination-one')
        flow.save(self.progress, state)
        self.gate = flow.approval_gate()

    def read(self): return json.loads(self.progress.read_text())

    def command(self, *args):
        import io
        from contextlib import redirect_stdout, redirect_stderr
        out = io.StringIO()
        with patch.object(sys, 'argv', ['setup','--repair', *map(str, args), '--progress', str(self.progress)]), redirect_stdout(out), redirect_stderr(out):
            status = flow.main()
        text = out.getvalue()
        for value in (CLOUD, COOLIFY, TAILSCALE, OAUTH, READ_SECRET, 'syntheticAuthPart'):
            assert value not in text, 'A value reached command output'
        return status, text

    def approve(self, effect, path):
        value = json.loads(Path(effect).read_text())
        Path(path).write_text(json.dumps(dict(effect_sha256=self.gate.effect_sha(value), effect=value['effect'],
            words='Synthetic fixture approval', approved_at='2026-12-01T12:00:00Z', method='foreground-terminal')))

    def protected(self, **values):
        path = Path(self.read()['config']['secrets'])
        path.write_text(''.join(key+'='+value+'\n' for key, value in values.items())); path.chmod(0o600)
        return path


@contextmanager
def person(place, approvals, cancel=(), confirmed=None, decline=()):
    """Stand in for the person at approve-effect and confirm-approval: record what they approve, or cancel."""
    def approve(effect, destination):
        step = re.fullmatch(r'(.+?)(?:-[0-9]+)?-approval\.json', Path(destination).name)[1]
        if step in cancel:
            raise gate.InputRefused('Approval cancelled. No approval was recorded.')
        assert not Path(destination).exists()
        approvals.append(step)
        place.approve_value(effect, destination)
    def approve_value(effect, destination):
        Path(destination).write_text(json.dumps(dict(effect_sha256=place.gate.effect_sha(effect), effect=effect['effect'],
            words='Synthetic fixture approval', approved_at='2026-12-01T12:00:00Z', method='foreground-terminal')))
    place.approve_value = approve_value
    # Inside the stand-ins, every command loads this same gate.
    gate = flow.approval_gate()
    def confirm(effect, path):
        step = re.fullmatch(r'(.+?)(?:-[0-9]+)?-approval\.json', Path(path).name)[1]
        gate.match_effect(effect, path)
        if step in decline:
            raise gate.GateRefused('The earlier approval was not confirmed, so it was not used.')
        if confirmed is not None: confirmed.append(step)
    with patch.object(gate, 'approve_effect', side_effect=approve), patch.object(gate, 'confirm_approval', side_effect=confirm):
        yield


def guide(place, *extra):
    return place.command('guide', '--stage-files', place.files, *extra)


def repair_feedback(work):
    # Local state and fixed boundary failures exercise warning ownership without
    # a transport. The other cases still check the real loopback transport.
    place = Place(work, 'project')
    effect = place.files/'project-effect.json'; approval = place.files/'project-approval.json'
    gate = place.gate
    @contextmanager
    def terminal(): yield None
    with patch.object(flow, 'approval_gate', return_value=gate), patch.object(gate, 'terminal', terminal):
        before = place.progress.read_bytes()
        status, text = place.command('prepare')
        assert status != 0 and text.startswith('Name the stage and new effect path.'), text
        repair_warning(text, 0)
        assert place.progress.read_bytes() == before and not list(place.files.iterdir())
        with patch.object(gate, 'approve_effect', side_effect=gate.InputRefused('Approval cancelled. No approval was recorded.')):
            status, text = guide(place)
        assert status != 0 and effect.is_file() and not approval.exists(), text
        assert 'No approval was recorded and nothing was sent' in text, text
        repair_warning(text, 1)
        place.approve(effect, approval)
        api = SimpleNamespace(token_abilities=lambda: None, coolify_team=lambda: dict(id=1),
                              coolify_version=lambda: flow.PINS['coolify'])
        with patch.object(flow, 'prompt', return_value='synthetic-only'), patch.object(flow, 'API', return_value=api), \
             patch.object(flow, 'run_stage', side_effect=flow.OperationRefused('Synthetic refusal after recording the attempt.')):
            status, text = place.command('run', '--step', 'project', '--effect', effect, '--approval', approval)
        assert status != 0 and place.read()['uncertain'] == 'project', text
        assert len(list(place.journal.glob('*.json'))) == 1
        repair_warning(text, 1)
        assert text.index('Synthetic refusal after recording the attempt.') < text.index(REPAIR_WARNING), text
        for step in ('project', 'claim', 'oauth-id', 'oauth-secret'):
            state = place.read(); state['uncertain'] = step; flow.save(place.progress, state)
            status, text = guide(place)
            assert status != 0 and 'Do not run it again' in text, text
            repair_warning(text, 0)
            recovery_commands(text, abandon=step == 'project')
    print('Passed: repair warnings follow results once, stay absent on input refusals and use fixed recovery options')


def full_guide(work):
    # From the claim to the record, every stage is prepared, approved by the
    # person and run once, in order; discovery reads Coolify and records the
    # single localhost server and its coolify destination.
    svc = Services(); place = Place(work); svc.progress = place.progress; svc.closed = False
    approvals = []
    with standins(svc), person(place, approvals):
        status, text = guide(place)
    assert status == 0, text
    repair_warning(text, 1)
    state = place.read()
    assert state['done'] == flow.STEPS and state['uncertain'] is None, state
    assert approvals == flow.STEPS, approvals
    assert state['server_uuid'] == 'server-one' and state['destination_uuid'] == 'destination-one'
    assert ('GET', '/api/v1/servers') in svc.calls
    assert json.loads(place.choice.read_text())['infrastructure']['plumbing']['canary_uuid'] == 'register-one'
    # Each stage wrote one receipt, all completed; no write was repeated.
    receipts = [json.loads(path.read_text()) for path in place.journal.glob('*.json')]
    assert len(receipts) == len(flow.STEPS) and all(r['status'] == 'completed' for r in receipts)
    assert len([w for w in svc.writes if w[1] == '/api/v1/projects']) == 1 and svc.restarts == 1
    assert 'Every place stage is complete' in text
    # Claim pages were printed and opened in the background before the prompt.
    assert len(svc.opened) == 4 and console_pages.BACKGROUND_NOTE in text
    # A second run has nothing left to do and changes nothing.
    before = place.progress.read_bytes()
    with standins(svc), person(place, approvals):
        status, text = guide(place)
    assert status == 0 and place.progress.read_bytes() == before and 'Every place stage is complete' in text
    repair_warning(text, 0)
    print('Passed: guide runs every remaining stage with one approval each')


def terminal_required(work):
    svc = Services(); place = Place(work); svc.progress = place.progress
    approvals = []
    with standins(svc), person(place, approvals):
        gate = flow.approval_gate()
        @contextmanager
        def absent():
            raise gate.InputRefused('Approval needs your terminal.')
            yield
        with patch.object(gate, 'terminal', absent):
            status, text = guide(place)
    assert status != 0 and 'The guide needs your foreground terminal' in text, text
    repair_warning(text, 0)
    assert not list(place.files.iterdir()) and not approvals and not svc.calls
    print('Passed: guide refuses without a foreground terminal and prepares nothing')


def stops_once(work):
    # A write whose result is unknown stops the guide with the exact recovery
    # commands. The write is never retried, by this run or the next.
    svc = Services(); place = Place(work, 'project'); svc.progress = place.progress
    approvals = []
    with standins(svc), person(place, approvals):
        svc.closed = False  # Registration reopened: the stage refuses after recording its attempt.
        status, text = guide(place)
        assert status != 0 and place.read()['uncertain'] == 'project', text
        assert approvals == ['project'] and not svc.writes
        effect = place.files/'project-effect.json'
        assert 'Do not run it again' in text and 'prepare-recovery --repair --abandon' in text, text
        repair_warning(text, 1)
        recovery_commands(text, abandon=True)
        assert text.index('Coolify registration is open or unreadable; no write is allowed.') < text.index(REPAIR_WARNING), text
        assert '--attempt-effect '+shlex.quote(str(effect)) in text and 'approve-effect' in text, text
        calls = len(svc.calls)
        status, text = guide(place)
        assert status != 0 and 'project has an uncertain result' in text and approvals == ['project']
        repair_warning(text, 0)
        recovery_commands(text, abandon=True)
        assert len(svc.calls) == calls and not svc.writes
    # Claim and OAuth recovery complete an inspected attempt without abandonment.
    for step in ('claim', 'oauth-id', 'oauth-secret'):
        state = place.read(); state['uncertain'] = step; flow.save(place.progress, state)
        with standins(svc), person(place, approvals):
            status, text = guide(place)
        assert status != 0 and 'Do not run it again' in text, text
        repair_warning(text, 0)
        recovery_commands(text, abandon=False)
    print('Passed: guide stops at an uncertain stage, prints its recovery and never retries')


def cancelled(work):
    # Cancelling an approval stops before the stage; nothing is sent. The next
    # run prepares that stage again at the same path and continues.
    svc = Services(); place = Place(work, 'project'); svc.progress = place.progress
    approvals = []
    with standins(svc), person(place, approvals, cancel=('docktail',)):
        status, text = guide(place)
    assert status != 0 and 'No approval was recorded and nothing was sent' in text, text
    repair_warning(text, 1)
    assert place.read()['done'] == flow.STEPS[:2] and len(svc.writes) == 1
    assert (place.files/'docktail-effect.json').exists() and not (place.files/'docktail-approval.json').exists()
    with standins(svc), person(place, approvals):
        status, text = guide(place)
    assert status == 0, text
    assert 'Replaced the earlier effect at this path' in text
    assert approvals == ['project', 'docktail', 'oauth-id', 'oauth-secret', 'start-docktail', 'register', 'start-register', 'record']
    print('Passed: a cancelled approval stops the guide; the next run prepares that stage again')


def unused_approval(work):
    # A run that fails before recording an attempt leaves the person's
    # approval unused. The next guide run uses it only after the person
    # confirms it by typing its checksum again; a declined confirmation sends
    # nothing and leaves both files in place.
    svc = Services(); place = Place(work, 'project'); svc.progress = place.progress
    approvals = []; confirmed = []
    svc.version = '4.7.6'
    with standins(svc), person(place, approvals):
        status, text = guide(place)
    assert status != 0 and 'before any attempt was recorded, so your approval is unused' in text, text
    assert 'it asks you to confirm that approval' in text, text
    assert not list(place.journal.glob('*.json')) and place.read()['uncertain'] is None
    svc.version = '4.7.5'
    writes = len(svc.writes)
    with standins(svc), person(place, approvals, confirmed=confirmed, decline=('project',)):
        status, text = guide(place)
    assert status != 0 and 'The earlier approval was not confirmed' in text and 'Nothing was sent' in text, text
    repair_warning(text, 0)
    assert 'move project-effect.json and project-approval.json out of this folder' in text, text
    assert len(svc.writes) == writes and not list(place.journal.glob('*.json')) and not confirmed
    assert (place.files/'project-approval.json').exists() and place.read()['done'] == ['claim']
    with standins(svc), person(place, approvals, confirmed=confirmed):
        status, text = guide(place)
    assert status == 0, text
    assert 'An earlier approval in project-approval.json matches this effect' in text
    assert approvals.count('project') == 1 and confirmed == ['project'], (approvals, confirmed)
    print('Passed: an unused approval is used by the next guide run only after the person confirms it again')


def discovery(work):
    # More than one candidate server, or a destination other than coolify,
    # stops the guide and asks for the identities; supplied ones are read back.
    for case in ('servers', 'destinations', 'swarm'):
        svc = Services(); place = Place(work/case, 'project', discovered=False); svc.progress = place.progress
        if case == 'servers': svc.servers = [dict(svc.server), dict(svc.server, uuid='server-two')]
        elif case == 'destinations':
            svc.destinations = [dict(uuid='destination-one', name='coolify', type='standalone'), dict(uuid='destination-two', name='other', type='standalone')]
        else: svc.destinations = [dict(uuid='destination-one', name='coolify', type='swarm')]
        approvals = []
        with standins(svc), person(place, approvals):
            status, text = guide(place)
            assert status != 0 and '--server-uuid and --destination-uuid' in text and not approvals, text
            assert 'server_uuid' not in place.read() and not svc.writes
            if case == 'servers':
                status, text = guide(place, '--server-uuid', 'server-one', '--destination-uuid', 'destination-one')
                assert status == 0 and place.read()['server_uuid'] == 'server-one', text
                assert place.read()['destination_uuid'] == 'destination-one' and place.read()['done'] == flow.STEPS
    print('Passed: ambiguous discovery stops the guide and accepts identities read in Coolify')


def replace_effect(work):
    # prepare replaces an effect only when it has no approval beside it and no
    # attempt receipt; otherwise it refuses with the reason shown first.
    svc = Services(); place = Place(work, 'project'); svc.progress = place.progress
    effect = place.files/'project-effect.json'; approval = place.files/'project-approval.json'
    with standins(svc):
        status, text = place.command('prepare', '--step', 'project', '--effect', effect)
        assert status == 0, text
        repair_warning(text, 1)
        effect.write_text(json.dumps(dict(json.loads(effect.read_text()), effect='An older prepared effect.')))
        status, text = place.command('prepare', '--step', 'project', '--effect', effect)
        assert status == 0 and 'Replaced the earlier effect' in text, text
        repair_warning(text, 1)
        assert json.loads(effect.read_text()) == flow.effect_for(place.read(), 'project')
        assert oct(effect.stat().st_mode & 0o777) == '0o600'
        # An approval for it refuses replacement; the reason is the first line.
        place.approve(effect, approval); before = effect.read_bytes()
        status, text = place.command('prepare', '--step', 'project', '--effect', effect)
        assert status != 0 and text.startswith('An approval is recorded for the effect at this path'), text
        repair_warning(text, 0)
        assert effect.read_bytes() == before
        # A spent effect is recovery evidence, even with its approval moved away.
        status, text = place.command('run', '--step', 'project', '--effect', effect, '--approval', approval)
        assert status == 0, text
        repair_warning(text, 1)
        approval.rename(work/'moved-approval.json')
        state = place.read(); state['done'] = ['claim']; state.pop('project_uuid'); flow.save(place.progress, state)
        status, text = place.command('prepare', '--step', 'project', '--effect', effect)
        assert status != 0 and text.startswith('An attempt receipt exists for the effect at this path'), text
        repair_warning(text, 0)
        assert effect.read_bytes() == before
        other = place.files/'not-an-effect.json'; other.write_text('[1, 2]')
        status, text = place.command('prepare', '--step', 'project', '--effect', other)
        assert status != 0 and text.startswith('The file at the effect path is not a kit effect'), text
        repair_warning(text, 0)
        assert other.read_text() == '[1, 2]'
    print('Passed: prepare replaces only an unapproved, unspent effect and names its refusal')


def docktail_pair(work):
    # Both OAuth stages exchange the docktail pair as docktail does, with no
    # scope, and refuse before any Coolify read or write when Tailscale rejects it.
    for step in ('oauth-id', 'oauth-secret'):
        svc = Services(); place = Place(work/step, step); svc.progress = place.progress
        effect = place.files/'effect.json'; approval = place.files/'approval.json'
        with standins(svc):
            assert place.command('prepare', '--step', step, '--effect', effect)[0] == 0
            place.approve(effect, approval)
            svc.pair_status = 401; before = place.progress.read_bytes()
            status, text = place.command('run', '--step', step, '--effect', effect, '--approval', approval)
            assert status != 0 and text.startswith('The docktail credential in the protected file was rejected by Tailscale'), text
            assert 'answered HTTP 401' in text and not svc.writes
            assert not [call for call in svc.calls if call[1].startswith('/api/')], svc.calls
            assert place.progress.read_bytes() == before and not list(place.journal.glob('*.json'))
            place.gate.match_effect(json.loads(effect.read_text()), approval)
            assert all('scope' not in body for body in svc.exchanges), svc.exchanges
            svc.pair_status = 200
            status, text = place.command('run', '--step', step, '--effect', effect, '--approval', approval)
            assert status == 0 and 'Tailscale accepted the docktail credential' in text, text
            assert len(svc.writes) == 1
    print('Passed: OAuth stages test the docktail pair and send nothing to Coolify when it is rejected')


def canary_hint(work):
    svc = Services(); svc.never = True; svc.started = 0; svc.clock.now = 60
    place = Place(work, 'record'); svc.progress = place.progress
    state = place.read(); state.update(project_uuid='project-one', docktail_uuid='docktail-one', register_uuid='register-one'); flow.save(place.progress, state)
    effect = place.files/'effect.json'; approval = place.files/'approval.json'
    with standins(svc):
        assert place.command('prepare', '--step', 'record', '--effect', effect)[0] == 0
        place.approve(effect, approval)
        status, text = place.command('run', '--step', 'record', '--effect', effect, '--approval', approval)
    assert status != 0 and 'The canary definition is absent' in text, text
    assert 'docktail may lack a working Tailscale credential' in text and 'check-secrets' in text
    assert 'coolify.docktail-logs' in text
    entry = console_pages.entry('coolify.docktail-logs')
    assert entry['shown_once'] is False and 'Read only' in entry['note']
    print('Passed: a canary definition that never appears points to the docktail credential and its logs')


def check_secrets(work):
    svc = Services(); place = Place(work, 'project'); svc.progress = place.progress
    svc.pairs.add((READ_ID, READ_SECRET))
    place.protected(TAILSCALE_READ_CLIENT_ID=READ_ID, TAILSCALE_READ_CLIENT_SECRET=READ_SECRET,
                    TAILSCALE_OAUTH_CLIENT_ID=OAUTH, TAILSCALE_OAUTH_CLIENT_SECRET=OAUTH,
                    TAILSCALE_AUTH_KEY=AUTH_KEY, COOLIFY_TEAM_TOKEN=COOLIFY, HETZNER_PROJECT_TOKEN=CLOUD)
    before = place.progress.read_bytes()
    with standins(svc):
        status, text = place.command('check-secrets')
        assert status == 0, text
        lines = dict(line.split(': ', 1) for line in text.splitlines() if ': ' in line and line.split(' (')[0].split(':')[0] in (
            'Tailscale read credential', 'docktail credential', 'Tailscale auth key', 'Coolify team token', 'Hetzner project token'))
        assert len(lines) == 5, text
        assert all(value.startswith('passed') for value in lines.values()), text
        assert 'client ID '+READ_ID in text and 'key ID kFixture42' in text and 'cannot be tested without spending it' in text
        # Read scopes for the read credential; none for docktail's own exchange.
        scopes = [body.get('scope') for body in svc.exchanges]
        assert scopes == [[' '.join(tailscale_reads.PREFLIGHT_SCOPES)], None], scopes
        assert not svc.writes and all(method == 'GET' for method, path in svc.calls if not path.endswith('/oauth/token'))
        assert place.progress.read_bytes() == before and not list(place.journal.glob('*.json'))
        # Rejected values fail with their status; the command reports failure.
        svc.pairs = {(READ_ID, READ_SECRET)}
        place.protected(TAILSCALE_READ_CLIENT_ID=READ_ID, TAILSCALE_READ_CLIENT_SECRET=READ_SECRET,
                        TAILSCALE_OAUTH_CLIENT_ID=OAUTH, TAILSCALE_OAUTH_CLIENT_SECRET=OAUTH,
                        COOLIFY_TEAM_TOKEN='synthetic-stale-team', HETZNER_PROJECT_TOKEN='synthetic-stale-project')
        status, text = place.command('check-secrets')
        assert status != 0, text
        assert 'synthetic-stale' not in text
        assert 'docktail credential (client ID withheld): failed.' in text and 'answered 401' in text, text
        assert 'Coolify team token: failed.' in text and 'Hetzner project token: failed.' in text, text
        assert 'Tailscale auth key: not checked.' in text, text
        assert not svc.writes and place.progress.read_bytes() == before
    print('Passed: check-secrets reads each value it can and prints only IDs and statuses')


def preflight_values(work):
    # Preflight tests the docktail pair and the project token in the file.
    svc = Services(); place = Place(work, 'claim'); svc.progress = place.progress
    def run():
        with patch.object(flow.toolchain, 'verify_tools'), patch.object(flow.preflight, 'bucket_read'), \
             patch.object(flow.preflight, 'read_token', return_value='synthetic-preflight-only'), \
             patch.object(flow.preflight, 'tailscale_reads'):
            return place.command('preflight')
    with standins(svc):
        place.protected(TAILSCALE_OAUTH_CLIENT_ID=OAUTH, TAILSCALE_OAUTH_CLIENT_SECRET=OAUTH, HETZNER_PROJECT_TOKEN=CLOUD)
        status, text = run()
        assert status == 0 and 'exchanged for a token' in text and 'project token answered a read' in text, text
        svc.pair_status = 401
        status, text = run()
        assert status != 0 and 'failed its token exchange: 401' in text and 'Preflight refused planning' in text, text
        svc.pair_status = 200
        place.protected(TAILSCALE_OAUTH_CLIENT_ID=OAUTH, TAILSCALE_OAUTH_CLIENT_SECRET=OAUTH, HETZNER_PROJECT_TOKEN='synthetic-stale-project')
        status, text = run()
        assert status != 0 and 'The Hetzner project token failed a read: 401' in text, text
        # Values absent from the file are not asked for or tested here.
        place.protected(STORAGE_ACCESS_KEY='fixture-access')
        calls = len(svc.calls); status, text = run()
        assert status == 0 and len(svc.calls) == calls, text
    print('Passed: preflight tests the docktail pair and project token held in the file')


def quiet_pages(work):
    # Console pages open without taking focus, and the claim confirmation
    # quotes its exact text after the pages are listed.
    seen = []
    def run(command, **kwargs):
        seen.append(command)
        import subprocess
        return subprocess.CompletedProcess(command, 0)
    with patch.object(console_pages.subprocess, 'run', side_effect=run), patch.object(console_pages.sys, 'platform', 'darwin'):
        console_pages.open_url('https://example.invalid/page')
    assert seen == [['open', '-g', 'https://example.invalid/page']], seen
    svc = Services(); place = Place(work); svc.progress = place.progress; svc.closed = False
    effect = place.files/'effect.json'; approval = place.files/'approval.json'
    labels = []
    with standins(svc):
        prompt = flow.prompt
        def recording(gate, label):
            labels.append((label, len(svc.opened)))
            return prompt(gate, label)
        with patch.object(flow, 'prompt', side_effect=recording):
            assert place.command('prepare', '--step', 'claim', '--effect', effect)[0] == 0
            place.approve(effect, approval)
            status, text = place.command('run', '--step', 'claim', '--effect', effect, '--approval', approval)
    assert status == 0, text
    claim = [(label, opened) for label, opened in labels if 'claimed' in label]
    assert claim == [('After creating your own account, type exactly "claimed test-place"', 4)], claim
    assert console_pages.BACKGROUND_NOTE in text and 'Configure 2FA' in text
    print('Passed: console pages open in the background before a quoted claim confirmation')


CASES = dict(repair=repair_feedback, full=full_guide, terminal=terminal_required, stops=stops_once, cancelled=cancelled, unused=unused_approval,
             discovery=discovery, replace=replace_effect, pair=docktail_pair, canary=canary_hint,
             secrets=check_secrets, preflight=preflight_values, pages=quiet_pages)


def main():
    parser = argparse.ArgumentParser(); parser.add_argument('--case', choices=['all', *CASES], default='all')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='place-guided-') as tmp:
        for name, case in CASES.items():
            if args.case in ('all', name): case(Path(tmp).resolve()/name)
    return 0


if __name__ == '__main__': sys.exit(main())
