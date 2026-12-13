"""Text checks of the deploy workflows on the new layout (no YAML library, no network)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def read(name: str) -> str:
    return (WORKFLOWS / name).read_text(encoding="utf-8")


def step(text: str, name: str) -> str:
    """The text of one step: from its name line to the next step."""
    return text.split(f"- name: {name}\n")[1].split("\n      - name:")[0]


@pytest.mark.parametrize("name", ["deploy.yml", "deploy-dev.yml", "deploy-prod.yml"])
def test_no_route53_zone_variable_is_left(name: str) -> None:
    assert "ROUTE53_ZONE_ID" not in read(name)


def test_the_concurrency_group_is_shared_with_certificate_and_destroy() -> None:
    deploy = read("deploy.yml")
    assert "group: iac-${{ inputs.environment }}" in deploy
    assert "group: deploy-" not in deploy
    assert "group: iac-${{ inputs.environment }}" in read("certificate.yml")
    assert "group: iac-dev" in read("destroy-dev.yml")


def test_front_checks_come_from_the_composite_action_with_bucket_and_prod_web_acl() -> None:
    front = step(read("deploy.yml"), "Front checks")
    assert "uses: ./.github/actions/front-checks" in front
    assert 'check-bucket: "true"' in front
    assert "check-web-acl: ${{ inputs.environment == 'prod' }}" in front
    assert "waf-web-acl-arn: ${{ vars.WAF_WEB_ACL_ARN }}" in front
    deploy = read("deploy.yml")
    for old in ("Configure AWS Credentials", "Verify target AWS account", "Validate branch"):
        assert f"- name: {old}" not in deploy


GATE = "if: ${{ inputs.mode == 'deploy' }}"
POST_DEPLOY_STEPS = (
    "Hand-off values for the backends",
    "Setup Flutter",
    "Build Flutter Web",
    "Publish web page",
    "Smoke test",
    "Smoke test BFF",
)


def test_the_cloudformation_step_passes_the_mode_and_the_contract_document() -> None:
    deploy = read("deploy.yml")
    cfn = step(deploy, "CloudFormation deploy")
    assert "CONTRACT_DOCUMENT: ${{ runner.temp }}/dns-contract-alias.json" in cfn
    assert "--review-only" in cfn and "--evidence" in cfn
    upload = step(deploy, "Upload the contract document")
    assert "actions/upload-artifact@" in upload
    assert "path: ${{ runner.temp }}/dns-contract-alias.json" in upload


def test_rollback_recovery_needs_dev_and_the_deploy_mode() -> None:
    code = [
        line.strip()
        for line in step(read("deploy.yml"), "CloudFormation deploy").splitlines()
        if not line.strip().startswith("#")
    ]
    flagged = [line for line in code if "--recover-rollback" in line]
    assert flagged == [
        'if [ "$TARGET" = "dev" ] && [ "$MODE" = "deploy" ]; then FLAGS+=(--recover-rollback); fi'
    ]
    assert any(
        'if [ "$MODE" = "review-only" ] || [ "$MODE" = "evidence" ]; then FLAGS+=(--review-only)'
        in line
        for line in code
    )
    assert any('if [ "$MODE" = "evidence" ]; then FLAGS+=(--evidence); fi' in line for line in code)


def test_the_mode_validation_step_closes_the_value_set_and_restricts_the_other_modes() -> None:
    validation = step(read("deploy.yml"), "Validate the mode")
    assert "MODE: ${{ inputs.mode }}" in validation
    assert "deploy) ;;" in validation
    assert "review-only | evidence | check-nested-policy)" in validation
    assert 'if [ "$TARGET" != "dev" ]; then' in validation
    assert "IAC_TOOL" not in validation
    assert "exit 1" in validation.split("*)")[1]


def test_inputs_are_never_interpolated_inside_a_run_block() -> None:
    for name in ("deploy.yml", "deploy-dev.yml", "deploy-prod.yml"):
        in_run = False
        for line in read(name).splitlines():
            stripped = line.strip()
            if stripped.startswith("run:"):
                in_run = stripped == "run: |" or "${{" in stripped
                assert "${{" not in stripped, f"{name}: {stripped}"
                continue
            if in_run and stripped and not line.startswith(" " * 10):
                in_run = False
            if in_run:
                assert "${{" not in line, f"{name}: {stripped}"


@pytest.mark.parametrize("name", POST_DEPLOY_STEPS)
def test_every_post_deploy_step_carries_the_exact_mode_gate(name: str) -> None:
    lines = step(read("deploy.yml"), name).splitlines()
    assert lines[0].strip() == GATE


def test_the_gate_is_used_by_the_post_deploy_steps_only() -> None:
    assert read("deploy.yml").count(GATE) == len(POST_DEPLOY_STEPS)


def test_publish_reads_the_root_outputs() -> None:
    publish = step(read("deploy.yml"), "Publish web page")
    assert "--key WebBucketName" in publish
    assert "--unit frontend" not in publish and "--key BucketName" not in publish


def test_only_deploy_dev_has_the_mode_input() -> None:
    dev, prod = read("deploy-dev.yml"), read("deploy-prod.yml")
    for option in ("deploy", "review-only", "evidence"):
        assert f"- {option}\n" in dev
    assert "mode: ${{ inputs.mode || 'deploy' }}" in dev
    assert "inputs:" not in prod and "mode:" not in prod
    reusable = read("deploy.yml")
    assert "mode:" in reusable and "default: deploy" in reusable


def code_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if not line.strip().startswith("#")]


def declared_secrets(text: str) -> dict[str, bool]:
    """Secrets declared under on.workflow_call.secrets, with their `required` flag."""
    found: dict[str, bool] = {}
    in_block, name = False, ""
    for line in code_lines(text):
        if line == "    secrets:":
            in_block = True
        elif in_block and re.match(r"^\S|^  \S|^    \S", line):
            in_block = False
        elif in_block and (match := re.match(r"^      (\w+):\s*$", line)):
            name = match.group(1)
            found[name] = False
        elif in_block and line.strip() == "required: true":
            found[name] = True
    return found


def called_workflows(text: str) -> list[str]:
    return re.findall(r"uses: \./\.github/workflows/([\w.-]+)", "\n".join(code_lines(text)))


def test_callers_never_use_secrets_inherit() -> None:
    for caller in sorted(WORKFLOWS.glob("*.yml")):
        assert not re.search(r"^\s*secrets:\s*inherit", caller.read_text("utf-8"), re.MULTILINE), (
            caller.name
        )


def test_reusable_workflows_declare_every_secret_they_read() -> None:
    for reusable in sorted(WORKFLOWS.glob("*.yml")):
        text = reusable.read_text(encoding="utf-8")
        if "workflow_call:" not in text:
            continue
        read_names = set(re.findall(r"secrets\.(\w+)", "\n".join(code_lines(text))))
        assert read_names == set(declared_secrets(text)), reusable.name


def test_callers_pass_every_secret_the_reusable_workflow_declares() -> None:
    for caller in sorted(WORKFLOWS.glob("*.yml")):
        text = caller.read_text(encoding="utf-8")
        for callee in called_workflows(text):
            for secret in declared_secrets(read(callee)):
                assert f"      {secret}: ${{{{ secrets.{secret} }}}}" in text, (
                    f"{caller.name} -> {callee}: {secret}"
                )
