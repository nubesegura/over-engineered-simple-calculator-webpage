"""IAC_TOOL=terraform is rejected in the first step of the three workflows (spec 010, A20).

The guard step is extracted from the parsed workflow and executed with bash, so a weakened
script, a conditional guard or an extra Terraform step turns these tests red.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
ROOT_HCL = ROOT / "environments" / "root.hcl"
# ci.yml validates and tests offline; no workflow may run a command that reaches the cloud.
CLOUD_COMMAND = re.compile(
    r"\bterra(form|grunt)\b[^\n]*?\s(plan|apply|import|destroy|run|run-all|output|show)\b"
)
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


@pytest.mark.parametrize("path", sorted(WORKFLOWS.glob("*.y*ml")), ids=lambda p: p.name)
def test_no_workflow_plans_applies_imports_or_destroys_with_terraform(path: Path) -> None:
    for _, job in jobs_with_steps(path.name):
        for step in job["steps"]:
            run = str(step.get("run", ""))
            body = "\n".join(line for line in run.splitlines() if "::error::" not in line)
            assert not CLOUD_COMMAND.search(body), step.get("name")


def test_the_root_keeps_the_guard() -> None:
    lines = ROOT_HCL.read_text(encoding="utf-8").splitlines()
    text = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
    allowed = re.search(r"^\s*offline_commands\s*=\s*\[([^\]]*)\]", text, re.MULTILINE)
    assert allowed
    assert sorted(re.findall(r'"([^"]*)"', allowed.group(1))) == [
        "fmt",
        "init",
        "render",
        "validate",
    ]
    # Whole expression: an added "|| true" or a plain value in place of tonumber is red.
    assert re.search(
        r"checked_command\s*=\s*\(\s*contains\(local\.offline_commands, get_terraform_command\(\)\)"
        r"\s*&& length\(local\.backend_args\) == 0\s*\?\s*get_terraform_command\(\)\s*:"
        r'\s*tonumber\("blocked by spec 011',
        text,
    )
    assert re.search(r'arguments\s*=\s*\["-backend=false"\]', text)


def test_every_unit_includes_the_root() -> None:
    units = sorted((ROOT_HCL.parent).glob("*/edge/*/terragrunt.hcl"))
    assert len(units) == 8
    for unit in units:
        text = unit.read_text(encoding="utf-8")
        assert re.search(
            r'^include "root" \{\s*path\s*=\s*find_in_parent_folders\("root\.hcl"\)\s*\}',
            text,
            re.MULTILINE,
        ), unit


@pytest.fixture(scope="module")
def tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Copy of the Terraform tree as its own git repository (the units use get_repo_root)."""
    if not (shutil.which("terragrunt") and shutil.which("terraform")):
        stop = pytest.fail if os.environ.get("CI") else pytest.skip
        stop("terragrunt and terraform are not installed")
    target = tmp_path_factory.mktemp("repo")
    ignore = shutil.ignore_patterns(".terraform", ".terragrunt-cache", "secrets.yml")
    for name in ("environments", "modules", "src/auth_bff/src", "src/auth_bff/handler.py"):
        source = ROOT / name
        if source.is_dir():
            shutil.copytree(source, target / name, ignore=ignore)
        else:
            shutil.copy(source, target / name)
    subprocess.run(["git", "init", "-q", str(target)], check=True, timeout=20)
    return target


def terragrunt(tree: Path, unit: str, *args: str) -> tuple[int, str]:
    """Run in a unit with no credentials, a false bucket name and a closed AWS endpoint."""
    home = tree / "home"
    home.mkdir(exist_ok=True)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "AWS_CONFIG_FILE": os.devnull,
        "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
        "AWS_EC2_METADATA_DISABLED": "true",
        "AWS_ENDPOINT_URL": "http://127.0.0.1:9",
        "TG_NON_INTERACTIVE": "true",
        "TF_STATE_BUCKET": "false-bucket-name",
    }
    env.update({k: v for k, v in os.environ.items() if k.startswith("TF_PLUGIN_CACHE")})
    result = subprocess.run(
        ["terragrunt", *args],
        cwd=tree / "environments" / unit,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    return result.returncode, result.stdout + result.stderr


@pytest.mark.parametrize(
    "command",
    [
        ("plan",),
        ("apply",),
        ("import", "aws_sns_topic.x", "x"),
        ("destroy",),
        ("output",),
        ("state", "list"),
        ("run", "--all", "--", "plan"),
        ("init", "-migrate-state"),
        ("init", "-backend=true"),
    ],
    ids=" ".join,
)
def test_the_root_stops_a_cloud_command(tree: Path, command: tuple[str, ...]) -> None:
    code, out = terragrunt(tree, "dev/edge/auth", *command)
    assert code != 0
    assert "spec 011" in out


@pytest.mark.parametrize("unit", ["prod/edge/cert", "prod/edge/frontend"])
def test_the_root_stops_a_plan_in_prod(tree: Path, unit: str) -> None:
    code, out = terragrunt(tree, unit, "plan")
    assert code != 0
    assert "spec 011" in out


# The units with dependencies: mocks are used and the automatic init stays without backend.
@pytest.mark.parametrize("unit", ["dev/edge/frontend", "prod/edge/auth-bff"])
def test_validate_passes_offline(tree: Path, unit: str) -> None:
    code, out = terragrunt(tree, unit, "validate")
    assert code == 0, out
