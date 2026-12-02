"""Install or run the macOS timetable snapshot collector."""

import argparse
import getpass
import os
import plistlib
import subprocess
import sys
from pathlib import Path

if __package__:
    from .load import METRO_DATABASE_PATH
else:
    from load import METRO_DATABASE_PATH

ROOT = Path(__file__).resolve().parents[1]
LABEL = "local.sydney-transport.realtime"
KEYCHAIN_SERVICE = "Sydney-Transport-AI-TfNSW"
INTERVAL_SECONDS = 120


def read_token():
    result = subprocess.run(
        [
            "/usr/bin/security", "find-generic-password", "-a", getpass.getuser(),
            "-s", KEYCHAIN_SERVICE, "-w",
        ],
        capture_output=True,
        text=True,
    )
    token = result.stdout.strip()
    if result.returncode or not token:
        raise SystemExit(f"Could not read the {KEYCHAIN_SERVICE} token from your login Keychain.")
    return token


def install():
    read_token()
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{LABEL}"
    agent_path = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
    log_path = ROOT / "realtime-refresh.log"
    loaded = subprocess.run(
        ["/bin/launchctl", "print", target], capture_output=True
    ).returncode == 0
    if loaded:
        print(f"Already scheduled. Log: {log_path}")
        return

    agent_path.parent.mkdir(parents=True, exist_ok=True)
    agent_path.write_bytes(plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [sys.executable, "-m", "etl.schedule", "run"],
        "WorkingDirectory": str(ROOT),
        "RunAtLoad": True,
        "StartInterval": INTERVAL_SECONDS,
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
    }))
    subprocess.run(["/bin/launchctl", "bootstrap", domain, str(agent_path)], check=True)
    print(f"Scheduled realtime imports every {INTERVAL_SECONDS // 60} minutes. Log: {log_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "run"))
    args = parser.parse_args()
    if args.action == "install":
        install()
    else:
        environment = os.environ.copy()
        environment["TFNSW_API_KEY"] = read_token()
        networks = "--all" if (ROOT / METRO_DATABASE_PATH).is_file() else "--both"
        return subprocess.run(
            [sys.executable, "-m", "etl.realtime", networks],
            cwd=ROOT,
            env=environment,
        ).returncode


if __name__ == "__main__":
    sys.exit(main())
