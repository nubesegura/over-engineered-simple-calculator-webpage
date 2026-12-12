"""Tests of scripts/dns_contract.py: records, manifests, canonical form and refusals (no AWS)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

import dns_contract as dc

FIXTURES = Path(__file__).parent / "fixtures" / "010"
WEB = "example.test"
TOKEN = "a1b2c3d4" * 4
VALIDATION = dc.ValidationInput(
    name=f"_{TOKEN}.{WEB}.",
    type="CNAME",
    value="_fedcba9876543210fedcba9876543210.abcdefghij.acm-validations.aws.",
)
ALIAS = dc.AliasInput(dns_name="d1abcdef2ghij.cloudfront.net")
ACCOUNT = "123456789012"


def contract(**overrides: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "env": "dev",
        "web_domain": WEB,
        "expected_web_domain": WEB,
        "validation": VALIDATION,
        "alias": ALIAS,
        "account_id": ACCOUNT,
    }
    arguments.update(overrides)
    return dc.build_contract(**arguments)


def by_id(document: dict[str, Any]) -> dict[str, Any]:
    return {record["id"]: record for record in document["records"]}


def test_validation_record_has_the_documented_fields() -> None:
    record = by_id(contract())["validation-web"]
    assert record == {
        "id": "validation-web",
        "kind": "validation",
        "name": f"_{TOKEN}.{WEB}",
        "type": "CNAME",
        "value": "_fedcba9876543210fedcba9876543210.abcdefghij.acm-validations.aws",
        "ttl": 300,
        "validates": WEB,
        "permanent": True,
    }


@pytest.mark.parametrize(
    ("record_id", "record_type"), [("alias-web-a", "A"), ("alias-web-aaaa", "AAAA")]
)
def test_alias_records_point_at_the_cloudfront_zone_without_ttl(
    record_id: str, record_type: str
) -> None:
    record = by_id(contract())[record_id]
    assert record == {
        "id": record_id,
        "kind": "alias",
        "name": WEB,
        "type": record_type,
        "alias": {
            "dns_name": "d1abcdef2ghij.cloudfront.net",
            "hosted_zone_id": "Z2FDTNDATAQYW2",
            "evaluate_target_health": False,
        },
        "routing": "simple",
    }
    assert "ttl" not in record


def test_zone_constant_is_the_one_used_by_the_frontend_template() -> None:
    assert dc.CLOUDFRONT_ALIAS_ZONE == "Z2FDTNDATAQYW2"


def test_manifests_list_sorted_ids_and_hash_only_their_kind() -> None:
    document = contract()
    alias = document["manifests"]["alias"]
    validation = document["manifests"]["validation"]
    assert set(alias) == {
        "schema_version",
        "producer",
        "environment",
        "web_domain",
        "kind",
        "record_ids",
        "sha256",
    }
    assert alias["schema_version"] == 2
    assert alias["producer"] == "webpage"
    assert alias["kind"] == "alias"
    assert alias["record_ids"] == ["alias-web-a", "alias-web-aaaa"]
    assert validation["record_ids"] == ["validation-web"]
    records = [r for r in document["records"] if r["kind"] == "alias"]
    expected = hashlib.sha256(dc.canonical_json(records).encode()).hexdigest()
    assert alias["sha256"] == expected


def test_same_inputs_give_byte_identical_output() -> None:
    assert dc.canonical_json(contract()) == dc.canonical_json(contract())


def test_a_kind_without_input_is_not_built() -> None:
    only_validation = contract(alias=None)
    assert sorted(only_validation["manifests"]) == ["validation"]
    assert [r["id"] for r in only_validation["records"]] == ["validation-web"]
    only_alias = contract(validation=None)
    assert sorted(only_alias["manifests"]) == ["alias"]


def test_a_contract_without_any_input_is_refused() -> None:
    with pytest.raises(dc.ContractError, match="no input"):
        contract(validation=None, alias=None)


def test_golden_vectors_equal_the_shared_resources_canonical_form() -> None:
    golden = json.loads((FIXTURES / "golden_shared_resources.json").read_text(encoding="utf-8"))
    web = golden["web_domain"]
    document = contract(
        web_domain=web,
        expected_web_domain=web,
        validation=dc.ValidationInput(
            golden["validation_name"] + ".", "CNAME", golden["validation_value"] + "."
        ),
        alias=dc.AliasInput(golden["distribution_domain"]),
    )
    validation = [r for r in document["records"] if r["kind"] == "validation"]
    assert dc.canonical_json(validation[0]) == golden["validation_record_canonical"]
    assert document["manifests"]["validation"]["sha256"] == golden["validation_sha256"]
    alias = [r for r in document["records"] if r["kind"] == "alias"]
    assert dc.canonical_json(alias) == golden["alias_records_canonical"]
    assert document["manifests"]["alias"]["sha256"] == golden["alias_sha256"]


def test_canonical_json_is_sorted_compact_and_ascii() -> None:
    assert dc.canonical_json({"b": 1, "a": ["é"]}) == '{"a":["\\u00e9"],"b":1}'


@pytest.mark.parametrize(
    ("override", "field"),
    [
        (
            {"validation": dc.ValidationInput(f"_{TOKEN}.other.test", "CNAME", VALIDATION.value)},
            "validation.name",
        ),
        (
            {
                "validation": dc.ValidationInput(
                    f"_{TOKEN.upper()}.{WEB}", "CNAME", VALIDATION.value
                )
            },
            "validation.name",
        ),
        (
            {"validation": dc.ValidationInput(f"_abc.{WEB}", "CNAME", VALIDATION.value)},
            "validation.name",
        ),
        ({"validation": dc.ValidationInput(WEB, "CNAME", VALIDATION.value)}, "validation.name"),
        (
            {"validation": dc.ValidationInput(f"_{TOKEN}.{WEB}", "TXT", VALIDATION.value)},
            "validation.type",
        ),
        (
            {"validation": dc.ValidationInput(f"_{TOKEN}.{WEB}", "CNAME", "_x.y.example.com")},
            "validation.value",
        ),
        ({"alias": dc.AliasInput("d1abc.example.com")}, "alias.dns_name"),
        ({"alias": dc.AliasInput("D1ABC.cloudfront.net")}, "alias.dns_name"),
        ({"alias": dc.AliasInput("evil.cloudfront.net")}, "alias.dns_name"),
        ({"expected_web_domain": "other.test"}, "web_domain"),
        ({"web_domain": "Example.test", "expected_web_domain": "Example.test"}, "web_domain"),
        ({"web_domain": "example.test.", "expected_web_domain": "example.test."}, "web_domain"),
        ({"env": "staging"}, "environment"),
    ],
)
def test_invalid_inputs_are_refused_naming_the_field(override: dict[str, Any], field: str) -> None:
    with pytest.raises(dc.ContractError, match=field):
        contract(**override)


@pytest.mark.parametrize(
    "value",
    [f"x{ACCOUNT}y", "a.arn:aws.example.test", "ARN:x", "a@b.example.test"],
)
def test_sensitive_values_are_refused_in_any_field(value: str) -> None:
    with pytest.raises(dc.ContractError, match="account id, ARN or email"):
        dc.ensure_safe({"validates": value}, "record", ACCOUNT)


def test_the_actual_account_id_is_refused_even_inside_an_acm_token() -> None:
    token = f"0123{ACCOUNT}456789abcdef0123"
    assert len(token) == 32
    entry = dc.ValidationInput(f"_{token}.{WEB}", "CNAME", VALIDATION.value)
    with pytest.raises(dc.ContractError, match="account id"):
        contract(validation=entry)


def test_a_twelve_digit_run_inside_an_acm_token_or_cloudfront_id_passes() -> None:
    other = "999988887777"
    token = f"0123{other}456789abcdef0123"
    value = f"_{other}aaaaaaaaaaaaaaaaaaaaaaaaaaaa.{other}.acm-validations.aws"
    document = contract(
        validation=dc.ValidationInput(f"_{token}.{WEB}", "CNAME", value),
        alias=dc.AliasInput(f"d{other}.cloudfront.net"),
    )
    assert by_id(document)["validation-web"]["name"] == f"_{token}.{WEB}"
    assert by_id(document)["alias-web-a"]["alias"]["dns_name"] == f"d{other}.cloudfront.net"


def test_a_twelve_digit_run_in_the_domain_is_refused_by_the_heuristic() -> None:
    domain = "x999988887777.example.test"
    with pytest.raises(dc.ContractError, match="account id, ARN or email"):
        contract(web_domain=domain, expected_web_domain=domain, account_id=None)


def test_a_hash_with_a_twelve_digit_run_is_not_refused() -> None:
    manifest = {"sha256": "a" + "123456789012" + "b" * 51}
    assert dc.ensure_safe(manifest, "manifest", None) is manifest


def test_a_record_over_4_kb_is_refused() -> None:
    huge = dc.AliasInput("d" + "a" * 4100 + ".cloudfront.net")
    with pytest.raises(dc.ContractError, match="4096"):
        contract(alias=huge)


def test_an_account_id_that_is_not_twelve_digits_is_refused() -> None:
    for bad in ("", "12345", "abcdefghijkl"):
        with pytest.raises(dc.ContractError, match="account_id"):
            contract(account_id=bad)


def test_without_an_account_id_only_the_heuristic_applies() -> None:
    assert contract(account_id=None)["environment"] == "dev"
