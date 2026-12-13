"""Tests of scripts/cert_stack.py with a fake clock, fake DNS and fake clients (no AWS access)."""

from __future__ import annotations

import json
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeCfn, FakeFactory, client_error

import cert_stack
from iac_common import REPO_ROOT

START = 1_700_000_000.0
DOMAIN = "web.example.test"
TOKEN = "a1b2c3d4" * 4
RECORD_NAME = f"_{TOKEN}.{DOMAIN}"
RECORD_VALUE = "_fedcba9876543210fedcba9876543210.abcdefghij.acm-validations.aws"
ARN1 = "arn:aws:acm:us-east-1:000000000000:certificate/c1"
ARN2 = "arn:aws:acm:us-east-1:000000000000:certificate/c2"
LOCATE_WAIT = (cert_stack.LOCATE_ATTEMPTS - 1) * cert_stack.LOCATE_POLL_SECONDS
STACK = {"dev": "stk-useast1-oecalc-web-cert-dev", "prod": "stk-useast1-oecalc-web-cert-prod"}


class TimedClock:
    """Wall clock whose sleeps advance time and fire the scheduled events."""

    def __init__(self, log: list[tuple[str, ...]]) -> None:
        self.now_value = START
        self.log = log
        self.events: list[tuple[float, Callable[[], None]]] = []

    def now(self) -> float:
        return self.now_value

    def sleep(self, seconds: float) -> None:
        self.log.append(("sleep", str(int(seconds))))
        self.now_value += seconds
        due = [e for e in self.events if e[0] <= self.now_value]
        self.events = [e for e in self.events if e[0] > self.now_value]
        for _, action in due:
            action()

    def at(self, seconds_after_start: float, action: Callable[[], None]) -> None:
        self.events.append((START + seconds_after_start, action))

    @property
    def elapsed(self) -> float:
        return self.now_value - START


class CertCfn(FakeCfn):
    """FakeCfn of us-east-1 that records the rollback switches and starts the certificate."""

    def __init__(self, world: World) -> None:
        super().__init__("us-east-1", world.log)
        self.world = world
        self.executions: list[dict[str, Any]] = []

    def execute_change_set(
        self, ChangeSetName: str, StackName: str | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        stack_name, _ = self.resolve(StackName, ChangeSetName)
        created = self.stacks[stack_name]["status"] == "REVIEW_IN_PROGRESS"
        self.log.append(("execute_change_set", stack_name))
        self.executions.append(kwargs)
        self.world.on_execute(created)
        return {}

    def set_stack_policy(self, StackName: str, StackPolicyBody: str) -> dict[str, Any]:
        super().set_stack_policy(StackName, "{}" if self.world.tamper_policy else StackPolicyBody)
        return {}

    def update_termination_protection(
        self, StackName: str, EnableTerminationProtection: bool
    ) -> dict[str, Any]:
        if self.world.ignore_protection:
            self.log.append(("termination_protection", StackName, "True"))
            return {}
        return super().update_termination_protection(StackName, EnableTerminationProtection)

    def describe_change_set(
        self, ChangeSetName: str, StackName: str | None = None, **kwargs: str
    ) -> dict[str, Any]:
        return super().describe_change_set(ChangeSetName, StackName, **kwargs)


class FakeAcm:
    def __init__(self, world: World) -> None:
        self.world = world
        self.certificates: dict[str, dict[str, Any]] = {}
        self.tags: dict[str, dict[str, str]] = {}
        self.record_missing_polls = 0

    def describe_certificate(self, CertificateArn: str) -> dict[str, Any]:
        if CertificateArn not in self.certificates:
            raise client_error("ResourceNotFoundException", "gone", "DescribeCertificate")
        cert = self.certificates[CertificateArn]
        options: list[dict[str, Any]] = [{"DomainName": DOMAIN}]
        if self.record_missing_polls > 0:
            self.record_missing_polls -= 1
        else:
            options[0]["ResourceRecord"] = {
                "Name": f"{RECORD_NAME}.",
                "Type": "CNAME",
                "Value": f"{RECORD_VALUE}.",
            }
        return {
            "Certificate": {
                **cert,
                "CertificateArn": CertificateArn,
                "DomainValidationOptions": options,
            }
        }

    def list_certificates(self, **kwargs: Any) -> dict[str, Any]:
        return {"CertificateSummaryList": [{"CertificateArn": a} for a in self.certificates]}

    def list_tags_for_certificate(self, CertificateArn: str) -> dict[str, Any]:
        tags = self.tags.get(CertificateArn, {})
        return {"Tags": [{"Key": k, "Value": v} for k, v in tags.items()]}


class World:
    """One us-east-1 account: the certificate stack, ACM, DNS, the clock and the call log."""

    def __init__(self, env: str = "dev", params: Path | None = None) -> None:
        self.env = env
        self.log: list[tuple[str, ...]] = []
        self.clock = TimedClock(self.log)
        self.cfn = CertCfn(self)
        self.acm = FakeAcm(self)
        self.factory = FakeFactory(
            {("cloudformation", "us-east-1"): self.cfn, ("acm", "us-east-1"): self.acm}
        )
        self.dns_ready = False
        self.publish_rc = 0
        self.published: list[list[str]] = []
        self.replace_on_update = False
        self.delayed_replacement = 0
        self.tamper_policy = False
        self.ignore_protection = False
        self.params = params
        self.environ = {
            "CREDENTIALS_ISSUED_AT": str(int(START)),
            "SUPPORT_EMAIL": "alerts@example.test",
            "GITHUB_RUN_ID": "7",
            "GITHUB_RUN_ATTEMPT": "1",
        }

    @property
    def stack(self) -> str:
        return STACK[self.env]

    def stack_in(self, status: str, with_certificate: bool = True) -> None:
        self.cfn.add_stack(self.stack, status)
        if with_certificate:
            self.new_certificate(ARN1)

    def new_certificate(self, arn: str, status: str = "PENDING_VALIDATION") -> None:
        self.acm.certificates[arn] = {"DomainName": DOMAIN, "Status": status}
        resources = self.cfn.stacks[self.stack]["resources"]
        resources[:] = [r for r in resources if r["LogicalResourceId"] != "Certificate"]
        resources.append(
            {
                "LogicalResourceId": "Certificate",
                "PhysicalResourceId": arn,
                "ResourceStatus": "CREATE_IN_PROGRESS",
            }
        )

    def on_execute(self, created: bool) -> None:
        if created:
            self.cfn.stacks[self.stack]["status"] = "CREATE_IN_PROGRESS"
            self.new_certificate(ARN1)
        elif self.delayed_replacement:
            self.clock.at(self.clock.elapsed + self.delayed_replacement, self.replace_now)
        elif self.replace_on_update:
            self.cfn.stacks[self.stack]["status"] = "UPDATE_IN_PROGRESS"
            self.new_certificate(ARN2)
        else:
            self.cfn.stacks[self.stack]["status"] = "UPDATE_COMPLETE"

    def replace_now(self) -> None:
        """CloudFormation starts the update a little after the execute: the old certificate goes."""
        self.cfn.stacks[self.stack]["status"] = "UPDATE_IN_PROGRESS"
        self.acm.certificates.pop(ARN1, None)
        self.new_certificate(ARN2)

    def set_stack(self, status: str) -> Callable[[], None]:
        return lambda: self.cfn.stacks[self.stack].update(status=status)

    def issue(self, arn: str = ARN1) -> Callable[[], None]:
        return lambda: self.acm.certificates[arn].update(Status="ISSUED")

    def resolver(self, name: str) -> list[str]:
        self.log.append(("resolve", name))
        return [RECORD_VALUE] if self.dns_ready else []

    def publisher(self, argv: list[str]) -> int:
        self.log.append(("publish", argv[argv.index("--kind") + 1]))
        self.published.append(argv)
        return self.publish_rc

    def calls(self, name: str) -> list[tuple[str, ...]]:
        return [c for c in self.log if c[0] == name]

    def run(self, *extra: str, environ: dict[str, str] | None = None) -> int:
        args = ["run", "--env", self.env, *extra]
        if self.params:
            args += ["--parameters-dir", str(self.params)]
        return cert_stack.main(
            args,
            self.factory,
            environ=self.environ if environ is None else environ,
            clock=self.clock,
            resolver=self.resolver,
            publisher=self.publisher,
        )


@pytest.fixture
def params(tmp_path: Path) -> Path:
    directory = tmp_path / "parameters"
    directory.mkdir()
    for env in ("dev", "prod"):
        config = {
            "Parameters": {
                "EnvType": env,
                "Context": "oecalc",
                "RegionCode": "useast2",
                "DomainName": DOMAIN,
            },
            "Tags": {
                "team-owner": "t",
                "project-name": "p",
                "app-name": "a",
                "repo-name": "r",
                "env-type": env,
            },
        }
        (directory / f"{env}-us-east-2.json").write_text(json.dumps(config), encoding="utf-8")
    return directory


@pytest.fixture
def world(params: Path) -> World:
    return World("dev", params)


# first run ----------------------------------------------------------------------------------
def test_first_run_is_red_after_two_minutes_with_the_record(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run() == 1
    assert world.clock.elapsed == 120
    err = capsys.readouterr().err
    for text in (DOMAIN, RECORD_NAME, "CNAME", RECORD_VALUE):
        assert text in err
    assert "apply the DNS repository, then run Certificate DEV again" in err


def test_create_uses_do_nothing_and_stack_tags(world: World) -> None:
    world.run()
    created = world.cfn.created[0]
    assert created["ChangeSetType"] == "CREATE"
    assert created["OnStackFailure"] == "DO_NOTHING"
    assert {t["Key"] for t in created["Tags"]} == {
        "team-owner",
        "project-name",
        "app-name",
        "repo-name",
        "env-type",
    }
    assert "Route53" not in created["TemplateBody"]
    names = {p["ParameterKey"] for p in created["Parameters"]}
    assert names == {"EnvType", "Context", "DomainName", "AlertEmail"}


def test_validation_is_published_before_the_first_wait(world: World) -> None:
    world.run()
    kinds = [c[0] for c in world.log]
    assert kinds.index("publish") < kinds.index("sleep")
    assert kinds.index("execute_change_set") < kinds.index("publish")
    argv = world.published[0]
    assert argv[argv.index("--validation-name") + 1] == RECORD_NAME
    assert argv[argv.index("--kind") + 1] == "validation"


def test_publish_failure_stops_before_any_wait(world: World) -> None:
    world.publish_rc = 1
    assert world.run() == 1
    assert world.calls("sleep") == []


def test_summary_and_artifact_paths_reach_the_publisher(world: World) -> None:
    world.run("--summary", "s.md", "--artifact", "a.json")
    argv = world.published[0]
    assert argv[argv.index("--summary") + 1] == "s.md"
    assert argv[argv.index("--artifact") + 1] == "a.json"


# second and third run -----------------------------------------------------------------------
def test_second_run_is_red_at_the_deadline_when_acm_stays_pending(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.dns_ready = True
    assert world.run() == 1
    assert world.cfn.created == []
    assert 45 * 60 <= world.clock.elapsed <= 45 * 60 + cert_stack.POLL_SECONDS
    assert "PENDING_VALIDATION" in capsys.readouterr().err


def test_deadline_follows_the_credential_issue_time(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.dns_ready = True
    world.environ["CERT_WAIT_MINUTES"] = "50"
    world.environ["CREDENTIALS_ISSUED_AT"] = str(int(START) - 1000)
    assert world.run() == 1
    assert 3600 - 300 - 1000 <= world.clock.elapsed <= 3600 - 300 - 1000 + cert_stack.POLL_SECONDS


def test_third_run_is_green_without_replacement_or_cleanup(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.dns_ready = True
    world.clock.at(60, world.issue())
    world.clock.at(90, world.set_stack("CREATE_COMPLETE"))
    assert world.run() == 0
    assert "Certificate DEV is issued: run Deploy DEV" in capsys.readouterr().out
    for forbidden in (
        "create_change_set",
        "delete_stack",
        "delete_change_set",
        "termination_protection",
    ):
        assert world.calls(forbidden) == []


def test_issued_certificate_with_complete_stack_needs_no_wait(world: World) -> None:
    world.stack_in("CREATE_COMPLETE")
    world.acm.certificates[ARN1]["Status"] = "ISSUED"
    assert world.run() == 0
    assert world.calls("sleep") == []
    assert world.calls("resolve") == []


def test_dns_resolving_to_another_value_counts_as_not_applied(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.resolver = lambda name: ["_other.acm-validations.aws"]  # type: ignore[method-assign]
    assert world.run() == 1
    assert world.clock.elapsed == 120


def test_certificate_issued_during_the_two_minutes_is_green(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.clock.at(100, world.issue())
    world.clock.at(100, world.set_stack("CREATE_COMPLETE"))
    assert world.run() == 0


def test_terminal_acm_status_is_red_at_once(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.dns_ready = True
    world.acm.certificates[ARN1]["Status"] = "VALIDATION_TIMED_OUT"
    assert world.run() == 1
    assert world.clock.elapsed < 60
    assert "VALIDATION_TIMED_OUT" in capsys.readouterr().err


# CREATE_FAILED while waiting ----------------------------------------------------------------
def test_create_failed_during_the_wait_switches_to_update_and_keeps_waiting(
    world: World,
) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.dns_ready = True
    world.replace_on_update = True
    world.clock.at(300, world.set_stack("CREATE_FAILED"))
    world.clock.at(600, world.issue(ARN2))
    world.clock.at(660, world.set_stack("UPDATE_COMPLETE"))
    assert world.run() == 0
    assert world.cfn.created[0]["ChangeSetType"] == "UPDATE"
    assert world.cfn.executions == [{"DisableRollback": True}]
    assert len(world.calls("publish")) == 2
    assert world.clock.elapsed < 45 * 60


def test_only_one_switch_is_made(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.dns_ready = True
    world.replace_on_update = True
    world.clock.at(300, world.set_stack("CREATE_FAILED"))
    world.clock.at(400, world.set_stack("CREATE_FAILED"))
    assert world.run() == 1
    assert len(world.cfn.created) == 1


# stack states -------------------------------------------------------------------------------
def test_update_of_a_complete_stack_runs_with_disable_rollback(world: World) -> None:
    world.stack_in("UPDATE_COMPLETE")
    world.acm.certificates[ARN1]["Status"] = "ISSUED"
    assert world.run() == 0
    assert world.cfn.created[0]["ChangeSetType"] == "UPDATE"
    assert "OnStackFailure" not in world.cfn.created[0]
    assert world.cfn.executions == [{"DisableRollback": True}]


def test_update_without_changes_executes_nothing(world: World) -> None:
    world.stack_in("UPDATE_COMPLETE")
    world.acm.certificates[ARN1]["Status"] = "ISSUED"
    world.cfn.no_changes.add(world.stack)
    assert world.run() == 0
    assert world.cfn.executions == []
    assert world.calls("delete_change_set") != []


def test_rollback_complete_dev_is_deleted_and_created_again(world: World) -> None:
    world.cfn.add_stack(world.stack, "ROLLBACK_COMPLETE")
    world.run()
    names = [c[0] for c in world.log]
    assert names.index("delete_stack") < names.index("create_change_set")
    assert world.cfn.created[0]["ChangeSetType"] == "CREATE"


def test_rollback_complete_prod_stops_red(params: Path) -> None:
    prod = World("prod", params)
    prod.cfn.add_stack(prod.stack, "ROLLBACK_COMPLETE")
    assert prod.run() == 1
    assert prod.calls("delete_stack") == []
    assert prod.cfn.created == []


@pytest.mark.parametrize(
    "status", ["DELETE_IN_PROGRESS", "UPDATE_ROLLBACK_FAILED", "DELETE_FAILED"]
)
def test_unexpected_status_stops_red(world: World, status: str) -> None:
    world.cfn.add_stack(world.stack, status)
    assert world.run() == 1
    assert world.cfn.created == []


def test_review_in_progress_is_created(world: World) -> None:
    world.cfn.add_stack(world.stack, "REVIEW_IN_PROGRESS")
    world.run()
    assert world.cfn.created[0]["ChangeSetType"] == "CREATE"


# guard ----------------------------------------------------------------------------------------
def certificate_change(action: str, replacement: str | None) -> list[dict[str, Any]]:
    detail: dict[str, Any] = {
        "Action": action,
        "LogicalResourceId": "Certificate",
        "ResourceType": "AWS::CertificateManager::Certificate",
    }
    if replacement is not None:
        detail["Replacement"] = replacement
    return [{"Type": "Resource", "ResourceChange": detail}]


@pytest.mark.parametrize(
    "changes",
    [
        certificate_change("Remove", None),
        certificate_change("Modify", "True"),
        certificate_change("Modify", "Conditional"),
        certificate_change("Modify", None),
    ],
)
def test_guard_refuses_removal_or_replacement_of_the_certificate(
    world: World, changes: list[dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    world.stack_in("UPDATE_COMPLETE")
    world.cfn.scripted_changes[world.stack] = changes
    assert world.run() == 1
    assert world.cfn.executions == []
    assert world.calls("delete_change_set") != []
    assert "Certificate" in capsys.readouterr().err


def test_guard_allows_modify_without_replacement(world: World) -> None:
    world.stack_in("UPDATE_COMPLETE")
    world.acm.certificates[ARN1]["Status"] = "ISSUED"
    world.cfn.scripted_changes[world.stack] = certificate_change("Modify", "False")
    assert world.run() == 0


def test_change_set_wait_is_bounded(world: World) -> None:
    world.stack_in("UPDATE_COMPLETE")
    world.cfn.change_set_state[world.stack] = ("CREATE_PENDING", "")
    assert world.run() == 1
    assert (
        world.clock.elapsed
        <= cert_stack.CHANGE_SET_TIMEOUT_SECONDS + cert_stack.CHANGE_SET_POLL_SECONDS
    )
    assert world.cfn.executions == []


# locating the certificate ---------------------------------------------------------------------
def test_certificate_is_found_in_acm_when_the_stack_does_not_list_it(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS", with_certificate=False)
    world.acm.certificates["arn:other"] = {"DomainName": "other.example.test", "Status": "ISSUED"}
    world.acm.certificates[ARN1] = {"DomainName": DOMAIN, "Status": "PENDING_VALIDATION"}
    world.acm.tags[ARN1] = {"Name": "acm-useast1-oecalc-web-dev"}
    world.run()
    assert world.published != []


def test_certificate_not_found_is_an_error(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS", with_certificate=False)
    assert world.run() == 1
    assert world.published == []


def test_validation_record_appearing_late_is_polled(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.acm.record_missing_polls = 2
    world.run()
    assert world.published != []


def test_validation_record_never_appearing_is_an_error(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.acm.record_missing_polls = 1000
    assert world.run() == 1
    assert world.published == []


# prod hardening ---------------------------------------------------------------------------------
def test_prod_green_sets_termination_protection_and_stack_policy(params: Path) -> None:
    prod = World("prod", params)
    prod.stack_in("CREATE_IN_PROGRESS")
    prod.dns_ready = True
    prod.clock.at(30, prod.issue())
    prod.clock.at(60, prod.set_stack("CREATE_COMPLETE"))
    assert prod.run() == 0
    assert prod.calls("termination_protection") == [("termination_protection", prod.stack, "True")]
    assert prod.calls("set_stack_policy") == [("set_stack_policy", prod.stack)]
    expected = (REPO_ROOT / "templates" / "stack-policy-cert-prod.json").read_text(encoding="utf-8")
    assert json.loads(prod.cfn.policies[prod.stack]) == json.loads(expected)


def test_prod_hardening_waits_for_a_complete_stack(params: Path) -> None:
    prod = World("prod", params)
    prod.stack_in("CREATE_IN_PROGRESS")
    prod.dns_ready = True
    prod.clock.at(30, prod.issue())
    prod.run()
    assert prod.calls("termination_protection") == []


def test_dev_green_makes_no_hardening_calls(world: World) -> None:
    world.stack_in("CREATE_COMPLETE")
    world.acm.certificates[ARN1]["Status"] = "ISSUED"
    world.run()
    assert world.calls("termination_protection") == []
    assert world.calls("set_stack_policy") == []


# input checks -----------------------------------------------------------------------------------
@pytest.mark.parametrize("minutes", ["0", "51", "abc", "-3", "4.5", ""])
def test_invalid_wait_minutes_stop_before_any_aws_call(world: World, minutes: str) -> None:
    world.environ["CERT_WAIT_MINUTES"] = minutes
    assert world.run() == 1
    assert world.factory.requested == []
    assert world.published == []


@pytest.mark.parametrize("missing", ["CREDENTIALS_ISSUED_AT", "SUPPORT_EMAIL"])
def test_missing_environment_stops_before_any_aws_call(world: World, missing: str) -> None:
    del world.environ[missing]
    assert world.run() == 1
    assert world.factory.requested == []


def test_pending_certificate_arn_is_never_printed(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.run()
    captured = capsys.readouterr()
    assert ARN1 not in captured.out + captured.err
    assert "alerts@example.test" not in captured.out + captured.err


def test_aws_error_is_reported_not_raised(world: World) -> None:
    class Broken:
        def describe_stacks(self, StackName: str) -> None:
            raise client_error("AccessDenied")

    world.factory.clients[("cloudformation", "us-east-1")] = Broken()
    assert world.run() == 1


# DNS resolver -------------------------------------------------------------------------------------
def answer_packet(query_id: int, name: str, target: str, rcode: int = 0) -> bytes:
    def encode(host: str) -> bytes:
        return b"".join(bytes([len(p)]) + p.encode() for p in host.split(".")) + b"\0"

    question = encode(name) + struct.pack("!HH", 5, 1)
    header = struct.pack("!HHHHHH", query_id, 0x8180 | rcode, 1, 1, 0, 0)
    rdata = encode(target)
    answer = b"\xc0\x0c" + struct.pack("!HHIH", 5, 1, 60, len(rdata)) + rdata
    return header + question + answer


def test_query_is_a_recursive_cname_question() -> None:
    query = cert_stack.build_query("a.b.test.", 0x1234)
    assert query[:4] == b"\x12\x34\x01\x00"
    assert query.endswith(b"\x01a\x01b\x04test\x00\x00\x05\x00\x01")


def test_cname_answers_are_parsed_lowercase_without_dot() -> None:
    packet = answer_packet(7, "a.example.test", "X.Acm-Validations.aws")
    assert cert_stack.parse_cname_answers(packet, 7) == ["x.acm-validations.aws"]


@pytest.mark.parametrize(
    "packet",
    [b"", b"\x00" * 5, answer_packet(8, "a.test", "t.aws"), answer_packet(7, "a.test", "t.aws", 3)],
)
def test_wrong_id_error_code_or_garbage_gives_no_answer(packet: bytes) -> None:
    assert cert_stack.parse_cname_answers(packet, 7) == []


def test_compression_loop_does_not_hang() -> None:
    header = struct.pack("!HHHHHH", 7, 0x8180, 0, 1, 0, 0)
    loop = b"\xc0\x0c" + struct.pack("!HHIH", 5, 1, 60, 2) + b"\xc0\x0c"
    assert cert_stack.parse_cname_answers(header + loop, 7) == []


def test_resolver_tries_the_next_server_when_one_fails() -> None:
    seen: list[str] = []

    def exchange(server: str, payload: bytes, timeout: float) -> bytes:
        seen.append(server)
        if server == "first":
            raise OSError("down")
        query_id = struct.unpack("!H", payload[:2])[0]
        return answer_packet(query_id, "a.test", "t.acm-validations.aws")

    result = cert_stack.resolve_cname("a.test", exchange=exchange, servers=("first", "second"))
    assert result == ["t.acm-validations.aws"]
    assert seen == ["first", "second"]


# stale certificate after the switch ---------------------------------------------------------------
def test_wait_follows_the_new_certificate_after_the_switch(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.dns_ready = True
    world.delayed_replacement = 45

    def fail_create() -> None:
        world.cfn.stacks[world.stack]["status"] = "CREATE_FAILED"
        world.acm.certificates[ARN1]["Status"] = "VALIDATION_TIMED_OUT"

    world.clock.at(300, fail_create)
    world.clock.at(700, world.issue(ARN2))
    world.clock.at(760, world.set_stack("UPDATE_COMPLETE"))
    assert world.run() == 0
    assert world.clock.elapsed < 45 * 60
    assert len(world.calls("publish")) == 2


def test_stack_still_failed_right_after_the_execute_is_tolerated(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.dns_ready = True
    world.delayed_replacement = 60
    world.clock.at(300, world.set_stack("CREATE_FAILED"))
    world.clock.at(800, world.issue(ARN2))
    world.clock.at(830, world.set_stack("UPDATE_COMPLETE"))
    assert world.run() == 0


def test_a_stack_that_stays_failed_after_the_switch_is_red(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS")
    world.dns_ready = True
    world.delayed_replacement = 10**6
    world.clock.at(300, world.set_stack("CREATE_FAILED"))
    assert world.run() == 1
    assert world.clock.elapsed < 45 * 60


def test_refused_certificate_replacement_on_a_failed_stack_says_the_owner_decides(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.stack_in("CREATE_FAILED")
    world.cfn.scripted_changes[world.stack] = certificate_change("Modify", "True")
    assert world.run() == 1
    err = capsys.readouterr().err
    assert "CREATE_FAILED" in err
    assert "owner" in err
    assert "delete the stack by hand" in err and "confirmed alert subscription" in err
    assert "dev rehearsal fixture" in err
    assert world.cfn.executions == []
    assert world.calls("delete_change_set") != []


# decoys and hardening verification --------------------------------------------------------------
def test_acm_fallback_ignores_other_domains_and_other_names(world: World) -> None:
    world.stack_in("CREATE_IN_PROGRESS", with_certificate=False)
    world.acm.certificates["arn:decoy-domain"] = {
        "DomainName": "other.example.test",
        "Status": "ISSUED",
    }
    world.acm.tags["arn:decoy-domain"] = {"Name": "acm-useast1-oecalc-web-dev"}
    world.acm.certificates["arn:decoy-tag"] = {"DomainName": DOMAIN, "Status": "ISSUED"}
    world.acm.tags["arn:decoy-tag"] = {"Name": "something-else"}
    world.acm.certificates["arn:decoy-untagged"] = {"DomainName": DOMAIN, "Status": "ISSUED"}
    world.acm.certificates[ARN1] = {"DomainName": DOMAIN, "Status": "PENDING_VALIDATION"}
    world.acm.tags[ARN1] = {"Name": "acm-useast1-oecalc-web-dev"}
    assert world.run() == 1
    assert world.clock.elapsed == LOCATE_WAIT + 120
    assert world.published != []


def test_prod_hardening_that_does_not_stick_is_red(params: Path) -> None:
    prod = World("prod", params)
    prod.stack_in("CREATE_COMPLETE")
    prod.acm.certificates[ARN1]["Status"] = "ISSUED"
    prod.tamper_policy = True
    assert prod.run() == 1


def test_prod_termination_protection_that_does_not_stick_is_red(params: Path) -> None:
    prod = World("prod", params)
    prod.stack_in("CREATE_COMPLETE")
    prod.acm.certificates[ARN1]["Status"] = "ISSUED"
    prod.ignore_protection = True
    assert prod.run() == 1


# DNS parser: truncation and names ---------------------------------------------------------------
def custom_packet(
    query_id: int, question: str, owner: str | None, target: str, flags: int = 0x8180
) -> bytes:
    def encode(host: str) -> bytes:
        return b"".join(bytes([len(p)]) + p.encode() for p in host.split(".")) + b"\0"

    header = struct.pack("!HHHHHH", query_id, flags, 1, 1, 0, 0)
    head = encode(question) + struct.pack("!HH", 5, 1)
    rdata = encode(target)
    name = b"\xc0\x0c" if owner is None else encode(owner)
    return header + head + name + struct.pack("!HHIH", 5, 1, 60, len(rdata)) + rdata + b""


def test_truncated_answer_counts_as_not_resolved() -> None:
    packet = custom_packet(7, "a.example.test", None, "t.acm-validations.aws", 0x8380)
    assert cert_stack.parse_cname_answers(packet, 7) == []


def test_answer_owned_by_another_name_is_ignored() -> None:
    packet = custom_packet(7, "a.example.test", "b.example.test", "t.acm-validations.aws")
    assert cert_stack.parse_cname_answers(packet, 7) == []


def test_answer_to_another_question_is_ignored() -> None:
    packet = custom_packet(7, "a.example.test", None, "t.acm-validations.aws")
    assert cert_stack.parse_cname_answers(packet, 7, "z.example.test") == []
    assert cert_stack.parse_cname_answers(packet, 7, "A.example.test.") == ["t.acm-validations.aws"]


def test_owner_may_be_written_out_in_full() -> None:
    packet = custom_packet(7, "a.example.test", "a.example.test", "t.acm-validations.aws")
    assert cert_stack.parse_cname_answers(packet, 7) == ["t.acm-validations.aws"]
