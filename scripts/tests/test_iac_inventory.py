"""Tests of scripts/iac_inventory.py with fake boto3 clients (no AWS access)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from botocore.exceptions import EndpointConnectionError
from fakes import FakeCfn, FakeFactory, FakeRootCfn, FakeSsm, client_error, resource

import iac_inventory

SECRET_VALUE = "super-secret-output-value"
ROOT = "stk-useast2-oecalc-web-dev"
CERT = "stk-useast1-oecalc-web-cert-dev"
BASE = "/oecalc/dev/dns-contract/webpage"
CONTRACT_VALUE = '{"id":"alias-web-a","secret":"contract-value"}'


def make_factory() -> tuple[FakeFactory, FakeRootCfn, FakeCfn]:
    log: list[tuple[str, ...]] = []
    east2, east1 = FakeRootCfn("us-east-2", log), FakeCfn("us-east-1", log)
    nested = {logical: east2.nested_stack_id(ROOT, logical) for logical in east2.NESTED}
    east2.add_stack(
        ROOT,
        "CREATE_COMPLETE",
        outputs={"UserPoolId": SECRET_VALUE, "AppClientId": SECRET_VALUE},
        resources=[
            resource(logical, "AWS::CloudFormation::Stack", physical)
            for logical, physical in nested.items()
        ],
    )
    east2.add_stack(
        nested["AuthStack"],
        "CREATE_COMPLETE",
        resources=[
            resource("UserPoolNonProd", "AWS::Cognito::UserPool", "pool-physical-id"),
            resource("AppClient", "AWS::Cognito::UserPoolClient", "client-physical-id"),
        ],
    )
    east2.add_stack(nested["AuthBffStack"], "UPDATE_COMPLETE")
    east2.add_stack(nested["FrontendStack"], "CREATE_COMPLETE", protection=False)
    east2.policies[ROOT] = "{}"
    east1.add_stack(
        CERT,
        "UPDATE_COMPLETE",
        protection=True,
        resources=[resource("Certificate", "AWS::CertificateManager::Certificate", "arn-physical")],
    )
    east1.policies[CERT] = "{}"
    ssm = FakeSsm(
        {
            f"{BASE}/records/alias-web-a": CONTRACT_VALUE,
            f"{BASE}/manifests/alias": CONTRACT_VALUE,
            "/oecalc/dev/dns-contract/other/records/x": CONTRACT_VALUE,
        }
    )
    factory = FakeFactory(
        {
            ("cloudformation", "us-east-2"): east2,
            ("cloudformation", "us-east-1"): east1,
            ("ssm", "us-east-2"): ssm,
        }
    )
    return factory, east2, east1


def test_inventory_lists_the_root_its_nested_stacks_and_the_certificate_stack() -> None:
    factory, _, _ = make_factory()
    inventory = iac_inventory.build_inventory("dev", factory)
    stacks = inventory["stacks"]
    assert [s["unit"] for s in stacks] == [
        "root",
        "root/AuthBffStack",
        "root/AuthStack",
        "root/FrontendStack",
        "cert",
    ]
    root, bff, auth, _frontend, cert = stacks
    assert root["stack"] == ROOT and root["parent"] is None
    assert bff["stack"] == f"{ROOT}-AuthBffStack-X1" and bff["parent"] == ROOT
    assert bff["status"] == "UPDATE_COMPLETE" and bff["region"] == "us-east-2"
    assert [r["logicalId"] for r in auth["resources"]] == ["AppClient", "UserPoolNonProd"]
    assert root["outputKeys"] == ["AppClientId", "UserPoolId"]
    assert cert["terminationProtection"] is True and cert["stackPolicy"] is True


def test_nested_stacks_are_found_by_the_parent_not_by_a_name_pattern() -> None:
    factory, east2, _ = make_factory()
    east2.add_stack("stk-useast2-oecalc-web-dev-Unrelated-ZZ", "CREATE_COMPLETE")
    names = [s["stack"] for s in iac_inventory.build_inventory("dev", factory)["stacks"]]
    assert "stk-useast2-oecalc-web-dev-Unrelated-ZZ" not in names


def test_the_contract_names_of_the_webpage_sub_path_are_listed_without_values() -> None:
    factory, _, _ = make_factory()
    contract = iac_inventory.build_inventory("dev", factory)["contract"]
    assert contract == {
        "path": BASE,
        "parameters": [f"{BASE}/manifests/alias", f"{BASE}/records/alias-web-a"],
    }
    text = json.dumps(contract) + iac_inventory.render_markdown(
        iac_inventory.build_inventory("dev", factory)
    )
    assert "contract-value" not in text


def test_an_absent_root_and_an_empty_contract_are_reported_as_absent() -> None:
    factory, east2, _ = make_factory()
    east2.stacks.clear()
    factory.clients[("ssm", "us-east-2")] = FakeSsm()
    inventory = iac_inventory.build_inventory("dev", factory)
    root = inventory["stacks"][0]
    assert root["status"] == "ABSENT" and root["resources"] == []
    assert [s["unit"] for s in inventory["stacks"]] == ["root", "cert"]
    assert inventory["contract"]["parameters"] == []


def test_a_contract_read_error_fails_closed() -> None:
    factory, _, _ = make_factory()
    ssm = FakeSsm()
    ssm.errors[("get_parameters_by_path", BASE)] = client_error("AccessDenied")
    factory.clients[("ssm", "us-east-2")] = ssm
    with pytest.raises(iac_inventory.InventoryError, match="AccessDenied"):
        iac_inventory.build_inventory("dev", factory)


def test_a_botocore_error_reading_the_contract_fails_closed() -> None:
    factory, _, _ = make_factory()
    ssm = FakeSsm()
    ssm.errors[("get_parameters_by_path", BASE)] = EndpointConnectionError(
        endpoint_url="https://ssm.invalid"
    )
    factory.clients[("ssm", "us-east-2")] = ssm
    with pytest.raises(iac_inventory.InventoryError, match="cannot read"):
        iac_inventory.build_inventory("dev", factory)


def test_inventory_holds_no_values() -> None:
    factory, _, _ = make_factory()
    text = json.dumps(
        iac_inventory.build_inventory("dev", factory)
    ) + iac_inventory.render_markdown(iac_inventory.build_inventory("dev", factory))
    assert SECRET_VALUE not in text
    assert "physical" not in text
    assert "arn:" not in text and "000000000000" not in text


def test_markdown_has_one_section_per_stack_and_one_for_the_contract() -> None:
    factory, _, _ = make_factory()
    markdown = iac_inventory.render_markdown(iac_inventory.build_inventory("dev", factory))
    assert markdown.count("### ") == 6
    assert "AWS::Cognito::UserPool" in markdown and f"### DNS contract ({BASE})" in markdown
    assert f"- {BASE}/manifests/alias" in markdown


def test_unreadable_stack_fails_closed() -> None:
    factory, east2, _ = make_factory()
    east2.describe_stacks = lambda StackName: (_ for _ in ()).throw(client_error("AccessDenied"))  # type: ignore[method-assign]
    assert iac_inventory.main(["--env", "dev"], client_factory=factory) == 1


def test_main_prints_json_and_writes_a_file(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    factory, _, _ = make_factory()
    assert iac_inventory.main(["--env", "dev"], client_factory=factory) == 0
    assert json.loads(capsys.readouterr().out)["environment"] == "dev"
    target = tmp_path / "inventory.md"
    code = iac_inventory.main(
        ["--env", "dev", "--format", "markdown", "--output", str(target)], client_factory=factory
    )
    assert code == 0 and target.read_text(encoding="utf-8").startswith("## ")
