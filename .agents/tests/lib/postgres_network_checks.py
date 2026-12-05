"""Run the actual database probe against isolated command stand-ins."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / '.agents/skills/go-live/scripts'))
import postgres


class PostgresNetwork(unittest.TestCase):
    def test_probe_rejects_host_network_and_implicit_public_ports(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary).resolve()
            docker = folder / 'docker'
            docker.write_text('''#!/bin/sh
case "$*" in
  *PortBindings*) printf '%s\\n' 0 ;;
  *PublishAllPorts*) printf '%s\\n' "$PROBE_PUBLIC" ;;
  *NetworkMode*) printf '%s\\n' "$PROBE_NETWORK" ;;
  *Mounts*) printf '%s\\n' volume:true ;;
  *Health*) printf '%s\\n' healthy ;;
  exec*) printf '%s\\n' 170012 ;;
  inspect*) exit 0 ;;
  *) exit 99 ;;
esac
''')
            docker.chmod(0o700)
            curl = folder / 'curl'
            curl.write_text("#!/bin/sh\nprintf '%s\\n' 123\n")
            curl.chmod(0o700)
            cases = [('private-service-network', 'false', 0),
                     ('private-service-network', 'true', 41),
                     ('host', 'false', 41), ('none', 'false', 41),
                     ('container:another-container', 'false', 41), ('', 'false', 41)]
            for network, public, expected in cases:
                with self.subTest(network=network, public=public):
                    result = subprocess.run(['/bin/sh', '-c', postgres.PROBE, 'probe', '123',
                                             'synthetic-database', 'synthetic_database'],
                                            env=dict(os.environ, PATH=str(folder) + ':/usr/bin:/bin',
                                                     PROBE_NETWORK=network, PROBE_PUBLIC=public),
                                            capture_output=True, timeout=5)
                    self.assertEqual(expected, result.returncode)
                    if expected == 0:
                        self.assertEqual(b'170012\n', result.stdout)


if __name__ == '__main__':
    unittest.main()
