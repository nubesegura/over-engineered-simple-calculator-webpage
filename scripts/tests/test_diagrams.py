"""Every diagram builder must reproduce its committed output byte for byte (``--check``)."""

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DIAGRAMS = REPO / "scripts" / "diagrams"

BUILDERS = {
    "workflows page": DIAGRAMS / "workflows" / "build.py",
    "architecture page": DIAGRAMS / "architecture" / "build.py",
    "layers drawio": DIAGRAMS / "architect_layers.py",
    "components drawio": DIAGRAMS / "architect_components.py",
}


@pytest.mark.parametrize("builder", BUILDERS.values(), ids=BUILDERS.keys())
def test_committed_output_is_up_to_date(builder: Path) -> None:
    # Each builder runs in a child interpreter: the two build.py files never share a module cache.
    result = subprocess.run(
        [sys.executable, str(builder), "--check"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_every_builder_is_listed() -> None:
    found = set(DIAGRAMS.glob("*/build.py")) | set(DIAGRAMS.glob("architect_*.py"))
    assert found == set(BUILDERS.values())
