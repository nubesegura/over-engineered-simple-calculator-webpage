"""Tests of scripts/iac_owner_guard.py with fake boto3 clients (no AWS access, no files written)."""

from __future__ import annotations

import io
import json
import tempfile
from typing import Any

import pytest
from botocore.exceptions import ProfileNotFound
from fakes import FakeFactory, FakeParameterStore, client_error

import iac_owner_guard as guard

ACCOUNT = "111122223333"
STATE_WITH_RESOURCES = json.dumps(
    {
        "version": 4,
        "resources": [
            {"mode": "data", "type": "aws_region", "instances": [{}]},
            {
                "mode": "managed",
                "type": "aws_x",
                "instances": [{"attributes": {"s": "SECRET-VALUE"}}],
            },
        ],
    }
)
STATE_EMPTY = json.dumps({"version": 4, "resources": []})
ROOT_STACK = "stk-useast2-oecalc-web-dev"
CERT_STACK = "stk-useast1-oecalc-web-cert-dev"
LEGACY_STACK = "stk-useast2-oecalc-auth-dev"
STATE_PARAMETER = "/addons/org/tfstate/bucket-name"
STATE_BUCKET = f"bckt-addons-tfstate-org-{ACCOUNT}-us-east-2-an"


class FakeCfn:
    def __init__(
        self, stacks: dict[str, str], error: str | None = None, malformed: bool = False
    ) -> None:
        self.stacks = stacks
        self.error = error
        self.malformed = malformed

    def describe_stacks(self, StackName: str) -> dict[str, Any]:
        if self.error:
            raise client_error(self.error)
        if self.malformed:
            return {"Stacks": [{"Name": StackName}]}
        if StackName not in self.stacks:
            raise client_error("ValidationError", f"Stack with id {StackName} does not exist")
        return {"Stacks": [{"StackName": StackName, "StackStatus": self.stacks[StackName]}]}


class FakeS3:
    def __init__(self, states: dict[str, str] | None = None, error: str | None = None) -> None:
        self.states = states or {}
        self.error = error
        self.buckets: list[str] = []
        self.keys: list[str] = []

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        self.buckets.append(Bucket)
        self.keys.append(Key)
        if self.error:
            raise client_error(self.error)
        for unit, body in self.states.items():
            if f"/{unit}/" in Key:
                return {"Body": io.BytesIO(body.encode())}
        raise client_error("NoSuchKey")


def factory(
    stacks: dict[str, str] | None = None,
    states: dict[str, str] | None = None,
    cfn_error: str | None = None,
    s3_error: str | None = None,
    parameters: dict[str, str] | None = None,
    malformed: bool = False,
) -> FakeFactory:
    return FakeFactory(
        {
            ("cloudformation", "*"): FakeCfn(stacks or {}, cfn_error, malformed),
            ("ssm", "*"): FakeParameterStore(
                {STATE_PARAMETER: STATE_BUCKET} if parameters is None else parameters
            ),
            ("s3", "*"): FakeS3(states, s3_error),
        }
    )


def run(argv: list[str], fake: FakeFactory, environ: dict[str, str] | None = None) -> int:
    return guard.main(argv, client_factory=fake, environ=environ or {})


@pytest.mark.parametrize(
    ("tool", "owner", "expected"),
    [
        ("terraform", "none", 0),
        ("cloudformation", "none", 0),
        ("terraform", "terraform", 0),
        ("cloudformation", "cloudformation", 0),
        ("terraform", "cloudformation", 2),
        ("cloudformation", "terraform", 2),
    ],
)
def test_tool_and_ownership_matrix(tool: str, owner: str, expected: int) -> None:
    stacks = {ROOT_STACK: "CREATE_COMPLETE"} if owner == "cloudformation" else {}
    states = {"edge/auth": STATE_WITH_RESOURCES} if owner == "terraform" else {}
    assert run(["check", "--env", "dev", "--tool", tool], factory(stacks, states)) == expected


def test_both_owners_is_inconsistent() -> None:
    fake = factory({ROOT_STACK: "CREATE_COMPLETE"}, {"edge/auth": STATE_WITH_RESOURCES})
    assert run(["check", "--env", "dev", "--tool", "cloudformation"], fake) == 3
    assert run(["detect", "--env", "dev"], fake) == 3


@pytest.mark.parametrize("value", [None, "", "  "])
def test_unset_tool_resolves_to_cloudformation(value: str | None) -> None:
    environ = {} if value is None else {"IAC_TOOL": value}
    terraform_owned = factory(states={"edge/auth-bff": STATE_WITH_RESOURCES})
    assert run(["check", "--env", "dev"], terraform_owned, environ) == 2
    assert run(["check", "--env", "dev"], factory(), environ) == 0


def test_tool_from_environment_variable() -> None:
    fake = factory({ROOT_STACK: "CREATE_COMPLETE"})
    assert run(["check", "--env", "dev"], fake, {"IAC_TOOL": "terraform"}) == 2


def test_bogus_tool_exits_with_clear_message(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(["check", "--env", "dev", "--tool", "bogus"], factory()) == 4
    assert "IAC_TOOL" in capsys.readouterr().out


def test_argument_errors_exit_4() -> None:
    assert run(["check", "--env", "staging"], factory()) == 4
    assert run([], factory()) == 4


def test_stacks_are_read_in_both_regions() -> None:
    fake = factory()
    run(["check", "--env", "prod", "--tool", "cloudformation"], fake)
    regions = {region for service, region in fake.requested if service == "cloudformation"}
    assert regions == {"us-east-1", "us-east-2"}


@pytest.mark.parametrize(
    "status", ["ROLLBACK_COMPLETE", "REVIEW_IN_PROGRESS", "DELETE_FAILED", "UPDATE_COMPLETE"]
)
def test_any_status_but_delete_complete_counts_as_present(status: str) -> None:
    fake = factory({CERT_STACK: status})
    assert run(["check", "--env", "dev", "--tool", "terraform"], fake) == 2


def test_delete_complete_counts_as_none() -> None:
    fake = factory({CERT_STACK: "DELETE_COMPLETE"})
    assert run(["check", "--env", "dev", "--tool", "terraform"], fake) == 0


def test_empty_state_counts_as_none() -> None:
    fake = factory(states={"edge/auth": STATE_EMPTY})
    assert run(["check", "--env", "dev", "--tool", "cloudformation"], fake) == 0


@pytest.mark.parametrize("code", ["NoSuchBucket", "NoSuchKey"])
def test_missing_state_object_or_bucket_counts_as_none(code: str) -> None:
    assert run(["detect", "--env", "dev"], factory(s3_error=code)) == 0


@pytest.mark.parametrize(
    "fake",
    [
        factory(cfn_error="AccessDenied"),
        factory(cfn_error="Throttling"),
        factory(malformed=True),
        factory(s3_error="AccessDenied"),
        factory(s3_error="SlowDown"),
        factory(parameters={}),
        factory(parameters={STATE_PARAMETER: ""}),
        factory(states={"edge/auth": "not json"}),
        factory(states={"edge/auth": json.dumps({"version": 4})}),
        factory(states={"edge/auth": json.dumps({"resources": "x"})}),
    ],
)
def test_unreadable_answers_fail_closed(fake: FakeFactory) -> None:
    assert run(["check", "--env", "dev", "--tool", "cloudformation"], fake) == 4
    assert run(["detect", "--env", "dev"], fake) == 4


def test_oversized_state_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "MAX_STATE_BYTES", 10)
    fake = factory(states={"edge/auth": STATE_WITH_RESOURCES})
    assert run(["check", "--env", "dev", "--tool", "terraform"], fake) == 4


@pytest.mark.parametrize(
    ("stacks", "states", "owner"),
    [
        ({}, {}, "none"),
        ({ROOT_STACK: "CREATE_COMPLETE"}, {}, "cloudformation"),
        ({CERT_STACK: "CREATE_COMPLETE"}, {}, "cloudformation"),
        ({}, {"edge/frontend": STATE_WITH_RESOURCES}, "terraform"),
        ({}, {"edge/cert": STATE_WITH_RESOURCES}, "terraform"),
    ],
)
def test_detect_prints_owner(
    stacks: dict[str, str],
    states: dict[str, str],
    owner: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(["detect", "--env", "dev"], factory(stacks, states)) == 0
    assert f"owner={owner}" in capsys.readouterr().out.splitlines()


def test_nothing_sensitive_is_printed(capsys: pytest.CaptureFixture[str]) -> None:
    fake = factory(states={"edge/auth": STATE_WITH_RESOURCES})
    run(["check", "--env", "dev", "--tool", "cloudformation"], fake)
    captured = capsys.readouterr()
    assert "SECRET-VALUE" not in captured.out + captured.err
    visible = [
        line
        for line in (captured.out + captured.err).splitlines()
        if not line.startswith("::add-mask::")
    ]
    assert ACCOUNT not in "\n".join(visible)


def test_no_temporary_file_is_created(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the guard must not create temporary files")

    for name in ("TemporaryDirectory", "NamedTemporaryFile", "mkstemp", "mkdtemp", "TemporaryFile"):
        monkeypatch.setattr(tempfile, name, forbidden)
    fake = factory(states={"edge/auth": STATE_WITH_RESOURCES})
    assert run(["check", "--env", "dev", "--tool", "terraform"], fake) == 0


@pytest.mark.parametrize("command", ["check", "detect"])
def test_unknown_profile_exits_4(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_profile(profile: str | None) -> Any:
        raise ProfileNotFound(profile=profile)

    monkeypatch.setattr(guard, "make_client_factory", no_profile)
    assert (
        guard.main(
            [command, "--env", "dev", "--profile", "nope"], environ={"IAC_TOOL": "terraform"}
        )
        == 4
    )
    assert "::error::" in capsys.readouterr().out


# -- spec 010: stack names, SSM bucket, legacy layout ------------------------------------------
@pytest.mark.parametrize("stack", [ROOT_STACK, CERT_STACK])
def test_the_root_stack_or_the_certificate_stack_alone_makes_cloudformation_the_owner(
    stack: str,
) -> None:
    fake = factory({stack: "CREATE_COMPLETE"})
    assert run(["check", "--env", "dev", "--tool", "terraform"], fake) == 2
    assert run(["check", "--env", "dev", "--tool", "cloudformation"], fake) == 0


def test_the_state_bucket_comes_from_ssm_and_the_four_unit_keys_are_read() -> None:
    fake = factory()
    run(["check", "--env", "dev", "--tool", "terraform"], fake)
    s3 = fake.clients[("s3", "*")]
    assert set(s3.buckets) == {STATE_BUCKET}
    assert [k.split("/")[2] + "/" + k.split("/")[3] for k in s3.keys] == [
        "edge/auth",
        "edge/auth-bff",
        "edge/cert",
        "edge/frontend",
    ]
    assert ("ssm", "us-east-2") in fake.requested
    assert all(service != "sts" for service, _ in fake.requested)


def test_the_state_bucket_is_masked_first_and_never_printed_otherwise(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(["check", "--env", "dev", "--tool", "terraform"], factory())
    out = capsys.readouterr().out
    assert out.splitlines()[0] == f"::add-mask::{STATE_BUCKET}"
    assert STATE_BUCKET not in "\n".join(out.splitlines()[1:])


def test_detect_masks_the_bucket_on_stderr_and_keeps_stdout_for_the_owner(
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(["detect", "--env", "dev"], factory())
    captured = capsys.readouterr()
    assert captured.out.splitlines() == ["owner=none"]
    assert f"::add-mask::{STATE_BUCKET}" in captured.err.splitlines()
    assert STATE_BUCKET not in captured.out


def test_a_missing_ssm_parameter_fails_closed_and_names_the_parameter(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(["check", "--env", "dev", "--tool", "cloudformation"], factory(parameters={})) == 4
    out = capsys.readouterr().out
    assert STATE_PARAMETER in out
    assert "the account tfstate add-on is missing: owner action" in out


def test_another_ssm_error_does_not_claim_the_add_on_is_missing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Denied:
        def get_parameter(self, Name: str) -> dict[str, Any]:
            raise client_error("AccessDenied")

    fake = factory()
    fake.clients[("ssm", "*")] = Denied()
    assert run(["check", "--env", "dev", "--tool", "cloudformation"], fake) == 4
    out = capsys.readouterr().out
    assert "AccessDenied" in out and "add-on is missing" not in out


def test_legacy_stacks_are_reported_separately_and_own_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = factory(
        {LEGACY_STACK: "CREATE_COMPLETE", "stk-useast1-oecalc-cert-dev": "UPDATE_COMPLETE"}
    )
    assert run(["check", "--env", "dev", "--tool", "terraform"], fake) == 0
    out = capsys.readouterr().out
    assert "CloudFormation stacks present in dev: 0" in out
    assert "Old-layout stacks present in dev (not an owner): 2" in out
    assert f"  {LEGACY_STACK} (CREATE_COMPLETE)" in out
    assert run(["detect", "--env", "dev"], fake) == 0
    assert "owner=none" in capsys.readouterr().out


def test_an_unreadable_legacy_stack_fails_closed() -> None:
    class Denied(FakeCfn):
        def describe_stacks(self, StackName: str) -> dict[str, Any]:
            if StackName == LEGACY_STACK:
                raise client_error("AccessDenied")
            return super().describe_stacks(StackName)

    fake = factory()
    fake.clients[("cloudformation", "*")] = Denied({})
    assert run(["check", "--env", "dev", "--tool", "cloudformation"], fake) == 4
