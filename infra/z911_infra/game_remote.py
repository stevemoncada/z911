"""Operate the Z911GameStack instance over SSM (no SSH). Used by the Makefile game targets.

    python -m z911_infra.game_remote deploy           # re-run bootstrap.sh: fetch code, restart
    python -m z911_infra.game_remote export DIR       # save every game as JSON into DIR
    python -m z911_infra.game_remote import-ratings FILE  # restore clue ratings from an export
    python -m z911_infra.game_remote run 'CMD'        # run a shell command as root, print output
    python -m z911_infra.game_remote secrets ENVFILE  # sync .env secrets -> SSM /z911/game/*

Run from infra/ (`make deploy-game`, `make export-game`, `make import-ratings`, `make game-run`,
`make game-secrets`).
Secret values are never printed or passed on a command line.
"""

from __future__ import annotations

import base64
import gzip
import json
import secrets
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PROFILE = "cdk"
REGION = "us-east-1"
STACK = "Z911GameStack"
GAME_DEPLOY_DIR = Path(__file__).resolve().parents[1] / "game"
SECRETS_PATH = "/z911/game/"
APP = "cd /opt/z911/current && MAD_XIX_DB=/var/lib/madxix/mad_xix.db .venv/bin/python"

# Copied from the local .env as-is. MAD_XIX_SESSION_SECRET is never copied: production gets its
# own random one (generated once; pass --rotate-session to replace it, which signs everyone out).
ENV_KEYS = (
    "CLERK_PUBLISHABLE_KEY",
    "CLERK_SECRET_KEY",
    "MAD_XIX_OAUTH_CLIENT_ID",
    "MAD_XIX_OAUTH_CLIENT_SECRET",
    "MAD_XIX_HOST_USERS",
)
SESSION_KEY = "MAD_XIX_SESSION_SECRET"
CHUNK = 20_000  # SSM returns at most 24,000 chars of stdout per invocation


def aws(*args: str) -> Any:
    out = subprocess.run(
        ["aws", *args, "--profile", PROFILE, "--region", REGION, "--output", "json"],
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        raise SystemExit(f"aws {args[0]} {args[1]} failed: {out.stderr.strip()}")
    return json.loads(out.stdout) if out.stdout.strip() else None


def instance_id() -> str:
    res = aws("cloudformation", "describe-stacks", "--stack-name", STACK)
    outputs = {o["OutputKey"]: o["OutputValue"] for o in res["Stacks"][0]["Outputs"]}
    return str(outputs["InstanceId"])


def wait_online(iid: str, timeout: float = 600) -> None:
    deadline = time.monotonic() + timeout
    while True:
        res = aws(
            "ssm",
            "describe-instance-information",
            "--filters",
            f"Key=InstanceIds,Values={iid}",
        )
        info = res["InstanceInformationList"]
        if info and info[0]["PingStatus"] == "Online":
            return
        if time.monotonic() > deadline:
            raise SystemExit(f"{iid} is not online in SSM")
        time.sleep(5)


def run(commands: list[str], *, timeout: int = 900, quiet: bool = False) -> str:
    """Run a shell script as root on the instance; return stdout. Exits on failure."""
    iid = instance_id()
    wait_online(iid)
    params = json.dumps({"commands": commands, "executionTimeout": [str(timeout)]})
    sent = aws(
        "ssm",
        "send-command",
        "--instance-ids",
        iid,
        "--document-name",
        "AWS-RunShellScript",
        "--timeout-seconds",
        "60",
        "--parameters",
        params,
    )
    cid = sent["Command"]["CommandId"]
    deadline = time.monotonic() + timeout + 120  # execution timeout + delivery/reporting margin
    not_yet = 0
    while True:
        if time.monotonic() > deadline:
            raise SystemExit(f"remote command {cid} still not finished after {timeout + 120}s")
        time.sleep(2)
        out = subprocess.run(
            [
                "aws",
                "ssm",
                "get-command-invocation",
                "--command-id",
                cid,
                "--instance-id",
                iid,
                "--profile",
                PROFILE,
                "--region",
                REGION,
                "--output",
                "json",
            ],
            capture_output=True,
            text=True,
        )
        if out.returncode != 0:
            # Only "InvocationDoesNotExist" right after send-command is expected; retry it briefly.
            if "InvocationDoesNotExist" in out.stderr and not_yet < 15:
                not_yet += 1
                continue
            raise SystemExit(f"aws ssm get-command-invocation failed: {out.stderr.strip()}")
        inv = json.loads(out.stdout)
        if inv["Status"] in ("Pending", "InProgress", "Delayed"):
            continue
        stdout, stderr = inv["StandardOutputContent"], inv["StandardErrorContent"]
        if inv["Status"] != "Success":
            sys.stderr.write(stdout + stderr)
            raise SystemExit(f"remote command {inv['Status']} (exit {inv['ResponseCode']})")
        if not quiet and stderr.strip():
            sys.stderr.write(stderr)
        return str(stdout)


def deploy() -> None:
    script = (GAME_DEPLOY_DIR / "bootstrap.sh").read_text()
    # On a fresh instance, let the first-boot user data finish before re-running it.
    print(run(["cloud-init status --wait >/dev/null 2>&1 || true", script]), end="")


def export(dest_dir: Path) -> Path:
    tmp = "/tmp/mad-xix-export.json.gz.b64"
    size = int(
        run(
            [
                "set -euo pipefail",
                f"{APP} -m mad_xix.export | gzip -9 | base64 -w0 > {tmp}",
                f"stat -c %s {tmp}",
            ]
        ).strip()
    )
    parts = [
        run([f"cut -c{start + 1}-{start + CHUNK} {tmp}"]).strip() for start in range(0, size, CHUNK)
    ]
    run([f"rm -f {tmp}"])
    data = json.loads(gzip.decompress(base64.b64decode("".join(parts))))
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = dest_dir / f"mad-xix-{stamp}.json"
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    for g in data["games"]:
        mark = "*" if g["active"] else " "
        print(f"{mark} #{g['id']} {g['name']}: {g['scores']}")
    print(f"wrote {path}")
    return path


RATING_KEYS = ("rating_dimensions", "clue_ratings", "taste_profile")


def import_ratings(export_file: Path) -> None:
    """Upload only the rating tables of a local export and run ``mad_xix.import_ratings`` on the
    instance (as the service user; idempotent, safe while the server runs)."""
    data = json.loads(export_file.read_text())
    payload = {k: data.get(k) or [] for k in RATING_KEYS}
    blob = base64.b64encode(gzip.compress(json.dumps(payload).encode(), 9)).decode()
    tmp = "/tmp/mad-xix-ratings.json.gz.b64"
    dest = "/tmp/mad-xix-ratings.json"
    run([f"rm -f {tmp} {dest}", f"install -m 600 /dev/null {tmp}"])
    for start in range(0, len(blob), CHUNK):  # base64: no shell quoting needed
        run([f"printf %s '{blob[start : start + CHUNK]}' >> {tmp}"])
    out = run(
        [
            "set -euo pipefail",
            f"base64 -d {tmp} | gunzip > {dest}",
            f"chown madxix {dest} && chmod 600 {dest}",
            "cd /opt/z911/current",
            "rc=0; sudo -u madxix MAD_XIX_DB=/var/lib/madxix/mad_xix.db .venv/bin/python "
            f"-m mad_xix.import_ratings {dest} || rc=$?",
            f"rm -f {tmp} {dest}",
            "exit $rc",
        ]
    )
    print(out, end="")


def read_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        env[key.removeprefix("export ").strip()] = value.strip().strip("'\"")
    return env


def put_secret(name: str, value: str) -> None:
    payload = {"Name": name, "Value": value, "Type": "SecureString", "Overwrite": True}
    # Via a private temp file so the value never appears in argv or output.
    with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
        json.dump(payload, f)
        f.flush()
        aws("ssm", "put-parameter", "--cli-input-json", f"file://{f.name}")


def sync_secrets(env_file: Path, *, rotate_session: bool = False) -> None:
    env = read_env(env_file)
    missing = [k for k in ENV_KEYS if not env.get(k)]
    if missing:
        raise SystemExit(f"{env_file} is missing: {', '.join(missing)}")
    for key in ENV_KEYS:
        put_secret(SECRETS_PATH + key, env[key])
        print(f"set {SECRETS_PATH}{key}")
    existing = aws(
        "ssm",
        "describe-parameters",
        "--parameter-filters",
        f"Key=Name,Values={SECRETS_PATH}{SESSION_KEY}",
    )["Parameters"]
    if existing and not rotate_session:
        print(f"kept {SECRETS_PATH}{SESSION_KEY}")
    else:
        put_secret(SECRETS_PATH + SESSION_KEY, secrets.token_urlsafe(48))
        print(f"generated {SECRETS_PATH}{SESSION_KEY}")
    print("restart the service to apply: make game-run CMD='systemctl restart madxix'")


def main(argv: list[str]) -> None:
    if not argv:
        raise SystemExit(__doc__)
    cmd, rest = argv[0], argv[1:]
    if cmd == "deploy":
        deploy()
    elif cmd == "export":
        export(Path(rest[0]) if rest else Path("../exports"))
    elif cmd == "import-ratings" and rest:
        import_ratings(Path(rest[0]))
    elif cmd == "run" and rest:
        print(run([" ".join(rest)]), end="")
    elif cmd == "secrets" and rest:
        sync_secrets(Path(rest[0]), rotate_session="--rotate-session" in rest[1:])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
