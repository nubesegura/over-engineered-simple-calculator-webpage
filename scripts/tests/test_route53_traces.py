"""Route 53 traces in the files the CI step "No Route 53" does not read.

The step scans code and configuration areas; `.gitignore` and `templates/README.md` are outside it,
so they stay here with the wider trace pattern. Task 5.4 replaces this file with a `git grep` over
all versioned files.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
TRACE = re.compile(r"route53|route 53|hosted.?zone|ROUTE53_ZONE_ID", re.IGNORECASE)
CLEANED = (
    ".gitignore",
    "templates/README.md",
)


@pytest.mark.parametrize("name", CLEANED)
def test_no_route53_trace_is_left(name: str) -> None:
    text = (REPO / name).read_text(encoding="utf-8")
    assert TRACE.findall(text) == []
