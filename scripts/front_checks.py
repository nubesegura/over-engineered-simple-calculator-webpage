#!/usr/bin/env python3
"""Read-only front checks shared by the certificate, deploy and destroy workflows.

Each check fails with a message that names the next step. Nothing is created or changed, and no
message contains an account id, an ARN or a bucket name (values are masked before printing).

    python scripts/front_checks.py --env dev|prod [--bucket] [--web-acl]
                                   [--profile P] [--parameters-dir DIR]

Always: (a) the web domain of the parameter file is a lowercase, well-formed name, (b) none of the
stacks of the old four-stack layout exists in the target account, (c) the baseline permissions
boundary policy exists. `--bucket` (deploy): (d) the SAM artifacts bucket named by SSM is the
account's own add-on bucket. `--web-acl` (prod deploy): (e) WAF_WEB_ACL_ARN is a CloudFront web ACL
of the verified account. Exit code 0 when every check passes, 1 otherwise.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError

from iac_common import (
    ENVIRONMENTS,
    PARAMETERS_DIR,
    PRIMARY_REGION,
    STACKS_FILE,
    ClientFactory,
    ConfigError,
    error_code,
    is_missing_stack,
    load_parameters,
    load_stacks,
    make_client_factory,
    parameters_path,
)

BUCKET_TAG_KEY = "repo-name"
BUCKET_TAG_VALUE = "nube-segura-account-addons"
BUCKET_REGION = "us-east-2"
BUCKET_ENCRYPTION = "AES256"
ADDONS_ACTION = "owner action: account add-ons (deployer StackSet sam-artifacts)"
BASELINE_ACTION = "owner action: account baseline"

_DOMAIN = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
_WEB_ACL_TAIL = re.compile(
    r"global/webacl/[A-Za-z0-9_-]{1,128}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
_ACCOUNT_ID = re.compile(r"\b\d{12}\b")
_ARN = re.compile(r"arn:\S+")


class FrontCheckError(Exception):
    """A front check failed; the message names the next step."""


def safe(text: str) -> str:
    """Hide account ids and ARNs in a message."""
    return _ACCOUNT_ID.sub("************", _ARN.sub("***", text))


def check_domain(env: str, parameters_dir: Path = PARAMETERS_DIR) -> None:
    """(a) Parameters.DomainName of the parameter file is lowercase and well formed."""
    file_name = parameters_path(env, parameters_dir).name
    try:
        domain = load_parameters(env, parameters_dir)["Parameters"]["DomainName"]
    except (ConfigError, KeyError) as exc:
        raise FrontCheckError(f"{file_name}: cannot read Parameters.DomainName ({exc})") from exc
    if not isinstance(domain, str) or not _DOMAIN.fullmatch(domain):
        raise FrontCheckError(
            f"{file_name}: Parameters.DomainName must be a lowercase, well-formed domain name "
            "without a trailing dot; fix the parameter file"
        )


def check_legacy_layout(env: str, factory: ClientFactory, stacks_file: Path = STACKS_FILE) -> None:
    """(b) None of the stacks of the old layout exists in the target account."""
    data, _ = load_stacks(env, stacks_file)
    legacy_stacks = data.get("legacyStacks", {}).get(env)
    if not legacy_stacks:
        raise FrontCheckError(
            f"{stacks_file.name} has no legacyStacks list for {env}: the old-layout check "
            "would pass without checking anything"
        )
    found: list[str] = []
    for legacy in legacy_stacks:
        client = factory("cloudformation", legacy["region"])
        try:
            client.describe_stacks(StackName=legacy["stack"])
        except ClientError as exc:
            if is_missing_stack(exc):
                continue
            raise FrontCheckError(
                f"cannot check the old layout: {legacy['stack']} ({error_code(exc)})"
            ) from exc
        found.append(f"{legacy['stack']} ({legacy['region']})")
    if found:
        raise FrontCheckError(
            f"old layout found, stop: {', '.join(found)} exists in this account. Destroy the old "
            "stacks (or use a clean account) before running this workflow; nothing was changed"
        )


def check_boundary(factory: ClientFactory, account: str, name: str) -> None:
    """(c) The baseline permissions boundary policy exists (ARN built from the verified account)."""
    arn = f"arn:aws:iam::{account}:policy/{name}"
    try:
        factory("iam", PRIMARY_REGION).get_policy(PolicyArn=arn)
    except ClientError as exc:
        if error_code(exc) == "NoSuchEntity":
            raise FrontCheckError(
                f"{BASELINE_ACTION}: the permissions boundary policy {name} does not exist in "
                "this account"
            ) from exc
        raise FrontCheckError(f"cannot read the permissions boundary ({error_code(exc)})") from exc


def _bucket_problem(factory: ClientFactory, account: str, bucket: str) -> str | None:
    s3 = factory("s3", BUCKET_REGION)
    try:
        s3.head_bucket(Bucket=bucket, ExpectedBucketOwner=account)
    except ClientError as exc:
        return f"head-bucket with the expected owner failed ({error_code(exc)})"
    except BotoCoreError as exc:
        return f"head-bucket failed ({type(exc).__name__})"
    try:
        location = s3.get_bucket_location(Bucket=bucket).get("LocationConstraint")
        if location != BUCKET_REGION:
            return f"the bucket Region is not {BUCKET_REGION}"
        tags = {t["Key"]: t["Value"] for t in s3.get_bucket_tagging(Bucket=bucket)["TagSet"]}
    except ClientError as exc:
        if error_code(exc) != "NoSuchTagSet":
            return f"cannot read the bucket Region or tags ({error_code(exc)})"
        tags = {}
    except BotoCoreError as exc:
        return f"cannot read the bucket Region or tags ({type(exc).__name__})"
    if tags.get(BUCKET_TAG_KEY) != BUCKET_TAG_VALUE:
        return f"the bucket tag {BUCKET_TAG_KEY} is not {BUCKET_TAG_VALUE}"
    try:
        rules = s3.get_bucket_encryption(Bucket=bucket)["ServerSideEncryptionConfiguration"][
            "Rules"
        ]
        algorithm = rules[0]["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"]
    except ClientError, KeyError, IndexError:
        return f"the bucket has no default encryption {BUCKET_ENCRYPTION}"
    if algorithm != BUCKET_ENCRYPTION:
        return f"the bucket default encryption is not {BUCKET_ENCRYPTION}"
    return None


def check_artifacts_bucket(
    factory: ClientFactory,
    account: str,
    parameter: str,
    on_name: Callable[[str], None] | None = None,
) -> str:
    """(d) The SAM artifacts bucket of the account; returns its name (never print it).

    `on_name` receives the name as soon as SSM returns it, before any call on the bucket, so a
    caller can mask it first.
    """
    try:
        bucket = str(
            factory("ssm", BUCKET_REGION).get_parameter(Name=parameter)["Parameter"]["Value"]
        )
    except (ClientError, BotoCoreError) as exc:
        label = error_code(exc) if isinstance(exc, ClientError) else type(exc).__name__
        raise FrontCheckError(
            f"{ADDONS_ACTION}: SSM parameter {parameter} cannot be read ({label})"
        ) from exc
    if on_name:
        on_name(bucket)
    problem = _bucket_problem(factory, account, bucket)
    if problem:
        raise FrontCheckError(f"{ADDONS_ACTION}: {problem}")
    return bucket


def check_web_acl(arn: str, account: str) -> None:
    """(e) WAF_WEB_ACL_ARN is a CloudFront web ACL of the verified account, exactly."""
    prefix = f"arn:aws:wafv2:us-east-1:{account}:"
    if not (arn.startswith(prefix) and _WEB_ACL_TAIL.fullmatch(arn[len(prefix) :])):
        raise FrontCheckError(
            "WAF_WEB_ACL_ARN must be the ARN of a CloudFront web ACL (WAFv2, us-east-1, global "
            "scope) of this account, with a name and an id; the value is not shown. Fix the "
            "prod GitHub environment variable"
        )


def verified_account(factory: ClientFactory) -> str:
    try:
        return str(factory("sts", PRIMARY_REGION).get_caller_identity()["Account"])
    except (ClientError, BotoCoreError, KeyError) as exc:
        raise FrontCheckError(f"cannot verify the caller identity ({type(exc).__name__})") from exc


def run_checks(
    env: str,
    factory: ClientFactory,
    *,
    bucket: bool = False,
    web_acl: str | None = None,
    parameters_dir: Path = PARAMETERS_DIR,
    stacks_file: Path = STACKS_FILE,
) -> tuple[list[str], list[str]]:
    """(passed check names, failure messages); every check runs even after a failure."""
    passed: list[str] = []
    failures: list[str] = []

    def attempt(label: str, check: Callable[[], object]) -> None:
        try:
            check()
        except (FrontCheckError, ConfigError) as exc:
            failures.append(str(exc))
        except (ClientError, BotoCoreError) as exc:
            failures.append(f"{label}: AWS call failed ({type(exc).__name__})")
        else:
            passed.append(label)

    attempt("domain", lambda: check_domain(env, parameters_dir))
    try:
        account = verified_account(factory)
        parameters = load_parameters(env, parameters_dir)["Parameters"]
        boundary = str(parameters["PermissionsBoundaryName"])
    except (FrontCheckError, ConfigError, KeyError) as exc:
        failures.append(str(exc) if not isinstance(exc, KeyError) else f"missing key {exc}")
        return passed, failures
    attempt("old layout", lambda: check_legacy_layout(env, factory, stacks_file))
    attempt("permissions boundary", lambda: check_boundary(factory, account, boundary))
    if bucket:
        data, _ = load_stacks(env, stacks_file)
        attempt(
            "artifacts bucket",
            lambda: check_artifacts_bucket(factory, account, data["artifactsBucketParameter"]),
        )
    if web_acl is not None:
        attempt("web ACL", lambda: check_web_acl(web_acl, account))
    return passed, failures


def main(
    argv: Sequence[str] | None = None,
    factory: ClientFactory | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--env", required=True, choices=ENVIRONMENTS)
    parser.add_argument("--bucket", action="store_true", help="also check the SAM artifacts bucket")
    parser.add_argument("--web-acl", action="store_true", help="also check WAF_WEB_ACL_ARN")
    parser.add_argument("--parameters-dir", type=Path, default=PARAMETERS_DIR)
    parser.add_argument("--profile")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    variables = environ if environ is not None else {}
    clients = factory or make_client_factory(args.profile)
    web_acl = variables.get("WAF_WEB_ACL_ARN", "") if args.web_acl else None
    passed, failures = run_checks(
        args.env,
        clients,
        bucket=args.bucket,
        web_acl=web_acl,
        parameters_dir=args.parameters_dir,
    )
    for label in passed:
        print(f"front check {label}: ok")
    for message in failures:
        print(f"::error::{safe(message)}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    import os

    sys.exit(main(environ=os.environ))
