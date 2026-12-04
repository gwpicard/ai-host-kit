"""Exercise the normal reservation and runtime entry points through pinned, simulated API routes."""

from hosted_preview_database_checks import (
    Provider,
    commit,
    json,
    live,
    marker,
    pg,
    place,
    pr,
    preview,
    test,
    tool,
)
from contextlib import ExitStack, nullcontext
import io
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import hosted_preview_database_runtime as runtime


class Runtime(Provider):
    def __init__(self):
        super().__init__()
        self.lost = False
        self.sent = []
        self.lost_operation = None
        self.volumes = [
            dict(name="postgres-data-independent", host_path=None, mount_path="/var/lib/postgresql/data")
        ]
        self.variables = []

    def request(self, method, url, token):
        if url.endswith("/independent/storages"):
            return dict(persistent_storages=self.volumes, file_storages=[])
        if url.endswith("/independent/envs"):
            return self.variables
        return super().request(method, url, token)

    def send(self, req, timeout):
        if req.full_url.endswith("/databases/postgresql"):
            return super().send(req, timeout)
        action = req.full_url.rsplit("/", 1)[1]
        assert req.full_url.endswith("/databases/independent/" + action) and action in ("start", "stop")
        assert req.get_method() == "POST" and json.loads(req.data) == ({"docker_cleanup": False} if action == "stop" else {})
        self.sent.append(action)
        self.container_exists = action == "start"
        self.rows[0]["status"] = "running:healthy" if self.container_exists else "exited:unhealthy"
        if action == self.lost_operation:
            raise TimeoutError("lost reply")
        reply = io.BytesIO(b'{"message":"queued"}')
        reply.status = 200
        return reply


def operations(folder, *, already_stopped=False):
    api = Runtime()
    incoming = dict(
        pr, number=34 if already_stopped else 33, id="PR_external" if already_stopped else "PR_runtime"
    )
    receipt = folder / "live.json"
    receipt.write_text(json.dumps(dict(state="verified", uuid="live-db")))
    args = SimpleNamespace(
        repo=folder,
        place=folder / "place-record.json",
        pull_request=incoming["number"],
        commit=commit,
        preview_environment="previews",
        live_database=receipt,
        preview_place=None,
        preview_secrets=None,
        secrets=None,
        approval=folder / "reserve-approval",
    )

    def call(stage):
        args.stage = stage
        runtime.execute(args)

    def verify(p, a, body, r):
        if r["uuid"] == "live-db":
            assert body == live
        else:
            assert (
                r == dict(target=body, uuid="independent")
                and body["environment_uuid"] == "previews"
                and api.container_exists
            )
        return dict(health="healthy", server_version_num=170012, published_ports=0)

    def approve(effect, path):
        path.write_text(pg.gate.effect_sha(effect))

    def match(effect, path):
        pg.require(path.read_text() == pg.gate.effect_sha(effect), "wrong approval")

    with ExitStack() as stack:

        def mock(obj, name, **kw):
            return stack.enter_context(patch.object(obj, name, **kw))

        mock(preview, "pull_state", return_value=("fixture/tool", incoming))
        mock(preview, "committed_handover", return_value=tool)
        mock(pg, "load_target", return_value=(place, api, live))
        mock(pg, "verify", side_effect=verify)
        mock(pg, "place_lock", return_value=nullcontext())
        mock(preview, "claim_marker", side_effect=marker)
        mock(preview, "stopped_on_server", side_effect=api.stopped)
        mock(api.opener, "open", side_effect=api.send)
        approved = mock(pg.gate, "approve_effect", side_effect=approve)
        mock(pg.gate, "match_effect", side_effect=match)
        args.stage = "plan"
        preview.execute(args)
        args.stage = "reserve"
        preview.execute(args)
        args.approval = folder / "run-approval"
        probe = mock(runtime, "node")
        for field, value in (
            ("name", "postgres-data-live-db"),
            ("host_path", "/unexpected"),
            ("mount_path", "/other"),
        ):
            with patch.dict(api.volumes[0], {field: value}), test.assertRaises(pg.Refused):
                call("plan-start")
        api.variables = [{"key": "changed"}]
        with test.assertRaises(pg.Refused):
            call("plan-start")
        api.variables = []
        with patch.dict(api.rows[0], init_scripts=["modified"]), test.assertRaises(pg.Refused):
            call("plan-start")
        with patch.dict(incoming, state="CLOSED"), test.assertRaises(pg.Refused):
            call("start")
        assert api.sent == []
        call("plan-start")
        approved.side_effect = pg.gate.GateRefused("declined")
        with test.assertRaises(pg.gate.GateRefused):
            call("start")
        assert not list(folder.glob("*.runtime.json")) and api.sent == []
        approved.side_effect = approve
        api.lost_operation = "start"
        with test.assertRaises(TimeoutError):
            call("start")
        with test.assertRaises(pg.Refused):
            call("start")
        call("check-running")
        saved = next(folder.glob("*.runtime.json"))
        assert (
            json.loads(saved.read_bytes())["state"] == "ready"
            and probe.call_args.args[-1] == "ready"
            and api.sent == ["start"]
        )
        call("close-if-finished")
        assert api.sent == ["start"]
        if already_stopped:
            incoming["state"] = "MERGED"
            api.rows[0]["status"] = "exited:unhealthy"
            api.container_exists = False
            call("close-if-finished")
            record = json.loads(saved.read_bytes())
            assert record["state"] == "stopped" and record["stop_requested_by_kit"] is False
            call("close-if-finished")
            assert api.sent == ["start"]
            return
        api.rows[0]["status"] = "running:unhealthy"
        with patch.dict(incoming, headRefOid="b" * 40):
            args.approval.write_text("different")
            with test.assertRaises(pg.Refused):
                call("close-if-finished")
            assert api.sent == ["start"]
            plan = json.loads(next(folder.glob("*.plan.json")).read_bytes())
            approve(runtime.review(plan, "independent"), args.approval)
            api.lost_operation = "stop"
            incoming["headRefOid"] = commit
            with patch.object(
                runtime.time, "sleep", side_effect=lambda _: incoming.update(headRefOid="b" * 40)
            ) as wait:
                with test.assertRaises(TimeoutError):
                    runtime.watch(args)
                wait.assert_called_once_with(60)
            assert json.loads(saved.read_bytes())["state"] == "stop-attempted"
            runtime.watch(args)
            call("close-if-finished")
        assert api.sent == ["start", "stop"] and json.loads(saved.read_bytes())["state"] == "stopped"
        with test.assertRaises(pg.Refused):
            call("start")


def server_checks(folder):
    # Execute the shipped shell with synthetic CLI outputs, including daemon read failures.
    for name, body in {
        "curl": "echo 12",
        "docker": """case "$1" in
volume|ps) [ "${FAIL:-0}" = 0 ] || exit 1; printf '%s' "${ITEM:-}";;
inspect) if [ "$3" = '{{.Config.Image}}' ]; then printf '%s' "$IMAGE"; else printf '%s' "${MOUNT:-volume:postgres-data-independent:true}"; fi;;
exec) printf '%s' "${COUNT:-0}";;
*) exit 1;; esac""",
    }.items():
        p = folder / name
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(0o700)
    real = subprocess.run
    environment = dict(os.environ, IMAGE=pg.IMAGE, PATH=str(folder) + ":" + os.environ["PATH"])

    def ssh(command, **kwargs):
        return real(shlex.split(command[-1]), env=environment, capture_output=True, timeout=5)

    with (
        patch.object(runtime.subprocess, "run", side_effect=ssh),
        patch.object(pg, "tailscale_env", return_value={}),
    ):
        for mode in ("empty-volume", "stopped", "owned", "ready"):
            runtime.node(place, "independent", "testdb", mode)
        for mode, changed in [
            ("empty-volume", {"FAIL": "1"}),
            ("empty-volume", {"ITEM": "postgres-data-independent"}),
            ("stopped", {"FAIL": "1"}),
            ("stopped", {"ITEM": "independent"}),
            ("ready", {"IMAGE": "unrelated"}),
            ("ready", {"COUNT": "1"}),
            ("ready", {"MOUNT": "volume:postgres-data-live-db:true"}),
        ]:
            with patch.dict(environment, changed), test.assertRaises(pg.Refused):
                runtime.node(place, "independent", "testdb", mode)


with tempfile.TemporaryDirectory() as temp:
    operations(Path(temp))
    other = Path(temp) / "external"
    other.mkdir()
    operations(other, already_stopped=True)
    server_checks(Path(temp))
print(
    "Verified reserved PostgreSQL starts, initial isolation, stale revisions, changed approvals, stop-on-finish and response-loss recovery."
)
