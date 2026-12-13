"""Packaging of the root stack from the add-on SAM artifacts bucket, and template integrity.

Library used by scripts/cfn_deploy.py (spec 010, design section 3):

* `Packager.package()` reads the bucket name from SSM, checks the bucket (owner, Region, tag,
  encryption), masks it, runs `sam build` and `sam package` and returns the packaged root. The root
  must reference every nested template by an uploaded https URL; a local TemplateURL, a template
  in another bucket or a missing nested stack is refused. The packaged root and the bucket name
  are never printed and never uploaded as an artifact.
* `verify_integrity()` compares, for every nested change set, the original template that
  CloudFormation will deploy with the child template read back right after the upload; a
  mismatch or a nested change without ChangeSetId deletes the root change set and refuses.
* `processed_resource_types()` returns the resource types of the processed AuthBffStack template
  (the evidence of owner decision OD10-1).
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from botocore.exceptions import BotoCoreError, ClientError

import cfn_guard
import front_checks
from iac_common import STACKS_FILE, ClientFactory, ConfigError, error_code, load_stacks

PRIMARY_REGION = "us-east-2"
ROOT_TEMPLATE = "templates/root.yaml"
BUILD_DIR = ".aws-sam/build"
PACKAGED_NAME = "packaged-root.yaml"
NESTED_STACKS = ("AuthStack", "AuthBffStack", "FrontendStack")
BFF_STACK = "AuthBffStack"
MAX_TEMPLATE_BYTES = 1024 * 1024
SAM_TIMEOUT_SECONDS = 1800

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


class PackageError(Exception):
    """Packaging or the integrity check failed; nothing was deployed."""


@dataclass(frozen=True)
class Child:
    """One nested template as uploaded: its URL, its digest and its text (never printed)."""

    logical: str
    url: str
    sha256: str
    text: str


@dataclass(frozen=True)
class PackagedRoot:
    path: Path
    children: dict[str, Child]


def digest(text: str) -> str:
    """SHA-256 of a template text, ignoring trailing whitespace added or removed by a service."""
    return hashlib.sha256(text.rstrip("\r\n \t").encode("utf-8")).hexdigest()


def default_runner(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, capture_output=True, text=True, check=False, timeout=SAM_TIMEOUT_SECONDS
    )


def template_urls(text: str) -> dict[str, str]:
    """Logical id -> TemplateURL of the nested stacks of a packaged root (two-space layout)."""
    urls: dict[str, str] = {}
    inside = False
    current: str | None = None
    for line in text.splitlines():
        if re.match(r"^\S", line):
            inside = line.startswith("Resources:")
            current = None
            continue
        if not inside:
            continue
        resource = re.match(r"^  ([A-Za-z0-9]+):\s*$", line)
        if resource:
            current = resource.group(1)
            continue
        url = re.match(r"^\s+TemplateURL:\s*(\S+)\s*$", line)
        if url and current:
            urls[current] = url.group(1).strip("'\"")
    return urls


def bucket_and_key(url: str, bucket: str) -> str | None:
    """The object key of an https S3 URL of this bucket (path or virtual-hosted style)."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        return None
    if not parsed.netloc.endswith((".amazonaws.com", ".amazonaws.com.cn")):
        return None
    path = parsed.path.lstrip("/")
    if parsed.netloc.startswith("s3.") or parsed.netloc.startswith("s3-"):
        head, _, key = path.partition("/")
        return key if head == bucket and key else None
    if parsed.netloc.startswith(f"{bucket}.s3") and path:
        return path
    return None


class Packager:
    def __init__(
        self,
        env: str,
        factory: ClientFactory,
        runner: Runner,
        environ: Mapping[str, str],
        *,
        stacks_file: Path = STACKS_FILE,
        say: Callable[[str], None] = print,
    ) -> None:
        self.env = env
        self.factory = factory
        self.runner = runner
        self.environ = environ
        self.say = say
        try:
            self.data, _ = load_stacks(env, stacks_file)
        except ConfigError as exc:
            raise PackageError(str(exc)) from exc
        self.hidden: tuple[str, ...] = ()
        self.account = ""

    def _mask(self, text: str) -> str:
        for value in self.hidden:
            text = text.replace(value, "***")
        return front_checks.safe(text)

    def _bucket(self) -> str:
        try:
            account = front_checks.verified_account(self.factory)
            self.hidden = (account,)
            self.say(f"::add-mask::{account}")
            bucket = front_checks.check_artifacts_bucket(
                self.factory,
                account,
                str(self.data["artifactsBucketParameter"]),
                on_name=self._hide,
            )
        except front_checks.FrontCheckError as exc:
            raise PackageError(self._mask(str(exc))) from exc
        except (ClientError, BotoCoreError) as exc:
            raise PackageError(f"the bucket check failed ({type(exc).__name__})") from exc
        self.account = account
        return bucket

    def _hide(self, bucket: str) -> None:
        self.hidden = (bucket, *self.hidden)
        self.say(f"::add-mask::{bucket}")

    def _run(self, command: list[str]) -> None:
        label = " ".join(command[:2])
        try:
            result = self.runner(command)
        except subprocess.TimeoutExpired as exc:
            raise PackageError(f"{label} timed out after {int(exc.timeout or 0)} seconds") from exc
        if result.returncode != 0:
            raise PackageError(f"{label} failed: {self._mask(result.stderr.strip())[:1500]}")

    def package(self) -> PackagedRoot:
        temp = self.environ.get("RUNNER_TEMP")
        if not temp:
            raise PackageError("RUNNER_TEMP is not set: the packaged root needs a private folder")
        bucket = self._bucket()
        output = Path(temp) / PACKAGED_NAME
        prefix = str(self.data["artifactsPrefixPattern"]).format(
            repository=self.data["repository"], env=self.env
        )
        self._run(
            [
                "sam",
                "build",
                "--template-file",
                ROOT_TEMPLATE,
                "--build-dir",
                BUILD_DIR,
                "--config-env",
                self.env,
            ]
        )
        self._run(
            [
                "sam",
                "package",
                "--template-file",
                f"{BUILD_DIR}/template.yaml",
                "--s3-bucket",
                bucket,
                "--s3-prefix",
                prefix,
                "--region",
                PRIMARY_REGION,
                "--output-template-file",
                str(output),
            ]
        )
        try:
            text = output.read_text(encoding="utf-8")
        except OSError as exc:
            raise PackageError("sam package wrote no packaged root") from exc
        return PackagedRoot(output, self._children(text, bucket))

    def _children(self, root_text: str, bucket: str) -> dict[str, Child]:
        urls = template_urls(root_text)
        children: dict[str, Child] = {}
        for logical in NESTED_STACKS:
            url = urls.get(logical)
            if url is None:
                raise PackageError(f"the packaged root has no nested stack {logical}")
            key = bucket_and_key(url, bucket)
            if key is None:
                raise PackageError(
                    f"{logical}: its template was not uploaded to the artifacts bucket "
                    "(local or foreign TemplateURL)"
                )
            text = self._read_child(logical, bucket, key)
            children[logical] = Child(logical, url, digest(text), text)
        return children

    def _read_child(self, logical: str, bucket: str, key: str) -> str:
        try:
            body = self.factory("s3", PRIMARY_REGION).get_object(
                Bucket=bucket, Key=key, ExpectedBucketOwner=self.account
            )["Body"]
            data = body.read(MAX_TEMPLATE_BYTES + 1)
        except (ClientError, BotoCoreError, KeyError) as exc:
            label = error_code(exc) if isinstance(exc, ClientError) else type(exc).__name__
            raise PackageError(f"{logical}: cannot read the uploaded template ({label})") from exc
        if len(data) > MAX_TEMPLATE_BYTES:
            raise PackageError(f"{logical}: the uploaded template is larger than 1 MB")
        try:
            return bytes(data).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PackageError(f"{logical}: the uploaded template is not UTF-8") from exc


def _nested_ids(
    cfn: Any, stack: str, change_set: str, sleep: Callable[[float], None] | None = None
) -> dict[str, str | None]:
    """Logical id -> nested ChangeSetId of the stack changes of the root change set."""
    try:
        changes = cfn_guard.describe_all(cfn, change_set, stack, sleep)
    except cfn_guard.GuardRefusedError as exc:
        raise PackageError(f"cannot read the root change set: {exc}") from exc
    ids: dict[str, str | None] = {}
    for change in changes:
        detail = change.get("ResourceChange", {})
        if detail.get("ResourceType") == cfn_guard.STACK_TYPE:
            ids[str(detail.get("LogicalResourceId"))] = detail.get("ChangeSetId")
    return ids


def _get_template(cfn: Any, change_set_id: str, stage: str) -> Any:
    try:
        return cfn.get_template(ChangeSetName=change_set_id, TemplateStage=stage)["TemplateBody"]
    except (ClientError, BotoCoreError, KeyError) as exc:
        label = error_code(exc) if isinstance(exc, ClientError) else type(exc).__name__
        raise PackageError(f"cannot read the {stage} template ({label})") from exc


def _refuse(cfn: Any, stack: str, change_set: str, message: str) -> PackageError:
    note = cfn_guard.delete_change_set(cfn, stack, change_set)
    return PackageError(
        f"{message}; the root change set was refused" + (f" ({note})" if note else "")
    )


def verify_integrity(
    cfn: Any,
    stack: str,
    change_set: str,
    children: Mapping[str, Child],
    sleep: Callable[[float], None] | None = None,
) -> None:
    """Every nested change set deploys exactly the template that was uploaded (M7)."""
    ids = _nested_ids(cfn, stack, change_set, sleep)
    for logical, nested_id in sorted(ids.items()):
        child = children.get(logical)
        if child is None:
            raise _refuse(cfn, stack, change_set, f"unknown nested stack {logical}")
        if not nested_id:
            raise _refuse(cfn, stack, change_set, f"{logical}: nested change without ChangeSetId")
        try:
            body = _get_template(cfn, str(nested_id), "Original")
        except PackageError as exc:
            raise _refuse(cfn, stack, change_set, f"{logical}: {exc}") from exc
        if not isinstance(body, str):
            raise _refuse(cfn, stack, change_set, f"{logical}: the original template is not text")
        if digest(body) != child.sha256:
            raise _refuse(
                cfn, stack, change_set, f"{logical}: the template differs from the uploaded one"
            )


def processed_resource_types(
    cfn: Any,
    stack: str,
    change_set: str,
    sleep: Callable[[float], None] | None = None,
) -> list[str]:
    """Sorted resource types of the processed AuthBffStack template (OD10-1 evidence)."""
    ids = _nested_ids(cfn, stack, change_set, sleep)
    nested_id = ids.get(BFF_STACK)
    if not nested_id:
        raise PackageError(f"the root change set has no {BFF_STACK} change set to inspect")
    body = _get_template(cfn, str(nested_id), "Processed")
    try:
        template = json.loads(body) if isinstance(body, str) else body
        return sorted({str(r["Type"]) for r in template["Resources"].values()})
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PackageError("the Processed template could not be read") from exc
