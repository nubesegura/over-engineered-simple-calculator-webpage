"""CloudFormation (SAM) deploy and destroy driver of the IAC_TOOL=cloudformation path.

The main stack is one us-east-2 root stack (nested auth, auth-bff and frontend) that is packaged
with SAM and deployed through one root change set that includes the nested change sets. The
CloudFront certificate lives in its own us-east-1 stack, managed by scripts/cert_stack.py: this
script only reads it and never creates, changes or waits on it. The workflow runs
scripts/iac_owner_guard.py and scripts/front_checks.py first; this script does not repeat them.

Command line (credentials from the environment or --profile; run from the repository root):

    python scripts/cfn_deploy.py deploy --env dev|prod [--recover-rollback] [--review-only]
                                        [--evidence] [--parameters-env dev|prod] [--profile P]
    python scripts/cfn_deploy.py destroy --env dev --mode plan|destroy [--profile P]
    python scripts/cfn_deploy.py output --env dev|prod --key UserPoolId [--unit root|cert]
                                        [--profile P]
    python scripts/cfn_deploy.py check-nested-policy --env dev [--profile P]

Exit codes: 0 done; 1 refused or failed (the message says why); 2 bad arguments.
Printed text hides account IDs (12 digits), the packaging bucket and the SUPPORT_EMAIL value; the
web bucket name is never printed.

deploy     Required variables (names only are validated, values are never printed): SUPPORT_EMAIL,
           and for prod also WAF_WEB_ACL_ARN. GITHUB_RUN_ID and GITHUB_RUN_ATTEMPT name the change
           set. Optional: GITHUB_STEP_SUMMARY (the contract table is appended) and CONTRACT_DOCUMENT
           (path where the contract document is written). Steps, each one stopping the run:
           1. fail-fast on the certificate: the CertificateArn output of the certificate stack must
              name an ISSUED certificate that covers the web domain;
           2. the root stack status (ROLLBACK_COMPLETE is recreated only with --recover-rollback,
              dev only) and, in prod, a read-only drift report;
           3. the orphan-pool check: a user pool named like the environment's pool that is not the
              pool of the root stack stops the run;
           4. packaging (scripts/cfn_package.py): sam build, sam package to the add-on bucket;
           5. one CreateChangeSet on the root (IncludeNestedStacks), the integrity check of every
              nested template, the change-set guard (scripts/cfn_guard.py); only then the root
              change set is executed. A refused change set is deleted, and so is the empty
              REVIEW_IN_PROGRESS root a first create leaves;
           6. prod only: termination protection, the root stack policy and the nested stack
              policies, each read back; a refused or unread nested policy is a warning (AD-P1);
           7. the deployed CodeSha256 must equal the uploaded zip, then the alias kind of the DNS
              contract is published from the DistributionDomainName output and the summary lines
              (COGNITO_USER_POOL_ID, COGNITO_APP_CLIENT_ID, COGNITO_PUBLIC_APP_CLIENT_ID) are
              printed last.
           --review-only stops after the guard, deletes the change set (and the empty root) and
           executes nothing. --evidence (dev only, with --review-only) replaces the certificate
           check by a placeholder ARN of the right shape, prints the OD10-1 evidence (change set
           statuses, processed resource types of AuthBffStack, template integrity) and fails when
           the evidence is not met. --recover-rollback is dev only and not combined with
           --review-only. --parameters-env (default: the value of --env) picks the parameter file
           parameters/<name>-us-east-2.json; allowed pairs (env, parameters-env): (dev, dev),
           (prod, prod) and (dev, prod), the last one only with --review-only.
destroy    dev only. plan lists the root stack, its nested stacks, the certificate stack, the
           Cognito user count and the DNS contract parameter names, and changes nothing. destroy
           empties the web bucket (all versions), deletes the root stack (nested stacks included),
           then the certificate stack, force-deletes the client secret when it is pending deletion
           and, last, deletes the DNS contract parameters of this repository
           (scripts/contract_publisher.py delete-all: the webpage sub-path only). Objects in the
           packaging bucket are not touched.
output     Prints one output of the root stack (or, with --unit cert, of the certificate stack).
check-nested-policy
           Rehearsal in dev: sets the prod nested stack policies on the nested stacks, reads them
           back, then restores an allow-all policy.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

import cfn_guard
import cfn_package
import contract_publisher
import front_checks
from iac_common import (
    ENVIRONMENTS,
    PARAMETERS_DIR,
    REPO_ROOT,
    STACKS_FILE,
    ClientFactory,
    ConfigError,
    error_code,
    error_message,
    is_missing_stack,
    load_stacks,
    make_client_factory,
    parameters_path,
)

TEMPLATES_DIR = REPO_ROOT / "templates"
ROOT_POLICY_FILE = "stack-policy-root-prod.json"
NESTED_POLICY_FILES = {
    "AuthStack": "stack-policy-auth-prod.json",
    "FrontendStack": "stack-policy-frontend-prod.json",
}
# Dev rehearsal only: prod policy ids that a dev nested stack has under another name
# (templates/auth.yaml: UserPoolProd only in prod, UserPoolNonProd elsewhere).
DEV_LOGICAL_IDS = {"UserPoolProd": "UserPoolNonProd"}
POLICY_ID_PREFIX = "LogicalResourceId/"
ERROR_TEXT_LIMIT = 160
ALLOW_ALL_POLICY: dict[str, Any] = {
    "Statement": [{"Effect": "Allow", "Action": "Update:*", "Principal": "*", "Resource": "*"}]
}

ROOT_UNIT = "root"
CERT_UNIT = "cert"
BFF_STACK = "AuthBffStack"
CAPABILITIES = ["CAPABILITY_IAM", "CAPABILITY_NAMED_IAM", "CAPABILITY_AUTO_EXPAND"]
TEMPLATE_BODY_LIMIT = 51200
POLL_SECONDS = 15
CHANGE_SET_POLL_SECONDS = 5
CHANGE_SET_TIMEOUT_SECONDS = 10 * 60
STACK_TIMEOUT_SECONDS = 60 * 60
DRIFT_TIMEOUT_SECONDS = 10 * 60
DELETE_SETTLE_SECONDS = 60
POOL_PAGE_SIZE = 60
MAX_POOL_PAGES = 100
PLACEHOLDER_CERTIFICATE_ID = "00000000-0000-0000-0000-000000000000"
CNAME_MARKER = "CNAMEAlreadyExists"
NO_CHANGES_MARKERS = ("didn't contain changes", "No updates are to be performed")

OK_TO_DEPLOY = frozenset(
    {"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE", "IMPORT_COMPLETE"}
)
TAG_PARAMETERS = {
    "TagTeamOwner": "team-owner",
    "TagProjectName": "project-name",
    "TagAppName": "app-name",
    "TagRepoName": "repo-name",
}
REQUIRED_TAGS = ("team-owner", "project-name", "app-name", "repo-name", "env-type")
REQUIRED_PARAMETERS = ("EnvType", "Context", "RegionCode", "DomainName", "PermissionsBoundaryName")
HIDDEN_VARIABLES = ("SUPPORT_EMAIL", "WAF_WEB_ACL_ARN")
ENV_PARAMETERS = {
    "AlertEmail": "SUPPORT_EMAIL",
    "WebAclArn": "WAF_WEB_ACL_ARN",
}
SUMMARY_OUTPUTS = (
    ("COGNITO_USER_POOL_ID", "UserPoolId"),
    ("COGNITO_APP_CLIENT_ID", "AppClientId"),
    ("COGNITO_PUBLIC_APP_CLIENT_ID", "PublicAppClientId"),
)
EXTRA_SUMMARY_OUTPUTS = (
    ("ISSUER_URL", "IssuerUrl"),
    ("DISTRIBUTION_ID", "DistributionId"),
    ("WEBSITE_URL", "WebsiteUrl"),
)

ALLOWED_PARAMETER_PAIRS = frozenset({("dev", "dev"), ("prod", "prod"), ("dev", "prod")})

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
FileReader = Callable[[Path], str]
Packaging = Callable[[], cfn_package.PackagedRoot]


class DeployError(Exception):
    """A stack could not be deployed, destroyed or checked safely."""


def mask(text: str, hidden: tuple[str, ...] = ()) -> str:
    """Hide account IDs (12 digits) and the given values in messages that come from other tools."""
    for value in hidden:
        if value:
            text = text.replace(value, "***")
    return re.sub(r"\b\d{12}\b", "************", text)


def hidden_values(environ: Mapping[str, str]) -> tuple[str, ...]:
    """The values of the variables that must never be printed."""
    return tuple(environ.get(name, "") for name in HIDDEN_VARIABLES)


class PolicyNotKeptError(DeployError):
    """A stack policy was accepted but reads back empty."""


def is_nested_policy_refusal(exc: Exception) -> bool:
    """True only for CloudFormation's refusal of a stack policy on a nested stack.

    Assumed shape (the real error code and text are not verified, task 6.6): a ValidationError
    whose message says that a policy on a nested stack is not supported. Throttling, AccessDenied,
    any other error and a malformed policy are not this refusal.
    """
    if not isinstance(exc, ClientError) or error_code(exc) != "ValidationError":
        return False
    message = error_message(exc).lower()
    return "nested" in message and "policy" in message and "not supported" in message


def error_label(exc: Exception) -> str:
    """A short, value-free description of an AWS error: the error code, or the exception type."""
    return (
        error_code(exc) if isinstance(exc, ClientError) and error_code(exc) else type(exc).__name__
    )


def reason_of(exc: Exception) -> str:
    """The message of our own errors, the short label of an AWS error."""
    return str(exc) if isinstance(exc, DeployError) else error_label(exc)


def default_runner(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, check=False, timeout=1800)


def read_utf8(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def template_parameters(template_text: str) -> dict[str, str | None]:
    """Names of the top-level Parameters of a template and their Default (None when there is none).

    The templates of this repository keep a fixed layout (two-space indentation), so no YAML library
    is needed (CloudFormation short-form tags such as !Ref do not load with a safe loader).
    """
    names: dict[str, str | None] = {}
    inside = False
    current: str | None = None
    for line in template_text.splitlines():
        if re.match(r"^\S", line):
            inside = line.startswith("Parameters:")
            current = None
            continue
        if not inside:
            continue
        key = re.match(r"^  ([A-Za-z0-9]+):\s*$", line)
        if key:
            current = key.group(1)
            names[current] = None
            continue
        default = re.match(r'^    Default:\s*"?(.*?)"?\s*$', line)
        if default and current:
            names[current] = default.group(1)
    return names


def load_stack_policy(name: str, reader: FileReader = read_utf8) -> dict[str, Any]:
    """A prod stack policy of templates/, checked for the shape this script relies on."""
    policy = json.loads(reader(TEMPLATES_DIR / name))
    statements = policy.get("Statement") if isinstance(policy, dict) else None
    if not (isinstance(statements, list) and len(statements) == 2):
        raise DeployError(f"{name} must hold one Allow and one Deny statement")
    allow, deny = statements
    if allow.get("Effect") != "Allow" or deny.get("Effect") != "Deny":
        raise DeployError(f"{name}: expected Allow first and Deny second")
    return dict(policy)


class Deployer:
    """Deploys, destroys and reads the stacks of one environment through injected AWS clients."""

    def __init__(
        self,
        env: str,
        factory: ClientFactory,
        runner: Runner = default_runner,
        environ: Mapping[str, str] | None = None,
        files: FileReader = read_utf8,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        profile: str | None = None,
        stacks_file: Path = STACKS_FILE,
        parameters_env: str | None = None,
        package: Packaging | None = None,
    ) -> None:
        self.env = env
        self.parameters_env = parameters_env or env
        if (env, self.parameters_env) not in ALLOWED_PARAMETER_PAIRS:
            raise DeployError(
                f"--parameters-env {self.parameters_env} is not allowed with --env {env}"
            )
        self.factory = factory
        self.runner = runner
        self.environ: Mapping[str, str] = os.environ if environ is None else environ
        self.files = files
        self.sleep = sleep
        self.monotonic = monotonic
        self.profile = profile
        self.policy_was_set = False  # True once a SetStackPolicy call has succeeded (last call)
        try:
            self.data, self.entries = load_stacks(env, stacks_file)
        except ConfigError as exc:
            raise DeployError(str(exc)) from exc
        self.stacks_file = stacks_file
        self.package = package or self.default_package
        self.domain = ""
        self.hidden_extra: tuple[str, ...] = ()
        self.hidden_arns: tuple[str, ...] = ()
        self.failure_reasons: list[str] = []

    # -- small readers ------------------------------------------------------
    def redact(self, text: str) -> str:
        return mask(text, (*hidden_values(self.environ), *self.hidden_extra, *self.hidden_arns))

    def cfn(self, entry: dict[str, Any]) -> Any:
        return self.factory("cloudformation", str(entry["region"]))

    def entry_of(self, unit: str) -> dict[str, Any]:
        for entry in self.entries:
            if entry["unit"] == unit:
                return entry
        raise DeployError(f"unknown unit {unit}")

    def describe(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        try:
            stacks = self.cfn(entry).describe_stacks(StackName=entry["stack"])["Stacks"]
        except ClientError as exc:
            if is_missing_stack(exc):
                return None
            raise DeployError(f"cannot describe stack {entry['stack']}: {error_code(exc)}") from exc
        except (BotoCoreError, KeyError) as exc:
            raise DeployError(
                f"cannot describe stack {entry['stack']}: {type(exc).__name__}"
            ) from exc
        if not stacks:
            raise DeployError(f"malformed describe-stacks answer for {entry['stack']}")
        return dict(stacks[0])

    def status(self, entry: dict[str, Any]) -> str | None:
        stack = self.describe(entry)
        return None if stack is None else str(stack["StackStatus"])

    def outputs(self, entry: dict[str, Any]) -> dict[str, str]:
        stack = self.describe(entry)
        if stack is None:
            raise DeployError(f"stack {entry['stack']} does not exist")
        return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}

    def nested_stack_ids(self, root: dict[str, Any]) -> dict[str, str]:
        """Logical id -> physical id (stack id) of the nested stacks of the root stack."""
        try:
            items = self.cfn(root).list_stack_resources(StackName=root["stack"])[
                "StackResourceSummaries"
            ]
        except (ClientError, BotoCoreError, KeyError) as exc:
            raise DeployError(
                f"cannot list the nested stacks of {root['stack']}: {error_label(exc)}"
            ) from exc
        return {
            str(item["LogicalResourceId"]): str(item["PhysicalResourceId"])
            for item in items
            if item.get("ResourceType") == cfn_guard.STACK_TYPE and item.get("PhysicalResourceId")
        }

    def output_of(self, unit: str, key: str) -> str:
        outputs = self.outputs(self.entry_of(unit))
        if key not in outputs:
            raise DeployError(f"stack of unit {unit} has no output {key}")
        return outputs[key]

    # -- configuration ------------------------------------------------------
    def load_parameters(self) -> dict[str, Any]:
        """parameters/<parameters-env>-us-east-2.json, refused when its EnvType is another
        environment."""
        path = parameters_path(self.parameters_env, PARAMETERS_DIR)
        try:
            config = json.loads(self.files(path))
            parameters, tags = config["Parameters"], config["Tags"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise DeployError(f"cannot read {path.name}: {exc}") from exc
        if not isinstance(parameters, dict) or not isinstance(tags, dict):
            raise DeployError(f"{path.name}: Parameters and Tags must be objects")
        missing = [f"Parameters.{k}" for k in REQUIRED_PARAMETERS if k not in parameters]
        missing += [f"Tags.{k}" for k in REQUIRED_TAGS if k not in tags]
        if missing:
            raise DeployError(f"{path.name} lacks required keys: {', '.join(missing)}")
        expected = self.parameters_env
        if parameters["EnvType"] != expected:
            raise DeployError(
                f"{path.name} has EnvType '{parameters['EnvType']}': it must be '{expected}'"
            )
        if tags["env-type"] != expected:
            raise DeployError(
                f"{path.name} has tag env-type '{tags['env-type']}': it must be '{expected}'"
            )
        return dict(config)

    def required_variables(self) -> list[str]:
        names = ["SUPPORT_EMAIL"]
        return [*names, "WAF_WEB_ACL_ARN"] if self.parameters_env == "prod" else names

    def check_variables(self) -> None:
        missing = [n for n in self.required_variables() if not self.environ.get(n)]
        if missing:
            raise DeployError(f"missing required variables: {', '.join(missing)}")

    def root_parameters(self, config: dict[str, Any], certificate_arn: str) -> list[dict[str, str]]:
        """Values for the parameters the root template declares, from the checked inputs only."""
        template = self.files(REPO_ROOT / str(self.entry_of(ROOT_UNIT)["template"]))
        declared = template_parameters(template)
        values: dict[str, str] = {k: str(v) for k, v in config["Parameters"].items()}
        for parameter, tag in TAG_PARAMETERS.items():
            values[parameter] = str(config["Tags"][tag])
        for parameter, variable in ENV_PARAMETERS.items():
            if self.environ.get(variable) is not None:
                values[parameter] = str(self.environ[variable])
        values["CertificateArn"] = certificate_arn
        missing = [n for n, default in declared.items() if n not in values and default is None]
        if missing:
            raise DeployError(f"{ROOT_UNIT} template: no value for parameters {missing}")
        return [
            {"ParameterKey": name, "ParameterValue": values[name]}
            for name in declared
            if name in values
        ]

    # -- checks before changes ---------------------------------------------
    def check_certificate(self) -> str:
        """Fail fast: the certificate stack names an ISSUED certificate that covers the web domain.

        Read-only. The certificate is never created, changed or waited on here (requirement 7.3).
        """
        env_label = self.env.upper()
        next_step = f"run Certificate {env_label}, apply the DNS repository, then run Deploy again"
        entry = self.entry_of(CERT_UNIT)
        stack = self.describe(entry)
        if stack is None:
            raise DeployError(
                f"the certificate stack {entry['stack']} does not exist "
                f"(web domain {self.domain}): {next_step}"
            )
        if stack.get("StackStatus") not in OK_TO_DEPLOY:
            raise DeployError(
                f"the certificate stack {entry['stack']} is {stack.get('StackStatus')}, expected "
                f"a finished state (web domain {self.domain}): {next_step}"
            )
        outputs = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
        arn = outputs.get("CertificateArn")
        if not arn:
            raise DeployError(
                f"the certificate stack {entry['stack']} has no CertificateArn output (web domain "
                f"{self.domain}): {next_step}"
            )
        try:
            certificate = self.factory("acm", str(entry["region"])).describe_certificate(
                CertificateArn=arn
            )["Certificate"]
        except (ClientError, BotoCoreError, KeyError) as exc:
            raise DeployError(f"cannot describe the certificate: {error_label(exc)}") from exc
        if certificate.get("Status") != "ISSUED":
            raise DeployError(
                f"the certificate of {self.domain} is {certificate.get('Status')}, expected "
                f"ISSUED: {next_step}"
            )
        names = {certificate.get("DomainName"), *certificate.get("SubjectAlternativeNames", [])}
        if self.domain not in names:
            raise DeployError(
                f"the issued certificate does not cover the web domain {self.domain}: {next_step}"
            )
        return str(arn)

    def placeholder_certificate(self) -> str:
        """A certificate ARN of the right shape for the evidence mode (nothing is executed)."""
        try:
            account = front_checks.verified_account(self.factory)
        except front_checks.FrontCheckError as exc:
            raise DeployError(str(exc)) from exc
        return f"arn:aws:acm:us-east-1:{account}:certificate/{PLACEHOLDER_CERTIFICATE_ID}"

    def check_orphan_pool(
        self, root: dict[str, Any], config: dict[str, Any], status: str | None
    ) -> None:
        """A user pool named like this environment's pool that the root stack does not own stops
        the run (a Retain pool left by a failed first create, design section 5)."""
        parameters = config["Parameters"]
        name = f"cgnp-{parameters['RegionCode']}-{parameters['Context']}-{parameters['EnvType']}"
        known = self.outputs(root).get("UserPoolId") if status in OK_TO_DEPLOY else None
        strays = [pool for pool in self.user_pools(root) if pool.get("Name") == name]
        strays = [pool for pool in strays if pool.get("Id") != known]
        if strays:
            ids = ", ".join(str(pool.get("Id")) for pool in strays)
            raise DeployError(
                f"a user pool named {name} exists that does not belong to {root['stack']} "
                f"({ids}): manual cleanup first. If the pool is empty, the owner turns its "
                "deletion protection off and deletes it; if it holds users, investigate before "
                "anything else. Then run Deploy again"
            )

    def user_pools(self, root: dict[str, Any]) -> list[dict[str, Any]]:
        client = self.factory("cognito-idp", str(root["region"]))
        pools: list[dict[str, Any]] = []
        token: str | None = None
        try:
            for _ in range(MAX_POOL_PAGES):
                extra = {"NextToken": token} if token else {}
                page = client.list_user_pools(MaxResults=POOL_PAGE_SIZE, **extra)
                pools.extend(page.get("UserPools", []))
                token = page.get("NextToken")
                if not token:
                    return pools
        except (ClientError, BotoCoreError) as exc:
            raise DeployError(f"cannot list the user pools: {error_label(exc)}") from exc
        raise DeployError("cannot list the user pools: too many pages")

    # -- packaging ----------------------------------------------------------
    def default_package(self) -> cfn_package.PackagedRoot:
        """sam build and sam package to the add-on bucket (cfn_package); the bucket stays hidden."""
        runner = self.runner
        if self.profile:
            profile = self.profile

            def runner(command: list[str]) -> subprocess.CompletedProcess[str]:
                return self.runner([*command, "--profile", profile])

        packager = cfn_package.Packager(
            self.env, self.factory, runner, self.environ, stacks_file=self.stacks_file
        )
        try:
            return packager.package()
        finally:
            self.hidden_extra = packager.hidden

    def verify_code(self, packaged: cfn_package.PackagedRoot, outputs: dict[str, str]) -> None:
        """The deployed function CodeSha256 must equal the SHA-256 of the zip that was uploaded."""
        child = packaged.children.get(BFF_STACK)
        found = re.search(r"CodeUri:\s*(s3://\S+)", child.text) if child else None
        if not found:
            raise DeployError(f"the packaged {BFF_STACK} template has no S3 CodeUri")
        bucket, _, key = found.group(1).removeprefix("s3://").partition("/")
        root = self.entry_of(ROOT_UNIT)
        region = str(root["region"])
        function = outputs.get("BffFunctionName")
        if not function:
            raise DeployError("the root stack has no output BffFunctionName")
        try:
            body = self.factory("s3", region).get_object(Bucket=bucket, Key=key)["Body"].read()
            deployed = self.factory("lambda", region).get_function_configuration(
                FunctionName=function
            )["CodeSha256"]
        except (ClientError, BotoCoreError, KeyError) as exc:
            raise DeployError(f"cannot verify the function code: {error_label(exc)}") from exc
        expected = base64.b64encode(hashlib.sha256(body).digest()).decode()
        if deployed != expected:
            raise DeployError(f"CodeSha256 of {function} does not match the uploaded package")
        print(f"{root['stack']}: CodeSha256 matches the uploaded package")

    # -- waits --------------------------------------------------------------
    def failed_events(self, entry: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        """(stack, event) of the failed events of the stack and, for the root, its nested stacks."""
        stacks = [str(entry["stack"])]
        if entry["unit"] == ROOT_UNIT:
            with contextlib.suppress(DeployError):
                stacks += list(self.nested_stack_ids(entry).values())
        found: list[tuple[str, dict[str, Any]]] = []
        for stack in stacks:
            try:
                events = self.cfn(entry).describe_stack_events(StackName=stack)["StackEvents"]
            except ClientError, BotoCoreError, KeyError:
                continue
            found += [
                (stack, event)
                for event in events[:40]
                if str(event.get("ResourceStatus", "")).endswith("_FAILED")
            ]
        return found

    def print_failed_events(self, entry: dict[str, Any]) -> None:
        self.failure_reasons = []
        for _, event in self.failed_events(entry):
            reason = self.redact(str(event.get("ResourceStatusReason", "")))
            self.failure_reasons.append(reason)
            print(f"  {event.get('LogicalResourceId')} {event['ResourceStatus']}: {reason}")

    def wait_stack(self, entry: dict[str, Any], expected: tuple[str, ...], timeout: float) -> None:
        start = self.monotonic()
        deadline = start + timeout
        deleting = "DELETE_COMPLETE" in expected
        while self.monotonic() < deadline:
            status = self.status(entry)
            if status is None and deleting:
                return
            if status is not None and not status.endswith("_IN_PROGRESS"):
                if status in expected:
                    return
                stale = (
                    deleting
                    and status != "DELETE_FAILED"
                    and self.monotonic() - start < DELETE_SETTLE_SECONDS
                )
                if stale:
                    self.sleep(CHANGE_SET_POLL_SECONDS)
                    continue
                self.print_failed_events(entry)
                raise DeployError(f"stack {entry['stack']} ended in {status}")
            self.sleep(POLL_SECONDS)
        raise DeployError(
            f"timed out after {int(timeout // 60)} minutes waiting for stack {entry['stack']}"
        )

    def describe_change_set(self, client: Any, stack: str, name: str) -> dict[str, Any]:
        """The change set with every page of Changes (NextToken followed)."""
        changes: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            args: dict[str, Any] = {"StackName": stack, "ChangeSetName": name}
            if token:
                args["NextToken"] = token
            page = client.describe_change_set(**args)
            changes.extend(page.get("Changes", []))
            token = page.get("NextToken")
            if not token:
                return {**page, "Changes": changes}

    def wait_change_set(self, entry: dict[str, Any], name: str) -> dict[str, Any] | None:
        """The finished change set; None when it holds no changes."""
        client, stack = self.cfn(entry), entry["stack"]
        deadline = self.monotonic() + CHANGE_SET_TIMEOUT_SECONDS
        while self.monotonic() < deadline:
            try:
                page = self.describe_change_set(client, stack, name)
            except (ClientError, BotoCoreError) as exc:
                raise DeployError(
                    f"cannot read the change set of {stack}: {type(exc).__name__}"
                ) from exc
            status = page.get("Status")
            if status == "CREATE_COMPLETE":
                return page
            if status == "FAILED":
                reason = str(page.get("StatusReason", ""))
                if any(marker in reason for marker in NO_CHANGES_MARKERS):
                    return None
                raise DeployError(f"change set of {stack} failed: {self.redact(reason)}")
            self.sleep(CHANGE_SET_POLL_SECONDS)
        raise DeployError(f"timed out waiting for the change set of {stack}")

    def wait_execution(
        self, entry: dict[str, Any], ref: str, timeout: float, kind: str = "UPDATE"
    ) -> None:
        """Wait until the change set reports that its execution finished.

        `ref` is the change set Id (ARN): CloudFormation can drop the change set of a CREATE once
        its execution starts, and then the name no longer resolves. If the change set is gone
        anyway, a CREATE whose stack is already in a CREATE_IN_PROGRESS/CREATE_COMPLETE state moves
        on to the stack wait; anything else fails closed.

        The status of the stack can still show the state before the execution for a moment, so the
        execution status of the change set is the signal; the stack status is checked afterwards.
        """
        client, stack = self.cfn(entry), entry["stack"]
        deadline = self.monotonic() + timeout
        while self.monotonic() < deadline:
            try:
                state = str(client.describe_change_set(ChangeSetName=ref).get("ExecutionStatus"))
            except (ClientError, BotoCoreError) as exc:
                gone = kind == "CREATE" and error_label(exc) == "ChangeSetNotFoundException"
                if gone and self.status(entry) in ("CREATE_IN_PROGRESS", "CREATE_COMPLETE"):
                    return
                raise DeployError(
                    f"cannot read the execution of {stack}: {type(exc).__name__}"
                ) from exc
            if state == "EXECUTE_COMPLETE":
                return
            if state not in ("EXECUTE_IN_PROGRESS", "AVAILABLE"):
                self.print_failed_events(entry)
                raise DeployError(f"stack {entry['stack']} ended in {state}")
            self.sleep(POLL_SECONDS)
        raise DeployError(f"timed out after {int(timeout // 60)} minutes waiting for stack {stack}")

    def discard_change_set(self, entry: dict[str, Any], name: str) -> None:
        """Delete the change set, and the empty REVIEW_IN_PROGRESS shell a first create leaves
        behind."""
        try:
            self.cfn(entry).delete_change_set(StackName=entry["stack"], ChangeSetName=name)
        except (ClientError, BotoCoreError) as exc:
            raise DeployError(f"cannot delete the change set {name}: {type(exc).__name__}") from exc
        self.delete_review_shell(entry)

    def delete_review_shell(self, entry: dict[str, Any]) -> None:
        """Delete the stack only when it is the empty REVIEW_IN_PROGRESS shell (status checked)."""
        if self.status(entry) != "REVIEW_IN_PROGRESS":
            return
        try:
            self.cfn(entry).delete_stack(StackName=entry["stack"])
        except (ClientError, BotoCoreError) as exc:
            raise DeployError(
                f"cannot delete the empty stack {entry['stack']}: {error_label(exc)}"
            ) from exc

    def delete_stack(self, entry: dict[str, Any]) -> None:
        try:
            self.cfn(entry).delete_stack(StackName=entry["stack"])
        except (ClientError, BotoCoreError) as exc:
            raise DeployError(f"cannot delete stack {entry['stack']}: {error_label(exc)}") from exc
        self.wait_stack(entry, ("DELETE_COMPLETE",), STACK_TIMEOUT_SECONDS)

    # -- hardening, nested policies (prod) -----------------------------------
    def apply_policy(self, client: Any, stack: str, policy: dict[str, Any]) -> None:
        """Set a stack policy and read it back; a policy that is missing afterwards is an error."""
        # A definite ClientError changed nothing; any other failure may have applied the policy.
        self.policy_was_set = False
        try:
            client.set_stack_policy(StackName=stack, StackPolicyBody=json.dumps(policy))
        except ClientError:
            raise
        except Exception:
            self.policy_was_set = True
            raise
        self.policy_was_set = True
        body = client.get_stack_policy(StackName=stack).get("StackPolicyBody")
        if not body:
            raise PolicyNotKeptError("the stack policy could not be read back")
        try:
            kept = json.loads(body)
        except ValueError as exc:
            raise DeployError("the stack policy read back is not JSON") from exc
        if kept != policy:
            raise DeployError("the stack policy read back differs from the one set")

    def try_nested_policy(
        self,
        client: Any,
        logical: str,
        stack: str,
        name: str,
        adapt: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> str | None:
        """Set a prod policy on a nested stack and read it back.

        Returns None when it is in place, the reason when it is the definite refusal or the
        policy reads back empty (AD-P1); every other error fails with a DeployError.
        """
        try:
            policy = load_stack_policy(name, self.files)
            self.apply_policy(client, stack, adapt(policy) if adapt else policy)
        except PolicyNotKeptError as exc:
            return str(exc)
        except ClientError as exc:
            if is_nested_policy_refusal(exc):
                return error_label(exc)
            detail = self.redact(" ".join(error_message(exc).split()))[:ERROR_TEXT_LIMIT]
            raise DeployError(
                f"{logical}: nested stack policy failed: {error_label(exc)}: {detail}"
            ) from exc
        except (BotoCoreError, DeployError) as exc:
            raise DeployError(f"{logical}: nested stack policy failed: {reason_of(exc)}") from exc
        return None

    def harden_prod(self, root: dict[str, Any]) -> None:
        """Root termination protection (L4), root policy (L2), nested policies (L3), read back.

        A nested policy that CloudFormation definitely refuses, or that reads back empty, is a
        warning: the accepted deviation AD-P1 applies (the change-set guard stays the protection of
        those resources). Any other error fails the run.
        """
        client, stack = self.cfn(root), root["stack"]
        try:
            client.update_termination_protection(StackName=stack, EnableTerminationProtection=True)
            self.apply_policy(client, stack, load_stack_policy(ROOT_POLICY_FILE, self.files))
        except (ClientError, BotoCoreError, DeployError) as exc:
            raise DeployError(f"cannot protect {stack}: {reason_of(exc)}") from exc
        print(f"{stack}: termination protection on, stack policy attached and read back")
        nested = self.nested_stack_ids(root)
        for logical, name in NESTED_POLICY_FILES.items():
            if logical not in nested:
                raise DeployError(f"the root stack has no nested stack {logical}")
            reason = self.try_nested_policy(client, logical, nested[logical], name)
            if reason is None:
                print(f"{logical}: nested stack policy attached and read back")
            else:
                print(
                    f"::warning::{logical}: the nested stack policy was not applied "
                    f"({reason}): AD-P1 applies, the change-set guard is the only "
                    "protection of its resources"
                )

    def dev_policy(
        self, client: Any, logical: str, stack: str, policy: dict[str, Any]
    ) -> dict[str, Any]:
        """The prod policy with the dev logical ids; every protected id must exist in the stack."""
        adapted = json.loads(json.dumps(policy))
        resources = adapted["Statement"][1]["Resource"]
        if isinstance(resources, str):
            resources = [resources]
        adapted["Statement"][1]["Resource"] = [
            POLICY_ID_PREFIX + DEV_LOGICAL_IDS.get(i, i)
            for i in (r.removeprefix(POLICY_ID_PREFIX) for r in resources)
        ]
        try:
            items: list[dict[str, Any]] = []
            token = ""
            while True:
                page = client.list_stack_resources(
                    StackName=stack, **({"NextToken": token} if token else {})
                )
                items.extend(page["StackResourceSummaries"])
                token = page.get("NextToken", "")
                if not token:
                    break
        except (ClientError, BotoCoreError, KeyError) as exc:
            raise DeployError(
                f"cannot list the resources of {logical}: {error_label(exc)}"
            ) from exc
        existing = {str(item["LogicalResourceId"]) for item in items}
        missing = [
            r.removeprefix(POLICY_ID_PREFIX)
            for r in adapted["Statement"][1]["Resource"]
            if r.removeprefix(POLICY_ID_PREFIX) not in existing
        ]
        if missing:
            raise DeployError(
                f"the policy of {logical} protects ids that the stack does not have: "
                f"{', '.join(missing)}"
            )
        return dict(adapted)

    def check_nested_policy(self) -> None:
        """Dev rehearsal: the prod nested policies on the dev nested stacks, read back, then an
        allow-all policy again. The restore runs only when the set call succeeded: a refused or
        denied set changed nothing, and the restore would be refused or denied the same way."""
        if self.env != "dev":
            raise DeployError("check-nested-policy is only allowed in dev")
        root = self.entry_of(ROOT_UNIT)
        if self.status(root) not in OK_TO_DEPLOY:
            raise DeployError(f"stack {root['stack']} does not exist or is not deployed")
        nested = self.nested_stack_ids(root)
        client = self.cfn(root)
        for logical, name in NESTED_POLICY_FILES.items():
            if logical not in nested:
                raise DeployError(f"the root stack has no nested stack {logical}")
            self.policy_was_set = False
            try:
                reason = self.try_nested_policy(
                    client,
                    logical,
                    nested[logical],
                    name,
                    partial(self.dev_policy, client, logical, nested[logical]),
                )
                if reason is None:
                    print(f"{logical}: the prod nested stack policy was set and read back")
                else:
                    print(
                        f"::warning::{logical}: the prod nested stack policy was refused or not "
                        f"kept ({reason}): AD-P1 applies"
                    )
            finally:
                if self.policy_was_set:
                    self.restore_policy(client, logical, nested[logical])

    def restore_policy(self, client: Any, logical: str, stack: str) -> None:
        try:
            self.apply_policy(client, stack, ALLOW_ALL_POLICY)
        except (ClientError, BotoCoreError, DeployError) as exc:
            raise DeployError(
                f"the allow-all policy of {logical} could not be restored ({reason_of(exc)}): "
                f"check the stack policy of {logical} by hand"
            ) from exc

    # -- deploy -------------------------------------------------------------
    def check_status(self, entry: dict[str, Any], status: str | None, recover: bool) -> str | None:
        if status in (None, "REVIEW_IN_PROGRESS") or status in OK_TO_DEPLOY:
            return status
        if recover and status == "ROLLBACK_COMPLETE":
            print(
                f"{entry['stack']}: ROLLBACK_COMPLETE, deleting this stack to create it again (dev)"
            )
            self.delete_stack(entry)
            if self.env == "dev":
                self.force_delete_secret()
            return None
        raise DeployError(
            f"stack {entry['stack']} is in {status}: investigate it (read-only) before deploying "
            "again"
        )

    def drift_report(self, entry: dict[str, Any]) -> None:
        """Read-only drift report of an existing prod stack. Problems are reported, not fatal."""
        client, stack = self.cfn(entry), entry["stack"]
        try:
            detection = client.detect_stack_drift(StackName=stack)["StackDriftDetectionId"]
            deadline = self.monotonic() + DRIFT_TIMEOUT_SECONDS
            while self.monotonic() < deadline:
                state = client.describe_stack_drift_detection_status(
                    StackDriftDetectionId=detection
                )
                if state["DetectionStatus"] != "DETECTION_IN_PROGRESS":
                    break
                self.sleep(POLL_SECONDS)
            else:
                print(f"{stack}: drift detection timed out (report skipped)")
                return
            drifts = client.describe_stack_resource_drifts(
                StackName=stack, StackResourceDriftStatusFilters=["MODIFIED", "DELETED"]
            )["StackResourceDrifts"]
        except (ClientError, BotoCoreError, KeyError) as exc:
            print(f"{stack}: drift report unavailable ({type(exc).__name__})")
            return
        print(f"{stack}: drift report, {len(drifts)} resources drifted")
        for drift in drifts:
            print(
                f"  {drift.get('LogicalResourceId')} {drift.get('ResourceType')}"
                f" {drift.get('StackResourceDriftStatus')}"
            )

    def check_modes(self, recover: bool, review_only: bool, evidence: bool) -> None:
        if recover and self.env != "dev":
            raise DeployError("--recover-rollback is only allowed in dev")
        if recover and review_only:
            raise DeployError("--recover-rollback cannot be combined with --review-only")
        if evidence and self.env != "dev":
            raise DeployError("--evidence is only allowed in dev")
        if evidence and not review_only:
            raise DeployError("--evidence needs --review-only")
        if self.parameters_env != self.env and not review_only:
            raise DeployError(
                f"--parameters-env {self.parameters_env} with --env {self.env} needs --review-only"
            )

    def deploy(
        self, recover: bool = False, review_only: bool = False, evidence: bool = False
    ) -> None:
        self.check_modes(recover, review_only, evidence)
        config = self.load_parameters()
        self.check_variables()
        self.domain = str(config["Parameters"]["DomainName"])
        root = self.entry_of(ROOT_UNIT)
        certificate_arn = self.placeholder_certificate() if evidence else self.check_certificate()
        self.hidden_arns = (certificate_arn,)
        status = self.check_status(root, self.status(root), recover)
        if self.env == "prod" and status in OK_TO_DEPLOY:
            self.drift_report(root)
        self.check_orphan_pool(root, config, status)
        try:
            packaged = self.package()
        except (cfn_package.PackageError, front_checks.FrontCheckError) as exc:
            raise DeployError(self.redact(str(exc))) from exc
        self.run_root_change_set(
            root, config, status, certificate_arn, packaged, review_only, evidence
        )
        if review_only:
            print("Review only: nothing was executed, all change sets were deleted.")
            return
        outputs = self.outputs(root)
        if self.env == "prod":
            self.harden_prod(root)
        self.verify_code(packaged, outputs)
        self.publish_alias(outputs)
        self.print_summary(outputs)

    def run_root_change_set(
        self,
        root: dict[str, Any],
        config: dict[str, Any],
        status: str | None,
        certificate_arn: str,
        packaged: cfn_package.PackagedRoot,
        review_only: bool,
        evidence: bool,
    ) -> None:
        stack = root["stack"]
        body = self.files(packaged.path)
        if len(body.encode("utf-8")) > TEMPLATE_BODY_LIMIT:
            raise DeployError(f"the packaged root is larger than {TEMPLATE_BODY_LIMIT} bytes")
        parameters = self.root_parameters(config, certificate_arn)
        run_id = self.environ.get("GITHUB_RUN_ID", str(int(time.time())))
        attempt = self.environ.get("GITHUB_RUN_ATTEMPT", "1")
        name = re.sub(r"[^A-Za-z0-9-]", "-", f"iac-{run_id}-{attempt}-root")[:128]
        kind = "CREATE" if status in (None, "REVIEW_IN_PROGRESS") else "UPDATE"
        try:
            created = self.cfn(root).create_change_set(
                StackName=stack,
                ChangeSetName=name,
                ChangeSetType=kind,
                TemplateBody=body,
                Parameters=parameters,
                Tags=[{"Key": k, "Value": str(v)} for k, v in config["Tags"].items()],
                Capabilities=CAPABILITIES,
                IncludeNestedStacks=True,
            )
        except (ClientError, BotoCoreError) as exc:
            raise DeployError(
                f"cannot create the change set of {stack}: {self.redact(str(exc))[:500]}"
            ) from exc
        try:
            page = self.wait_change_set(root, name)
        except DeployError:
            self.discard_change_set(root, name)
            raise
        if page is None:
            self.discard_change_set(root, name)
            print(f"{stack}: no changes")
            return
        evidence_met = self.review_change_set(root, name, page, packaged, evidence)
        if review_only:
            self.discard_change_set(root, name)
            print(f"{stack}: reviewed, change set deleted, nothing executed")
            if not evidence_met:
                raise DeployError(
                    "OD10-1 evidence not met: the SAM transform in a nested change set did not "
                    "produce the expected result; use the pre-approved fallback B (plain "
                    "CloudFormation child)"
                )
            return
        self.execute(root, str(created.get("Id") or name), kind)

    def review_change_set(
        self,
        root: dict[str, Any],
        name: str,
        page: dict[str, Any],
        packaged: cfn_package.PackagedRoot,
        evidence: bool,
    ) -> bool:
        """Optional evidence, the nested-aware guard, then template integrity.

        The guard runs before the integrity check because it waits for every nested change set to
        be CREATE_COMPLETE; GetTemplate on a nested change set is never issued before that. Both
        must pass before anything is executed. A refusal has already deleted the root change set;
        the empty root a first create leaves is deleted here. Returns whether the OD10-1 evidence
        was met (True when not asked for).
        """
        cfn, stack = self.cfn(root), root["stack"]
        try:
            met = (
                self.evidence_status(cfn, stack, name, page, list(packaged.children))
                if evidence
                else True
            )
            changes = cfn_guard.check_root_change_set(cfn, stack, name, self.sleep)
            cfn_package.verify_integrity(cfn, stack, name, packaged.children, self.sleep)
            if evidence:
                met = self.evidence_types(cfn, stack, name) and met
        except cfn_guard.GuardRefusedError as exc:
            for violation in exc.violations:
                print(f"::error::Change set guard: {stack}: {self.redact(violation)}")
            self.delete_review_shell(root)
            raise DeployError(
                f"the change set guard refused {stack}; the change set was deleted"
            ) from exc
        except cfn_package.PackageError as exc:
            self.delete_review_shell(root)
            raise DeployError(self.redact(str(exc))) from exc
        for change in changes:
            detail = change.get("ResourceChange", {})
            print(
                f"  {str(detail.get('Action')):<7} {str(detail.get('ResourceType')):<45}"
                f" {detail.get('LogicalResourceId')} replacement={detail.get('Replacement', '-')}"
            )
        return met

    def nested_status(self, cfn: Any, nested_id: str) -> tuple[str, str]:
        """Status and reason of a nested change set, waiting (bounded) while it is pending."""
        waited = 0
        while True:
            described = cfn.describe_change_set(ChangeSetName=nested_id)
            status = str(described.get("Status"))
            if status not in cfn_guard.PENDING or waited >= cfn_guard.TIMEOUT_SECONDS:
                return status, str(described.get("StatusReason") or "")
            self.sleep(cfn_guard.POLL_SECONDS)
            waited += cfn_guard.POLL_SECONDS

    def evidence_status(
        self, cfn: Any, stack: str, name: str, page: dict[str, Any], expected: list[str]
    ) -> bool:
        """OD10-1 evidence, part 1 (before the guard, which may delete the change set): the root
        change set status and the status and reason of every nested change set. Met when the
        AuthBffStack change set is CREATE_COMPLETE."""
        print("OD10-1 evidence (review only, nothing is executed):")
        print(f"  root change set status: {page.get('Status')}")
        try:
            listed = {
                str(change["ResourceChange"].get("LogicalResourceId")): change[
                    "ResourceChange"
                ].get("ChangeSetId")
                for change in cfn_guard.describe_all(cfn, name, stack)
                if change.get("ResourceChange", {}).get("ResourceType") == cfn_guard.STACK_TYPE
            }
            statuses: dict[str, str] = {}
            for logical in sorted({*expected, *listed}):
                nested_id = listed.get(logical)
                if not nested_id:
                    print(f"  {logical} change set: not listed in the root change set")
                    continue
                statuses[logical], reason = self.nested_status(cfn, str(nested_id))
                print(
                    f"  {logical} change set status: {statuses[logical]}"
                    + (f" ({reason})" if reason else "")
                )
        except (ClientError, BotoCoreError, cfn_guard.GuardRefusedError) as exc:
            print(f"  the nested change sets could not be read: {error_label(exc)}")
            return False
        return statuses.get(BFF_STACK) == "CREATE_COMPLETE"

    def evidence_types(self, cfn: Any, stack: str, name: str) -> bool:
        """OD10-1 evidence, part 2 (after the guard): the processed template of AuthBffStack holds
        a Lambda function, and the nested templates passed the integrity check."""
        try:
            types = cfn_package.processed_resource_types(cfn, stack, name)
        except cfn_package.PackageError as exc:
            print(f"  the processed {BFF_STACK} template could not be read: {exc}")
            return False
        print(f"  processed resource types of {BFF_STACK}: {', '.join(types)}")
        print("  integrity: ok (every nested template equals the uploaded one)")
        return "AWS::Lambda::Function" in types

    def execute(self, root: dict[str, Any], ref: str, kind: str) -> None:
        """Execute the (already guarded) root change set only and wait for it."""
        stack = root["stack"]
        try:
            self.cfn(root).execute_change_set(ChangeSetName=ref)
        except (ClientError, BotoCoreError) as exc:
            raise DeployError(
                f"cannot execute the change set of {stack}: {type(exc).__name__}"
            ) from exc
        try:
            self.wait_execution(root, ref, STACK_TIMEOUT_SECONDS, kind)
            self.wait_stack(root, ("CREATE_COMPLETE", "UPDATE_COMPLETE"), STACK_TIMEOUT_SECONDS)
        except DeployError as exc:
            if any(CNAME_MARKER in reason for reason in self.failure_reasons):
                raise DeployError(
                    f"the CloudFront alias {self.domain} is already used by another distribution "
                    f"({CNAME_MARKER}, dependency D4): release the alias in the old environment, "
                    f"then run Deploy {self.env.upper()} again"
                ) from exc
            raise
        print(f"{stack}: {kind.lower()} complete")

    def publish_alias(self, outputs: dict[str, str]) -> None:
        """Publish the alias kind of the DNS contract from the root output (after success only)."""
        domain = outputs.get("DistributionDomainName")
        if not domain:
            raise DeployError("the root stack has no output DistributionDomainName")
        argv = ["publish", "--env", self.env, "--kind", "alias", "--distribution-domain", domain]
        for option, variable in (
            ("--summary", "GITHUB_STEP_SUMMARY"),
            ("--artifact", "CONTRACT_DOCUMENT"),
        ):
            if self.environ.get(variable):
                argv += [option, self.environ[variable]]
        if contract_publisher.main(argv, self.factory) != 0:
            raise DeployError("the alias contract could not be published (see the message above)")

    def print_summary(self, outputs: dict[str, str]) -> None:
        """Identifiers only: no secret, no ARN, no bucket name. The Cognito names come last."""
        lines: list[str] = []
        for label, key in (*EXTRA_SUMMARY_OUTPUTS, *SUMMARY_OUTPUTS):
            value = outputs.get(key)
            if not value:
                raise DeployError(f"the root stack has no output {key}")
            if "arn:" in value:
                raise DeployError(f"the root output {key} holds an ARN: it is not printed")
            lines.append(f"{label}={value}")
        print("Deploy summary (identifiers only, no secret values):")
        for line in lines:
            print(line)

    # -- destroy (dev only) -------------------------------------------------
    def empty_bucket(self, bucket: str) -> int:
        """Delete every object version and delete marker of the web bucket (dev only)."""
        if self.env != "dev":
            raise DeployError("buckets are emptied only in dev")
        s3 = self.factory("s3", str(self.entry_of(ROOT_UNIT)["region"]))
        removed = 0
        while True:
            try:
                page = s3.list_object_versions(Bucket=bucket, MaxKeys=1000)
            except ClientError as exc:
                if error_code(exc) == "NoSuchBucket":
                    return removed
                raise DeployError(f"cannot empty the web bucket: {error_code(exc)}") from exc
            objects = [
                {"Key": item["Key"], "VersionId": item["VersionId"]}
                for kind in ("Versions", "DeleteMarkers")
                for item in page.get(kind) or []
            ]
            if not objects:
                return removed
            result = s3.delete_objects(Bucket=bucket, Delete={"Objects": objects, "Quiet": True})
            errors = result.get("Errors") or []
            if errors:
                sample = "; ".join(f"{e.get('Key')}: {e.get('Code')}" for e in errors[:5])
                raise DeployError(
                    f"cannot empty the web bucket: {len(errors)} objects not deleted ({sample})"
                )
            removed += len(objects)

    def user_count(self, root: dict[str, Any]) -> str:
        try:
            pool = self.outputs(root)["UserPoolId"]
            users = self.factory("cognito-idp", str(root["region"])).describe_user_pool(
                UserPoolId=pool
            )["UserPool"]["EstimatedNumberOfUsers"]
        except DeployError, ClientError, BotoCoreError, KeyError:
            return "unknown"
        return str(users)

    def secret_name(self) -> str:
        parameters = self.load_parameters()["Parameters"]
        return f"sm-{parameters['RegionCode']}-{parameters['Context']}-auth-app-client-{self.env}"

    def force_delete_secret(self) -> None:
        """A secret left pending deletion keeps its name for days: delete it now so it can be
        recreated."""
        region = str(self.entry_of(ROOT_UNIT)["region"])
        client = self.factory("secretsmanager", region)
        name = self.secret_name()
        try:
            secret = client.describe_secret(SecretId=name)
            if secret.get("DeletedDate"):
                client.delete_secret(SecretId=name, ForceDeleteWithoutRecovery=True)
                print("The client secret was pending deletion: deleted now, without recovery (dev)")
            else:
                print("The client secret is still active; the leftover check will report it")
        except ClientError as exc:
            if error_code(exc) != "ResourceNotFoundException":
                raise DeployError(f"cannot handle the client secret: {error_code(exc)}") from exc

    def contract_store(self) -> contract_publisher.GuardedStore:
        region = contract_publisher.SSM_REGION
        return contract_publisher.GuardedStore(
            contract_publisher.SsmStore(self.factory("ssm", region)), self.env
        )

    def contract_names(self) -> list[str]:
        try:
            return sorted(self.contract_store().read())
        except contract_publisher.PublishError as exc:
            raise DeployError(f"cannot read the DNS contract parameters: {exc}") from exc

    def delete_contract(self) -> None:
        """Delete the webpage sub-path of the DNS contract (dev only), after everything else."""
        argv = ["delete-all", "--env", self.env]
        if contract_publisher.main(argv, self.factory) != 0:
            raise DeployError(
                "the DNS contract parameters could not be deleted (see the message above)"
            )

    def destroy_stack(self, entry: dict[str, Any]) -> None:
        stack, client = entry["stack"], self.cfn(entry)
        print(f"::group::Delete {stack}")
        described = self.describe(entry)
        if described and described.get("EnableTerminationProtection"):
            try:
                client.update_termination_protection(
                    StackName=stack, EnableTerminationProtection=False
                )
            except (ClientError, BotoCoreError) as exc:
                raise DeployError(
                    f"cannot prepare the deletion of {stack}: {error_label(exc)}"
                ) from exc
            print("Termination protection turned off (dev)")
        self.delete_stack(entry)
        print(f"{stack}: deleted")
        print("::endgroup::")

    def empty_web_bucket(self, root: dict[str, Any]) -> None:
        bucket = self.outputs(root).get("WebBucketName")
        if bucket:
            print(f"Emptied the web bucket: {self.empty_bucket(bucket)} versions removed")
        else:
            print("The root stack has no WebBucketName output: the web bucket was not emptied")

    def destroy(self, mode: str) -> None:
        if self.env != "dev":
            raise DeployError("destroy is only supported for dev")
        self.load_parameters()
        root, cert = self.entry_of(ROOT_UNIT), self.entry_of(CERT_UNIT)
        present = [
            (entry, status) for entry in (root, cert) if (status := self.status(entry)) is not None
        ]
        for entry, status in present:
            if status.endswith("_IN_PROGRESS"):
                raise DeployError(
                    f"stack {entry['stack']} is {status}: wait for it before destroying"
                )
        print(f"Destroy DEV with CloudFormation: {len(present)} stacks present")
        for entry, status in present:
            print(f"- {entry['stack']} ({status})")
        has_root = any(entry is root for entry, _ in present)
        if has_root:
            for logical in sorted(self.nested_stack_ids(root)):
                print(f"- nested stack {logical} (deleted with the root stack)")
            print(
                f"Cognito users in the pool: {self.user_count(root)} (all are deleted with the "
                "pool)"
            )
        names = self.contract_names()
        print(f"DNS contract parameters to delete last: {len(names)}")
        for name in names:
            print(f"- {name}")
        if mode != "destroy":
            print("Nothing was deleted (mode plan).")
            return
        if has_root:
            self.empty_web_bucket(root)
            self.destroy_stack(root)
        if any(entry is cert for entry, _ in present):
            self.destroy_stack(cert)
        self.force_delete_secret()
        self.delete_contract()


def command_deploy(deployer: Deployer, args: argparse.Namespace) -> int:
    deployer.deploy(
        recover=args.recover_rollback, review_only=args.review_only, evidence=args.evidence
    )
    return 0


def command_destroy(deployer: Deployer, args: argparse.Namespace) -> int:
    deployer.destroy(args.mode)
    return 0


def command_output(deployer: Deployer, args: argparse.Namespace) -> int:
    print(deployer.output_of(args.unit, args.key))
    return 0


def command_check_nested_policy(deployer: Deployer, args: argparse.Namespace) -> int:
    deployer.check_nested_policy()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="CloudFormation deploy and destroy driver")
    sub = parser.add_subparsers(dest="command", required=True)
    deploy = sub.add_parser("deploy")
    deploy.add_argument("--env", required=True, choices=ENVIRONMENTS)
    deploy.add_argument("--recover-rollback", action="store_true")
    deploy.add_argument("--review-only", action="store_true")
    deploy.add_argument("--evidence", action="store_true")
    deploy.add_argument("--parameters-env", choices=ENVIRONMENTS, default=None)
    deploy.set_defaults(handler=command_deploy)
    destroy = sub.add_parser("destroy")
    destroy.add_argument("--env", required=True, choices=["dev"])
    destroy.add_argument("--mode", required=True, choices=["plan", "destroy"])
    destroy.set_defaults(handler=command_destroy)
    output = sub.add_parser("output")
    output.add_argument("--env", required=True, choices=ENVIRONMENTS)
    output.add_argument("--unit", choices=[ROOT_UNIT, CERT_UNIT], default=ROOT_UNIT)
    output.add_argument("--key", required=True)
    output.set_defaults(handler=command_output)
    nested = sub.add_parser("check-nested-policy")
    nested.add_argument("--env", required=True, choices=["dev"])
    nested.set_defaults(handler=command_check_nested_policy)
    for command in (deploy, destroy, output, nested):
        command.add_argument("--profile", default=None, help="AWS profile (local runs only)")
    return parser


def main(
    argv: list[str] | None = None,
    factory: ClientFactory | None = None,
    runner: Runner = default_runner,
    environ: Mapping[str, str] | None = None,
    files: FileReader = read_utf8,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    package: Packaging | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    hidden = hidden_values(os.environ if environ is None else environ)
    try:
        deployer = Deployer(
            env=args.env,
            factory=factory or make_client_factory(args.profile),
            runner=runner,
            environ=environ,
            files=files,
            sleep=sleep,
            monotonic=monotonic,
            profile=args.profile,
            parameters_env=getattr(args, "parameters_env", None),
            package=package,
        )
        return int(args.handler(deployer, args))
    except DeployError as exc:
        print(f"::error::{mask(str(exc), hidden)}")
        return 1
    except BotoCoreError as exc:
        print(f"::error::AWS configuration error: {type(exc).__name__}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
