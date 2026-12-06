"""Run the external media tools: always an argument list, never a shell."""

import subprocess

from topbins.errors import PublishError


def run(command: str, args: list[str], *, timeout: float, error: str) -> bytes:
    try:
        result = subprocess.run(
            [command, *args],
            capture_output=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as cause:
        raise PublishError(error) from cause
    if result.returncode != 0:
        raise PublishError(error)
    return result.stdout


def run_text(command: str, args: list[str], *, timeout: float, error: str) -> str:
    return run(command, args, timeout=timeout, error=error).decode("utf-8")
