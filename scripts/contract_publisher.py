#!/usr/bin/env python3
"""Build, publish and compare the DNS contract of the webpage in SSM Parameter Store.

Subcommands (inputs come from flags and the parameter file; AWS only through the client factory):
  build       offline: print the contract JSON built from the input flags (no AWS call).
  publish     --kind validation|alias: write the changed records of that kind under
              /oecalc/<env>/dns-contract/webpage/records/<id>, delete the stale ids of the same
              kind and write the manifest last.
  diff        read-only: compare the published parameters with a fresh build.
  delete-all  --env dev: delete the whole webpage sub-path (used by the destroy workflow of dev).

Inputs: the certificate validation record (--validation-name, --validation-value) for the
`validation` kind and the distribution domain name (--distribution-domain) for the `alias` kind.
For `publish` only the inputs of --kind are read.

Exit code 0 on success, 1 on any error (nothing more is written after the first SSM error), 2 when
`diff` finds a difference. The parameters live in us-east-2 whatever Region the caller runs in.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

import dns_contract
from iac_common import (
    ENVIRONMENTS,
    PARAMETERS_DIR,
    ClientFactory,
    ConfigError,
    error_code,
    load_parameters,
    make_client_factory,
)

CONTEXT = "oecalc"
SSM_REGION = "us-east-2"
CHANGED_MESSAGE = "contract changed, apply the DNS repository"
MANDATORY_TAGS = ("team-owner", "project-name", "app-name", "repo-name", "env-type")
RECORD_PREFIX = {"validation": "validation-", "alias": "alias-"}
EXIT_ERROR = 1
EXIT_DIFFERENT = 2


class PublishError(RuntimeError):
    """Reading or changing the published contract, or an output file, failed."""


def base_path(env: str) -> str:
    return f"/{CONTEXT}/{env}/dns-contract/webpage"


class SsmStore:
    """The SSM calls of the publisher; every failure names the path and the error code."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def read(self, path: str) -> dict[str, str]:
        values: dict[str, str] = {}
        token: str | None = None
        try:
            while True:
                extra = {"NextToken": token} if token else {}
                page = self._client.get_parameters_by_path(
                    Path=path, Recursive=True, WithDecryption=False, **extra
                )
                values.update({p["Name"]: p["Value"] for p in page.get("Parameters", [])})
                token = page.get("NextToken")
                if not token:
                    return values
        except ClientError as exc:
            if error_code(exc) == "ParameterNotFound":
                return {}
            raise PublishError(f"cannot read {path}/: {error_code(exc)}") from exc

    def create(self, name: str, value: str, tags: Mapping[str, str]) -> None:
        self._call(
            name,
            lambda: self._client.put_parameter(
                Name=name, Value=value, Type="String", Tier="Standard", Tags=_tag_list(tags)
            ),
        )

    def update(self, name: str, value: str, tags: Mapping[str, str]) -> None:
        self._call(
            name,
            lambda: self._client.put_parameter(
                Name=name, Value=value, Type="String", Tier="Standard", Overwrite=True
            ),
        )
        self._call(
            name,
            lambda: self._client.add_tags_to_resource(
                ResourceType="Parameter", ResourceId=name, Tags=_tag_list(tags)
            ),
        )

    def delete(self, name: str) -> None:
        try:
            self._client.delete_parameter(Name=name)
        except ClientError as exc:
            if error_code(exc) != "ParameterNotFound":
                raise PublishError(f"cannot delete {name}: {error_code(exc)}") from exc

    @staticmethod
    def _call(name: str, call: Callable[[], Any]) -> None:
        try:
            call()
        except ClientError as exc:
            raise PublishError(f"cannot write {name}: {error_code(exc)}") from exc


def _tag_list(tags: Mapping[str, str]) -> list[dict[str, str]]:
    return [{"Key": key, "Value": value} for key, value in sorted(tags.items())]


class GuardedStore:
    """Writes and deletes only webpage records and manifests; reads only the webpage sub-path."""

    def __init__(self, store: SsmStore, env: str) -> None:
        self._store = store
        self._base = base_path(env)
        self._allowed = re.compile(rf"{re.escape(self._base)}/(records|manifests)/[a-z0-9-]+")

    def _check(self, name: str) -> None:
        if not self._allowed.fullmatch(name):
            raise PublishError(f"refusing to change {name}: outside the webpage contract records")

    def read(self) -> dict[str, str]:
        return self._store.read(self._base)

    def create(self, name: str, value: str, tags: Mapping[str, str]) -> None:
        self._check(name)
        self._store.create(name, value, tags)

    def update(self, name: str, value: str, tags: Mapping[str, str]) -> None:
        self._check(name)
        self._store.update(name, value, tags)

    def delete(self, name: str) -> None:
        self._check(name)
        self._store.delete(name)


@dataclass
class Write:
    name: str
    value: str
    tag_id: str
    create: bool


@dataclass
class Plan:
    writes: list[Write] = field(default_factory=list)
    deletes: list[str] = field(default_factory=list)
    manifest: Write | None = None

    def names(self) -> list[str]:
        written = [w.name for w in self.writes] + ([self.manifest.name] if self.manifest else [])
        return sorted(written + self.deletes)


def plan_kind(current: Mapping[str, str], env: str, kind: str, document: dict[str, Any]) -> Plan:
    """What must change in the store so that this kind equals the document."""
    base = base_path(env)
    plan = Plan()
    desired = {
        f"{base}/records/{r['id']}": (r["id"], dns_contract.canonical_json(r))
        for r in document["records"]
        if r["kind"] == kind
    }
    for name, (record_id, value) in sorted(desired.items()):
        if current.get(name) != value:
            plan.writes.append(Write(name, value, record_id, name not in current))
    own = f"{base}/records/{RECORD_PREFIX[kind]}"
    plan.deletes = sorted(n for n in current if n.startswith(own) and n not in desired)
    manifest_name = f"{base}/manifests/{kind}"
    manifest_value = dns_contract.canonical_json(document["manifests"][kind])
    if current.get(manifest_name) != manifest_value:
        plan.manifest = Write(
            manifest_name, manifest_value, f"manifest-{kind}", manifest_name not in current
        )
    return plan


def apply_plan(store: GuardedStore, plan: Plan, tags_for: Callable[[str], dict[str, str]]) -> None:
    """Records first, stale ids next, the manifest last; the first failure stops the run."""
    for write in plan.writes:
        _put(store, write, tags_for)
    for name in plan.deletes:
        store.delete(name)
    if plan.manifest:
        _put(store, plan.manifest, tags_for)


def _put(store: GuardedStore, write: Write, tags_for: Callable[[str], dict[str, str]]) -> None:
    action = store.create if write.create else store.update
    action(write.name, write.value, tags_for(write.tag_id))


def render_summary(document: Mapping[str, Any], changed: Sequence[str]) -> str:
    lines = [
        f"### DNS contract of the webpage ({document['environment']})",
        "",
        "| id | name | type | value or alias target |",
        "|---|---|---|---|",
    ]
    for record in document["records"]:
        target = record["value"] if record["type"] == "CNAME" else record["alias"]["dns_name"]
        lines.append(f"| {record['id']} | {record['name']} | {record['type']} | {target} |")
    lines += ["", "| manifest | records | sha256 |", "|---|---|---|"]
    for kind, manifest in sorted(document["manifests"].items()):
        lines.append(f"| {kind} | {len(manifest['record_ids'])} | {manifest['sha256']} |")
    lines.append("")
    lines += [f"**{CHANGED_MESSAGE}** ({kind})" for kind in changed]
    return "\n".join(lines) + "\n"


def _write_file(path: str, text: str, mode: str) -> None:
    try:
        with open(path, mode, encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except OSError as exc:
        raise PublishError(f"cannot write {path}") from exc


@dataclass(frozen=True)
class Settings:
    web_domain: str
    context: str
    region_code: str
    tags: dict[str, str]


def read_settings(env: str, parameters_dir: Path) -> Settings:
    config = load_parameters(env, parameters_dir)
    parameters, tags = config["Parameters"], config["Tags"]
    missing = [key for key in MANDATORY_TAGS if key not in tags]
    if missing:
        raise PublishError(f"parameter file of {env}: missing tags {', '.join(missing)}")
    return Settings(
        parameters["DomainName"], parameters["Context"], parameters["RegionCode"], dict(tags)
    )


def _inputs(
    args: argparse.Namespace, kinds: Sequence[str]
) -> tuple[dns_contract.ValidationInput | None, dns_contract.AliasInput | None]:
    validation = alias = None
    if "validation" in kinds:
        if not (args.validation_name and args.validation_value):
            raise PublishError("the validation kind needs --validation-name and --validation-value")
        validation = dns_contract.ValidationInput(
            args.validation_name, args.validation_type, args.validation_value
        )
    if "alias" in kinds:
        if not args.distribution_domain:
            raise PublishError("the alias kind needs --distribution-domain")
        alias = dns_contract.AliasInput(args.distribution_domain)
    return validation, alias


def _kinds(args: argparse.Namespace) -> list[str]:
    if getattr(args, "kind", None):
        return [args.kind]
    given = [
        kind
        for kind, flag in (
            ("validation", args.validation_name),
            ("alias", args.distribution_domain),
        )
        if flag
    ]
    if not given:
        raise PublishError("give the inputs of at least one kind")
    return given


def _document(
    args: argparse.Namespace, settings: Settings, kinds: Sequence[str], account_id: str | None
) -> dict[str, Any]:
    validation, alias = _inputs(args, kinds)
    return dns_contract.build_contract(
        args.env,
        settings.web_domain,
        expected_web_domain=settings.web_domain,
        validation=validation,
        alias=alias,
        account_id=account_id,
    )


def _account_id(factory: ClientFactory) -> str:
    try:
        return str(factory("sts", SSM_REGION).get_caller_identity()["Account"])
    except ClientError as exc:
        raise PublishError(f"cannot verify the caller identity: {error_code(exc)}") from exc


def _store(factory: ClientFactory, env: str) -> GuardedStore:
    return GuardedStore(SsmStore(factory("ssm", SSM_REGION)), env)


def cmd_build(args: argparse.Namespace, factory: ClientFactory) -> int:
    settings = read_settings(args.env, args.parameters_dir)
    print(dns_contract.canonical_json(_document(args, settings, _kinds(args), None)))
    return 0


def _notice_ignored_flags(args: argparse.Namespace) -> None:
    """Tell on stderr which input flags of the other kind publish does not read."""
    given = {
        "validation": [
            flag
            for flag, value in (
                ("--validation-name", args.validation_name),
                ("--validation-value", args.validation_value),
            )
            if value
        ],
        "alias": ["--distribution-domain"] if args.distribution_domain else [],
    }
    other = "alias" if args.kind == "validation" else "validation"
    if given[other]:
        print(
            f"notice: --kind {args.kind} ignores {', '.join(given[other])} (inputs of {other})",
            file=sys.stderr,
        )


def cmd_publish(args: argparse.Namespace, factory: ClientFactory) -> int:
    _notice_ignored_flags(args)
    settings = read_settings(args.env, args.parameters_dir)
    document = _document(args, settings, [args.kind], _account_id(factory))
    store = _store(factory, args.env)
    plan = plan_kind(store.read(), args.env, args.kind, document)

    def tags_for(tag_id: str) -> dict[str, str]:
        prefix = f"ssmp-{settings.region_code}-{settings.context}-dns-contract-webpage"
        name = f"{prefix}-{tag_id}-{args.env}"
        return {"Name": name, **settings.tags}

    apply_plan(store, plan, tags_for)
    if args.artifact:
        _write_file(args.artifact, dns_contract.canonical_json(document) + "\n", "w")
    if args.summary:
        _write_file(
            args.summary, render_summary(document, [args.kind] if plan.manifest else []), "a"
        )
    changed = len(plan.writes) + len(plan.deletes) + (1 if plan.manifest else 0)
    print(f"{args.kind}: {changed} parameter(s) changed under {base_path(args.env)}/")
    return 0


def cmd_diff(args: argparse.Namespace, factory: ClientFactory) -> int:
    settings = read_settings(args.env, args.parameters_dir)
    kinds = _kinds(args)
    document = _document(args, settings, kinds, _account_id(factory))
    current = _store(factory, args.env).read()
    differences = sorted(
        name for kind in kinds for name in plan_kind(current, args.env, kind, document).names()
    )
    for name in differences:
        print(f"differs: {name}")
    return EXIT_DIFFERENT if differences else 0


def cmd_delete_all(args: argparse.Namespace, factory: ClientFactory) -> int:
    if args.env != "dev":
        raise PublishError("delete-all is only for dev: refusing to touch another environment")
    store = _store(factory, args.env)
    names = sorted(store.read(), key=lambda n: ("/manifests/" not in n, n))
    for name in names:
        store.delete(name)
    print(f"deleted {len(names)} parameter(s) under {base_path(args.env)}/")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("build", "publish", "diff", "delete-all"):
        command = sub.add_parser(name)
        command.add_argument("--env", required=True, choices=ENVIRONMENTS)
        command.add_argument("--parameters-dir", type=Path, default=PARAMETERS_DIR)
        if name != "build":
            command.add_argument("--profile")
        if name == "delete-all":
            continue
        command.add_argument("--validation-name", help="validation record name reported by ACM")
        command.add_argument("--validation-type", default="CNAME")
        command.add_argument("--validation-value", help="validation record value reported by ACM")
        command.add_argument("--distribution-domain", help="DistributionDomainName output")
        if name == "publish":
            command.add_argument("--kind", choices=sorted(RECORD_PREFIX), required=True)
            command.add_argument("--summary", help="Markdown file the table is appended to")
            command.add_argument("--artifact", help="file the contract JSON is written to")
        elif name == "diff":
            command.add_argument("--kind", choices=sorted(RECORD_PREFIX))
    return parser


COMMANDS: dict[str, Callable[[argparse.Namespace, ClientFactory], int]] = {
    "build": cmd_build,
    "publish": cmd_publish,
    "diff": cmd_diff,
    "delete-all": cmd_delete_all,
}


def main(argv: Sequence[str] | None = None, factory: ClientFactory | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else EXIT_ERROR
    try:
        if args.command == "build":
            clients: ClientFactory = _no_aws
        else:
            clients = factory or make_client_factory(args.profile)
        return COMMANDS[args.command](args, clients)
    except (PublishError, ConfigError, dns_contract.ContractError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR


def _no_aws(service: str, region: str) -> Any:
    raise PublishError("this command does not call AWS")


if __name__ == "__main__":
    sys.exit(main())
