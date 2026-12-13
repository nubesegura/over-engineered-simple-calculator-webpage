"""Consistency of parameters/<env>-us-east-2.json and templates/stacks.json."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from iac_common import (
    REPO_ROOT,
    ConfigError,
    load_parameters,
    load_stacks,
    parameters_path,
)

MANDATORY_TAGS = {"team-owner", "project-name", "app-name", "repo-name", "env-type"}
FORBIDDEN_KEYS = ("Email", "Secret", "Password", "Token", "HostedZoneId")
DOMAINS = {
    "dev": "over-engineered-simple-calculator.dev.nube-segura.com",
    "prod": "over-engineered-simple-calculator.nube-segura.com",
}
BOUNDARY = "iamp-useast2-baseline-boundary-org"


def test_old_parameter_files_are_gone() -> None:
    assert not (REPO_ROOT / "parameters" / "dev.json").exists()
    assert not (REPO_ROOT / "parameters" / "prod.json").exists()
    assert sorted(p.name for p in (REPO_ROOT / "parameters").iterdir()) == [
        "dev-us-east-2.json",
        "prod-us-east-2.json",
    ]


def test_loader_reads_the_regional_file() -> None:
    assert parameters_path("dev").name == "dev-us-east-2.json"
    assert load_parameters("prod")["Parameters"]["EnvType"] == "prod"


def test_loader_refuses_missing_and_malformed_files(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_parameters("dev", tmp_path)
    parameters_path("dev", tmp_path).write_text('{"Parameters": {}}', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_parameters("dev", tmp_path)


def test_both_files_have_identical_keys() -> None:
    dev, prod = load_parameters("dev"), load_parameters("prod")
    assert set(dev) == set(prod) == {"Parameters", "Tags"}
    assert set(dev["Parameters"]) == set(prod["Parameters"])
    assert set(dev["Tags"]) == set(prod["Tags"]) == MANDATORY_TAGS


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_environment_identity_is_consistent(env: str) -> None:
    config = load_parameters(env)
    assert config["Parameters"]["EnvType"] == env
    assert config["Tags"]["env-type"] == env
    assert config["Tags"]["repo-name"] == "over-engineered-simple-calculator-webpage"
    assert config["Parameters"]["DomainName"] == DOMAINS[env]
    assert config["Parameters"]["PermissionsBoundaryName"] == BOUNDARY


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_values_are_strings_without_secrets_or_account_data(env: str) -> None:
    config = load_parameters(env)
    assert all(isinstance(v, str) for v in config["Parameters"].values())
    assert all(isinstance(v, str) for v in config["Tags"].values())
    assert not [k for k in config["Parameters"] if any(word in k for word in FORBIDDEN_KEYS)]
    assert config["Parameters"]["WebAclArn"] == ""
    text = json.dumps(config)
    assert not re.search(r"\d{12}", text)
    assert "arn:" not in text
    # No host other than the two web domains (the temporary management-account host stays out).
    hosts = set(re.findall(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", text))
    assert hosts == {DOMAINS[env]}


def test_prod_invariants_hold() -> None:
    prod = load_parameters("prod")["Parameters"]
    assert prod["UserPoolDeletionProtection"] == "ACTIVE"
    assert prod["TracingMode"] == "Active"
    assert prod["LogRetentionDays"] == "365"
    assert prod["PriceClass"] == "PriceClass_All"
    assert ".dev." not in prod["DomainName"]


def test_dev_uses_the_cheap_settings() -> None:
    dev = load_parameters("dev")["Parameters"]
    assert dev["UserPoolDeletionProtection"] == "INACTIVE"
    assert dev["TracingMode"] == "PassThrough"
    assert dev["PriceClass"] == "PriceClass_100"
    assert dev["DomainName"].split(".", 1)[1].startswith("dev.")


def test_catalog_has_root_and_cert_per_environment() -> None:
    for env in ("dev", "prod"):
        _, entries = load_stacks(env)
        assert [e["unit"] for e in entries] == ["root", "cert"]
        root, cert = entries
        assert root["stack"] == f"stk-useast2-oecalc-web-{env}"
        assert (root["region"], root["template"], root["sam"]) == (
            "us-east-2",
            "templates/root.yaml",
            True,
        )
        assert cert["stack"] == f"stk-useast1-oecalc-web-cert-{env}"
        assert (cert["region"], cert["template"], cert["sam"]) == (
            "us-east-1",
            "templates/cert.yaml",
            False,
        )


def test_catalog_lists_the_four_legacy_stacks_per_environment() -> None:
    data, _ = load_stacks("dev")
    for env in ("dev", "prod"):
        legacy = data["legacyStacks"][env]
        assert [(e["stack"], e["region"]) for e in legacy] == [
            (f"stk-useast2-oecalc-auth-{env}", "us-east-2"),
            (f"stk-useast1-oecalc-cert-{env}", "us-east-1"),
            (f"stk-useast2-oecalc-auth-bff-{env}", "us-east-2"),
            (f"stk-useast2-oecalc-frontend-{env}", "us-east-2"),
        ]


def test_catalog_reads_both_buckets_from_ssm_and_units_include_the_cert() -> None:
    data, _ = load_stacks("dev")
    assert data["artifactsBucketParameter"] == "/addons/org/sam-artifacts/bucket-name"
    assert data["terraformStateBucketParameter"] == "/addons/org/tfstate/bucket-name"
    assert "terraformStateBucketPattern" not in data
    assert "edge/cert" in data["terraformUnits"]
    text = (REPO_ROOT / "templates" / "stacks.json").read_text(encoding="utf-8")
    assert "bckt-" not in text
    assert not re.search(r"\d{12}", text)


def test_catalog_matches_between_environments() -> None:
    _, dev = load_stacks("dev")
    _, prod = load_stacks("prod")
    keys = ("unit", "region", "template", "sam")
    assert [[e[k] for k in keys] for e in dev] == [[e[k] for k in keys] for e in prod]
    assert all(e["stack"].endswith("-dev") for e in dev)
    assert all(e["stack"].endswith("-prod") for e in prod)
