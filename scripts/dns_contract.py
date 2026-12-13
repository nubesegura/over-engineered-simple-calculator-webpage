"""Builder of the DNS contract, schema version 2 (producer `webpage`).

Pure functions from typed inputs (the certificate validation record reported by ACM, the
CloudFront distribution domain name) to records, manifests and the contract document. The output
is deterministic: records sorted by id, canonical JSON (sorted keys, compact separators, ASCII;
the same form as the shared-resources producer), SHA-256 per record kind. Nothing here reads the
environment or calls AWS. Every refusal is a ContractError that names the field.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

SCHEMA_VERSION = 2
PRODUCER = "webpage"
VALIDATION_TTL = 300
MAX_PARAMETER_BYTES = 4096
# Fixed hosted zone ID of every CloudFront alias target (same value as templates/frontend.yaml).
CLOUDFRONT_ALIAS_ZONE = "Z2FDTNDATAQYW2"
ENVIRONMENTS = ("dev", "prod")
KINDS = ("alias", "validation")
VALIDATION_ID = "validation-web"
ALIAS_IDS = (("alias-web-a", "A"), ("alias-web-aaaa", "AAAA"))

_DOMAIN = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
_ACCOUNT_ID = re.compile(r"[0-9]{12}")
_VALIDATION_VALUE = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*\.acm-validations\.aws")
_CLOUDFRONT_HOST = re.compile(r"d[a-z0-9]+\.cloudfront\.net")
_SENSITIVE = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])|arn:|@", re.IGNORECASE)
# ACM tokens (name and value of the validation record), CloudFront ids and SHA-256 digests are
# long random strings: a run of 12 digits inside them is chance, not an account id.
_RANDOM_FIELDS = frozenset({"name", "value", "dns_name", "sha256"})

Record = dict[str, Any]


class ContractError(ValueError):
    """A value must not enter the contract, or an input does not have the expected shape."""


@dataclass(frozen=True)
class ValidationInput:
    """The validation record of the certificate as DescribeCertificate reports it."""

    name: str
    type: str
    value: str


@dataclass(frozen=True)
class AliasInput:
    """The domain name of the CloudFront distribution (root stack output)."""

    dns_name: str


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _strings(value: Any, key: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield key, value
    elif isinstance(value, dict):
        for name, item in value.items():
            yield from _strings(name, key)
            yield from _strings(item, str(name))
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item, key)


def ensure_safe(value: Any, label: str, account_id: str | None) -> Any:
    """Refuse the actual account id, ARNs, email addresses and 12-digit runs outside random ids."""
    for key, text in _strings(value):
        lowered = text.lower()
        hit = (account_id is not None and account_id in text) or "arn:" in lowered or "@" in text
        if not hit and key not in _RANDOM_FIELDS:
            hit = _SENSITIVE.search(text) is not None
        if hit:
            raise ContractError(f"{label}: a value looks like an account id, ARN or email")
    return value


def _checked(value: Any, label: str, account_id: str | None) -> Any:
    """ensure_safe plus the size limit of one SSM Standard parameter."""
    ensure_safe(value, label, account_id)
    if len(canonical_json(value).encode("utf-8")) > MAX_PARAMETER_BYTES:
        raise ContractError(f"{label}: larger than {MAX_PARAMETER_BYTES} bytes")
    return value


def check_inputs(
    env: str, web_domain: str, expected_web_domain: str, account_id: str | None
) -> None:
    if env not in ENVIRONMENTS:
        raise ContractError(f"environment: expected one of {', '.join(ENVIRONMENTS)}")
    if not _DOMAIN.fullmatch(web_domain):
        raise ContractError("web_domain: must be lowercase, well formed and without a trailing dot")
    if web_domain != expected_web_domain:
        raise ContractError("web_domain: differs from the DomainName of the parameter file")
    if account_id is not None and not _ACCOUNT_ID.fullmatch(account_id):
        raise ContractError("account_id: must be the 12-digit id of the verified caller")


def _no_trailing_dot(text: str) -> str:
    """ACM reports DNS names with a trailing dot; the contract never has one."""
    return text[:-1] if text.endswith(".") else text


def validation_record(web_domain: str, entry: ValidationInput) -> Record:
    name = _no_trailing_dot(entry.name)
    value = _no_trailing_dot(entry.value)
    if not re.fullmatch(rf"_[0-9a-f]{{32}}\.{re.escape(web_domain)}", name):
        raise ContractError(f"validation.name: must be _<32 hex>.{web_domain}, lowercase, no dot")
    if entry.type != "CNAME":
        raise ContractError("validation.type: must be CNAME")
    if not _VALIDATION_VALUE.fullmatch(value):
        raise ContractError("validation.value: must end in .acm-validations.aws")
    return {
        "id": VALIDATION_ID,
        "kind": "validation",
        "name": name,
        "type": "CNAME",
        "value": value,
        "ttl": VALIDATION_TTL,
        "validates": web_domain,
        "permanent": True,
    }


def alias_record(record_id: str, record_type: str, web_domain: str, entry: AliasInput) -> Record:
    return {
        "id": record_id,
        "kind": "alias",
        "name": web_domain,
        "type": record_type,
        "alias": {
            "dns_name": entry.dns_name,
            "hosted_zone_id": CLOUDFRONT_ALIAS_ZONE,
            "evaluate_target_health": False,
        },
        "routing": "simple",
    }


def check_alias_record(record: Record, web_domain: str) -> None:
    """Refuse a distribution domain name that is not d<id>.cloudfront.net.

    The record name and the zone are set by alias_record itself from the web domain and the
    CLOUDFRONT_ALIAS_ZONE constant, so only the caller-supplied target needs checking.
    """
    if not _CLOUDFRONT_HOST.fullmatch(record["alias"]["dns_name"]):
        raise ContractError("alias.dns_name: must be d<id>.cloudfront.net, lowercase")


def build_validation_records(
    web_domain: str, entry: ValidationInput, account_id: str | None = None
) -> list[Record]:
    record = validation_record(web_domain, entry)
    return [_checked(record, "validation record", account_id)]


def build_alias_records(
    web_domain: str, entry: AliasInput, account_id: str | None = None
) -> list[Record]:
    records = [alias_record(i, t, web_domain, entry) for i, t in ALIAS_IDS]
    for record in records:
        check_alias_record(record, web_domain)
        _checked(record, f"alias record {record['id']}", account_id)
    return sorted(records, key=lambda record: record["id"])


def kind_hash(records: list[Record]) -> str:
    """SHA-256 of the canonical content of one kind, records in id order."""
    ordered = sorted(records, key=lambda record: record["id"])
    return hashlib.sha256(canonical_json(ordered).encode("utf-8")).hexdigest()


def build_manifest(
    kind: str,
    records: list[Record],
    env: str,
    web_domain: str,
    account_id: str | None = None,
) -> Record:
    ordered = sorted(records, key=lambda record: record["id"])
    manifest: Record = {
        "schema_version": SCHEMA_VERSION,
        "producer": PRODUCER,
        "environment": env,
        "web_domain": web_domain,
        "kind": kind,
        "record_ids": [record["id"] for record in ordered],
        "sha256": kind_hash(ordered),
    }
    _checked(manifest, f"manifest {kind}", account_id)
    return manifest


def build_contract(
    env: str,
    web_domain: str,
    *,
    expected_web_domain: str,
    validation: ValidationInput | None = None,
    alias: AliasInput | None = None,
    account_id: str | None = None,
) -> Record:
    """Contract document of the kinds that have inputs (the others are not built at all)."""
    check_inputs(env, web_domain, expected_web_domain, account_id)
    ensure_safe([env, web_domain], "contract header", account_id)
    by_kind: dict[str, list[Record]] = {}
    if validation is not None:
        by_kind["validation"] = build_validation_records(web_domain, validation, account_id)
    if alias is not None:
        by_kind["alias"] = build_alias_records(web_domain, alias, account_id)
    if not by_kind:
        raise ContractError("contract: no input given for any kind")
    return {
        "schema_version": SCHEMA_VERSION,
        "producer": PRODUCER,
        "environment": env,
        "web_domain": web_domain,
        "manifests": {
            kind: build_manifest(kind, records, env, web_domain, account_id)
            for kind, records in sorted(by_kind.items())
        },
        "records": [record for kind in sorted(by_kind) for record in by_kind[kind]],
    }
