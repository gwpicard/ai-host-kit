# Create and retire an empty place

This is the Coolify on Hetzner sequence. The [recorded trial](PROVEN.md)
defines which stages have been checked and their limits. Provider writes need
approval of their specific effect. The complete real-run record determines
whether the recipe can appear on the proven menu.
Run it from the person's private place repository, never the kit source.

The person first provides a recorded Coolify on Hetzner choice in
`hosting/place-record.json`, their organisation and region, an existing SSH
public key, the server type, an existing Object Storage bucket and key path,
and the name of the state-key custodian. Copy `setup.example.json` into that
repository and replace its non-secret example settings. Never put a key,
password or token in that file. Record the actual tailnet key expiry and
confirm that it uses the shortest available expiry that covers apply: one day,
Tailscale's shortest option.

## Select a separate Cloud project

Use a separate Hetzner Cloud project for each Place created by this module.
The module creates a firewall with the fixed name `coolify`; that name must be
available in the selected project. A different Place name does not rename the
firewall. Check the selected project and existing resources before planning.

If another Place already uses that firewall name, stop and select a separate
project and its project-scoped token. Do not delete, import, adopt or rename
another Place's firewall to make the new plan proceed. Keep each Place's state
key, ownership labels and saved plans separate. Creating the project and token
needs the owner's specific approval. It does not replace the separate bucket,
credential and tailnet access decisions.

Console work has its own approvals. The person approves creating a project
token for the selected Hetzner project, a storage key for the selected bucket,
and a single-use, pre-approved `tag:server` Tailscale auth key for a persistent
node. The auth key must not be reusable or ephemeral. The person reviews the
tailnet's server SSH grants, MagicDNS, HTTPS and service approval policy. A
separate approval covers creating the docktail OAuth client and its abilities
to register services. Keep its ID and secret in the person's password manager.
The person also provides a read OAuth credential for Tailscale, a test
domain for the later public-lane run and the separately kept state passphrase.
This empty-place canary uses the tailnet domain; the test domain is not changed.

Copy `secrets.example.env` to `~/.config/ai-host-kit/places/<place-name>.env`,
outside every Git repository. Set mode 600 with `chmod 600` before adding
values. The file must be a regular file owned by you, with no symlink and no
group or other permissions. The kit checks these conditions before reading it.
The [console page map](console-pages.json) owns URLs, menu paths, buttons,
fields and one-time value warnings, keyed by provider and checked version.
Before collecting any console value, run the relevant entry through
`python3 "$RECIPE/scripts/setup.py" console --page provider.entry`. Add `--no-open` to print the same dated entry when a browser tool will navigate or the person will follow the steps manually.
It prints the entry and opens its URL with the system opener. On macOS the
page opens in the background, so the terminal keeps the keyboard; switch to
the browser yourself, then come back to type. Coolify entries
also take `--address` with the checked tailnet IPv4 address and `--config`
with the non-secret setup settings. Missing-value prompts do the same.
The template names the entry for each value. Use plain `KEY=value` lines and full-line comments. There is
no shell expansion, quote removal or `export` syntax. Do not source this file.
An optional `op://vault/item/field` value is resolved by `op read`; install and
unlock the 1Password CLI first. Its output and errors are withheld.

`setup.json` names the non-secret path in `secrets`; omission uses the default
above. `root` retains that path in progress. Every command accepts `--secrets`
to override it. `check.py`, `lane.py` and standalone `retire.py` also read the
path from `--config` (default `setup.json`), then use the place-name default.
A missing file or blank field falls back to the terminal prompt. Unsafe files
are refused. File values are never printed. Hidden prompts acknowledge receipt
without displaying any part of the value. All local inputs are collected
before recording an attempt or spending approval. An input refusal leaves neither a receipt nor an uncertain
marker. A write or failed read-back after an attempt still needs inspection.

With all required values in the file, `init`, `plan`, `plan-destroy`, `summary`,
`bootstrap`, `discover` and `check.py` can run from the coding agent's shell.
Approvals and typed claim and retirement confirmations still require the
person's foreground terminal. When a value is missing and no terminal can ask
for it, the command names the missing value and stops; it does not ask for
approval. See the [approval limits](https://github.com/gwpicard/ai-host-kit/blob/main/docs/PROMISES.md#protected-place-secrets)
for the Claude Code deny rule and the limits of that boundary.

### Save the new Coolify team token

Before the person creates the team token, give them the exact protected file
path selected by `--secrets`, or by `setup.json` or progress when there is no
override, and help them open it for editing.
Copy any command for opening the file before copying the token: copying that
command replaces the clipboard. The coding agent leaves credential creation,
copying and editing to the person.

Follow `coolify.team-token` in the console page map for permissions and team
access. While the one-time token dialog is still open, the person copies the
token into `COOLIFY_TEAM_TOKEN=` in that protected file, saves it and closes
the editor. Keep the token dialog open until `secrets-status` reports the
field set, the native guide shows the authenticated team and the person
confirms that team. When no guide is running, use an authorised `check-secrets` read instead.
Do not run `check-secrets` while the guide holds the progress lock. A set field
alone does not verify the token. Never print the token or put it in chat.

In the native guide, save the token before typing `claimed <place-name>`.
The guide reloads the protected file after that confirmation. Explain this
sequence before the person creates the token. A hidden token prompt uses
the value only for the current process; it does not save it for later checks
or deployment. Do not describe successful hidden entry as a saved credential.

An already-running legacy claim does not reload the edited file. If it asks
for the token, paste it at that hidden prompt from the still-open dialog.
Verify the saved value with `check-secrets` after the stage releases its lock.

If the one-time dialog has closed and the token was not retained, prepare
one replacement with the same reviewed permissions and team access. Have the
person save and verify it before closing its dialog. A lost token does not
require repeating the completed Place setup or administrator claim.

### Check the protected values

Use `setup.py secrets-status --config setup.json` before provisioning, or
`setup.py secrets-status --progress "$PROGRESS"` after preparing the root.
It lists each supported name, whether it is set or blank, and the commands
that use it. A stored reference counts as set. This reads the protected file
locally using its normal permission checks. It makes no provider or password
manager calls. Use this command for the inventory and keep the file closed.

After permission for provider reads, `check-secrets` tests each value in the
protected file that a read can test, and reports one line per value: a public
ID part where one exists, the HTTP status and passed, failed or not checked.
It never prints a value or a reply body, never prompts, and changes nothing.

```sh
python3 "$RECIPE/scripts/setup.py" check-secrets --progress "$PROGRESS"
```

| Value | Test |
|---|---|
| Tailscale read credential | Token exchange for the read scopes preflight uses |
| docktail credential | Token exchange naming no scope, as docktail 1.8.6 does, so Tailscale grants the credential's own scopes. The token is discarded unused. |
| Tailscale auth key | Its key ID only. A key cannot be tested without spending it. |
| Coolify team token | `GET /api/v1/team` over the tailnet, once bootstrap has recorded the address |
| Hetzner project token | `GET /v1/locations` |

The command exits with status 1 when a test fails. A value missing from the
file is reported as not checked.

### Prompt visibility

This table owns prompt visibility for the Place flow. Shown input appears as
it is typed, and backspace corrects it. Each burst of input, such as a paste,
is checked for secret-shaped text before it is displayed; text that fails is
refused, and anything already displayed is erased. Confirmations with known
text, such as the place name and `claimed <place-name>`, quote that text
exactly. A key that cannot continue it is ignored with a bell, and typing
continues; a paste is taken whole only when it continues the text, so a wrong
paste shows nothing. Enter on incomplete text asks once more, and a second
Enter refuses. The approval checksum works the same way for characters that
cannot be part of a checksum. A complete checksum that differs is asked for
once more; a second difference refuses. Enter alone, Ctrl-C or Ctrl-D cancels
either prompt. A refused or cancelled prompt records no approval and spends
none. The check can reject harmless text and cannot detect every secret. Each
prompt names its visibility.

| Input | Visibility |
|---|---|
| State passphrase, Hetzner project token, storage secret key, one-off Tailscale auth key, Coolify team token, Tailscale API token, read and docktail OAuth secrets | Hidden; receipt acknowledged without displaying any part of the value |
| Storage access key, read and docktail OAuth client IDs | Shown identifiers |
| Place name at retirement, approval checksum and words, `claimed <place-name>` | Shown as typed; foreground terminal required |

After approval for local downloads and installation, run
`python3 "$RECIPE/scripts/setup.py" install-tools`. It installs OpenTofu
1.13.2 and the pinned Python environment under `~/.local/share/ai-host-kit/`.
It compares published and pinned OpenTofu checksums, permits only Python
wheels and verifies installed versions. It reports each verification and
refuses existing tool destinations. If installation fails, it names the failed
step and remaining folders. It removes nothing. Inspect and remove existing
tool destinations before retrying, or use `--tools-home` with a new home. It
checks checksums over HTTPS, without release signatures.
Install Tailscale separately. Put the printed opentofu and venv/bin folders on
PATH. Node and npm are not needed: the kit calls Coolify's API itself. A
`coolify-mcp-3.10.1` folder left by an earlier kit is no longer used; review it
before deleting it.

Use the `tailscale.read-credential` entry for the recommended read OAuth route.
It has Services Read plus the read scopes required for policy, DNS and HTTPS
preflight. The kit exchanges it for a short-lived token with only the command's
read scopes. Keep it separate from docktail's write credential. The
`tailscale.access-token` fallback has the creating user's full API permissions,
including permitted writes and deletions. It is not read-only. Use one day and
revoke it after setup. An OAuth failure never silently falls back to that token.

docktail 1.8.6 runs unmodified with its observed `update_check=true`: an outbound
version check, not an automatic upgrade. This recipe retains it because an off
switch has not been verified against this version. The create and start effects
name that traffic before approval. No model or agent is installed on the server.

Set these non-secret paths in the person's shell. The kit chooses new numbered
plan and approval files under `~/.local/share/ai-host-kit/plans/<place>/`,
outside every repository. It records the current paths in the progress file;
shell variables do not select them. Both `plans/` and the place folder must
belong to you with mode 700. The kit creates them that way, but a folder made
by hand or by an earlier kit version may have mode 755. Planning then refuses,
names the folder, its owner and mode, and prints the `chmod 700` command; it
never changes a mode itself. Such a folder can hold older saved plans with
spent auth keys. Keep encrypted state in the selected bucket, with its
passphrase elsewhere.

```sh
cd "$PLACE"
SETUP="$RECIPE/scripts/setup.py"
PROGRESS="$PLACE/hosting/place-progress.json"
```

`PLACE`, `RECIPE` and `GATE` are supplied as
absolute paths by the person. `RECIPE` is the installed host-fit recipe folder;
`GATE` is the installed setup-hosting scripts folder.
`SERVER_UUID` and `DESTINATION_UUID` are non-secret values read from the newly
created place, not invented in advance.

## First real run: create

1. Prepare the local root for review. This creates no provider resources.

   ```sh
   python3 "$SETUP" root --config "$PLACE/setup.json" --progress "$PROGRESS"
   ```

   Review `hosting/tofu/`, its module snapshot and `backend.json`. The person
   approves initialisation against that exact bucket, key, endpoint and region,
   then runs the next command. It reads the state passphrase
   and storage key pair from the protected file, prompting for missing values. It does not create the bucket or migrate state.

   ```sh
   python3 "$SETUP" init --progress "$PROGRESS"
   ```

2. After permission for provider reads, run preflight, then save a real plan
   and show its summary. `plan` repeats preflight before collecting the auth key
   or saving any plan. Preflight checks pinned tools, the signed bucket HEAD
   read, tag ownership, service auto-approval, administrator root SSH,
   MagicDNS and HTTPS certificates. Missing prerequisites refuse planning and
   name the map entry and only the missing policy lines. An allow-all grant is
   reported as a notice with a narrower canary proposal, as guidance for
   narrowing access rather than a failed prerequisite; it is not edited.
   Preflight tells apart a storage timeout or provider error, which needs a
   retry, from a refused key pair or a missing bucket. It also tells apart a
   Tailscale read credential that was never supplied, one the token endpoint
   rejected, and a read that failed for lack of scope. When the protected file
   holds the docktail credential or the project token, preflight also tests
   them as `check-secrets` does and refuses planning if either fails. Adding a narrow grant
   does not cancel an existing broad grant. The person reviews and approves
   each policy change in the console. Bucket reachability does not prove
   versioning, retention, object-write permissions or lock behaviour.
   The one-day Tailscale auth key is the last value. Create it after preflight
   passes, just before `plan`: its day starts at creation, it works once and
   the saved plan embeds it. When the key is neither in the file nor typed at
   a terminal, `plan` refuses after preflight with that reason and the console
   entry, before any other prompt or plan. Before saving the plan, `plan`
   prints the key's public ID, the `<ID>` in `tskey-auth-<ID>-...`. Compare it
   with the newest key in the Tailscale console; a different ID means an older
   key is in the file.
   The plan command reads the passphrase, project token, one-off tailnet
   key and storage pair from the protected file. Summary and approval need the
   passphrase and same storage pair. Missing values use prompts. The one-off key is in Hetzner user data and encrypted plans
   and state; server cloud-init copies can remain. The summary says these
   copies cannot be recalled and why a spent or expired key is worthless.

   ```sh
   python3 "$SETUP" preflight --progress "$PROGRESS"
   python3 "$SETUP" plan --progress "$PROGRESS"
   python3 "$SETUP" summary --progress "$PROGRESS"
   ```

   The summary shows resource names, server type, location, image, labels,
   IPv4 and IPv6 settings, and firewall ports and sources. Secrets, user data
   and sensitive or unknown values stay withheld. It ends with the checksum.
   When a newer plan supersedes one for the same place and operation, the kit
   offers cleanup. Run `prune-plans --progress "$PROGRESS"` through `"$SETUP"`
   to review the files. Enter keeps them; typing `delete` removes only the
   listed plans and identity sidecars. A plan can hold a spent key. Approval
   records and receipts remain. Cleanup never runs automatically.

3. The person reviews the exact summary and runs approval themselves, typing
   its checksum alone, shown as typed. Enter alone cancels. Their own words
   are optional and are shown after checks for secret-shaped text. Only that
   saved plan may be applied. Apply
   reads the passphrase, project token and storage pair from the same file.

   ```sh
   python3 "$SETUP" approve --progress "$PROGRESS"
   python3 "$SETUP" apply --progress "$PROGRESS"
   ```

4. Cloud-init takes several minutes. After permission for reads, run bootstrap.
   It finds the approved node name in the person's local Tailscale client and
   waits for cloud-init to finish. No match or several matching nodes stops it.
   This step neither fixes the node nor installs anything.

   ```sh
   python3 "$SETUP" bootstrap --progress "$PROGRESS"
   ```

   If needed, supply a checked tailnet IPv4 address with `--address`.
   Immediately after apply, the new node may not have joined yet. If bootstrap
   reports no matching node, wait for that exact new Place name to appear in
   the local Tailscale peer list, then repeat only the bootstrap read. Do not
   apply again or substitute an unchecked address.
   Bootstrap still requires the
   Hetzner instance ID to match, the node name and address to match, the key
   file to be gone, `tag:server`, disabled node-key expiry, Tailscale SSH and
   completed cloud-init and a healthy Coolify container. It waits up to twenty
   minutes for cloud-init, with progress. A failed row reports its reason and,
   where recognised, the failed cloud-init module. A failed Tailscale SSH read
   is retried within the same twenty minutes, with progress. After that,
   bootstrap stops with the last reason, such as the `tailscale ssh` exit
   status; command output is withheld. The kit passes only `PATH` and `HOME`
   to the Tailscale command, which needs `HOME` on macOS.

5. From here, the native guided operation reviews the nine remaining stages
   together. Read `setup-hosting/operations.md` beside the installed Host skills,
   then use `guide --progress "$PROGRESS" --operation` with this recipe's
   installed setup path. It still pauses for administrator ownership, 2FA and
   the protected team token. Follow [the token save sequence](#save-the-new-coolify-team-token)
   before the person confirms the claim. Its fresh hosted proof remains required before
   advertising the new first-journey approval count.

   The legacy guided command below runs every
   remaining stage in order: the administrator claim, discovery of the
   localhost server and its destination, then `project` through `record`. For
   each stage it prepares the effect, shows it and waits for the person to
   type its checksum in their own foreground terminal, then runs that stage
   once, with the same checks, receipts and locks as the manual commands. It
   refuses to start without a foreground terminal and never approves for the
   person. The steps below say what each stage does and when to act in Coolify
   or a console.

   ```sh
   python3 "$SETUP" guide --progress "$PROGRESS"
   ```

   It stops at the first refusal, failure or uncertain result. For an
   uncertain result it prints the exact reviewed recovery commands and never
   retries the write. Running it again continues from progress: a stage that
   was prepared but not approved is prepared again. An approval that no
   attempt used is shown with its time and words, and is used only after the
   person types its checksum again: an approval file is plain JSON that any
   program able to write the folder could create. Effect and approval files
   go in the current folder, or in `--stage-files`, as `<stage>-effect.json` and
   `<stage>-approval.json`. A path holding a spent effect is kept as evidence,
   and the next numbered name, such as `claim-2-effect.json`, is used.
   Discovery reads Coolify's server list. It needs exactly one server named
   `localhost` with a loopback address or `host.docker.internal`, and exactly
   one destination on it, the standalone Docker destination `coolify`;
   otherwise it stops and asks for
   `--server-uuid` and `--destination-uuid`, read in Coolify. Pass `--secrets`
   when the protected file is not at its recorded path. The manual commands
   below remain available for any single stage.

6. Prepare and approve the first-administrator effect. The person runs the
   approval command, then the run command. The runner reads the Hetzner project
   token, resolves any stored Coolify token and checks the closed firewall
   before recording an attempt. Under
   that approval it restarts the `coolify` container over Tailscale SSH and
   waits for health, then displays the tailnet `/register` address. The person
   has ten minutes from the restart to create the first administrator. Nothing
   is public. The password goes only into Coolify.

   Follow map entries `coolify.claim`, `coolify.two-factor`,
   `coolify.api-access` and `coolify.team-token`. The runner prints them and
   opens them in the background before its prompt, so the terminal keeps the
   keyboard. The run command then asks the person to type exactly
   `claimed <place-name>`, quoted in the prompt, and asks for that token. It
   requires registration to redirect to this instance's login page and the
   authenticated team read to succeed. A closed setup window is
   reported as not claimed, with its consumed receipt retained. Prepare a new
   effect and obtain fresh approval to restart and reopen the window. An HTTP
   429 is not a completed claim; inspect it before reviewed recovery.

   ```sh
   python3 "$SETUP" prepare --progress "$PROGRESS" --step claim --effect "$PLACE/claim-effect.json"
   python3 "$GATE/approval_gate.py" approve-effect "$PLACE/claim-effect.json" "$PLACE/claim-approval.json"
   python3 "$SETUP" run --progress "$PROGRESS" --step claim --effect "$PLACE/claim-effect.json" --approval "$PLACE/claim-approval.json"
   ```

7. Read the localhost server and Docker destination identities in Coolify.
   Use map entry `coolify.destination` before collecting either identifier.
   After permission for reads, select them here. The API read-back refuses a
   server unless its name is `localhost` and its address is `127.0.0.1`,
   `localhost` or `host.docker.internal`, the built-in address in Coolify 4.7.5.
   It also refuses a destination outside that server.

   ```sh
   python3 "$SETUP" discover --progress "$PROGRESS" --server-uuid "$SERVER_UUID" --destination-uuid "$DESTINATION_UUID"
   ```

8. The following helper prepares one effect, lets the person approve it in
   their foreground terminal, then performs that one stage. The person calls
   it separately for each line below. Do not run a loop or approve on their
   behalf. Each run reads the Coolify token from the file or prompts if it is missing. The API has no current-token
   abilities route; the script says when scope remains a declaration. Check
   the actual token's scopes and whole-team access in Coolify before proceeding.

   ```sh
   stage() {
     python3 "$SETUP" prepare --progress "$PROGRESS" --step "$1" --effect "$PLACE/$1-effect.json" &&
     python3 "$GATE/approval_gate.py" approve-effect "$PLACE/$1-effect.json" "$PLACE/$1-approval.json" &&
     python3 "$SETUP" run --progress "$PROGRESS" --step "$1" --effect "$PLACE/$1-effect.json" --approval "$PLACE/$1-approval.json"
   }
   stage project
   stage docktail
   stage oauth-id
   stage oauth-secret
   stage start-docktail
   stage register
   stage start-register
   stage record
   ```

   A refused or cancelled approval writes no approval file. Running the
   helper again prepares the same stage at the same path: `prepare` replaces
   an effect that has no approval beside it and no attempt receipt. It refuses,
   and names the reason, when an approval for that effect is in the same
   folder or the effect has an attempt receipt, which recovery needs.

   `project` creates only the infrastructure project. `docktail` creates its
   unmodified container definition with Docker and Tailscale socket access.
   The two OAuth stages separately approve storing each prompted value in
   Coolify's runtime environment. Each reads the key first, updates it with
   `PATCH` if present and creates it with `POST` only if absent. Coolify
   creates empty keys while parsing Compose, so a duplicate create would fail.
   Coolify 4.7.5 finds a service variable by key alone, whatever its preview
   scope, so the stage writes only when there is no row or exactly one
   production row; otherwise it sends nothing. The kit reduces every read
   inside its local transport to set or unset and deployment flags, and
   discards the write reply, which echoes the value; no value reaches command
   output. The read-back requires exactly one production row that is set,
   runtime on and not preview. The write sends only the key and value.
   Coolify 4.7.5's service variable routes drop build-time, runtime and
   preview flags unread, so the kit refuses to send them, and Coolify keeps
   the build time it set while parsing Compose. Build time only feeds image
   builds. The read-back accepts it because the kit's own docktail definition
   pulls a pinned image and has no `build:` section; for any definition with a
   build step it still requires build time off.
   `start-docktail` approves its ability to
   reconcile labelled Tailscale services. `register` defines the pinned canary
   with no published ports. `start-register` lets docktail advertise it to the
   people allowed by the reviewed tailnet policy. Registration stages ask for
   the separate Tailscale read credential and refuse different write-once service ports.
   Map entries `tailscale.docktail-credential` and `coolify.docktail-variables`
   own credential creation and any separately approved manual variable entry.
   Both OAuth stages first exchange the whole docktail pair with Tailscale, as
   docktail does. If Tailscale rejects it, the stage stops before any Coolify
   read or write and before recording an attempt, so its approval stays unused.
   `record` waits up to five minutes, with progress, for reconciliation and a
   certificate under the existing policy. If policy needs changing, stop for
   a separate specific approval. It requires the control-plane TCP 443
   definition and an HTTPS 200 in this server's tailnet, then replaces only the
   unchanged choice draft. It preserves the choice and records plumbing IDs.
   All read-only checks and record validation run before consuming approval or
   marking this local write uncertain. A failed readiness check leaves both
   progress and the choice unchanged. If the canary definition never appears,
   the timeout names a likely cause: docktail may lack a working Tailscale
   credential. It points to `check-secrets` and to the read-only map entry
   `coolify.docktail-logs`, where a 401 or 403 from Tailscale shows.

9. After permission for reads, run the place checks and review every row.

   ```sh
   python3 "$RECIPE/scripts/check.py" --record "$PLACE/hosting/place-record.json"
   ```

10. A public-lane test has a separate effect approval naming the selected ports.
   Preparation reads and shows the current firewall rules. Approval binds those
   rules, the requested ports, the receipt generation and one attempt. Keep
   `hosting/place-attempts/` and `hosting/place-attempts-generation.json`:
   receipts consume approvals before writes and retain uncertain results.
   The generation also lives in setup progress and the created place record.
   Apply refuses a missing or replaced journal, including a copied directory.
   Inspect the live state and obtain fresh approval through reviewed recovery.
   Deleting or replacing that directory does not revive an old approval, but
   restoring its earlier contents in place does: the receipts are local files,
   so anyone who can rewrite them can undo their record. Keep them as they are
   and never restore them from a backup. Local operations hold
   exclusive place and firewall locks through observation, comparison, write
   and read-back. A competing operation refuses plainly. These locks cover
   cooperating kit processes on this computer, not console or remote writers.
   After closure or a failed read-back, inspect the live rules, prepare a new
   effect at a new path and obtain fresh approval before applying again.

   This example opens TCP 80 and 443 to the internet, with no tool deployed.
   Coolify's proxy (`coolify-proxy`, Traefik) already listens on host ports 80
   and 443, so it answers from the internet once they open: HTTP 503 until a
   tool is routed. The lane effect names this. Approve that reachability
   explicitly. Other ports are refused. The command reads the project token
   and Coolify read token from the file, prompting for missing values, and
   saves a new record.
   The person reviews and adopts that local record before checking again.

   ```sh
   python3 "$RECIPE/scripts/lane.py" prepare --record "$PLACE/hosting/place-record.json" --lane public --port 80 --port 443 --effect "$PLACE/public-effect.json"
   python3 "$GATE/approval_gate.py" approve-effect "$PLACE/public-effect.json" "$PLACE/public-approval.json"
   python3 "$RECIPE/scripts/lane.py" apply --record "$PLACE/hosting/place-record.json" --lane public --port 80 --port 443 --effect "$PLACE/public-effect.json" --approval "$PLACE/public-approval.json" --new-record "$PLACE/hosting/place-record-public.json"
   mv "$PLACE/hosting/place-record-public.json" "$PLACE/hosting/place-record.json"
   python3 "$RECIPE/scripts/check.py" --record "$PLACE/hosting/place-record.json"
   ```

   `check.py` expects each approved port to connect and reports the HTTP
   status that answers there, without reading the body. Record whether the
   outside probes actually match; do not turn a mismatch into a pass or tick
   the real-run outcome without the required evidence.

## Second real run: retire

There must be no live tool to export in this slice. From the same private place
repository, after separate permission for retirement reads, save and show a
destroy plan. The person supplies the passphrase, project token and storage
pair. The same project token must be supplied for plan and apply; its digest is
bound to the exact saved-plan checksum in local progress, never printed.
The spent auth key is not requested; a synthetic unused input satisfies
the required variable while planning deletion.

```sh
python3 "$SETUP" plan-destroy --progress "$PROGRESS"
python3 "$SETUP" summary --progress "$PROGRESS"
python3 "$SETUP" approve --progress "$PROGRESS"
python3 "$SETUP" retire --progress "$PROGRESS" --choice "$PLACE/hosting/place-record.json"
```

The person reviews and approves the exact destroy summary themselves, then
types the exact place name at retirement. Destruction loses the server disk
and its containers. The wrapper accepts only the three owned deletions,
checks live ownership and applies those exact encrypted saved bytes. It lists
remaining Cloud resources, including snapshot and backup images and resources
it did not own. The printed page-map entries name the service, machine, docktail
and read OAuth credentials, and fallback API token that may remain, with their
pages and removal buttons. Review Object Storage and DNS through
`hetzner.leftovers`. After destruction, every category is reported as listed, empty or
unchecked. An unreadable category leaves retirement incomplete with exit status
2; the later console checks are still printed. No leftover is removed
automatically. Keep the state and its key until recovery and retained copies
have been reviewed. Each further console
removal needs its own approval naming the data or access it removes.

When destruction completes, every inventory category is readable and none
lists a destroyed server, firewall or SSH key, retirement records itself in the
progress file. It adds an entry to `retired` with the time, mode, saved-plan
checksum and listed inventory. The applied flag, outputs, completed stages,
saved plan and approval, and the Coolify and tailnet fields of the destroyed
server move into that entry. The progress file then counts the place as not
applied, so a new create starts again at `plan`. Receipts and the journal
generation stay unchanged. This works the same for `retire` and
`retire --partial`. If a category is unreadable or still lists an owned
resource, the place still counts as applied. The attempt is added to
`retirement_incomplete`, and `plan` refuses with that reason.

`plan` and `approve` refuse a new create while progress counts the place as
applied, before preflight runs. `bootstrap`, `discover` and later stages refuse
once retirement has cleared the record and outputs. After the `record` stage,
the choice file holds the created record, which keeps the original choice.
When a full retirement completes, the kit rebuilds the choice draft from that
record and restores it only when its fingerprint matches the one progress was
prepared with. It keeps the retired record beside it as
`place-record.retired-<date>.json`, so the same place can be planned again. If
the fingerprint or the server differs, both files stay as they are, the
command says so, and `plan` refuses until the recorded choice is restored or a
new root is prepared.

### Progress after an older retirement

Retirement with an earlier kit version left the applied flag and outputs in
the progress file. `plan` and `approve` now refuse a new create for that file,
with the reason. The kit does not change the file for you. Confirm in the
Hetzner console that the server, firewall and SSH key named in its outputs are
gone, then ask for a reviewed reset of the progress file. Keep a copy of the
file, and keep receipts, approvals and the journal unchanged.

## If a stage fails

Stop. The first line of the error names the kit's own reason when its text
holds no value, such as a gate refusal or `do not apply a place twice`.
Output from OpenTofu, providers and libraries stays withheld. Before apply,
the runner has prepared local files only. After attempted
apply, the server, firewall and SSH key may exist. The progress file records
an uncertain write before it is sent and blocks later writes if its result is
unknown. Inspect the provider and Coolify records, with permission for those
reads, before deciding what to do. Do not clear the marker and retry blindly.

### Reviewed stage recovery

Keep the original effect, progress, receipt and journal generation. Recovery
holds the same place and firewall locks as a write. It binds the original
effect and uncertain receipt to a separate recovery effect, which the person
reviews and approves. It refuses a replaced journal, a changed effect or a
closed receipt. A spent write approval never authorises recovery or a retry.

For an uncertain administrator claim, prepare and approve the local recovery:

```sh
python3 "$SETUP" prepare-recovery --progress "$PROGRESS" --step claim --attempt-effect "$PLACE/claim-effect.json" --effect "$PLACE/claim-recovery.json"
python3 "$GATE/approval_gate.py" approve-effect "$PLACE/claim-recovery.json" "$PLACE/claim-recovery-approval.json"
python3 "$SETUP" recover --progress "$PROGRESS" --step claim --attempt-effect "$PLACE/claim-effect.json" --effect "$PLACE/claim-recovery.json" --approval "$PLACE/claim-recovery-approval.json"
```

The command reads both tokens and repeats the closed-firewall read,
registration redirect and authenticated team read, checks reported token
abilities when available, and asks for `claimed <place-name>`. Only a complete
pass records the claim as done and completes its receipt. A failure leaves
the stage uncertain and reports the failed check or HTTP status. It changes
no account or inbound firewall rule.

For an uncertain `oauth-id` or `oauth-secret` stage, inspect the variable in
Coolify, then prepare and approve a recovery that only reads. Set `STEP` to
the uncertain stage:

```sh
python3 "$SETUP" prepare-recovery --progress "$PROGRESS" --step "$STEP" --attempt-effect "$PLACE/$STEP-effect.json" --effect "$PLACE/$STEP-recovery.json"
python3 "$GATE/approval_gate.py" approve-effect "$PLACE/$STEP-recovery.json" "$PLACE/$STEP-recovery-approval.json"
python3 "$SETUP" recover --progress "$PROGRESS" --step "$STEP" --attempt-effect "$PLACE/$STEP-effect.json" --effect "$PLACE/$STEP-recovery.json" --approval "$PLACE/$STEP-recovery-approval.json"
```

The command reads the Coolify token and requires the team recorded at the
attempt. It then reads the docktail service variables through the same
reduced transport as the stage read-back and applies the same check. Only a
pass records the stage as done and completes its receipt. A failure names the
failed condition, never a value, and leaves the stage uncertain. Recovery
sends no value and changes nothing in Coolify. If the variable is wrong,
recovery cannot repair it; a manual edit needs its own approval.

For an abandoned attempt, use `--abandon` on both recovery commands. Set
`STEP` to the failed stage and use new recovery paths:

```sh
python3 "$SETUP" prepare-recovery --abandon --progress "$PROGRESS" --step "$STEP" --attempt-effect "$PLACE/$STEP-effect.json" --effect "$PLACE/$STEP-recovery.json"
python3 "$GATE/approval_gate.py" approve-effect "$PLACE/$STEP-recovery.json" "$PLACE/$STEP-recovery-approval.json"
python3 "$SETUP" recover --abandon --progress "$PROGRESS" --step "$STEP" --attempt-effect "$PLACE/$STEP-effect.json" --effect "$PLACE/$STEP-recovery.json" --approval "$PLACE/$STEP-recovery-approval.json"
```

Abandonment requires the runner's durable evidence that it never dispatched
the write, or a complete Coolify inventory in the same team recorded in the
receipt showing that the named project or service creation is absent. An
older receipt without that team identity cannot use the absence route.
A start acknowledgement, a stopped container or
masked environment values cannot prove absence of a write. Without suitable
evidence, recovery refuses and keeps the uncertainty. The administrator claim
and the OAuth variable stages have their own completion routes above.

On success, recovery retains the old receipt as `not-written` and appends the
abandoned attempt and reason to progress. That changes the next effect's
checksum. Prepare a new effect at a new path and obtain fresh approval before
running the stage. Keep the old effect and approval; neither can be reused.
Recovery also accepts the matching uncertain receipt if a crash happened
before progress could be marked uncertain. If a recovery itself stops during
its local writes, keep all evidence for inspection; do not restore receipts
from an earlier copy.

### Effects from a kit that used the MCP package

Earlier kits wrote to Coolify through the `@masonator/coolify-mcp` package,
and their Coolify write effects name an MCP tool. This kit calls Coolify's
API directly, so those effects name the API request instead and have a
different checksum. A prepared but unused effect from an earlier kit is
refused before anything is sent. Prepare that stage again and approve the
new effect. An uncertain attempt recorded by an earlier kit keeps its original
effect and receipt; the recovery commands above accept it unchanged, and
their reads and proofs are the same.

After bootstrap, export a fresh candidate record for retirement without
claiming that setup finished:

```sh
python3 "$SETUP" candidate --progress "$PROGRESS" --config "$PLACE/hosting/place-candidate.json"
```

Use the retire sequence with `--choice` pointing to that candidate. If apply
was partial and bootstrap never passed, use the partial retirement mode:

```sh
python3 "$SETUP" plan-destroy --partial --progress "$PROGRESS"
python3 "$SETUP" summary --progress "$PROGRESS"
python3 "$SETUP" approve --progress "$PROGRESS"
python3 "$SETUP" retire --partial --progress "$PROGRESS"
```

These commands read the state passphrase, project token and storage pair from
the protected file, prompting for missing values. Partial mode reads the encrypted state into
a recovery record in the progress file. It accepts only resources at the kit's
three generated addresses, checks their live identities, names and ownership
labels against that record, requires the typed place name and applies only
the deletions in the approved saved plan. A resource outside those addresses
is refused. Keep the state and request a reviewed recovery step if credentials
or state are unavailable. A failed command may have created resources.


## Stage repair boundary

Normal setup uses the saved-plan approval and `guide --operation`, as described
in [guided operations](../../setup-hosting/operations.md). The stage examples
in this guide are repair references. Add `--repair` to `prepare`, `run`,
`prepare-recovery`, `recover` and a guide without `--operation`. They warn that
restoring an earlier local journal can revive a used approval. Lane changes
have no guided equivalent and retain that warning and their separate approval.
