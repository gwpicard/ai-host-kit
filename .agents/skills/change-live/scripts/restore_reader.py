"""Build a local recovery reader from one checked-in portable starter revision."""

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

sys.dont_write_bytecode = True
from restore_drill import Scratch, Refused, require, run, save

NODE = "node:22.23.2-alpine3.23"
NODE_DIGEST = "sha256:72c5815a06aed9a2273aea5628d74d348af57843a7b547af2fe53dd3e4b95261"
PROBE = Path(__file__).with_name("restore_file_port.mjs")
# Only the dependency stage can use the network. The source and test driver
# are added after npm finishes. No application lifecycle scripts are run.
DOCKERFILE = f"""FROM {NODE}@{NODE_DIGEST}
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund --ignore-scripts && npm cache clean --force
COPY src ./src
COPY restore_file_port.mjs ./
RUN --network=none node --input-type=module -e "import {{build}} from 'esbuild'; await build({{entryPoints:['restore_file_port.mjs'],bundle:true,platform:'node',format:'esm',target:'node22',packages:'external',outfile:'reader.mjs',plugins:[{{name:'server-only',setup(b){{b.onResolve({{filter:/^server-only$/}},()=>({{path:'marker',namespace:'noop'}}));b.onLoad({{filter:/.*/,namespace:'noop'}},()=>({{contents:''}}))}}}}]}})"
USER node
ENTRYPOINT ["node","/app/reader.mjs"]
"""
LABEL = "org.ai-host-kit.restore-source"


def build(repo, commit, receipt):
    require(
        not receipt.exists() and re.fullmatch("[0-9a-f]{40}", commit),
        "Choose a full source commit and new receipt.",
    )
    top = Path(run(["git", "-C", str(repo), "rev-parse", "--show-toplevel"]).decode().strip()).resolve()
    require(
        repo.resolve() == top
        and run(["git", "-C", str(repo), "rev-parse", commit + "^{commit}"]).decode().strip() == commit,
        "Use the tool repository root and its exact commit.",
    )
    dockerfile = run(["git", "-C", str(repo), "show", commit + ":Dockerfile"]).decode()
    require(
        f"FROM {NODE} AS dependencies" in dockerfile.splitlines(),
        "This reader builder supports the portable starter’s pinned Node runtime.",
    )
    handover = json.loads(run(["git", "-C", str(repo), "show", commit + ":hosting/handover.json"]))
    from file_backup import pg

    handover_hash = pg.fingerprint(handover)
    context = io.BytesIO()
    with tempfile.TemporaryFile() as tracked, tarfile.open(fileobj=context, mode="w") as archive:
        status = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "archive",
                "--format=tar",
                commit,
                "src",
                "package.json",
                "package-lock.json",
            ],
            stdout=tracked,
            stderr=subprocess.DEVNULL,
            timeout=60,
        )
        require(
            status.returncode == 0 and tracked.tell() <= 16 * 1024 * 1024,
            "The supported starter source archive is missing or too large.",
        )
        tracked.seek(0)
        source = tarfile.open(fileobj=tracked)
        for member in source:
            require(
                member.isdir() or member.isfile(),
                "The app reader source must contain only regular files and directories.",
            )
            archive.addfile(member, source.extractfile(member) if member.isfile() else None)
        for name, data in [
            ("Dockerfile", DOCKERFILE.encode()),
            ("restore_file_port.mjs", PROBE.read_bytes()),
        ]:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    content = context.getvalue()
    fingerprint = hashlib.sha256(content).hexdigest()
    scratch = Scratch()
    with tempfile.TemporaryDirectory() as work:
        iid = Path(work) / "image"
        run(
            [
                *scratch.cli,
                "build",
                "--label",
                LABEL + "=" + commit,
                "--label",
                "org.ai-host-kit.restore-context=" + fingerprint,
                "--label",
                "org.ai-host-kit.restore-handover=" + handover_hash,
                "--iidfile",
                str(iid),
                "-",
            ],
            # Docker also accepts a plain Dockerfile on stdin. The gzip magic
            # identifies this as a build context even when a Git PAX header comes first.
            data=gzip.compress(content, mtime=0),
            env=scratch.env,
            timeout=900,
        )
        image = iid.read_text().strip()
    require(re.fullmatch("sha256:[0-9a-f]{64}", image), "Docker returned an invalid reader image.")
    save(
        receipt,
        dict(source_commit=commit, context_sha256=fingerprint, handover_sha256=handover_hash, image=image),
    )


def verified(scratch, receipt):
    from file_backup import record

    value = record(receipt)
    require(
        set(value) == {"source_commit", "context_sha256", "handover_sha256", "image"}
        and re.fullmatch("[0-9a-f]{40}", value["source_commit"])
        and re.fullmatch("[0-9a-f]{64}", value["context_sha256"])
        and re.fullmatch("[0-9a-f]{64}", value["handover_sha256"])
        and re.fullmatch("sha256:[0-9a-f]{64}", value["image"]),
        "Select the original reader build receipt.",
    )
    obj = json.loads(scratch.docker("image", "inspect", value["image"]))[0]
    labels = obj["Config"]["Labels"]
    require(
        obj["Id"] == value["image"]
        and labels.get(LABEL) == value["source_commit"]
        and labels.get("org.ai-host-kit.restore-context") == value["context_sha256"]
        and labels.get("org.ai-host-kit.restore-handover") == value["handover_sha256"],
        "The recovery reader image differs from the selected local build.",
    )
    return value


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--receipt", required=True, type=Path)
    args = parser.parse_args()
    try:
        build(args.repo, args.commit, args.receipt)
    except (Refused, AttributeError, OSError, ValueError, tarfile.TarError, subprocess.SubprocessError):
        sys.exit("Could not build the recovery reader from this source. Raw output is withheld.")
    print("Saved the local reader image identity and source commit in the build receipt.")
