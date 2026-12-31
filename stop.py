#!/usr/bin/env python3
"""Stop only this project's EMA crossover process.

This script reads the PID file written by this folder's main.py and sends
SIGTERM to that verified process. It does not scan for other strategies.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
PROJECT_MAIN = (PROJECT_DIR / "main.py").resolve()
DEFAULT_RUNTIME_DIR = "/tmp/ema_crossover_runtime"
PID_FILE_NAME = "ema_crossover.pid"
STOP_TIMEOUT_SECONDS = 20


def load_runtime_dir() -> Path:
    """Resolve RUNTIME_DIR from the environment, then this project's .env."""

    env_runtime = os.environ.get("RUNTIME_DIR", "").strip()
    if env_runtime:
        return Path(env_runtime)

    env_path = PROJECT_DIR / ".env"
    if env_path.exists():
        try:
            from dotenv import dotenv_values

            values = dotenv_values(env_path)
            configured = str(values.get("RUNTIME_DIR") or "").strip()
            if configured:
                return Path(configured)
        except Exception:
            for raw_line in env_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                if key.strip() == "RUNTIME_DIR" and value.strip():
                    return Path(value.strip().strip('"').strip("'"))
    return Path(DEFAULT_RUNTIME_DIR)


def process_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def process_command(pid: int) -> str:
    """Return the live command line for a PID on Linux or macOS."""

    proc_cmdline = Path(f"/proc/{pid}/cmdline")
    if proc_cmdline.exists():
        try:
            return proc_cmdline.read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace")
        except OSError:
            return ""
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return ""
    return (result.stdout or "").strip()


def process_cwd(pid: int) -> Path | None:
    """Return the working directory of a live process when the OS exposes it."""

    proc_cwd = Path(f"/proc/{pid}/cwd")
    if proc_cwd.exists():
        try:
            return proc_cwd.resolve()
        except OSError:
            return None
    try:
        result = subprocess.run(
            ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    for line in (result.stdout or "").splitlines():
        if line.startswith("n"):
            try:
                return Path(line[1:]).resolve()
            except OSError:
                return None
    return None


def resolved_main_script(pid: int, command: str) -> Path | None:
    """Resolve the main.py argument against the process working directory."""

    for token in command.split():
        cleaned = token.strip("\"'")
        if not cleaned.replace("\\", "/").endswith("main.py"):
            continue
        candidate = Path(cleaned)
        if not candidate.is_absolute():
            cwd = process_cwd(pid)
            if cwd is None:
                return None
            candidate = cwd / candidate
        try:
            return candidate.resolve()
        except OSError:
            return None
    return None


def command_belongs_to_this_strategy(pid: int, command: str) -> bool:
    """Accept only this folder's main.py, including a relative `python main.py` start."""

    return resolved_main_script(pid, command) == PROJECT_MAIN


def read_pid_payload(path: Path) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def main() -> int:
    runtime_dir = load_runtime_dir()
    pid_path = runtime_dir / PID_FILE_NAME
    if not pid_path.exists():
        print(
            "This strategy is not running. "
            f"No PID file was found at {pid_path}."
        )
        return 0

    payload = read_pid_payload(pid_path)
    if not payload:
        print(f"PID file {pid_path} is unreadable. No process was stopped.", file=sys.stderr)
        return 1

    recorded_main = str(payload.get("main_path") or "")
    if recorded_main != str(PROJECT_MAIN):
        print(
            "Refusing to stop a process that does not belong to this strategy folder. "
            f"PID file main_path is {recorded_main or 'missing'}.",
            file=sys.stderr,
        )
        return 1

    try:
        pid = int(payload.get("pid", 0))
    except (TypeError, ValueError):
        print(f"PID file {pid_path} does not contain a valid PID.", file=sys.stderr)
        return 1

    if not process_is_running(pid):
        try:
            pid_path.unlink()
        except OSError:
            pass
        print("This strategy is not running. The stale PID file was removed.")
        return 0

    command = process_command(pid)
    if not command_belongs_to_this_strategy(pid, command):
        print(
            "Refusing to stop PID "
            f"{pid} because its command line is not this project's main.py. "
            "Another strategy was left untouched.",
            file=sys.stderr,
        )
        return 1

    print(f"Stopping this strategy only: PID {pid} ({PROJECT_MAIN})")
    os.kill(pid, signal.SIGTERM)

    deadline = time.time() + STOP_TIMEOUT_SECONDS
    while time.time() < deadline:
        if not process_is_running(pid):
            print("This strategy stopped. Open positions were not flattened.")
            return 0
        time.sleep(0.25)

    print(
        f"PID {pid} is still running after {STOP_TIMEOUT_SECONDS} seconds. "
        "No other process was signaled.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
