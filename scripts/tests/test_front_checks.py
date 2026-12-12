"""Tests of scripts/front_checks.py with fake AWS clients (no AWS access)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes import (
    FakeBucket,
    FakeCfn,
    FakeFactory,
    FakeIam,
    FakeParameterStore,
    FakeSts,
    client_error,
)

import front_checks as fc

ACCOUNT = "123456789012"
BOUNDARY = "iamp-useast2-baseline-boundary-org"
BOUNDARY_ARN = f"arn:aws:iam::{ACCOUNT}:policy/{BOUNDARY}"
BUCKET_PARAMETER = "/addons/org/sam-artifacts/bucket-name"
BUCKET_NAME = f"bckt-addons-sam-artifacts-org-{ACCOUNT}-us-east-2-an"
WAF = "arn:aws:wafv2:us-east-1:{account}:global/webacl/web-acl/01234567-89ab-cdef-0123-456789abcdef"


def write_parameters(directory: Path, domain: str = "web.example.test") -> Path:
    directory.mkdir(exist_ok=True)
    config = {
        "Parameters": {
            "EnvType": "dev",
            "DomainName": domain,
            "PermissionsBoundaryName": BOUNDARY,
        },
        "Tags": {"env-type": "dev"},
    }
    (directory / "dev-us-east-2.json").write_text(json.dumps(config), encoding="utf-8")
    return directory


@pytest.fixture
def params(tmp_path: Path) -> Path:
    return write_parameters(tmp_path / "parameters")


def factory(
    *,
    legacy: tuple[str, ...] = (),
    policies: set[str] | None = None,
    bucket: FakeBucket | None = None,
    parameters: dict[str, str] | None = None,
) -> FakeFactory:
    log: list[tuple[str, ...]] = []
    east2, east1 = FakeCfn("us-east-2", log), FakeCfn("us-east-1", log)
    for name in legacy:
        (east1 if "useast1" in name else east2).add_stack(name, "CREATE_COMPLETE")
    return FakeFactory(
        {
            ("cloudformation", "us-east-2"): east2,
            ("cloudformation", "us-east-1"): east1,
            ("sts", "*"): FakeSts(ACCOUNT),
            ("iam", "*"): FakeIam({BOUNDARY_ARN} if policies is None else policies),
            ("ssm", "*"): FakeParameterStore(
                {BUCKET_PARAMETER: BUCKET_NAME} if parameters is None else parameters
            ),
            ("s3", "*"): bucket or FakeBucket(ACCOUNT),
        }
    )


# (a) web domain format ------------------------------------------------------------------------
def test_domain_passes(params: Path) -> None:
    fc.check_domain("dev", params)


@pytest.mark.parametrize(
    "domain", ["Web.Example.test", "web..example.test", "example", "a b.test", ""]
)
def test_domain_refused_names_file_and_key(tmp_path: Path, domain: str) -> None:
    directory = write_parameters(tmp_path / "p", domain)
    with pytest.raises(fc.FrontCheckError) as caught:
        fc.check_domain("dev", directory)
    assert "dev-us-east-2.json" in str(caught.value)
    assert "DomainName" in str(caught.value)


def test_domain_missing_file(tmp_path: Path) -> None:
    with pytest.raises(fc.FrontCheckError, match="dev-us-east-2.json"):
        fc.check_domain("dev", tmp_path)


# (b) old layout --------------------------------------------------------------------------------
def test_legacy_absent_passes() -> None:
    fc.check_legacy_layout("dev", factory())


@pytest.mark.parametrize(
    "name",
    [
        "stk-useast2-oecalc-auth-dev",
        "stk-useast1-oecalc-cert-dev",
        "stk-useast2-oecalc-auth-bff-dev",
        "stk-useast2-oecalc-frontend-dev",
    ],
)
def test_each_legacy_stack_stops(name: str) -> None:
    with pytest.raises(fc.FrontCheckError) as caught:
        fc.check_legacy_layout("dev", factory(legacy=(name,)))
    assert name in str(caught.value)
    assert "old layout" in str(caught.value)


def test_legacy_other_environment_is_ignored() -> None:
    fc.check_legacy_layout("prod", factory(legacy=("stk-useast2-oecalc-auth-dev",)))


def test_legacy_unreadable_fails_closed() -> None:
    class Denied(FakeCfn):
        def describe_stacks(self, StackName: str) -> dict[str, object]:
            raise client_error("AccessDenied")

    clients = factory()
    clients.clients[("cloudformation", "us-east-2")] = Denied("us-east-2", [])
    with pytest.raises(fc.FrontCheckError, match="AccessDenied"):
        fc.check_legacy_layout("dev", clients)


# (c) permissions boundary ----------------------------------------------------------------------
def test_boundary_present_builds_arn_from_verified_account() -> None:
    clients = factory()
    fc.check_boundary(clients, ACCOUNT, BOUNDARY)
    assert clients.clients[("iam", "*")].requested == [BOUNDARY_ARN]


def test_boundary_missing_is_owner_action() -> None:
    with pytest.raises(fc.FrontCheckError, match="owner action: account baseline"):
        fc.check_boundary(factory(policies=set()), ACCOUNT, BOUNDARY)


def test_boundary_other_error_fails() -> None:
    clients = factory()
    clients.clients[("iam", "*")] = FakeIam(error=client_error("AccessDenied"))
    with pytest.raises(fc.FrontCheckError, match="AccessDenied"):
        fc.check_boundary(clients, ACCOUNT, BOUNDARY)


# (d) artifacts bucket --------------------------------------------------------------------------
def test_bucket_passes_and_returns_name() -> None:
    assert fc.check_artifacts_bucket(factory(), ACCOUNT, BUCKET_PARAMETER) == BUCKET_NAME


def test_bucket_parameter_missing() -> None:
    with pytest.raises(fc.FrontCheckError, match="owner action: account add-ons"):
        fc.check_artifacts_bucket(factory(parameters={}), ACCOUNT, BUCKET_PARAMETER)


@pytest.mark.parametrize(
    ("bucket", "text"),
    [
        (FakeBucket(owner="999999999999"), "owner"),
        (FakeBucket(ACCOUNT, missing=True), "head-bucket"),
        (FakeBucket(ACCOUNT, region="us-west-2"), "Region"),
        (FakeBucket(ACCOUNT, tags={"repo-name": "other"}), "repo-name"),
        (FakeBucket(ACCOUNT, tags={}), "repo-name"),
        (FakeBucket(ACCOUNT, encryption="aws:kms"), "encryption"),
        (FakeBucket(ACCOUNT, encryption=None), "encryption"),
    ],
)
def test_bucket_refused(bucket: FakeBucket, text: str) -> None:
    with pytest.raises(fc.FrontCheckError) as caught:
        fc.check_artifacts_bucket(factory(bucket=bucket), ACCOUNT, BUCKET_PARAMETER)
    assert text in str(caught.value)
    assert "owner action: account add-ons (deployer StackSet sam-artifacts)" in str(caught.value)
    assert BUCKET_NAME not in str(caught.value)


def test_head_bucket_is_called_first_with_expected_owner() -> None:
    bucket = FakeBucket(ACCOUNT, tags={"repo-name": "other"})
    with pytest.raises(fc.FrontCheckError):
        fc.check_artifacts_bucket(factory(bucket=bucket), ACCOUNT, BUCKET_PARAMETER)
    assert bucket.calls[0] == "head_bucket"


# (e) web ACL -----------------------------------------------------------------------------------
def test_web_acl_exact_match_passes() -> None:
    fc.check_web_acl(WAF.format(account=ACCOUNT), ACCOUNT)


@pytest.mark.parametrize(
    "arn",
    [
        "",
        WAF.format(account="999999999999"),
        WAF.format(account=ACCOUNT).replace("us-east-1", "us-east-2"),
        WAF.format(account=ACCOUNT).replace("global", "regional"),
        WAF.format(account=ACCOUNT) + "/extra",
        WAF.format(account=ACCOUNT).replace("web-acl/01234567", "web-acl/id"),
    ],
)
def test_web_acl_refused_without_echoing_the_value(arn: str) -> None:
    with pytest.raises(fc.FrontCheckError) as caught:
        fc.check_web_acl(arn, ACCOUNT)
    assert "WAF_WEB_ACL_ARN" in str(caught.value)
    assert "arn:aws" not in str(caught.value)


# the whole run ---------------------------------------------------------------------------------
def run(
    argv: list[str], clients: FakeFactory, params: Path, environ: dict[str, str] | None = None
) -> int:
    return fc.main([*argv, "--parameters-dir", str(params)], clients, environ or {})


def test_run_passes_for_cert_workflow(params: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["--env", "dev"], factory(), params) == 0
    out = capsys.readouterr().out
    assert "domain: ok" in out
    assert "bucket" not in out


def test_run_deploy_prod_checks_bucket_and_web_acl(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path / "p"
    directory.mkdir()
    config = {
        "Parameters": {"DomainName": "web.example.test", "PermissionsBoundaryName": BOUNDARY},
        "Tags": {},
    }
    (directory / "prod-us-east-2.json").write_text(json.dumps(config), encoding="utf-8")
    environ = {"WAF_WEB_ACL_ARN": WAF.format(account=ACCOUNT)}
    args = ["--env", "prod", "--bucket", "--web-acl"]
    assert run(args, factory(), directory, environ) == 0
    out = capsys.readouterr().out
    assert ACCOUNT not in out
    assert "arn:aws" not in out


def test_run_reports_every_failure_and_no_account_or_arn(
    params: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clients = factory(
        legacy=("stk-useast2-oecalc-auth-dev",),
        policies=set(),
        bucket=FakeBucket(owner="999999999999"),
    )
    environ = {"WAF_WEB_ACL_ARN": WAF.format(account="999999999999")}
    assert run(["--env", "dev", "--bucket", "--web-acl"], clients, params, environ) == 1
    out = capsys.readouterr()
    text = out.out + out.err
    assert text.count("::error::") == 4
    for secret in (ACCOUNT, "999999999999", "arn:aws", BUCKET_NAME):
        assert secret not in text


def test_run_web_acl_variable_missing(params: Path) -> None:
    assert run(["--env", "dev", "--web-acl"], factory(), params, {}) == 1


def test_run_aws_error_is_reported_not_raised(params: Path) -> None:
    clients = factory()
    clients.clients[("sts", "*")] = type(
        "Broken",
        (),
        {"get_caller_identity": lambda self: (_ for _ in ()).throw(client_error("ExpiredToken"))},
    )()
    assert run(["--env", "dev"], clients, params) == 1


def test_messages_never_contain_account_ids() -> None:
    assert fc.safe(f"x {ACCOUNT} y arn:aws:iam::{ACCOUNT}:policy/p z") == "x ************ y *** z"


def test_botocore_error_in_the_bucket_check_is_a_failure_without_the_name() -> None:
    from botocore.exceptions import EndpointConnectionError

    class Unreachable(FakeBucket):
        def head_bucket(
            self, Bucket: str, ExpectedBucketOwner: str | None = None
        ) -> dict[str, object]:
            raise EndpointConnectionError(
                endpoint_url=f"https://{Bucket}.s3.us-east-2.amazonaws.com"
            )

    with pytest.raises(fc.FrontCheckError) as caught:
        fc.check_artifacts_bucket(factory(bucket=Unreachable(ACCOUNT)), ACCOUNT, BUCKET_PARAMETER)
    assert BUCKET_NAME not in str(caught.value)
    assert "EndpointConnectionError" in str(caught.value)


def test_botocore_error_reading_the_parameter_is_a_failure() -> None:
    from botocore.exceptions import EndpointConnectionError

    class Broken:
        def get_parameter(self, Name: str) -> None:
            raise EndpointConnectionError(endpoint_url="https://ssm.example")

    clients = factory()
    clients.clients[("ssm", "*")] = Broken()
    with pytest.raises(fc.FrontCheckError, match="owner action: account add-ons"):
        fc.check_artifacts_bucket(clients, ACCOUNT, BUCKET_PARAMETER)


def test_the_name_is_handed_to_the_callback_before_the_bucket_is_checked() -> None:
    seen: list[str] = []
    bucket = FakeBucket(owner="999999999999")
    with pytest.raises(fc.FrontCheckError):
        fc.check_artifacts_bucket(
            factory(bucket=bucket), ACCOUNT, BUCKET_PARAMETER, on_name=seen.append
        )
    assert seen == [BUCKET_NAME]
    assert bucket.calls == ["head_bucket"]


@pytest.mark.parametrize(
    "legacy", [None, {}, {"dev": []}, {"prod": [{"stack": "x", "region": "us-east-2"}]}]
)
def test_missing_legacy_list_fails_instead_of_passing(tmp_path: Path, legacy: object) -> None:
    data: dict[str, object] = {"environments": {"dev": []}}
    if legacy is not None:
        data["legacyStacks"] = legacy
    stacks = tmp_path / "stacks.json"
    stacks.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(fc.FrontCheckError, match="legacyStacks"):
        fc.check_legacy_layout("dev", factory(), stacks)
