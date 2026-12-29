"""scripts/install-scanner.sh against local release archives (file:// base URL)."""

from __future__ import annotations

import hashlib
import io
import os
import platform
import subprocess
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts/install-scanner.sh"
MACHINE = {"amd64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
SUFFIX = {
    ("gitleaks", "Linux", "x86_64"): "linux_x64", ("gitleaks", "Linux", "arm64"): "linux_arm64",
    ("gitleaks", "Darwin", "x86_64"): "darwin_x64", ("gitleaks", "Darwin", "arm64"): "darwin_arm64",
    ("trivy", "Linux", "x86_64"): "Linux-64bit", ("trivy", "Linux", "arm64"): "Linux-ARM64",
    ("trivy", "Darwin", "x86_64"): "macOS-64bit", ("trivy", "Darwin", "arm64"): "macOS-ARM64",
}
BINARY = b"#!/bin/sh\necho fake\n"


def _archive(base: Path, tool: str, members: dict[str, bytes]) -> str:
    """Writes the archive of version 1.2.3 of the tool for this machine; returns its sha256."""
    path = base / "v1.2.3" / f"{tool}_1.2.3_{SUFFIX[tool, platform.system(), MACHINE]}.tar.gz"
    path.parent.mkdir(parents=True)
    with tarfile.open(path, "w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(tmp_path: Path, tool: str, **env: str) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "TOOL"))}
    full = {
        **clean, "TOOL": tool, "TOOL_VERSION": "v1.2.3", "TOOL_BASE_URL": f"file://{tmp_path / 'releases'}",
        "TOOL_SHA256": "a" * 64, "DEST": str(tmp_path / "dest"), **env,
    }
    return subprocess.run(["bash", str(SCRIPT)], env=full, capture_output=True, text=True)


@pytest.mark.parametrize("tool", ["gitleaks", "trivy"])
def test_installs_the_binary_of_the_checked_archive(tmp_path: Path, tool: str):
    # A copy on PATH is not used: it may be another version, which finds other things.
    other = tmp_path / "bin" / tool
    other.parent.mkdir()
    other.write_text("#!/bin/sh\nexit 1\n")
    other.chmod(0o755)
    sha = _archive(tmp_path / "releases", tool, {tool: BINARY, "LICENSE": b"x"})
    result = _run(tmp_path, tool, TOOL_SHA256=sha, PATH=f"{other.parent}{os.pathsep}{os.environ['PATH']}")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "dest" / tool).read_bytes() == BINARY
    assert os.access(tmp_path / "dest" / tool, os.X_OK)
    assert not (tmp_path / "dest/LICENSE").exists()


def test_refuses_an_archive_with_another_sha256(tmp_path: Path):
    _archive(tmp_path / "releases", "trivy", {"trivy": BINARY})
    result = _run(tmp_path, "trivy")
    assert result.returncode == 1
    assert f"expected {'a' * 64} (trivy-sha256 must match trivy-version" in result.stderr
    assert not (tmp_path / "dest/trivy").exists()


def test_refuses_an_archive_without_the_tool(tmp_path: Path):
    sha = _archive(tmp_path / "releases", "gitleaks", {"other": BINARY})
    result = _run(tmp_path, "gitleaks", TOOL_SHA256=sha)
    assert result.returncode == 1
    assert "holds no gitleaks binary" in result.stderr
    assert not (tmp_path / "dest/gitleaks").exists()


def test_fails_when_the_archive_is_missing(tmp_path: Path):
    result = _run(tmp_path, "trivy")
    assert result.returncode == 1
    assert "could not download" in result.stderr


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"TOOL": "crane"}, "TOOL must be gitleaks or trivy"),
        ({"TOOL_VERSION": "1.2.3"}, "trivy-version must be vX.Y.Z"),
        ({"TOOL_SHA256": "abc"}, "trivy-sha256 must be"),
        ({"DEST": ""}, "DEST is required"),
    ],
)
def test_refuses_bad_inputs_before_any_download(tmp_path: Path, env: dict[str, str], message: str):
    result = _run(tmp_path, "trivy", **env)
    assert result.returncode == 1
    assert message in result.stderr
