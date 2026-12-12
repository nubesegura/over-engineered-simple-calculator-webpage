"""Offline tests of scripts/ci/install_actionlint.sh (spec 010, task 4.2), no network."""

import hashlib
import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "ci" / "install_actionlint.sh"
VERSION = "9.9.9"
TARBALL = f"actionlint_{VERSION}_linux_amd64.tar.gz"


def _release(directory: Path) -> str:
    """Write a fake release tarball into directory and return its SHA-256."""
    payload = b"#!/bin/sh\necho fake actionlint\n"
    info = tarfile.TarInfo("actionlint")
    info.size = len(payload)
    info.mode = 0o755
    path = directory / TARBALL
    with tarfile.open(path, "w:gz") as archive:
        archive.addfile(info, io.BytesIO(payload))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(release: Path, sha256: str, target: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "ACTIONLINT_BASE_URL": release.as_uri()}
    return subprocess.run(
        ["bash", str(SCRIPT), VERSION, sha256, str(target)],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_matching_checksum_installs_the_binary(tmp_path: Path) -> None:
    release = tmp_path / "release"
    release.mkdir()
    target = tmp_path / "bin"

    result = _run(release, _release(release), target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "actionlint").is_file()


def test_tampered_tarball_installs_nothing(tmp_path: Path) -> None:
    release = tmp_path / "release"
    release.mkdir()
    pinned = _release(release)
    (release / TARBALL).write_bytes(b"tampered")
    target = tmp_path / "bin"

    result = _run(release, pinned, target)

    assert result.returncode == 1
    assert "Checksum mismatch" in result.stdout
    assert not target.exists()


@pytest.mark.parametrize("bad", ["", "abc", "A" * 64, "g" * 64, "0" * 63, "0" * 65])
def test_malformed_checksum_is_rejected_before_any_download(tmp_path: Path, bad: str) -> None:
    release = tmp_path / "missing-release"
    target = tmp_path / "bin"

    result = _run(release, bad, target)

    assert result.returncode == 1
    assert not target.exists()
