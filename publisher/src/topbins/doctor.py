import subprocess
from dataclasses import dataclass

MEDIA_TOOLS: tuple[tuple[str, str], ...] = (
    ("exiftool", "-ver"),
    ("ffmpeg", "-version"),
    ("ffprobe", "-version"),
)


@dataclass(frozen=True)
class ToolStatus:
    command: str
    ok: bool
    version: str


def inspect_tools() -> list[ToolStatus]:
    statuses = []
    for command, flag in MEDIA_TOOLS:
        try:
            result = subprocess.run(
                [command, flag],
                capture_output=True,
                text=True,
                timeout=10,
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except OSError, subprocess.TimeoutExpired:
            statuses.append(ToolStatus(command, ok=False, version=""))
            continue
        lines = (result.stdout or "").splitlines()
        statuses.append(
            ToolStatus(
                command,
                ok=result.returncode == 0,
                version=lines[0].strip() if lines else "",
            )
        )
    return statuses
