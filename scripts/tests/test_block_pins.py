"""Block pin check: a branch source and a wrong commit must fail."""

from __future__ import annotations

# pytest asserts; git runs with fixed argument lists.
# ruff: noqa: S101, S607
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import block_pins  # noqa: E402

SOURCE = (
    "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/sqs-queue?ref="
)


def git(cwd: Path, *args: str) -> str:
    identity = [
        "-c",
        "user.name=ci",
        "-c",
        "user.email=ci@example.com",
        "-c",
        "commit.gpgsign=false",
    ]
    command = ["git", *identity, *args]
    done = subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True)  # noqa: S603
    return done.stdout.strip()


@pytest.mark.parametrize(
    ("ref", "recorded", "expected"), [("v0.1.0", "", 0), ("main", "", 1), ("v0.1.0", "0" * 40, 1)]
)
def test_sources_and_commits(tmp_path: Path, ref: str, recorded: str, expected: int) -> None:
    remote = tmp_path / "remote"
    remote.mkdir()
    git(remote, "init", "-q")
    git(remote, "commit", "-q", "--allow-empty", "-m", "release")
    git(remote, "tag", "v0.1.0")
    tree = tmp_path / "modules"
    tree.mkdir()
    (tmp_path / "environments").mkdir()
    (tree / "main.tf").write_text(
        f'module "queue" {{\n  source = "{SOURCE}{ref}"\n}}\n', encoding="utf-8"
    )
    commit = recorded or git(remote, "rev-parse", "HEAD")
    (tmp_path / "block-pins.txt").write_text(f"v0.1.0 {commit}\n", encoding="utf-8")

    assert block_pins.main(tmp_path, str(remote)) == expected

    # Without a single block source the check fails, so an emptied tree cannot pass.
    (tree / "main.tf").unlink()
    assert block_pins.main(tmp_path, str(remote)) == 1
