"""Tests of scripts/post_destroy_check.py with a fake AWS CLI wrapper (no AWS access)."""

from __future__ import annotations

from typing import Any

import pytest

import post_destroy_check as check

REPO = "over-engineered-simple-calculator-webpage"
BASE = ["--repo-name", REPO, "--env", "dev"]
EAST2, EAST1 = "us-east-2", "us-east-1"


class FakeCli:
    """Answers aws(args, profile, region) from {(service, command, region): response}."""

    def __init__(self, answers: dict[tuple[str, str, str], Any] | None = None) -> None:
        self.answers = answers or {}
        self.calls: list[tuple[str, str, str]] = []
        self.commands: list[tuple[list[str], str]] = []

    def __call__(self, args: list[str], profile: str | None, region: str) -> dict[str, Any]:
        key = (args[0], args[1], region)
        self.calls.append(key)
        self.commands.append((args, region))
        answer = self.answers.get(key, {})
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


def run(monkeypatch: pytest.MonkeyPatch, cli: FakeCli, *extra: str) -> int:
    monkeypatch.setattr(check, "aws", cli)
    return check.main([*BASE, *extra])


def secret(name: str, deleted: bool = False) -> dict[str, Any]:
    item: dict[str, Any] = {"Name": name, "Tags": [{"Key": "repo-name", "Value": REPO}]}
    if deleted:
        item["DeletedDate"] = 1.0
    return item


def test_clean_environment_passes_and_both_regions_are_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = FakeCli()
    assert run(monkeypatch, cli) == 0
    regions = {region for _, _, region in cli.calls}
    assert regions == {EAST2, EAST1}
    for service, command in (
        ("secretsmanager", "list-secrets"),
        ("sns", "list-topics"),
        ("cloudwatch", "describe-alarms"),
        ("logs", "describe-log-groups"),
    ):
        assert (service, command, EAST1) in cli.calls and (service, command, EAST2) in cli.calls


def test_region_option_limits_the_regions(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = FakeCli()
    assert run(monkeypatch, cli, "--region", EAST2) == 0
    assert {region for _, _, region in cli.calls} == {EAST2}


def test_active_secret_is_left_over(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = FakeCli(
        {
            ("secretsmanager", "list-secrets", EAST2): {
                "SecretList": [secret("sm-useast2-oecalc-auth-app-client-dev")]
            }
        }
    )
    assert run(monkeypatch, cli) == 1
    assert "sm-useast2-oecalc-auth-app-client-dev" in capsys.readouterr().out


def test_pending_deletion_secret_is_expected_unless_strict(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = {
        ("secretsmanager", "list-secrets", EAST2): {
            "SecretList": [secret("sm-useast2-oecalc-auth-app-client-dev", deleted=True)]
        }
    }
    assert run(monkeypatch, FakeCli(answers)) == 0
    assert run(monkeypatch, FakeCli(answers), "--strict-secrets") == 1


def test_secret_of_another_repository_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    other = {
        "Name": "sm-useast2-oecalc-other-dev",
        "Tags": [{"Key": "repo-name", "Value": "other"}],
    }
    cli = FakeCli({("secretsmanager", "list-secrets", EAST2): {"SecretList": [other]}})
    assert run(monkeypatch, cli) == 0


def test_sns_topic_in_us_east_1_is_left_over(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arn = "arn:aws:sns:us-east-1:000000000000:sns-useast1-oecalc-web-alerts-dev"
    cli = FakeCli(
        {
            ("sns", "list-topics", EAST1): {"Topics": [{"TopicArn": arn}]},
            ("sns", "list-tags-for-resource", EAST1): {
                "Tags": [{"Key": "repo-name", "Value": REPO}]
            },
        }
    )
    assert run(monkeypatch, cli) == 1
    assert "sns topic" in capsys.readouterr().out


def test_topic_of_another_environment_or_repository_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    topics = [
        {"TopicArn": "arn:aws:sns:us-east-2:000000000000:sns-useast2-oecalc-auth-bff-alerts-prod"},
        {"TopicArn": "arn:aws:sns:us-east-2:000000000000:sns-useast2-oecalc-other-alerts-dev"},
    ]
    cli = FakeCli(
        {
            ("sns", "list-topics", EAST2): {"Topics": topics},
            ("sns", "list-tags-for-resource", EAST2): {
                "Tags": [{"Key": "repo-name", "Value": "other"}]
            },
        }
    )
    assert run(monkeypatch, cli) == 0


def test_alarm_is_left_over(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    alarm = {
        "AlarmName": "alrm-useast1-oecalc-web-cert-expiry-30d-dev",
        "AlarmArn": "arn:aws:cloudwatch:us-east-1:000000000000:alarm:"
        "alrm-useast1-oecalc-web-cert-expiry-30d-dev",
    }
    cli = FakeCli(
        {
            ("cloudwatch", "describe-alarms", EAST1): {"MetricAlarms": [alarm]},
            ("cloudwatch", "list-tags-for-resource", EAST1): {
                "Tags": [{"Key": "repo-name", "Value": REPO}]
            },
        }
    )
    assert run(monkeypatch, cli) == 1
    assert "alarm" in capsys.readouterr().out


def test_log_group_is_left_over(monkeypatch: pytest.MonkeyPatch) -> None:
    group = {
        "logGroupName": "/aws/lambda/fnc-useast2-oecalc-auth-bff-dev",
        "arn": "arn:aws:logs:us-east-2:000000000000:log-group:"
        "/aws/lambda/fnc-useast2-oecalc-auth-bff-dev:*",
    }
    cli = FakeCli({("logs", "describe-log-groups", EAST2): {"logGroups": [group]}})
    assert run(monkeypatch, cli) == 1


def test_tagged_resource_is_left_over(monkeypatch: pytest.MonkeyPatch) -> None:
    item = {"ResourceARN": "arn:aws:cloudfront::000000000000:distribution/EFAKE"}
    cli = FakeCli(
        {("resourcegroupstaggingapi", "get-resources", EAST1): {"ResourceTagMappingList": [item]}}
    )
    assert run(monkeypatch, cli) == 1


def test_read_failure_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = FakeCli({("resourcegroupstaggingapi", "get-resources", EAST2): RuntimeError("boom")})
    assert run(monkeypatch, cli) == 2


def test_missing_permission_on_an_optional_check_is_reported_as_skipped(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = FakeCli({("sns", "list-topics", EAST2): RuntimeError("AccessDenied")})
    assert run(monkeypatch, cli) == 0
    out = capsys.readouterr().out
    assert "SKIPPED" in out and "sns" in out


def oac_list(*names: str) -> dict[str, Any]:
    return {
        "OriginAccessControlList": {
            "Items": [{"Id": f"E{i}", "Name": n} for i, n in enumerate(names)]
        }
    }


def rhp_list(*names: str) -> dict[str, Any]:
    items = [
        {
            "Type": "custom",
            "ResponseHeadersPolicy": {"Id": f"P{i}", "ResponseHeadersPolicyConfig": {"Name": n}},
        }
        for i, n in enumerate(names)
    ]
    return {"ResponseHeadersPolicyList": {"Items": items}}


def test_cloudfront_oac_and_response_headers_policy_are_left_over(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = FakeCli(
        {
            ("cloudfront", "list-origin-access-controls", EAST2): oac_list(
                "oac-useast2-oecalc-web-dev",
                "oac-useast2-oecalc-auth-bff-dev",
                "oac-useast2-oecalc-web-prod",
                "other",
            ),
            ("cloudfront", "list-response-headers-policies", EAST2): rhp_list(
                "rhp-useast2-oecalc-web-dev", "rhp-useast2-oecalc-web-prod", "rhp-other-dev"
            ),
        }
    )
    assert run(monkeypatch, cli) == 1
    out = capsys.readouterr().out
    assert out.count("- cloudfront origin access control:") == 2
    assert "cloudfront response headers policy: rhp-useast2-oecalc-web-dev" in out
    assert "prod" not in out.split("LEFT OVER")[1].split("Expected")[0]


def test_cloudfront_is_global_and_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = FakeCli()
    assert run(monkeypatch, cli) == 0
    assert (
        sum(1 for s, c, _ in cli.calls if s == "cloudfront" and c == "list-origin-access-controls")
        == 1
    )
    assert (
        sum(
            1
            for s, c, _ in cli.calls
            if s == "cloudfront" and c == "list-response-headers-policies"
        )
        == 1
    )


def test_cloudfront_empty_lists_are_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = FakeCli(
        {
            ("cloudfront", "list-origin-access-controls", EAST2): {
                "OriginAccessControlList": {"Quantity": 0}
            },
            ("cloudfront", "list-response-headers-policies", EAST2): {
                "ResponseHeadersPolicyList": {"Quantity": 0}
            },
        }
    )
    assert run(monkeypatch, cli) == 0


# -- spec 010: root and nested stacks, certificate stack, DNS contract sub-path ------------------
ROOT_ARN = "arn:aws:cloudformation:us-east-2:000000000000:stack/stk-useast2-oecalc-web-dev/uuid"
OTHER_ARN = "arn:aws:cloudformation:us-east-2:000000000000:stack/stk-useast2-oecalc-web-prod/uuid"


def summary(name: str, status: str = "CREATE_COMPLETE", root: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"StackName": name, "StackStatus": status}
    if root:
        item.update({"ParentId": root, "RootId": root})
    return item


def test_root_nested_and_certificate_stacks_are_left_over(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = FakeCli(
        {
            ("cloudformation", "list-stacks", EAST2): {
                "StackSummaries": [
                    summary("stk-useast2-oecalc-web-dev", "DELETE_FAILED"),
                    summary("stk-useast2-oecalc-web-dev-AuthStack-AB12", root=ROOT_ARN),
                    summary("stk-useast2-oecalc-web-prod"),
                    summary("stk-useast2-oecalc-web-prod-AuthStack-CD34", root=OTHER_ARN),
                    summary("unrelated-stack"),
                ]
            },
            ("cloudformation", "list-stacks", EAST1): {
                "StackSummaries": [summary("stk-useast1-oecalc-web-cert-dev")]
            },
        }
    )
    assert run(monkeypatch, cli) == 1
    out = capsys.readouterr().out
    assert "cloudformation stack: stk-useast2-oecalc-web-dev [us-east-2] (DELETE_FAILED)" in out
    assert "cloudformation nested stack: stk-useast2-oecalc-web-dev-AuthStack-AB12" in out
    assert "cloudformation stack: stk-useast1-oecalc-web-cert-dev [us-east-1]" in out
    left = out.split("LEFT OVER")[1].split("Expected")[0]
    assert "prod" not in left and "unrelated" not in left


def test_deleted_stacks_are_not_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = FakeCli()
    assert run(monkeypatch, cli) == 0
    asked = [args for args, _ in cli.commands if args[:2] == ["cloudformation", "list-stacks"]]
    assert len(asked) == 2
    for args in asked:
        statuses = args[args.index("--stack-status-filter") + 1 :]
        assert "DELETE_COMPLETE" not in statuses and "DELETE_FAILED" in statuses


def test_contract_parameters_of_the_webpage_sub_path_are_left_over_without_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    base = "/oecalc/dev/dns-contract/webpage"
    cli = FakeCli(
        {
            ("ssm", "get-parameters-by-path", EAST2): {
                "Parameters": [{"Name": f"{base}/manifests/alias", "Value": "contract-value"}]
            }
        }
    )
    assert run(monkeypatch, cli) == 1
    out = capsys.readouterr().out
    assert f"dns contract parameter: {base}/manifests/alias [us-east-2]" in out
    assert "contract-value" not in out
    path_args = [a for a, r in cli.commands if a[:2] == ["ssm", "get-parameters-by-path"]]
    assert len(path_args) == 1
    assert path_args[0][path_args[0].index("--path") + 1] == base
    assert "--recursive" in path_args[0] and "--with-decryption" not in path_args[0]


def test_the_contract_is_read_only_in_its_own_region(monkeypatch: pytest.MonkeyPatch) -> None:
    cli = FakeCli()
    assert run(monkeypatch, cli, "--region", EAST1) == 0
    assert all(service != "ssm" for service, _, _ in cli.calls)


@pytest.mark.parametrize(
    "key",
    [("cloudformation", "list-stacks", EAST2), ("cloudformation", "list-stacks", EAST1)],
)
@pytest.mark.parametrize("error", ["AccessDenied", "not authorized", "Throttling", "boom"])
def test_a_failed_cloudformation_stacks_check_fails_the_run_and_never_says_zero(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    key: tuple[str, str, str],
    error: str,
) -> None:
    assert run(monkeypatch, FakeCli({key: RuntimeError(error)})) == 2
    out = capsys.readouterr().out
    assert "cannot complete the check" in out
    assert "LEFT OVER: 0" not in out and "SKIPPED" not in out


@pytest.mark.parametrize("error", ["AccessDenied", "not authorized", "Throttling"])
def test_a_failed_dns_contract_check_fails_the_run_and_never_says_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: str
) -> None:
    cli = FakeCli({("ssm", "get-parameters-by-path", EAST2): RuntimeError(error)})
    assert run(monkeypatch, cli) == 2
    out = capsys.readouterr().out
    assert "cannot complete the check" in out
    assert "LEFT OVER: 0" not in out and "SKIPPED" not in out
