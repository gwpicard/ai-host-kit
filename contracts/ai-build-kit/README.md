# Published AI Build Kit handover schema

AI Build Kit owns this published schema. AI Host Kit vendors it unchanged at
`handover.schema.json`. The [contract guide](../README.md) describes its use.

`upstream.json` pins the origin with exactly these fields:

| Field | Content |
|---|---|
| `repository` | `https://github.com/gwpicard/ai-build-kit.git`, the only allowed repository. |
| `ref` | A release tag such as `v1.3.0`, or the existing pre-release branch name. A release must point at the exact pinned commit. |
| `commit` | The full, lower-case 40-character commit ID. |
| `path` | The file's repository-relative path at that commit. |
| `blob` | The full, lower-case 40-character Git blob ID. |
| `sha256` | The lower-case SHA-256 of the file's exact bytes. |

The check reads the pin from `HEAD` and requires the working copy to match it.
For a release it fetches only the named tag and resolves it to its commit.
For an earlier branch pin it checks that the pinned commit belongs to the branch.
Both paths check the blob ID, SHA-256 and vendored bytes. Fetch or confirmation
failures return exit 2. A difference in the vendored bytes returns exit 1.

The command accepts no pin, file or transport overrides. Tests replace only
the transport through an internal Python argument; a local repository cannot
be named in the pin. Save an adopted pin and unchanged schema together.


## Compatibility with AI Build Kit v2.0.0

On 6 December 2026, the schema blob at AI Build Kit's `v2.0.0` was fetched
and compared with this pinned `v1.3.0` copy. Its bytes are identical: Git blob
`fdc401860c75279ccc10a576ffc615834585c086`, SHA-256
`3252aeec8f4ab73e894e86967e33795a33e8fed2abae7144ad0d74e4f0a34905`.
That comparison did not change the pin. This comparison covers the handover schema,
not every behaviour of either release.


## Schema 1.2

The current pin is AI Build Kit `v2.2.0`, commit
`9980e5fca4f70c8bb84934a7b6b4a3e868dc183c`. It adds optional outside services.
The schema is copied byte for byte through the confirmed upstream reader;
`upstream.json` owns its blob and SHA-256. Host Kit also checks that each
outside-service setting name occurs in `config`, and applies the published
`outsideServiceConfig` definition to those declarations. Schema 1.1 handovers
remain valid. Older Host Kit releases need an update to accept Supabase
handovers that omit the Host-managed database and sign-in declarations.
