"""IAC_TOOL=terraform is rejected in the first step of the three workflows (spec 010, A20).

The guard step is extracted from the parsed workflow and executed with bash, so a weakened
script, a conditional guard or an extra Terraform step turns these tests red.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
GUARDED = ["certificate.yml", "deploy.yml", "destroy-dev.yml"]
GATED = ["deploy-dev.yml", "deploy-prod.yml"]
GUARD_NAME = "Reject the Terraform path"
TERRAFORM_COMMAND = re.compile(
    r"\b(terraform|terragrunt)\b\s+(-\S+\s+)*(init|plan|apply|run|run-all|destroy|output|validate)\b",
    re.IGNORECASE,
)
TERRAFORM_ACTION = re.compile(r"setup-terraform|setup-iac|terragrunt", re.IGNORECASE)


def load(name: str) -> dict[str, Any]:
    data = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def jobs_with_steps(name: str) -> list[tuple[str, dict[str, Any]]]:
    return [(key, job) for key, job in load(name)["jobs"].items() if "steps" in job]


def guard_runs(name: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return [(job, job["steps"][0]) for _, job in jobs_with_steps(name)]


def run_guard(job: dict[str, Any], step: dict[str, Any], tool: str) -> tuple[int, str]:
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env={"IAC_TOOL": tool, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    return result.returncode, result.stdout


@pytest.mark.parametrize("name", GUARDED)
def test_every_job_starts_with_an_unconditional_guard_step(name: str) -> None:
    runs = guard_runs(name)
    assert runs
    for _, step in runs:
        assert step["name"] == GUARD_NAME
        assert "if" not in step
        assert "uses" not in step


@pytest.mark.parametrize("name", GUARDED)
def test_the_tool_defaults_to_cloudformation(name: str) -> None:
    for job, _ in guard_runs(name):
        assert job["env"]["IAC_TOOL"] == "${{ vars.IAC_TOOL || 'cloudformation' }}"


@pytest.mark.parametrize("tool", ["terraform", "Terraform", "TERRAFORM", "", "other"])
@pytest.mark.parametrize("name", GUARDED)
def test_the_guard_script_rejects_any_tool_but_cloudformation(name: str, tool: str) -> None:
    for job, step in guard_runs(name):
        code, out = run_guard(job, step, tool)
        assert code != 0
        assert "::error::" in out


@pytest.mark.parametrize("name", GUARDED)
def test_the_guard_script_accepts_cloudformation(name: str) -> None:
    for job, step in guard_runs(name):
        code, out = run_guard(job, step, "cloudformation")
        assert code == 0
        assert "::error::" not in out


@pytest.mark.parametrize("name", GUARDED)
def test_no_step_runs_terraform_or_terragrunt(name: str) -> None:
    for _, job in jobs_with_steps(name):
        for step in job["steps"]:
            text = "\n".join(str(step.get(key, "")) for key in ("run", "uses", "with"))
            body = "\n".join(line for line in text.splitlines() if "::error::" not in line)
            assert not TERRAFORM_COMMAND.search(body), step.get("name")
            assert not TERRAFORM_ACTION.search(body), step.get("name")
            assert "terraform" not in str(step.get("if", "")).lower()


def test_destroy_dev_refuses_a_terraform_owner_before_the_cloudformation_destroy() -> None:
    steps = load("destroy-dev.yml")["jobs"]["destroy"]["steps"]
    names = [step.get("name") for step in steps]
    detect = names.index("Detect the owning tool")
    destroy = names.index("CloudFormation destroy (plan or destroy)")
    assert detect < destroy
    assert "if" not in steps[detect] and "if" not in steps[destroy]
    assert "continue-on-error" not in steps[detect]
    script = steps[detect]["run"]
    assert re.search(r"^\s*terraform\).*exit 5 ;;$", script, re.MULTILINE)


def owner_script(owner_line: str, detect_rc: int, temp: Path) -> subprocess.CompletedProcess[str]:
    steps = load("destroy-dev.yml")["jobs"]["destroy"]["steps"]
    script = next(s["run"] for s in steps if s.get("name") == "Detect the owning tool")
    fake = (
        "python() { printf '%s\\n' \"$FAKE_OWNER\"; return " + str(detect_rc) + "; }\n"
        "export -f python\n"
    )
    return subprocess.run(
        ["bash", "-e", "-c", fake + script],
        env={
            "PATH": "/usr/bin:/bin",
            "RUNNER_TEMP": str(temp),
            "GITHUB_OUTPUT": "/dev/null",
            "FAKE_OWNER": owner_line,
        },
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


@pytest.mark.parametrize(
    ("owner_line", "rc", "expected"),
    [
        ("owner=terraform", 0, 5),
        ("owner=cloudformation", 0, 0),
        ("owner=none", 0, 0),
        ("owner=weird", 0, 4),
        ("", 0, 4),
        ("owner=cloudformation", 3, 3),
        ("owner=cloudformation", 7, 7),
    ],
)
def test_the_owner_step_fails_closed(
    owner_line: str, rc: int, expected: int, tmp_path: Path
) -> None:
    result = owner_script(owner_line, rc, tmp_path)
    assert result.returncode == expected


@pytest.mark.parametrize("name", GATED)
def test_ci_and_deploy_share_the_same_gate(name: str) -> None:
    jobs = load(name)["jobs"]
    assert jobs["ci"]["if"] == jobs["deploy"]["if"]
    assert "workflow_dispatch" in jobs["ci"]["if"]
    assert "DEPLOY_ON_PUSH" in jobs["ci"]["if"]
