"""Resolve a private PostgreSQL template's S3, SMTP and sign-in configuration."""

from pathlib import Path
import re

import files
import postgres as pg

HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
S3_KEYS = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}
MAIL_KEYS = {"SMTP_USER", "SMTP_PASSWORD"}


def fields(obj, names):
    pg.require(
        isinstance(obj, dict) and set(obj) == set(names),
        "The runtime configuration has missing or unrecognised fields.",
    )


def resolve(tool, place, journal, config):
    fields(config, ("tailnet_name", "files", "smtp", "staff"))
    fields(config["files"], ("bucket", "declared", "region"))
    fields(config["smtp"], ("host", "port", "sender", "residency"))
    name, suffix = config["tailnet_name"], journal["tailnet_suffix"]
    pg.require(
        LABEL.fullmatch(name)
        and HOST.fullmatch(suffix)
        and suffix.endswith(".ts.net")
        and name != place["infrastructure"]["plumbing"]["tailnet_service_name"],
        "Choose a private service name in the recorded tailnet distinct from the canary.",
    )
    origin = "https://" + name + "." + suffix
    storage = config["files"]
    bucket, region = storage["bucket"], storage["region"]
    declared = tool.get("files") or {}
    buckets = declared.get("buckets", [])
    state = pg.gate.s3_settings(journal["config"]["backend"])
    endpoint = "https://" + region + ".your-objectstorage.com"
    pg.require(
        declared.get("port") == "s3"
        and len(buckets) == 1
        and buckets[0]["name"] == storage["declared"]
        and buckets[0]["private"]
        and 0 < buckets[0]["link_minutes"] <= 10080
        and re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
        and ".." not in bucket
        and bucket != state["bucket"]
        and place["encrypted_state"]["location"] == "s3://" + state["bucket"] + "/" + state["key"]
        and endpoint in pg.gate.S3_ENDPOINTS
        and tool["residency"] in ("eu", "any"),
        "Choose the declared private application bucket in a supported Hetzner region, separate from infrastructure state.",
    )
    mail, email = config["smtp"], tool.get("email") or {}
    pg.require(
        email.get("transport") == "smtp"
        and email.get("inbound") is False
        and HOST.fullmatch(mail["host"])
        and type(mail["port"]) is int
        and mail["port"] in (465, 587)
        and re.fullmatch(r"[A-Za-z0-9.!#$%&\x27*+/=?^_{}|~-]+@[a-z0-9.-]+", mail["sender"])
        and mail["sender"].split("@")[1] == email["sender_domain"]
        and HOST.fullmatch(email["sender_domain"])
        and mail["residency"] in ("eu", "any")
        and (tool["residency"] == "any" or mail["residency"] == tool["residency"]),
        "The SMTP host, TLS port, sender domain and declared processing region must fit the handover.",
    )
    sign = tool.get("sign_in") or {}
    provider, staff = sign.get("staff_provider"), config["staff"]
    pg.require(
        provider in ("none", "google", "microsoft")
        and staff.get("provider") == provider
        and tool["postgres"].get("sign_in")
        and tool.get("jobs", {}).get("runner") == "worker",
        "The sign-in provider and worker must match this PostgreSQL template.",
    )
    shared = dict(
        NODE_ENV="production",
        JOBS_MODE="worker",
        FILES_ADAPTER="s3",
        FILES_LINK_SECONDS=str(buckets[0]["link_minutes"] * 60),
        FILES_S3_BUCKET=bucket,
        FILES_S3_REGION=region,
        FILES_S3_ENDPOINT=endpoint,
        FILES_S3_FORCE_PATH_STYLE="true",
        SMTP_HOST=mail["host"],
        SMTP_PORT=str(mail["port"]),
        SMTP_SECURE=str(mail["port"] == 465).lower(),
        MAIL_FROM=mail["sender"],
    )
    web = dict(
        PORT=str(tool["processes"]["web"]["port"]),
        HOSTNAME="0.0.0.0",
        AUTH_BASE_URL=origin,
        AUTH_SECRET_FILE="/run/kit/auth",
        SMTP_FROM=mail["sender"],
        SMTP_PASSWORD_FILE="/run/kit/mail",
        STAFF_PROVIDER=provider,
    )
    secret_names = S3_KEYS | MAIL_KEYS
    if provider == "none":
        fields(staff, ("provider",))
    else:
        scope = "workspace_domain" if provider == "google" else "tenant_id"
        fields(staff, ("provider", "client_id", scope))
        pg.require(
            re.fullmatch(r"[A-Za-z0-9._-]{1,256}", staff["client_id"]),
            "Invalid staff application identifier.",
        )
        web.update(STAFF_CLIENT_ID=staff["client_id"], STAFF_CLIENT_SECRET_FILE="/run/kit/staff")
        secret_names = secret_names | {"STAFF_CLIENT_SECRET"}
        if provider == "google":
            pg.require(HOST.fullmatch(staff[scope]), "Choose one Google Workspace domain.")
            web.update(STAFF_ISSUER="https://accounts.google.com", GOOGLE_WORKSPACE_DOMAIN=staff[scope])
        else:
            pg.require(
                re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", staff[scope]),
                "Choose one Microsoft tenant UUID.",
            )
            web.update(
                STAFF_ISSUER="https://login.microsoftonline.com/" + staff[scope] + "/v2.0",
                MICROSOFT_TENANT_ID=staff[scope],
            )
    declarations = {e["name"]: e for e in tool["config"] if e["phase"] == "runtime"}
    secrets = (
        S3_KEYS | MAIL_KEYS | {"AUTH_SECRET_FILE", "SMTP_PASSWORD_FILE", "AUTH_DATABASE_URL", "DATABASE_URL"}
    )
    if provider != "none":
        secrets.add("STAFF_CLIENT_SECRET_FILE")
    for key in set(shared) | set(web) | {"SOURCE_COMMIT"} | secrets:
        expected = "secret" if key in secrets else "setting"
        pg.require(
            key in declarations
            and declarations[key]["kind"] == expected
            and declarations[key]["source"] == "host",
            "The handover is missing an expected host-provided runtime declaration.",
        )
    return dict(
        name=name,
        origin=origin,
        web=web,
        shared=shared,
        staff=provider,
        keys=sorted(secret_names),
        storage=storage,
        state=state,
        mail_region=mail["residency"],
    )


def staff_scope(profile):
    if profile["staff"] == "google":
        return "Google Workspace domain " + profile["web"]["GOOGLE_WORKSPACE_DOMAIN"]
    if profile["staff"] == "microsoft":
        return "Microsoft tenant " + profile["web"]["MICROSOFT_TENANT_ID"]
    return "invited email users only"


def protected_inputs(paths, profile):
    pg.require(
        1 <= len(paths) <= len(profile["keys"]),
        "Select the dedicated protected application credential files.",
    )
    values, stamps = {}, []
    for path in paths:
        path = Path(path).expanduser().absolute()
        old = path.stat()
        pg.require(0 < old.st_size <= 65536, "The dedicated runtime key file is empty or too large.")
        pg.gate.configure_secrets(path)
        fields_read = dict(pg.gate.SECRET_VALUES)
        info = path.stat()
        pg.require(
            (old.st_dev, old.st_ino, old.st_size, old.st_ctime_ns)
            == (info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns),
            "A protected runtime input changed while it was read.",
        )
        pg.require(
            fields_read and not set(values).intersection(fields_read),
            "Choose distinct dedicated runtime key files.",
        )
        values.update(fields_read)
        stamps.append([sorted(fields_read), info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns])
    pg.require(
        set(values) == set(profile["keys"])
        and all(
            isinstance(v, str) and 1 <= len(v) <= 4096 and all(32 <= ord(c) <= 126 for c in v)
            for v in values.values()
        ),
        "Use dedicated files containing exactly the declared runtime credentials.",
    )
    pg.require(
        all(re.fullmatch("[A-Za-z0-9/+=_-]{8,256}", values[k]) for k in S3_KEYS),
        "The dedicated application storage credentials are invalid.",
    )
    return values, sorted(stamps)


def check_storage(profile, values):
    public = profile["storage"]
    key = tuple(values[k] for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"))
    endpoint = profile["shared"]["FILES_S3_ENDPOINT"]
    state = profile["state"]
    files.preflight(
        dict(bucket=public["bucket"], region=public["region"], state=state),
        files.S3(endpoint, public["region"], key),
        files.S3(state["endpoint"], state["region"], key),
    )
