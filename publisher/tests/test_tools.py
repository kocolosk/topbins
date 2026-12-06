import subprocess
from typing import Any

import pytest
from conftest import SRGB_PROFILE

from topbins import doctor
from topbins.cli import main
from topbins.color_profiles import validate_color_profile
from topbins.errors import PublishError


def test_preserves_only_approved_complete_icc_profiles() -> None:
    validate_color_profile(b"")
    validate_color_profile(SRGB_PROFILE)
    private_description = bytearray(SRGB_PROFILE)
    private_description[252:256] = b"NAME"
    with pytest.raises(PublishError, match="privacy/color review"):
        validate_color_profile(bytes(private_description))
    with pytest.raises(PublishError):
        validate_color_profile(SRGB_PROFILE + b"private")


def test_checks_tools_with_argument_lists_and_a_timeout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def fake(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, "test version\nmore output", "")

    monkeypatch.setattr(subprocess, "run", fake)
    assert doctor.inspect_tools() == [
        doctor.ToolStatus("exiftool", ok=True, version="test version"),
        doctor.ToolStatus("ffmpeg", ok=True, version="test version"),
        doctor.ToolStatus("ffprobe", ok=True, version="test version"),
    ]
    assert calls[2][0] == ["ffprobe", "-version"]
    assert calls[2][1]["timeout"] == 10
    assert "shell" not in calls[2][1]
    assert main(["doctor"]) == 0
    assert "OK ffprobe: test version" in capsys.readouterr().out


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError("exiftool"),
        subprocess.TimeoutExpired("exiftool", 10),
        subprocess.CompletedProcess([], 1, "", ""),
    ],
)
def test_reports_missing_broken_or_timed_out_tools(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: BaseException | subprocess.CompletedProcess[str],
) -> None:
    def fake(*_: Any, **__: Any) -> subprocess.CompletedProcess[str]:
        if isinstance(failure, BaseException):
            raise failure
        return failure

    monkeypatch.setattr(subprocess, "run", fake)
    assert not any(tool.ok for tool in doctor.inspect_tools())
    assert main(["doctor"]) == 1
    assert "FAIL exiftool" in capsys.readouterr().out
