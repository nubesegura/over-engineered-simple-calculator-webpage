"""Dev and prod values of the Terraform tree equal the CloudFormation ones (accepted difference 5).

Terraform has no template rule that refuses a wrong value, so a change on one side only fails here.
"""

from __future__ import annotations

import re

import pytest

from iac_common import REPO_ROOT, load_parameters

# local of environments/<env>/env.hcl -> parameter of parameters/<env>-us-east-2.json
VALUES = {
    "web_domain_name": "DomainName",
    "user_pool_deletion_protection": "UserPoolDeletionProtection",
    "bff_log_retention_days": "LogRetentionDays",
    "bff_tracing_mode": "TracingMode",
    "cloudfront_price_class": "PriceClass",
}


def literal(text: str, name: str) -> str:
    """The one literal assigned to `name`; an expression or a second assignment fails."""
    found = re.findall(rf'^\s*{name}\s*=\s*("[^"\n]*"|\d+)\s*$', text, re.MULTILINE)
    assert len(found) == 1, name
    return str(found[0]).strip('"')


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_environment_values_equal_the_parameters(env: str) -> None:
    text = (REPO_ROOT / "environments" / env / "env.hcl").read_text(encoding="utf-8")
    parameters = load_parameters(env)["Parameters"]
    assert {name: literal(text, name) for name in VALUES} == {
        name: parameters[key] for name, key in VALUES.items()
    }


def test_mfa_equals_the_template() -> None:
    # MFA is fixed on both sides, the same in every environment.
    component = (REPO_ROOT / "modules" / "auth" / "main.tf").read_text(encoding="utf-8")
    template = (REPO_ROOT / "templates" / "auth.yaml").read_text(encoding="utf-8")
    values = re.findall(r'^\s*MfaConfiguration:\s*"?(\w+)"?\s*$', template, re.MULTILINE)
    assert values
    assert set(values) == {literal(component, "mfa_configuration")}
