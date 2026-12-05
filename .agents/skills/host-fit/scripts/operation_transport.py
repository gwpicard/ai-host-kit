"""Carry fixed operation-journal requests to the recorded server over Tailscale SSH."""

import ipaddress
import json
import shlex
import subprocess
import tempfile


class TransportRefused(ValueError):
    pass


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise TransportRefused('The operation journal returned duplicate JSON fields.')
        result[key] = value
    return result


class OperationSSH:
    """The remote helper independently checks the cloud instance metadata ID.

    The caller must freshly select this Place and its provider ownership before
    using this transport. SSH remains a trusted transport, not a remote signer.
    """

    def __init__(self, place, helper, environment):
        infrastructure = place.get('infrastructure', {})
        server = infrastructure.get('server_id')
        address = infrastructure.get('tailnet_ipv4')
        try:
            ip = ipaddress.IPv4Address(address)
        except (ValueError, TypeError, ipaddress.AddressValueError):
            raise TransportRefused('Select the recorded private server address.') from None
        if (type(server) is not int or server <= 0
                or ip not in ipaddress.IPv4Network('100.64.0.0/10')
                or not isinstance(helper, str) or not helper or len(helper) > 131072
                or not isinstance(environment, dict)):
            raise TransportRefused('Select the pinned operation helper and recorded server.')
        self.server = server
        self.address = str(ip)
        self.helper = helper
        self.environment = dict(environment)

    def __call__(self, packet):
        if (not isinstance(packet, dict)
                or packet.get('action') not in ('snapshot', 'create', 'replace')):
            raise TransportRefused('The operation journal action is unsupported.')
        try:
            data = json.dumps(packet, separators=(',', ':'), allow_nan=False).encode()
        except (ValueError, TypeError, RecursionError):
            raise TransportRefused('The operation journal request is malformed.') from None
        if len(data) > 1048576:
            raise TransportRefused('The operation journal request is too large.')
        command = shlex.join(['python3', '-I', '-c', self.helper, str(self.server)])
        try:
            with tempfile.TemporaryFile() as output:
                reply = subprocess.run(
                    ['tailscale', 'ssh', 'root@' + self.address, command], input=data,
                    stdout=output, stderr=subprocess.DEVNULL, stdin=None,
                    timeout=45, env=self.environment)
                if reply.returncode != 0:
                    raise TransportRefused('The remote operation journal remains unconfirmed.')
                output.seek(0)
                raw = output.read(1048577)
            if not raw or len(raw) > 1048576:
                raise TransportRefused('The remote operation journal returned an invalid response size.')
            result = json.loads(raw, object_pairs_hook=unique_object,
                                parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
            raise TransportRefused(
                'The remote operation journal remains unconfirmed. Inspect before any provider write.') from None
