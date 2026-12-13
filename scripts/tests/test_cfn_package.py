"""Tests of scripts/cfn_package.py with a fake SAM runner and fake clients (no AWS access)."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fakes import (
    FakeBody,
    FakeBucket,
    FakeCfn,
    FakeFactory,
    FakeParameterStore,
    FakeSts,
    client_error,
)

import cfn_package as cp

ACCOUNT = "123456789012"
BUCKET = f"bckt-addons-sam-artifacts-org-{ACCOUNT}-us-east-2-an"
PARAMETER = "/addons/org/sam-artifacts/bucket-name"
PREFIX = "over-engineered-simple-calculator-webpage/dev"
URL = f"https://s3.us-east-2.amazonaws.com/{BUCKET}/{PREFIX}"
CHILDREN = {
    "AuthStack": "auth: template\n",
    "AuthBffStack": "bff: template\nCodeUri: s3://bucket/key-zip\n",
    "FrontendStack": "frontend: template\n",
}
KEYS = {name: f"{PREFIX}/{name.lower()}.template" for name in CHILDREN}


def packaged_root(overrides: dict[str, str] | None = None, skip: str | None = None) -> str:
    lines = ["Resources:"]
    for name in CHILDREN:
        if name == skip:
            continue
        target = (overrides or {}).get(
            name, f"https://s3.us-east-2.amazonaws.com/{BUCKET}/{KEYS[name]}"
        )
        lines += [
            f"  {name}:",
            "    Type: AWS::CloudFormation::Stack",
            "    Properties:",
            f"      TemplateURL: {target}",
        ]
    return "\n".join(lines) + "\n"


class Bucket(FakeBucket):
    """The add-on bucket, also serving the uploaded child templates."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        super().__init__(ACCOUNT)
        self.objects = objects

    def get_object(
        self, Bucket: str, Key: str, ExpectedBucketOwner: str | None = None
    ) -> dict[str, Any]:
        self.calls.append(f"get_object {Key}")
        assert ExpectedBucketOwner == ACCOUNT
        return {"Body": FakeBody(self.objects[Key])}


class TemplateCfn(FakeCfn):
    def __init__(self, log: list[tuple[str, ...]]) -> None:
        super().__init__("us-east-2", log)
        self.templates: dict[tuple[str, str], Any] = {}

    def get_template(self, ChangeSetName: str, TemplateStage: str, **kwargs: Any) -> dict[str, Any]:
        self.log.append(("get_template", ChangeSetName, TemplateStage))
        return {"TemplateBody": self.templates[(ChangeSetName, TemplateStage)]}


class Runner:
    def __init__(self, root_text: str, log: list[tuple[str, ...]]) -> None:
        self.root_text = root_text
        self.log = log
        self.commands: list[list[str]] = []
        self.returncode = 0
        self.stderr = ""
        self.timeout = False

    def __call__(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        self.log.append(("run", command[1]))
        if self.timeout:
            raise subprocess.TimeoutExpired(command, 1800)
        if command[1] == "package" and self.returncode == 0:
            Path(command[command.index("--output-template-file") + 1]).write_text(
                self.root_text, encoding="utf-8"
            )
        return subprocess.CompletedProcess(command, self.returncode, "", self.stderr)


class Setup:
    def __init__(self, tmp_path: Path) -> None:
        self.log: list[tuple[str, ...]] = []
        self.objects = {KEYS[n]: text.encode() for n, text in CHILDREN.items()}
        self.bucket = Bucket(self.objects)
        self.cfn = TemplateCfn(self.log)
        self.runner = Runner(packaged_root(), self.log)
        self.parameters = FakeParameterStore({PARAMETER: BUCKET})
        self.environ = {"RUNNER_TEMP": str(tmp_path)}
        self.tmp_path = tmp_path

    def factory(self) -> FakeFactory:
        return FakeFactory(
            {
                ("sts", "*"): FakeSts(ACCOUNT),
                ("ssm", "*"): self.parameters,
                ("s3", "*"): self.bucket,
                ("cloudformation", "*"): self.cfn,
            }
        )

    def packager(self) -> cp.Packager:
        return cp.Packager("dev", self.factory(), self.runner, self.environ)


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


# -- bucket and commands -----------------------------------------------------------------------
def test_commands_run_in_order_with_the_bucket_from_ssm(setup: Setup) -> None:
    setup.packager().package()
    build, package = setup.runner.commands
    assert build[:4] == ["sam", "build", "--template-file", "templates/root.yaml"]
    assert build[build.index("--build-dir") + 1] == ".aws-sam/build"
    assert build[build.index("--config-env") + 1] == "dev"
    assert package[:2] == ["sam", "package"]
    assert package[package.index("--s3-bucket") + 1] == BUCKET
    assert package[package.index("--s3-prefix") + 1] == PREFIX
    assert package[package.index("--template-file") + 1] == ".aws-sam/build/template.yaml"
    output = package[package.index("--output-template-file") + 1]
    assert output == str(setup.tmp_path / "packaged-root.yaml")


def test_bucket_is_masked_before_it_is_used_and_never_printed_otherwise(
    setup: Setup, capsys: pytest.CaptureFixture[str]
) -> None:
    setup.packager().package()
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == [f"::add-mask::{ACCOUNT}", f"::add-mask::{BUCKET}"]
    assert all(BUCKET not in line and ACCOUNT not in line for line in lines[2:])


def test_missing_parameter_stops_before_any_command(setup: Setup) -> None:
    setup.parameters.parameters.clear()
    with pytest.raises(cp.PackageError, match="owner action: account add-ons"):
        setup.packager().package()
    assert setup.runner.commands == []


@pytest.mark.parametrize(
    "bucket",
    [
        FakeBucket(owner="999999999999"),
        FakeBucket(ACCOUNT, region="us-west-2"),
        FakeBucket(ACCOUNT, tags={"repo-name": "other"}),
        FakeBucket(ACCOUNT, encryption="aws:kms"),
    ],
)
def test_foreign_bucket_stops_before_any_command(setup: Setup, bucket: FakeBucket) -> None:
    setup.bucket = bucket  # type: ignore[assignment]
    with pytest.raises(cp.PackageError, match="owner action: account add-ons"):
        setup.packager().package()
    assert setup.runner.commands == []


def test_sam_failure_is_reported_with_masked_output(setup: Setup) -> None:
    setup.runner.returncode = 1
    setup.runner.stderr = f"upload to {BUCKET} failed for account {ACCOUNT}"
    with pytest.raises(cp.PackageError) as caught:
        setup.packager().package()
    assert BUCKET not in str(caught.value)
    assert ACCOUNT not in str(caught.value)
    assert "sam build" in str(caught.value)
    assert len(setup.runner.commands) == 1


def test_sam_timeout_is_reported(setup: Setup) -> None:
    setup.runner.timeout = True
    with pytest.raises(cp.PackageError, match="timed out"):
        setup.packager().package()


def test_runner_temp_is_required(setup: Setup) -> None:
    del setup.environ["RUNNER_TEMP"]
    with pytest.raises(cp.PackageError, match="RUNNER_TEMP"):
        setup.packager().package()
    assert setup.runner.commands == []


# -- the packaged root -------------------------------------------------------------------------
@pytest.mark.parametrize("local", ["auth.yaml", "./auth.yaml", "templates/auth.yaml", "file:///x"])
def test_a_local_template_url_is_refused(setup: Setup, local: str) -> None:
    setup.runner.root_text = packaged_root({"AuthStack": local})
    with pytest.raises(cp.PackageError, match="AuthStack.*not uploaded"):
        setup.packager().package()


def test_a_template_in_another_bucket_is_refused(setup: Setup) -> None:
    other = "https://s3.us-east-2.amazonaws.com/another-bucket/key.template"
    setup.runner.root_text = packaged_root({"FrontendStack": other})
    with pytest.raises(cp.PackageError, match="FrontendStack"):
        setup.packager().package()


def test_a_missing_nested_stack_is_refused(setup: Setup) -> None:
    setup.runner.root_text = packaged_root(skip="AuthBffStack")
    with pytest.raises(cp.PackageError, match="AuthBffStack"):
        setup.packager().package()


def test_virtual_hosted_urls_are_understood(setup: Setup) -> None:
    urls = {n: f"https://{BUCKET}.s3.us-east-2.amazonaws.com/{KEYS[n]}" for n in CHILDREN}
    setup.runner.root_text = packaged_root(urls)
    assert set(setup.packager().package().children) == set(CHILDREN)


def test_children_are_read_back_and_hashed(setup: Setup) -> None:
    packaged = setup.packager().package()
    for name, text in CHILDREN.items():
        assert packaged.children[name].sha256 == hashlib.sha256(text.rstrip().encode()).hexdigest()
    assert packaged.children["AuthBffStack"].text == CHILDREN["AuthBffStack"]
    assert packaged.path == setup.tmp_path / "packaged-root.yaml"


def test_an_oversized_child_is_refused(setup: Setup) -> None:
    setup.objects[KEYS["AuthStack"]] = b"x" * (cp.MAX_TEMPLATE_BYTES + 1)
    with pytest.raises(cp.PackageError, match="AuthStack"):
        setup.packager().package()


def test_an_unreadable_child_is_reported(setup: Setup) -> None:
    del setup.objects[KEYS["AuthStack"]]
    with pytest.raises(cp.PackageError, match="AuthStack"):
        setup.packager().package()


# -- integrity of the nested templates ---------------------------------------------------------
def stack_change(logical: str, change_set_id: str | None, action: str = "Add") -> dict[str, Any]:
    detail: dict[str, Any] = {
        "Action": action,
        "LogicalResourceId": logical,
        "ResourceType": "AWS::CloudFormation::Stack",
    }
    if change_set_id:
        detail["ChangeSetId"] = change_set_id
    return {"Type": "Resource", "ResourceChange": detail}


def prepared(setup: Setup, ids: dict[str, str | None] | None = None) -> cp.PackagedRoot:
    packaged = setup.packager().package()
    ids = ids if ids is not None else {n: f"nested-{n}" for n in CHILDREN}
    setup.cfn.add_stack("root", "REVIEW_IN_PROGRESS")
    setup.cfn.scripted_changes["root"] = [stack_change(n, i) for n, i in ids.items()]
    setup.cfn.create_change_set(StackName="root", ChangeSetName="cs")
    for name, text in CHILDREN.items():
        setup.cfn.templates[(f"nested-{name}", "Original")] = text
    return packaged


def test_matching_templates_pass(setup: Setup) -> None:
    packaged = prepared(setup)
    cp.verify_integrity(setup.cfn, "root", "cs", packaged.children)
    assert setup.log.count(("delete_change_set", "root")) == 0
    assert len([c for c in setup.log if c[0] == "get_template"]) == 3


def test_a_trailing_newline_difference_is_not_a_mismatch(setup: Setup) -> None:
    packaged = prepared(setup)
    setup.cfn.templates[("nested-AuthStack", "Original")] = CHILDREN["AuthStack"] + "\n\n"
    cp.verify_integrity(setup.cfn, "root", "cs", packaged.children)


def test_a_mismatch_is_refused_and_the_root_change_set_deleted(setup: Setup) -> None:
    packaged = prepared(setup)
    setup.cfn.templates[("nested-AuthBffStack", "Original")] = "tampered: true\n"
    with pytest.raises(cp.PackageError, match="AuthBffStack"):
        cp.verify_integrity(setup.cfn, "root", "cs", packaged.children)
    assert ("delete_change_set", "root") in setup.log


def test_a_nested_change_without_change_set_id_is_refused(setup: Setup) -> None:
    packaged = prepared(setup, {"AuthStack": None})
    with pytest.raises(cp.PackageError, match="AuthStack"):
        cp.verify_integrity(setup.cfn, "root", "cs", packaged.children)
    assert ("delete_change_set", "root") in setup.log


def test_an_unknown_nested_stack_is_refused(setup: Setup) -> None:
    packaged = prepared(setup, {"SurpriseStack": "nested-x"})
    with pytest.raises(cp.PackageError, match="SurpriseStack"):
        cp.verify_integrity(setup.cfn, "root", "cs", packaged.children)
    assert ("delete_change_set", "root") in setup.log


def test_a_get_template_error_is_refused(setup: Setup) -> None:
    packaged = prepared(setup)

    def boom(**kwargs: Any) -> None:
        raise client_error("AccessDenied")

    setup.cfn.get_template = boom  # type: ignore[method-assign,assignment]
    with pytest.raises(cp.PackageError, match="AccessDenied"):
        cp.verify_integrity(setup.cfn, "root", "cs", packaged.children)
    assert ("delete_change_set", "root") in setup.log


def test_a_non_text_template_body_is_refused(setup: Setup) -> None:
    packaged = prepared(setup)
    setup.cfn.templates[("nested-AuthStack", "Original")] = {"Resources": {}}
    with pytest.raises(cp.PackageError, match="AuthStack"):
        cp.verify_integrity(setup.cfn, "root", "cs", packaged.children)


# -- evidence (OD10-1) -------------------------------------------------------------------------
def test_processed_resource_types_of_the_bff_stack(setup: Setup) -> None:
    prepared(setup)
    processed = {
        "Resources": {
            "Function": {"Type": "AWS::Lambda::Function"},
            "Role": {"Type": "AWS::IAM::Role"},
            "Alarm": {"Type": "AWS::CloudWatch::Alarm"},
            "Alarm2": {"Type": "AWS::CloudWatch::Alarm"},
        }
    }
    setup.cfn.templates[("nested-AuthBffStack", "Processed")] = json.dumps(processed)
    assert cp.processed_resource_types(setup.cfn, "root", "cs") == [
        "AWS::CloudWatch::Alarm",
        "AWS::IAM::Role",
        "AWS::Lambda::Function",
    ]


def test_evidence_needs_the_bff_change(setup: Setup) -> None:
    prepared(setup, {"AuthStack": "nested-AuthStack"})
    with pytest.raises(cp.PackageError, match="AuthBffStack"):
        cp.processed_resource_types(setup.cfn, "root", "cs")


def test_evidence_with_an_unreadable_body_is_an_error(setup: Setup) -> None:
    prepared(setup)
    setup.cfn.templates[("nested-AuthBffStack", "Processed")] = "not json"
    with pytest.raises(cp.PackageError, match="Processed"):
        cp.processed_resource_types(setup.cfn, "root", "cs")


@pytest.mark.parametrize(
    "url",
    [
        "https://bkt.s3.evil.example/k",
        "https://s3.evil.example/bkt/k",
        "https://s3.us-east-2.amazonaws.com.evil.example/bkt/k",
        "http://s3.us-east-2.amazonaws.com/bkt/k",
    ],
)
def test_foreign_s3_hosts_are_refused(url: str) -> None:
    host_bucket = "bkt"
    assert cp.bucket_and_key(url, host_bucket) is None
    assert cp.bucket_and_key(url.replace("bkt", BUCKET), BUCKET) is None


def test_china_partition_hosts_are_understood() -> None:
    url = "https://s3.cn-north-1.amazonaws.com.cn/bkt/k"
    assert cp.bucket_and_key(url, "bkt") == "k"


def test_children_are_read_with_the_expected_owner(setup: Setup) -> None:
    setup.packager().package()
    assert [c for c in setup.bucket.calls if c.startswith("get_object")]


def test_unicode_spaces_are_not_ignored_by_the_digest() -> None:
    assert cp.digest("a\n\r\n \t") == cp.digest("a")
    assert cp.digest("a\u00a0") != cp.digest("a")
    assert cp.digest("a\u2028") != cp.digest("a")


def test_boto_error_in_the_bucket_check_does_not_leak_the_name(
    setup: Setup, capsys: pytest.CaptureFixture[str]
) -> None:
    from botocore.exceptions import EndpointConnectionError

    class Unreachable(Bucket):
        def head_bucket(
            self, Bucket: str, ExpectedBucketOwner: str | None = None
        ) -> dict[str, Any]:
            raise EndpointConnectionError(endpoint_url=f"https://{Bucket}.s3.amazonaws.com")

    setup.bucket = Unreachable(setup.objects)
    with pytest.raises(cp.PackageError) as caught:
        setup.packager().package()
    assert BUCKET not in str(caught.value) and ACCOUNT not in str(caught.value)
    assert setup.runner.commands == []
    lines = capsys.readouterr().out.splitlines()
    assert lines == [f"::add-mask::{ACCOUNT}", f"::add-mask::{BUCKET}"]


def test_boto_error_reading_a_child_is_a_package_error(setup: Setup) -> None:
    from botocore.exceptions import EndpointConnectionError

    class Broken(Bucket):
        def get_object(
            self, Bucket: str, Key: str, ExpectedBucketOwner: str | None = None
        ) -> dict[str, Any]:
            raise EndpointConnectionError(endpoint_url=f"https://{Bucket}.s3.amazonaws.com")

    setup.bucket = Broken(setup.objects)
    with pytest.raises(cp.PackageError) as caught:
        setup.packager().package()
    assert BUCKET not in str(caught.value)


def test_integrity_paces_a_pending_root_change_set(setup: Setup) -> None:
    packaged = prepared(setup)
    setup.cfn.change_set_state["root"] = ("CREATE_PENDING", "")
    slept: list[float] = []
    with pytest.raises(cp.PackageError):
        cp.verify_integrity(setup.cfn, "root", "cs", packaged.children, sleep=slept.append)
    assert slept
    with pytest.raises(cp.PackageError):
        cp.processed_resource_types(setup.cfn, "root", "cs", sleep=slept.append)
