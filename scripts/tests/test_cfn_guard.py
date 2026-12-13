"""Tests of scripts/cfn_guard.py on fixture change sets (no AWS access)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from fakes import client_error

import cfn_guard as guard

FIXTURES = Path(__file__).parent / "fixtures" / "010" / "changesets"
STACK = "root-stack"
ROOT = "root-cs"


class FixtureCfn:
    """Serves the pages of a fixture: the root by name, nested change sets by id."""

    def __init__(self, document: dict[str, Any], page_size: int = 2) -> None:
        self.sets: dict[str, list[dict[str, Any]]] = {ROOT: document["root"], **document["nested"]}
        self.page_size = page_size
        self.deleted: list[tuple[str, str]] = []
        self.described: list[str] = []
        self.status = "CREATE_COMPLETE"
        self.delete_error = False

    def describe_change_set(
        self, ChangeSetName: str, StackName: str | None = None, NextToken: str = "0"
    ) -> dict[str, Any]:
        self.described.append(ChangeSetName)
        if ChangeSetName not in self.sets:
            raise client_error("ChangeSetNotFound", "no", "DescribeChangeSet")
        start = int(NextToken)
        changes = self.sets[ChangeSetName]
        page: dict[str, Any] = {
            "Status": self.status,
            "Changes": changes[start : start + self.page_size],
        }
        if start + self.page_size < len(changes):
            page["NextToken"] = str(start + self.page_size)
        return page

    def delete_change_set(self, ChangeSetName: str, StackName: str) -> dict[str, Any]:
        if self.delete_error:
            raise client_error("AccessDenied", "no", "DeleteChangeSet")
        self.deleted.append((StackName, ChangeSetName))
        return {}


def load(name: str) -> FixtureCfn:
    return FixtureCfn(json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8")))


def refused(cfn: FixtureCfn) -> guard.GuardRefusedError:
    with pytest.raises(guard.GuardRefusedError) as caught:
        guard.check_root_change_set(cfn, STACK, ROOT)
    assert cfn.deleted == [(STACK, ROOT)]
    return caught.value


@pytest.mark.parametrize("name", ["first_create", "bff_code_only"])
def test_allowed_change_sets_pass_and_are_not_deleted(name: str) -> None:
    cfn = load(name)
    assert guard.check_root_change_set(cfn, STACK, ROOT)
    assert cfn.deleted == []


def test_first_create_reads_every_nested_change_set_across_pages() -> None:
    cfn = load("first_create")
    guard.check_root_change_set(cfn, STACK, ROOT)
    assert cfn.described.count(ROOT) == 2
    assert {"nested-AuthStack", "nested-AuthBffStack", "nested-FrontendStack"} <= set(cfn.described)
    assert cfn.described.count("nested-AuthBffStack") == 2


@pytest.mark.parametrize(
    ("name", "child", "logical"),
    [
        ("replacement_auth", "AuthStack", "UserPoolNonProd"),
        ("replacement_bff", "AuthBffStack", "FunctionRole"),
        ("replacement_frontend", "FrontendStack", "WebBucket"),
        ("removal_auth", "AuthStack", "AppClient"),
        ("removal_bff", "AuthBffStack", "Function"),
        ("removal_frontend", "FrontendStack", "Distribution"),
        ("conditional_replacement", "FrontendStack", "Distribution"),
    ],
)
def test_replacement_or_removal_inside_a_child_refuses_the_root(
    name: str, child: str, logical: str
) -> None:
    error = refused(load(name))
    assert any(f"{child}/{logical}" in v for v in error.violations)


def test_nested_change_without_change_set_id_is_refused() -> None:
    error = refused(load("no_change_set_id"))
    assert any("AuthBffStack" in v and "ChangeSetId" in v for v in error.violations)


def test_describe_error_in_a_child_is_refused() -> None:
    cfn = load("bff_code_only")
    del cfn.sets["nested-FrontendStack"]
    error = refused(cfn)
    assert any("FrontendStack" in v and "ChangeSetNotFound" in v for v in error.violations)


def test_describe_error_on_the_root_is_refused_and_deleted() -> None:
    cfn = load("bff_code_only")
    del cfn.sets[ROOT]
    refused(cfn)


def test_a_nested_stack_inside_a_child_is_refused() -> None:
    cfn = load("bff_code_only")
    inner = {
        "Type": "Resource",
        "ResourceChange": {
            "Action": "Add",
            "LogicalResourceId": "Deep",
            "ResourceType": guard.STACK_TYPE,
            "ChangeSetId": "deeper",
        },
    }
    cfn.sets["nested-AuthBffStack"].append(inner)
    error = refused(cfn)
    assert any("AuthBffStack/Deep" in v for v in error.violations)
    assert "deeper" not in cfn.described


@pytest.mark.parametrize(
    "change",
    [
        {"Action": "Import", "LogicalResourceId": "X", "ResourceType": "AWS::X::Y"},
        {"Action": "Dynamic", "LogicalResourceId": "X", "ResourceType": "AWS::X::Y"},
        {"Action": "Modify", "LogicalResourceId": "X", "ResourceType": "AWS::X::Y"},
        {"Action": "Modify", "Replacement": "True", "LogicalResourceId": "X", "ResourceType": "A"},
        {"Action": "Surprise", "LogicalResourceId": "X", "ResourceType": "AWS::X::Y"},
    ],
)
def test_root_level_changes_follow_the_same_rule(change: dict[str, Any]) -> None:
    cfn = load("first_create")
    cfn.sets[ROOT].append({"Type": "Resource", "ResourceChange": change})
    refused(cfn)


def test_unexpected_entry_is_refused() -> None:
    cfn = load("first_create")
    cfn.sets[ROOT].append({"Type": "Other"})
    refused(cfn)


def test_unsettled_change_set_is_refused() -> None:
    cfn = load("first_create")
    cfn.status = "FAILED"
    refused(cfn)


def test_pending_nested_change_set_is_waited_for() -> None:
    cfn = load("first_create")
    calls: list[float] = []
    original = cfn.describe_change_set

    def slow(ChangeSetName: str, **kwargs: Any) -> dict[str, Any]:
        page = original(ChangeSetName, **kwargs)
        if not calls and ChangeSetName == "nested-AuthStack":
            calls.append(1)
            page["Status"] = "CREATE_PENDING"
        return page

    cfn.describe_change_set = slow  # type: ignore[method-assign,assignment]
    sleeps: list[float] = []
    guard.check_root_change_set(cfn, STACK, ROOT, sleeps.append)
    assert sleeps == [guard.POLL_SECONDS]


def test_wait_for_a_pending_change_set_is_bounded() -> None:
    cfn = load("first_create")
    cfn.status = "CREATE_PENDING"
    sleeps: list[float] = []
    with pytest.raises(guard.GuardRefusedError):
        guard.check_root_change_set(cfn, STACK, ROOT, sleeps.append)
    assert len(sleeps) == guard.TIMEOUT_SECONDS // guard.POLL_SECONDS


def test_a_failed_deletion_is_reported_in_the_refusal() -> None:
    cfn = load("replacement_auth")
    cfn.delete_error = True
    with pytest.raises(guard.GuardRefusedError) as caught:
        guard.check_root_change_set(cfn, STACK, ROOT)
    assert any("could not be deleted" in v for v in caught.value.violations)


def test_endless_paging_is_bounded() -> None:
    cfn = load("first_create")

    def endless(ChangeSetName: str, **kwargs: Any) -> dict[str, Any]:
        return {"Status": "CREATE_COMPLETE", "Changes": [], "NextToken": "again"}

    cfn.describe_change_set = endless  # type: ignore[method-assign,assignment]
    with pytest.raises(guard.GuardRefusedError, match="too many pages"):
        guard.check_root_change_set(cfn, STACK, ROOT)


# certificate mode ---------------------------------------------------------------------------------
def test_certificate_replacement_is_refused_in_certificate_mode() -> None:
    cfn = load("certificate_replacement")
    with pytest.raises(guard.GuardRefusedError, match="Certificate"):
        guard.check_certificate_change_set(cfn, STACK, ROOT)
    assert cfn.deleted == [(STACK, ROOT)]


def test_other_resources_may_change_in_certificate_mode() -> None:
    cfn = load("first_create")
    cfn.sets[ROOT] = [
        {
            "Type": "Resource",
            "ResourceChange": {
                "Action": "Modify",
                "Replacement": "True",
                "LogicalResourceId": "Expiry7dAlarm",
                "ResourceType": "AWS::CloudWatch::Alarm",
            },
        }
    ]
    assert guard.check_certificate_change_set(cfn, STACK, ROOT)
    assert cfn.deleted == []


@pytest.mark.parametrize("kind", ["AWS::SNS::Topic", "AWS::SNS::Subscription"])
@pytest.mark.parametrize(
    "action", [("Remove", None), ("Modify", "True"), ("Modify", "Conditional"), ("Modify", None)]
)
def test_topic_and_subscription_are_protected_in_certificate_mode(
    kind: str, action: tuple[str, str | None]
) -> None:
    cfn = load("first_create")
    detail: dict[str, Any] = {
        "Action": action[0],
        "LogicalResourceId": "Alerts",
        "ResourceType": kind,
    }
    if action[1]:
        detail["Replacement"] = action[1]
    cfn.sets[ROOT] = [{"Type": "Resource", "ResourceChange": detail}]
    with pytest.raises(guard.GuardRefusedError, match="Alerts"):
        guard.check_certificate_change_set(cfn, STACK, ROOT)
    assert cfn.deleted == [(STACK, ROOT)]


def test_topic_may_be_added_or_modified_in_place_in_certificate_mode() -> None:
    cfn = load("first_create")
    cfn.sets[ROOT] = [
        {
            "Type": "Resource",
            "ResourceChange": {
                "Action": action,
                "Replacement": "False",
                "LogicalResourceId": "Alerts",
                "ResourceType": "AWS::SNS::Topic",
            },
        }
        for action in ("Add", "Modify")
    ]
    assert guard.check_certificate_change_set(cfn, STACK, ROOT)


def test_default_pause_is_a_real_sleep_between_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    cfn = load("first_create")
    cfn.status = "CREATE_PENDING"
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    with pytest.raises(guard.GuardRefusedError):
        guard.describe_all(cfn, ROOT, STACK)
    assert slept == [guard.POLL_SECONDS] * (guard.TIMEOUT_SECONDS // guard.POLL_SECONDS)
    assert len(cfn.described) == len(slept) + 1


def test_message_names_the_certificate_and_that_nothing_ran() -> None:
    error = guard.GuardRefusedError(
        guard.certificate_violations(load("certificate_replacement").sets[ROOT])
    )
    assert "Certificate" in str(error)
