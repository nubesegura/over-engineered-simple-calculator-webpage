"""Every diagram builder must reproduce its committed output byte for byte (``--check``)."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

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


def _page_data() -> dict[str, Any]:
    html = (REPO / "docs" / "workflows-flow-animation.html").read_text(encoding="utf-8")
    start = html.index("const DATA = ") + len("const DATA = ")
    data, _ = json.JSONDecoder().raw_decode(html[start:])
    return cast(dict[str, Any], data)


def test_workflows_page_matches_the_workflow_files() -> None:
    # Content, not bytes: the jobs, the first step and the concurrency group come from the YAML.
    page = _page_data()
    stages = list(page["stages"].values())
    for path in sorted((REPO / ".github" / "workflows").glob("*.yml")):
        jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
        for job, spec in jobs.items():
            if "uses" in spec:
                called = spec["uses"].split("@")[0].split("/")[-1]
                assert called in page["files"][path.name]["calls"], (path.name, job)
                continue
            drawn = [s for s in stages if s["file"] == path.name and s["job"] == job]
            assert drawn, f"{path.name}: job {job} is not on the page"
            if path.name not in ("certificate.yml", "deploy.yml", "destroy-dev.yml"):
                continue
            assert spec["steps"][0]["name"] == "Reject the Terraform path", path.name
            first = min(
                (line, t["steps"][0]) for s in drawn for t in s["tasks"] for line in t["lines"][:1]
            )
            assert first[1] == "Reject the Terraform path", path.name
            group = spec["concurrency"]["group"].replace("${{ inputs.environment }}", "<env>")
            assert group.startswith("iac-"), path.name
            assert all(f"concurrency {group}" in s["meta"] for s in drawn), path.name
