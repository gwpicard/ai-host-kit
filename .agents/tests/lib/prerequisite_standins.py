"""Read-only boundaries for command tests whose subject follows preflight."""
from contextlib import ExitStack, contextmanager
from unittest.mock import patch


POLICY = dict(tagOwners={'tag:server':['autogroup:admin'], 'tag:container':['tag:server']},
    autoApprovers=dict(services={'tag:container':['tag:server']}),
    ssh=[dict(action='check',src=['autogroup:admin'],dst=['tag:server'],users=['root'])])


@contextmanager
def ready(flow):
    # Older commands have no preflight boundary to replace. Do not invent one:
    # baseline regressions must enter the command and inspect its behaviour.
    if not hasattr(flow, 'preflight'):
        yield
        return
    def read(self, method, url, token):
        assert method=='GET' and token=='synthetic-preflight-only'
        base='https://api.tailscale.com/api/v2/tailnet/-/'
        return {base+'acl':POLICY, base+'dns/preferences':dict(magicDNS=True),
                base+'settings':dict(httpsEnabled=True)}[url]
    with ExitStack() as stack:
        # Stored-value checks send token exchanges and provider reads; they
        # have their own tests. Older commands have no such step.
        if hasattr(flow.preflight, 'stored_values'):
            stack.enter_context(patch.object(flow.preflight, 'stored_values'))
        stack.enter_context(patch.object(flow.preflight,'bucket_read'))
        stack.enter_context(patch.object(flow.toolchain,'verify_tools'))
        stack.enter_context(patch.object(flow.preflight,'read_token',return_value='synthetic-preflight-only'))
        stack.enter_context(patch.object(flow.preflight.API,'request',read))
        yield
