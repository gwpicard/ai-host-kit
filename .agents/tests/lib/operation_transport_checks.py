"""Exercise the SSH journal boundary with offline transport replies."""

import importlib.util
from pathlib import Path
import shlex
import subprocess
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    'operation_transport', ROOT / '.agents/skills/setup-hosting/scripts/operation_transport.py')
transport = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(transport)


class OperationTransport(unittest.TestCase):
    def setUp(self):
        self.place = {'infrastructure': {'server_id': 123, 'tailnet_ipv4': '100.64.0.1'}}
        self.helper = 'print("synthetic journal helper")'
        self.exchange = transport.OperationSSH(self.place, self.helper, {'PATH': '/bin'})
        self.packet = {'action': 'snapshot', 'operation_id': 'a' * 32}

    def run_reply(self, content, status=0):
        def fake(argv, **kwargs):
            self.assertEqual(argv[:3], ['tailscale', 'ssh', 'root@100.64.0.1'])
            self.assertEqual(shlex.split(argv[3]), ['python3', '-I', '-c', self.helper, '123'])
            self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
            self.assertEqual(kwargs['env'], {'PATH': '/bin'})
            kwargs['stdout'].write(content)
            return subprocess.CompletedProcess(argv, status)
        return fake

    def test_exact_address_helper_and_instance_are_bound(self):
        with patch.object(transport.subprocess, 'run', self.run_reply(b'{"receipts":[]}')):
            self.assertEqual(self.exchange(self.packet), {'receipts': []})

    def test_bad_reply_never_produces_a_success(self):
        for reply in (b'', b'not-json', b'[]', b'{"receipts":[],"receipts":[]}',
                      b'{"value":NaN}', b'x' * 1048577):
            with self.subTest(size=len(reply)):
                with patch.object(transport.subprocess, 'run', self.run_reply(reply)):
                    with self.assertRaises(transport.TransportRefused):
                        self.exchange(self.packet)

    def test_timeout_and_failed_ssh_remain_uncertain(self):
        with patch.object(transport.subprocess, 'run', self.run_reply(b'{"receipts":[]}', 1)):
            with self.assertRaises(transport.TransportRefused):
                self.exchange(self.packet)
        with patch.object(transport.subprocess, 'run', side_effect=subprocess.TimeoutExpired('ssh', 45)):
            with self.assertRaises(transport.TransportRefused):
                self.exchange(self.packet)

    def test_public_addresses_and_non_instance_identifiers_refuse(self):
        for address in ('1.2.3.4', '::1', '100.128.0.1', 'host.example.test'):
            changed = {'infrastructure': {'server_id': 123, 'tailnet_ipv4': address}}
            with self.assertRaises(transport.TransportRefused):
                transport.OperationSSH(changed, self.helper, {})
        for identity in (True, '123', 0, -1):
            changed = {'infrastructure': {'server_id': identity, 'tailnet_ipv4': '100.64.0.1'}}
            with self.assertRaises(transport.TransportRefused):
                transport.OperationSSH(changed, self.helper, {})

    def test_unknown_action_does_not_open_ssh(self):
        with patch.object(transport.subprocess, 'run') as run:
            with self.assertRaises(transport.TransportRefused):
                self.exchange({'action': 'arbitrary-command'})
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
