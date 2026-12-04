"""Read the packaged release outcome from a local HTTPS host and a GitHub stand-in."""
import argparse
import http.server
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[3]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--reader', required=True, type=Path)
parser.add_argument('--host-scripts', required=True, type=Path)
args = parser.parse_args()
reader, host_scripts = args.reader.resolve(), args.host_scripts.resolve()
commit = 'f' * 40


class Service(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != '/api/health':
            self.send_error(404)
            return
        response = json.dumps(self.server.report).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, fmt, *values):
        pass


with tempfile.TemporaryDirectory() as work:
    private = Path(work).resolve()
    tool = private/'tool'
    tool.mkdir()
    bin_dir = private/'bin'
    bin_dir.mkdir()
    gh = bin_dir/'gh'
    gh.write_text("""#!/bin/sh
set -eu
case "$1 $2" in
  'repo view') test "$3" = github.com/example/tool; echo main ;;
  'pr view') test "$3" = 14; test "$4" = --repo; test "$5" = github.com/example/tool; cat "$GH_FIXTURE" ;;
  *) exit 2 ;;
esac
""")
    gh.chmod(0o700)
    env = dict(os.environ,PATH=str(bin_dir)+os.pathsep+os.environ['PATH'],
               GH_FIXTURE=str(private/'pull.json'),SSL_CERT_FILE=str(private/'ca.pem'))
    def command(cmd, expected=0):
        done = subprocess.run(cmd,cwd=tool,env=env,capture_output=True,text=True,timeout=20)
        assert done.returncode == expected, (Path(cmd[0]).name,done.returncode,done.stdout,done.stderr)
        return done.stdout.strip()
    command(['git','init','-q'])
    command(['git','remote','add','origin','https://github.com/example/tool.git'])
    command(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1',
             '-subj','/CN=localhost','-addext','subjectAltName=DNS:localhost',
             '-keyout',str(private/'key.pem'),'-out',env['SSL_CERT_FILE']])
    cert = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    cert.load_cert_chain(env['SSL_CERT_FILE'],keyfile=private/'key.pem')
    host = http.server.ThreadingHTTPServer(('127.0.0.1',0),Service)
    host.socket = cert.wrap_socket(host.socket,server_side=True)
    thread = threading.Thread(target=host.serve_forever,daemon=True)
    thread.start()
    try:
        records = tool/'hosting'
        records.mkdir()
        fixtures = ROOT/'.agents/tests/fixtures/contracts'
        shutil.copyfile(fixtures/'handover/valid.json', records/'handover.json')
        record = json.loads((fixtures/'host-record/valid.json').read_text())
        record.update(deploys_on_merge=True,health_address=f'https://localhost:{host.server_port}/api/health')
        (records/'host-record.json').write_text(json.dumps(record))
        pull = dict(id='PR_local',state='MERGED',number=14,headRefOid=commit,headRefName='feature',
                    mergeCommit=dict(oid=commit),baseRefName='main')
        Path(env['GH_FIXTURE']).write_text(json.dumps(pull))
        for output, code, payload in [('passed',0,{'status':'ok','database':'ok','jobs':'ok','commit':commit}),
                              ('failed',1,{'status':'ok','database':'ok','jobs':'ok','commit':'b'*40}),
                              ('could-not-check',2,{'bad':'unknown'})]:
            host.report = payload
            exchange = command(['node',reader,'prepare-release',tool,commit,'false'])
            command([sys.executable,host_scripts/'release_check.py','--project',tool,'--exchange',exchange,
                     '--merged-pull-request','14'],code)
            result=json.loads(command(['node',reader,'read-release',tool,exchange],code))
            assert result['read']=='usable' and result['status']==output and result['pull_request']==14
            if code == 0:
                assert result['running_commit']==commit
            if code == 1:
                assert result['running_commit']=='b'*40
        print('Both installed readers verified the served merge commit, a different running commit and an unreadable health reply via local TLS.')
    finally:
        host.shutdown()
        host.server_close()
        thread.join()
