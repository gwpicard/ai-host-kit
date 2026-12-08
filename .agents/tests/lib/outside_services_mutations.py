"""Remove each scoped Supabase protection in disposable files and require its check to fail."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
CASES = [
    ('setting membership', 'host-fit/resources/record_validation.py', "if name not in declarations:", 'if False:', 'test_contract_compatibility_and_setting_names'),
    ('published config rule', 'host-fit/resources/record_validation.py', "elif 'outsideServiceConfig' in schema.get('$defs', {}):", 'elif False:', 'test_contract_compatibility_and_setting_names'),
    ('older-reader update', 'host-fit/resources/record_validation.py', "and 'outside_services' not in schema.get('properties', {}):", 'and False:', 'test_older_reader_names_the_update'),
    ('named recovery acceptance', 'host-fit/scripts/host_fit.py', "if len(matches) != 1 or any(not matches[0]['acceptance'][key].strip() for key in ('words', 'by')):", 'if False:', 'test_service_gap_is_required_even_with_a_restore_receipt'),
    ('handover identity', 'host-fit/scripts/host_fit.py', "if handover['tool']['name'] != value['tool']:", 'if False:', 'test_service_gap_is_required_even_with_a_restore_receipt'),
    ('normal restore gate', 'host-fit/scripts/host_fit.py', "        drill = value.get('last_restore_drill')", "        return value\n        drill = value.get('last_restore_drill')", 'test_normal_app_still_needs_restore'),
    ('record writer gate', 'go-live/scripts/record_host.py', "host_fit.record_for_write(host_fit.rv.read_json(draft),\n                                      host_fit.rv.read_json(restore) if restore else None,\n                                      handover=host_fit.handover(handover) if handover else None)", 'host_fit.rv.read_json(draft)', 'test_first_writer_and_check_live_keep_the_gap'),
    ('visible accepted gap', 'check-live/scripts/tool_health.py', 'gaps = recovery_summary(record)', "gaps = ''", 'test_first_writer_and_check_live_keep_the_gap'),
    ('repeat notice suppression', 'go-live/scripts/supabase_runtime.py', "return {'notices': [], 'draft': old}", "return {'notices': value['gaps'], 'draft': old}", 'test_free_notice_once_and_answer_retained'),
    ('exact protected names', 'go-live/scripts/supabase_runtime.py', 'and set(values) == set(names)', 'and True', 'test_protected_inputs_require_the_exact_runtime_names'),
    ('public build binding', 'go-live/scripts/build_image.py', "digest.update(json.dumps(build_values, sort_keys=True, separators=(',', ':')).encode())", 'pass', 'test_build_context_changes_with_public_setting_values'),
    ('public build transport', 'go-live/scripts/build_image.py', "args += ['--build-arg',name]", 'pass', 'test_build_transport_passes_public_values_to_docker'),
    ('migration confirmation', 'go-live/scripts/supabase_runtime.py', ").strip().lower() == 'yes',", ").strip().lower() != 'never-confirmed',", 'test_every_apply_asks_about_migrations_before_dispatch'),
    ('local preview refusal', 'go-live/scripts/local_preview.py', "    if handover.get('outside_services'):\n        raise ValueError('Previews are off for Supabase projects.')\n", '', 'test_previews_stop_before_database_selection'),
    ('hosted preview refusal', 'go-live/scripts/hosted_preview_database.py', "    pg.require(not tool.get('outside_services'), 'Previews are off for Supabase projects.')\n", '', 'test_previews_stop_before_database_selection'),
    ('unexpected database stage', 'go-live/scripts/supabase_runtime.py', "        run('docker','compose','--project-name',p['name'],'--file',str(folder / 'compose.json'),'up','-d')", "        run('docker','run','postgres:17')\n        run('docker','compose','--project-name',p['name'],'--file',str(folder / 'compose.json'),'up','-d')", 'test_remote_container_checks_settings_ports_and_spends_attempt'),
    ('remote port check', 'go-live/scripts/supabase_runtime.py', "        assert not row['HostConfig']['PortBindings'] and row['HostConfig']['NetworkMode'] != 'host'\n", '', 'test_remote_container_checks_settings_ports_and_spends_attempt'),
    ('remote settings check', 'go-live/scripts/supabase_runtime.py', "        assert all(actual.get(k) == v for k,v in p['values'].items())\n", '', 'test_remote_container_checks_settings_ports_and_spends_attempt'),
    ('spent remote attempt', 'go-live/scripts/supabase_runtime.py', '(claims / claim).mkdir(mode=0o700)', '(claims / claim).mkdir(mode=0o700, exist_ok=True)', 'test_remote_container_checks_settings_ports_and_spends_attempt'),
]


def main():
    # The system temporary directory keeps these copies portable in Linux CI.
    with tempfile.TemporaryDirectory(prefix='ahk-outside-mutations-') as folder:
        scratch = Path(folder)
        shutil.copytree(ROOT / '.agents', scratch / '.agents', ignore=shutil.ignore_patterns('__pycache__', 'tmp'))
        for label, relative, before, after, case in CASES:
            path = scratch / '.agents/skills' / relative
            original = path.read_text()
            if original.count(before) != 1:
                raise AssertionError('Mutation did not have one target: ' + label)
            path.write_text(original.replace(before, after, 1))
            try:
                result = subprocess.run([sys.executable, '-B', str(scratch / '.agents/tests/lib/outside_services_checks.py'), 'Outside.' + case],
                                        capture_output=True, text=True, timeout=30)
                if result.returncode == 0 or 'FAILED (' not in result.stderr:
                    raise AssertionError('Protection removal escaped its assertion: ' + label + '\n' + result.stdout + result.stderr)
                print('Removal detected: ' + label, flush=True)
            finally:
                path.write_text(original)


if __name__ == '__main__':
    main()
