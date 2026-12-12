"""Change-set guard shared by the certificate runner and the deploy script.

Two modes, both read-only until a change set is refused (then it is deleted):

* certificate mode: the certificate stack may not remove or replace `Certificate`, its alert topic
  or its subscription (requirement 3.4).
* nested mode: the root change set and every nested change set it points to follow the same rule.
  `Add` is allowed; `Modify` only with `Replacement` False; `Remove`, `Import`, `Dynamic`,
  `Conditional` or `True` replacement, a missing `Replacement`, an unknown action, a nested stack
  change without `ChangeSetId`, a describe error and a nested change set below a nested one refuse
  the whole root change set. The allow-list of exceptions is empty.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

from iac_common import error_code

STACK_TYPE = "AWS::CloudFormation::Stack"
CERTIFICATE_TYPE = "AWS::CertificateManager::Certificate"
# Certificate mode protects the certificate and the alert topic and subscription (a replaced
# subscription asks for a new confirmation email).
PROTECTED_TYPES = frozenset({CERTIFICATE_TYPE, "AWS::SNS::Topic", "AWS::SNS::Subscription"})
POLL_SECONDS = 5
TIMEOUT_SECONDS = 10 * 60
SETTLED = "CREATE_COMPLETE"
PENDING = ("CREATE_PENDING", "CREATE_IN_PROGRESS")
MAX_PAGES = 200


class GuardRefusedError(Exception):
    """The change set was refused; `violations` lists what is wrong, one entry per change."""

    def __init__(self, violations: list[str]) -> None:
        super().__init__("; ".join(violations))
        self.violations = violations


def _label(change: dict[str, Any], scope: str) -> str:
    detail = change["ResourceChange"]
    prefix = f"{scope}/" if scope else ""
    return f"{prefix}{detail.get('LogicalResourceId')} ({detail.get('ResourceType')})"


def _entry(change: dict[str, Any]) -> dict[str, Any] | None:
    detail = change.get("ResourceChange")
    return detail if change.get("Type") == "Resource" and isinstance(detail, dict) else None


def resource_violations(changes: list[dict[str, Any]], scope: str = "") -> list[str]:
    """The generic rule on one list of changes (no nested stack handling)."""
    violations: list[str] = []
    for change in changes:
        detail = _entry(change)
        if detail is None:
            violations.append(f"unexpected change entry in {scope or 'the change set'}")
            continue
        action, label = detail.get("Action"), _label(change, scope)
        if action == "Add":
            continue
        if action == "Modify":
            if detail.get("Replacement") != "False":
                violations.append(f"Modify with Replacement={detail.get('Replacement')}: {label}")
            continue
        violations.append(f"{action} is not allowed: {label}")
    return violations


def certificate_violations(changes: list[dict[str, Any]]) -> list[str]:
    """Certificate mode: the protected types may not be removed or replaced."""
    violations: list[str] = []
    for change in changes:
        detail = _entry(change)
        if detail is None or detail.get("ResourceType") not in PROTECTED_TYPES:
            continue
        action = detail.get("Action")
        label = _label(change, "")
        if action == "Add":
            continue
        if action == "Modify" and detail.get("Replacement") == "False":
            continue
        violations.append(f"{action} with Replacement={detail.get('Replacement')} refused: {label}")
    return violations


def describe_all(
    cfn: Any,
    change_set: str,
    stack: str | None = None,
    sleep: Callable[[float], None] | None = None,
) -> list[dict[str, Any]]:
    """Every change of a change set (all pages), once its status is CREATE_COMPLETE."""
    pause = sleep or time.sleep
    waited = 0
    while True:
        first = _describe(cfn, change_set, stack, None)
        status = first.get("Status")
        if status == SETTLED:
            break
        if status not in PENDING or waited >= TIMEOUT_SECONDS:
            raise GuardRefusedError([f"change set status is {status}, expected {SETTLED}"])
        pause(POLL_SECONDS)
        waited += POLL_SECONDS
    changes = list(first.get("Changes", []))
    token = first.get("NextToken")
    pages = 1
    while token:
        pages += 1
        if pages > MAX_PAGES:
            raise GuardRefusedError(["change set has too many pages"])
        page = _describe(cfn, change_set, stack, token)
        changes.extend(page.get("Changes", []))
        token = page.get("NextToken")
    return changes


def _describe(cfn: Any, change_set: str, stack: str | None, token: str | None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"ChangeSetName": change_set}
    if stack:
        arguments["StackName"] = stack
    if token:
        arguments["NextToken"] = token
    try:
        return dict(cfn.describe_change_set(**arguments))
    except (ClientError, BotoCoreError) as exc:
        label = error_code(exc) if isinstance(exc, ClientError) else type(exc).__name__
        raise GuardRefusedError([f"cannot describe the change set ({label})"]) from exc


def nested_violations(
    cfn: Any,
    root_changes: list[dict[str, Any]],
    sleep: Callable[[float], None] | None = None,
) -> list[str]:
    """The rule on the root changes and on every nested change set they point to."""
    violations = resource_violations(root_changes)
    for change in root_changes:
        if not _is_followed(change):
            continue
        detail = change["ResourceChange"]
        logical = str(detail.get("LogicalResourceId"))
        child_id = detail.get("ChangeSetId")
        if not child_id:
            violations.append(f"nested stack change without ChangeSetId: {logical}")
            continue
        try:
            child = describe_all(cfn, str(child_id), None, sleep)
        except GuardRefusedError as exc:
            violations += [f"{logical}: {v}" for v in exc.violations]
            continue
        violations += resource_violations(child, scope=logical)
        violations += [
            f"a nested stack inside a nested stack is not supported: {_label(c, logical)}"
            for c in child
            if _is_followed(c)
        ]
    return violations


def _is_stack(change: dict[str, Any]) -> bool:
    detail = _entry(change)
    return detail is not None and detail.get("ResourceType") == STACK_TYPE


def _is_followed(change: dict[str, Any]) -> bool:
    """A nested stack change whose own change set must be read (Add or Modify)."""
    return _is_stack(change) and change["ResourceChange"].get("Action") in ("Add", "Modify")


def delete_change_set(cfn: Any, stack: str, change_set: str) -> str | None:
    """Delete a refused change set; returns a note when the deletion itself failed."""
    try:
        cfn.delete_change_set(ChangeSetName=change_set, StackName=stack)
    except (ClientError, BotoCoreError) as exc:
        label = error_code(exc) if isinstance(exc, ClientError) else type(exc).__name__
        return f"the change set could not be deleted ({label}); delete it by hand"
    return None


def _refuse(cfn: Any, stack: str, change_set: str, violations: list[str]) -> GuardRefusedError:
    note = delete_change_set(cfn, stack, change_set)
    return GuardRefusedError([*violations, note] if note else violations)


def check_certificate_change_set(
    cfn: Any, stack: str, change_set: str, sleep: Callable[[float], None] | None = None
) -> list[dict[str, Any]]:
    """Certificate mode; returns the changes, or deletes the change set and raises."""
    try:
        changes = describe_all(cfn, change_set, stack, sleep)
        violations = certificate_violations(changes)
    except GuardRefusedError as exc:
        raise _refuse(cfn, stack, change_set, exc.violations) from exc
    if violations:
        raise _refuse(cfn, stack, change_set, violations)
    return changes


def check_root_change_set(
    cfn: Any, stack: str, change_set: str, sleep: Callable[[float], None] | None = None
) -> list[dict[str, Any]]:
    """Nested mode; returns the root changes, or deletes the root change set and raises."""
    try:
        changes = describe_all(cfn, change_set, stack, sleep)
        violations = nested_violations(cfn, changes, sleep)
    except GuardRefusedError as exc:
        raise _refuse(cfn, stack, change_set, exc.violations) from exc
    if violations:
        raise _refuse(cfn, stack, change_set, violations)
    return changes
