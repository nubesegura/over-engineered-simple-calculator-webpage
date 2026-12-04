"""The versioned architecture page must match its generators.

A stale page (templates or scenes changed) fails here.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BUILD = REPO / "scripts" / "diagrams" / "architecture" / "build.py"


def test_the_architecture_page_is_up_to_date_with_its_generators() -> None:
    result = subprocess.run(
        [sys.executable, str(BUILD), "--check"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, (
        f"docs/architecture-scenarios.html is stale: run `python {BUILD.relative_to(REPO)}` "
        f"and commit the page.\n{result.stdout}{result.stderr}"
    )
