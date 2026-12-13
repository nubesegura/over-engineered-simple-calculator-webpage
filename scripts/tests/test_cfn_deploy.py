"""Tests of scripts/cfn_deploy.py with fake boto3 clients and a fake packager (no AWS access)."""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import BotoCoreError, ClientError, ProfileNotFound
from fakes import (
    Clock,
    FakeBody,
    FakeCfn,
    FakeFactory,
    FakeRootCfn,
    FakeSsm,
    FakeSts,
    client_error,
    resource,
)

import cfn_deploy
import cfn_package

EMAIL = "alerts@example.test"
WAF = "arn:aws:wafv2:us-east-1:123456789012:global/webacl/fake/id"
ZIP_BYTES = b"zip-content"
ZIP_SHA = base64.b64encode(hashlib.sha256(ZIP_BYTES).digest()).decode()
ZIP_URI = "s3://artifacts-bucket-fake/prefix/abc"
POOL = "us-east-2_FAKEPOOL"
CLIENT = "fakeclientid"
PUBLIC_CLIENT = "fakepublicclientid"
CERT_ARN = "arn:aws:acm:us-east-1:123456789012:certificate/11111111-2222-3333-4444-555555555555"
DEV_DOMAIN = "over-engineered-simple-calculator.dev.nube-segura.com"
PROD_DOMAIN = "over-engineered-simple-calculator.nube-segura.com"
DISTRIBUTION = "d1234abcd.cloudfront.net"
REPO = Path(__file__).resolve().parents[2]
CHILDREN = {
    "AuthStack": "auth: template\n",
    "AuthBffStack": f"bff: template\nCodeUri: {ZIP_URI}\n",
    "FrontendStack": "frontend: template\n",
}
PROCESSED = json.dumps(
    {
        "Resources": {
            "Function": {"Type": "AWS::Lambda::Function"},
            "Role": {"Type": "AWS::IAM::Role"},
        }
    }
)


def add_change(
    action: str, replacement: str | None = None, kind: str = "AWS::X::Y"
) -> dict[str, Any]:
    detail: dict[str, Any] = {"Action": action, "LogicalResourceId": "Res", "ResourceType": kind}
    if replacement is not None:
        detail["Replacement"] = replacement
    return {"Type": "Resource", "ResourceChange": detail}


class FakeS3:
    def __init__(self, log: list[tuple[str, ...]]) -> None:
        self.log = log
        self.versions: list[dict[str, str]] = []
        self.delete_errors: list[dict[str, str]] = []
        self.deleted: list[list[dict[str, str]]] = []
        self.keys: list[tuple[str, str]] = []

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        self.keys.append((Bucket, Key))
        return {"Body": FakeBody(ZIP_BYTES)}

    def list_object_versions(self, Bucket: str, **kwargs: Any) -> dict[str, Any]:
        return {"Versions": list(self.versions), "DeleteMarkers": []}

    def delete_objects(self, Bucket: str, Delete: dict[str, Any]) -> dict[str, Any]:
        self.deleted.append(Delete["Objects"])
        self.versions = []
        return {"Errors": self.delete_errors}


class FakeAcm:
    def __init__(self, log: list[tuple[str, ...]], domain: str) -> None:
        self.log = log
        self.status = "ISSUED"
        self.domain = domain
        self.alternatives: list[str] = []
        self.error: ClientError | None = None

    def describe_certificate(self, CertificateArn: str) -> dict[str, Any]:
        self.log.append(("acm_describe", CertificateArn))
        if self.error:
            raise self.error
        return {
            "Certificate": {
                "Status": self.status,
                "DomainName": self.domain,
                "SubjectAlternativeNames": [self.domain, *self.alternatives],
            }
        }


class FakeLambda:
    def __init__(self, sha: str = ZIP_SHA) -> None:
        self.sha = sha

    def get_function_configuration(self, FunctionName: str) -> dict[str, str]:
        return {"CodeSha256": self.sha}


class FakeSecrets:
    def __init__(self, secret: dict[str, Any] | None) -> None:
        self.secret = secret
        self.forced: list[str] = []

    def describe_secret(self, SecretId: str) -> dict[str, Any]:
        if self.secret is None:
            raise client_error("ResourceNotFoundException")
        return self.secret

    def delete_secret(self, SecretId: str, ForceDeleteWithoutRecovery: bool) -> dict[str, Any]:
        assert ForceDeleteWithoutRecovery is True
        self.forced.append(SecretId)
        return {}


class FakeCognito:
    """User pools of the account: list_user_pools in pages of two, describe_user_pool."""

    def __init__(self, log: list[tuple[str, ...]]) -> None:
        self.log = log
        self.pools: list[dict[str, str]] = []
        self.error: ClientError | None = None

    def list_user_pools(self, MaxResults: int, **kwargs: str) -> dict[str, Any]:
        self.log.append(("list_user_pools",))
        if self.error:
            raise self.error
        start = int(kwargs.get("NextToken", "0"))
        page: dict[str, Any] = {"UserPools": self.pools[start : start + 2]}
        if start + 2 < len(self.pools):
            page["NextToken"] = str(start + 2)
        return page

    def describe_user_pool(self, UserPoolId: str) -> dict[str, Any]:
        return {"UserPool": {"EstimatedNumberOfUsers": 7}}


class World:
    """The fake account: a root-stack Region, the certificate Region and the other services."""

    def __init__(self, env: str = "dev", tmp: Path | None = None) -> None:
        self.env = env
        self.domain = DEV_DOMAIN if env == "dev" else PROD_DOMAIN
        self.log: list[tuple[str, ...]] = []
        self.east2 = FakeRootCfn("us-east-2", self.log)
        self.east1 = FakeCfn("us-east-1", self.log)
        self.s3 = FakeS3(self.log)
        self.acm = FakeAcm(self.log, self.domain)
        self.lambda_ = FakeLambda()
        self.cognito = FakeCognito(self.log)
        self.secrets = FakeSecrets(None)
        self.ssm = FakeSsm()
        self.commands: list[list[str]] = []
        self.clock = Clock()
        self.tmp = tmp
        self.packaged_calls = 0
        self.package_error: cfn_package.PackageError | None = None
        root = self.stack("root")
        self.east1.add_stack(
            self.stack("cert"), "CREATE_COMPLETE", outputs={"CertificateArn": CERT_ARN}
        )
        self.east2.outputs_on_create = {
            root: {
                "UserPoolId": POOL,
                "AppClientId": CLIENT,
                "PublicAppClientId": PUBLIC_CLIENT,
                "IssuerUrl": f"https://cognito-idp.us-east-2.amazonaws.com/{POOL}",
                "BffFunctionName": f"fnc-useast2-oecalc-auth-bff-{env}",
                "WebBucketName": "web-bucket",
                "DistributionId": "EFAKE",
                "DistributionDomainName": DISTRIBUTION,
                "WebsiteUrl": f"https://{self.domain}",
            }
        }
        for logical, text in CHILDREN.items():
            nested = self.east2.nested_id(logical)
            self.east2.templates[(nested, "Original")] = text
        self.east2.templates[(self.east2.nested_id("AuthBffStack"), "Processed")] = PROCESSED

    def factory(self) -> FakeFactory:
        return FakeFactory(
            {
                ("cloudformation", "us-east-2"): self.east2,
                ("cloudformation", "us-east-1"): self.east1,
                ("s3", "*"): self.s3,
                ("acm", "us-east-1"): self.acm,
                ("lambda", "*"): self.lambda_,
                ("secretsmanager", "*"): self.secrets,
                ("ssm", "*"): self.ssm,
                ("cognito-idp", "*"): self.cognito,
                ("sts", "*"): FakeSts("123456789012"),
            }
        )

    def package(self) -> cfn_package.PackagedRoot:
        self.log.append(("package",))
        if self.package_error:
            raise self.package_error
        children = {
            logical: cfn_package.Child(
                logical, f"https://example.test/{logical}", cfn_package.digest(text), text
            )
            for logical, text in CHILDREN.items()
        }
        return cfn_package.PackagedRoot(Path("/private/packaged-root.yaml"), children)

    def runner(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    def files(self, path: Path) -> str:
        if path.name == "packaged-root.yaml":
            return "packaged root text\n"
        return path.read_text(encoding="utf-8")

    def environ(self) -> dict[str, str]:
        values = {"SUPPORT_EMAIL": EMAIL, "GITHUB_RUN_ID": "7", "GITHUB_RUN_ATTEMPT": "1"}
        if self.env == "prod":
            values["WAF_WEB_ACL_ARN"] = WAF
        return values

    def deployer(
        self, environ: dict[str, str] | None = None, parameters_env: str | None = None
    ) -> cfn_deploy.Deployer:
        return cfn_deploy.Deployer(
            env=self.env,
            factory=self.factory(),
            runner=self.runner,
            environ=self.environ() if environ is None else environ,
            files=self.files,
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
            parameters_env=parameters_env,
            package=self.package,
        )

    def stack(self, unit: str) -> str:
        if unit == "root":
            return f"stk-useast2-oecalc-web-{self.env}"
        if unit == "cert":
            return f"stk-useast1-oecalc-web-cert-{self.env}"
        region = "useast1" if unit == "cert" else "useast2"
        return f"stk-{region}-oecalc-{unit}-{self.env}"

    def cfn_of(self, unit: str) -> FakeCfn:
        return self.east1 if unit == "cert" else self.east2

    def operations(self, name: str) -> list[str]:
        return [entry[1] for entry in self.log if entry[0] == name]

    def nested_physical(self, logical: str) -> str:
        return self.east2.nested_stack_id(self.stack("root"), logical)

    def deploy_root_now(self, status: str = "UPDATE_COMPLETE") -> None:
        """The root stack already exists (an update, not a first create)."""
        self.east2.add_stack(
            self.stack("root"),
            status,
            outputs=dict(self.east2.outputs_on_create[self.stack("root")]),
            resources=[
                resource(logical, "AWS::CloudFormation::Stack", self.nested_physical(logical))
                for logical in FakeRootCfn.NESTED
            ],
        )


@pytest.fixture
def world() -> World:
    return World()


def failing(*_args: Any, **_kwargs: Any) -> Any:
    raise client_error("AccessDenied", "denied for 123456789012")


def run_main(world: World, argv: list[str]) -> int:
    return cfn_deploy.main(
        argv,
        factory=world.factory(),
        runner=world.runner,
        environ=world.environ(),
        files=world.files,
        sleep=world.clock.sleep,
        monotonic=world.clock.monotonic,
        package=world.package,
    )


# ---------------------------------------------------------------------------
# 3.8 Pre-checks: certificate fail-fast
# ---------------------------------------------------------------------------
def test_missing_certificate_stack_is_red_and_names_the_domain_and_the_next_step(
    world: World,
) -> None:
    world.east1.stacks.clear()
    with pytest.raises(cfn_deploy.DeployError) as raised:
        world.deployer().deploy()
    message = str(raised.value)
    assert DEV_DOMAIN in message and "run Certificate DEV, apply the DNS repository" in message
    assert world.log == []


def test_certificate_output_missing_is_red(world: World) -> None:
    world.east1.stacks[world.stack("cert")]["outputs"] = {}
    with pytest.raises(cfn_deploy.DeployError, match="CertificateArn"):
        world.deployer().deploy()
    assert ("package",) not in world.log


@pytest.mark.parametrize("status", ["PENDING_VALIDATION", "FAILED", "EXPIRED", "INACTIVE"])
def test_certificate_that_is_not_issued_is_red(world: World, status: str) -> None:
    world.acm.status = status
    with pytest.raises(cfn_deploy.DeployError) as raised:
        world.deployer().deploy()
    assert status in str(raised.value)
    assert DEV_DOMAIN in str(raised.value)
    assert "run Certificate DEV, apply the DNS repository" in str(raised.value)
    assert ("package",) not in world.log and world.operations("create_change_set") == []


def test_certificate_issued_for_another_name_is_red(world: World) -> None:
    world.acm.domain = "other.example.test"
    with pytest.raises(cfn_deploy.DeployError, match="does not cover"):
        world.deployer().deploy()
    assert world.operations("create_change_set") == []


def test_certificate_that_covers_the_domain_through_an_alternative_name_passes(
    world: World,
) -> None:
    world.acm.domain = "other.example.test"
    world.acm.alternatives = [DEV_DOMAIN]
    world.deployer().deploy()
    assert world.operations("execute_change_set") == [world.stack("root")]


@pytest.mark.parametrize("status", ["CREATE_FAILED", "UPDATE_IN_PROGRESS", "ROLLBACK_COMPLETE"])
def test_certificate_stack_that_is_not_in_a_finished_state_is_red_even_with_an_old_output(
    world: World, status: str
) -> None:
    world.east1.stacks[world.stack("cert")]["status"] = status
    with pytest.raises(cfn_deploy.DeployError, match=status):
        world.deployer().deploy()
    assert "acm_describe" not in [entry[0] for entry in world.log]
    assert ("package",) not in world.log and world.operations("create_change_set") == []


def test_certificate_describe_error_is_a_deploy_error(world: World) -> None:
    world.acm.error = client_error("AccessDenied")
    with pytest.raises(cfn_deploy.DeployError, match="AccessDenied"):
        world.deployer().deploy()


def test_matching_certificate_arn_reaches_the_change_set_only_after_the_check(
    world: World,
) -> None:
    world.deployer().deploy()
    names = [entry[0] for entry in world.log]
    assert names.index("acm_describe") < names.index("create_change_set")
    parameters = {
        p["ParameterKey"]: p["ParameterValue"] for p in world.east2.created[0]["Parameters"]
    }
    assert parameters["CertificateArn"] == CERT_ARN


def test_the_certificate_is_never_created_changed_or_waited_on(world: World) -> None:
    world.deployer().deploy()
    cert = world.stack("cert")
    assert [e for e in world.log if cert in e] == []
    assert world.east1.created == [] and world.east1.executed == set()
    assert world.east1.stacks[cert]["status"] == "CREATE_COMPLETE"


# Orphan user pool -------------------------------------------------------------------------
POOL_NAME = "cgnp-useast2-oecalc-dev"


def test_orphan_pool_with_the_environment_name_stops_the_run_with_the_cleanup(
    world: World,
) -> None:
    world.cognito.pools = [{"Id": "us-east-2_ORPHAN", "Name": POOL_NAME}]
    with pytest.raises(cfn_deploy.DeployError) as raised:
        world.deployer().deploy()
    message = str(raised.value)
    assert (
        POOL_NAME in message and "deletion protection" in message and "us-east-2_ORPHAN" in message
    )
    assert ("package",) not in world.log and world.operations("create_change_set") == []


def test_pool_of_the_root_stack_is_not_an_orphan(world: World) -> None:
    world.deploy_root_now()
    world.cognito.pools = [{"Id": POOL, "Name": POOL_NAME}]
    world.deployer().deploy()
    assert world.operations("create_change_set") == [world.stack("root")]


def test_a_second_pool_with_the_name_beside_the_root_pool_is_an_orphan(world: World) -> None:
    world.deploy_root_now()
    world.cognito.pools = [
        {"Id": POOL, "Name": POOL_NAME},
        {"Id": "us-east-2_SECOND", "Name": POOL_NAME},
    ]
    with pytest.raises(cfn_deploy.DeployError, match="us-east-2_SECOND"):
        world.deployer().deploy()


def test_pools_with_other_names_are_ignored_and_every_page_is_read(world: World) -> None:
    world.cognito.pools = [
        {"Id": "us-east-2_A", "Name": "other-a"},
        {"Id": "us-east-2_B", "Name": "other-b"},
        {"Id": "us-east-2_C", "Name": "cgnp-useast2-oecalc-prod"},
    ]
    world.deployer().deploy()
    assert world.log.count(("list_user_pools",)) == 2


def test_orphan_pool_found_on_a_later_page_is_refused(world: World) -> None:
    world.cognito.pools = [
        {"Id": "us-east-2_A", "Name": "other-a"},
        {"Id": "us-east-2_B", "Name": "other-b"},
        {"Id": "us-east-2_ORPHAN", "Name": POOL_NAME},
    ]
    with pytest.raises(cfn_deploy.DeployError, match="us-east-2_ORPHAN"):
        world.deployer().deploy()


def test_pool_list_error_is_a_deploy_error(world: World) -> None:
    world.cognito.error = client_error("AccessDenied")
    with pytest.raises(cfn_deploy.DeployError, match="AccessDenied"):
        world.deployer().deploy()


# Route 53 is gone --------------------------------------------------------------------------
def test_no_route53_client_variable_or_parameter_remains(world: World) -> None:
    deployer = world.deployer()
    assert "ROUTE53_ZONE_ID" not in deployer.required_variables()
    assert not hasattr(deployer, "check_hosted_zone")
    deployer.deploy()
    assert all(service != "route53" for service, _ in deployer.factory.requested)  # type: ignore[attr-defined]
    keys = {p["ParameterKey"] for p in world.east2.created[0]["Parameters"]}
    assert "HostedZoneId" not in keys


# ---------------------------------------------------------------------------
# 3.9 Deploy core: one root change set with nested change sets
# ---------------------------------------------------------------------------
def test_create_path_runs_the_steps_in_order_and_executes_only_the_root(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.deployer().deploy()
    root = world.stack("root")
    names = [entry[0] for entry in world.log]
    order = [
        "acm_describe",
        "list_user_pools",
        "package",
        "create_change_set",
        "get_template",
        "execute_change_set",
    ]
    assert [names.index(step) for step in order] == sorted(names.index(step) for step in order)
    assert world.operations("create_change_set") == [root]
    assert world.operations("execute_change_set") == [root]
    assert world.east1.created == []
    out = capsys.readouterr().out
    assert f"COGNITO_USER_POOL_ID={POOL}" in out


def test_no_template_is_read_from_a_nested_change_set_before_it_is_complete(
    world: World,
) -> None:
    world.east2.nested_pending = {"AuthStack": 2, "AuthBffStack": 1, "FrontendStack": 3}
    world.deployer().deploy()
    latest: dict[str, str] = {}
    reads = 0
    for entry in world.log:
        if entry[0] == "describe_nested":
            latest[entry[1]] = entry[2]
        elif entry[0] == "get_template":
            reads += 1
            assert latest.get(entry[1]) == "CREATE_COMPLETE", entry
    assert reads == 3
    assert world.operations("execute_change_set") == [world.stack("root")]


def test_a_nested_change_set_that_never_completes_is_refused_without_reading_a_template(
    world: World,
) -> None:
    world.east2.nested_pending = {"AuthStack": 10_000}
    with pytest.raises(cfn_deploy.DeployError, match="guard refused"):
        world.deployer().deploy()
    assert world.operations("get_template") == []
    assert world.operations("execute_change_set") == []


def test_the_change_set_is_the_packaged_root_with_nested_stacks_and_checked_inputs(
    world: World,
) -> None:
    world.deployer().deploy()
    created = world.east2.created[0]
    assert created["ChangeSetType"] == "CREATE"
    assert created["IncludeNestedStacks"] is True
    assert created["Capabilities"] == [
        "CAPABILITY_IAM",
        "CAPABILITY_NAMED_IAM",
        "CAPABILITY_AUTO_EXPAND",
    ]
    assert created["TemplateBody"] == "packaged root text\n"
    assert "TemplateURL" not in created
    assert {"Key": "env-type", "Value": "dev"} in created["Tags"]
    assert len(created["Tags"]) == 5
    parameters = {p["ParameterKey"]: p["ParameterValue"] for p in created["Parameters"]}
    assert parameters["AlertEmail"] == EMAIL
    assert parameters["DomainName"] == DEV_DOMAIN
    assert parameters["PermissionsBoundaryName"] == "iamp-useast2-baseline-boundary-org"
    assert parameters["TagRepoName"] == "over-engineered-simple-calculator-webpage"
    assert "WebAclArn" in parameters and parameters["WebAclArn"] == ""
    assert "DisableRollback" not in created and "OnStackFailure" not in created


def test_prod_passes_the_web_acl_variable(capsys: pytest.CaptureFixture[str]) -> None:
    world = World("prod")
    world.deployer().deploy()
    parameters = {
        p["ParameterKey"]: p["ParameterValue"] for p in world.east2.created[0]["Parameters"]
    }
    assert parameters["WebAclArn"] == WAF
    assert parameters["DomainName"] == PROD_DOMAIN
    assert WAF not in capsys.readouterr().out


def test_update_of_an_existing_root_uses_an_update_change_set(world: World) -> None:
    world.deploy_root_now()
    world.deployer().deploy()
    assert world.east2.created[0]["ChangeSetType"] == "UPDATE"


def test_review_only_never_executes_and_leaves_no_change_set_or_empty_root(
    world: World,
) -> None:
    world.deployer().deploy(review_only=True)
    assert world.operations("execute_change_set") == []
    assert world.operations("delete_change_set") == [world.stack("root")]
    assert world.operations("delete_stack") == [world.stack("root")]
    assert world.stack("root") not in world.east2.stacks
    assert world.east2.change_sets == {}


def test_review_only_keeps_an_existing_root_and_deletes_only_the_change_set(world: World) -> None:
    world.deploy_root_now()
    world.deployer().deploy(review_only=True)
    assert world.operations("delete_change_set") == [world.stack("root")]
    assert world.operations("delete_stack") == []
    assert world.east2.stacks[world.stack("root")]["status"] == "UPDATE_COMPLETE"


def test_review_only_does_not_harden_publish_or_verify(world: World) -> None:
    world.deployer().deploy(review_only=True)
    assert world.ssm.calls == [] and world.s3.keys == []
    assert world.operations("termination_protection") == []


def test_refused_change_set_is_deleted_with_the_empty_root_and_stops_the_run(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.east2.nested_changes["FrontendStack"] = [add_change("Modify", "True", "AWS::X::Y")]
    with pytest.raises(cfn_deploy.DeployError, match="guard refused"):
        world.deployer().deploy()
    assert world.operations("execute_change_set") == []
    assert world.operations("delete_change_set") == [world.stack("root")]
    assert world.operations("delete_stack") == [world.stack("root")]
    assert "Replacement=True" in capsys.readouterr().out


def test_refused_update_change_set_keeps_the_existing_root(world: World) -> None:
    world.deploy_root_now()
    world.east2.nested_changes["AuthStack"] = [add_change("Remove")]
    with pytest.raises(cfn_deploy.DeployError, match="guard refused"):
        world.deployer().deploy()
    assert world.operations("delete_change_set") == [world.stack("root")]
    assert world.operations("delete_stack") == []
    assert world.stack("root") in world.east2.stacks


def test_the_empty_root_is_deleted_only_in_review_in_progress(world: World) -> None:
    world.deploy_root_now("UPDATE_COMPLETE")
    world.east2.nested_changes["AuthStack"] = [add_change("Remove")]
    with pytest.raises(cfn_deploy.DeployError):
        world.deployer().deploy()
    assert world.operations("delete_stack") == []
    first = World()
    first.east2.nested_changes["AuthStack"] = [add_change("Remove")]
    with pytest.raises(cfn_deploy.DeployError):
        first.deployer().deploy()
    assert first.operations("delete_stack") == [first.stack("root")]


def test_template_integrity_mismatch_refuses_and_deletes_the_change_set(world: World) -> None:
    nested = world.east2.nested_id("FrontendStack")
    world.east2.templates[(nested, "Original")] = "frontend: tampered\n"
    with pytest.raises(cfn_deploy.DeployError, match="differs from the uploaded"):
        world.deployer().deploy()
    assert world.operations("execute_change_set") == []
    assert world.operations("delete_change_set") == [world.stack("root")]
    assert world.operations("delete_stack") == [world.stack("root")]


def test_packaging_error_stops_before_any_change_set(world: World) -> None:
    world.package_error = cfn_package.PackageError("sam build failed")
    with pytest.raises(cfn_deploy.DeployError, match="sam build failed"):
        world.deployer().deploy()
    assert world.operations("create_change_set") == []


def test_oversized_packaged_root_is_refused_before_the_change_set(world: World) -> None:
    deployer = world.deployer()
    deployer.files = lambda path: (
        "x" * 51201 if path.name == "packaged-root.yaml" else world.files(path)
    )
    with pytest.raises(cfn_deploy.DeployError, match="larger than 51200"):
        deployer.deploy()
    assert world.operations("create_change_set") == []


def test_no_changes_executes_nothing_and_deletes_the_change_set(world: World) -> None:
    world.deploy_root_now()
    world.east2.no_changes.add(world.stack("root"))
    world.deployer().deploy()
    assert world.operations("execute_change_set") == []
    assert world.operations("delete_change_set") == [world.stack("root")]


def test_cname_conflict_in_a_nested_stack_names_the_domain_and_the_dependency(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.east2.failed_execution.add(world.stack("root"))
    frontend = world.nested_physical("FrontendStack")
    world.east2.events_by_stack[frontend] = [
        {
            "LogicalResourceId": "Distribution",
            "ResourceStatus": "CREATE_FAILED",
            "ResourceStatusReason": "CNAMEAlreadyExists: alias already associated",
        }
    ]
    with pytest.raises(cfn_deploy.DeployError) as raised:
        world.deployer().deploy()
    message = str(raised.value)
    assert DEV_DOMAIN in message and "D4" in message and "CNAMEAlreadyExists" in message
    assert "Distribution CREATE_FAILED" in capsys.readouterr().out


def test_other_failed_execution_is_reported_with_the_failed_events(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.east2.failed_execution.add(world.stack("root"))
    world.east2.events = [
        {
            "LogicalResourceId": "Boom",
            "ResourceStatus": "CREATE_FAILED",
            "ResourceStatusReason": "x",
        }
    ]
    with pytest.raises(cfn_deploy.DeployError) as raised:
        world.deployer().deploy()
    assert "D4" not in str(raised.value)
    assert "Boom CREATE_FAILED" in capsys.readouterr().out


def test_failed_events_hide_account_ids_and_the_support_email(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.east2.failed_execution.add(world.stack("root"))
    world.east2.events = [
        {
            "LogicalResourceId": "Boom",
            "ResourceStatus": "CREATE_FAILED",
            "ResourceStatusReason": f"denied for 123456789012 and {EMAIL}",
        }
    ]
    with pytest.raises(cfn_deploy.DeployError):
        world.deployer().deploy()
    out = capsys.readouterr().out
    assert "123456789012" not in out and EMAIL not in out and "Boom CREATE_FAILED" in out


def test_code_sha_mismatch_is_red_and_nothing_is_published(world: World) -> None:
    world.lambda_.sha = "other"
    with pytest.raises(cfn_deploy.DeployError, match="CodeSha256"):
        world.deployer().deploy()
    assert world.ssm.parameters == {}


def test_code_sha_is_read_from_the_uploaded_bff_zip(world: World) -> None:
    world.deployer().deploy()
    assert world.s3.keys == [("artifacts-bucket-fake", "prefix/abc")]


def test_dev_recovery_deletes_only_the_rollback_complete_root_and_creates_it_again(
    world: World,
) -> None:
    world.east2.add_stack(world.stack("root"), "ROLLBACK_COMPLETE")
    world.deployer().deploy(recover=True)
    assert world.operations("delete_stack") == [world.stack("root")]
    assert world.east2.created[0]["ChangeSetType"] == "CREATE"


def test_recovery_waits_for_the_delete_not_for_a_stale_status(world: World) -> None:
    world.east2.delete_lag = 2
    world.east2.add_stack(world.stack("root"), "ROLLBACK_COMPLETE")
    world.deployer().deploy(recover=True)
    assert world.east2.created[0]["ChangeSetType"] == "CREATE"


def test_recovery_is_refused_in_prod() -> None:
    world = World("prod")
    with pytest.raises(cfn_deploy.DeployError, match="only allowed in dev"):
        world.deployer().deploy(recover=True)
    assert world.log == []


def test_recovery_never_touches_other_failed_states(world: World) -> None:
    world.east2.add_stack(world.stack("root"), "UPDATE_ROLLBACK_FAILED")
    with pytest.raises(cfn_deploy.DeployError, match="UPDATE_ROLLBACK_FAILED"):
        world.deployer().deploy(recover=True)
    assert world.operations("delete_stack") == []


def test_recovery_delete_error_is_a_deploy_error(world: World) -> None:
    world.east2.add_stack(world.stack("root"), "ROLLBACK_COMPLETE")
    world.east2.delete_stack = failing  # type: ignore[method-assign]
    with pytest.raises(cfn_deploy.DeployError, match="AccessDenied"):
        world.deployer().deploy(recover=True)


def test_recovery_force_deletes_the_secret_the_rollback_left_pending(world: World) -> None:
    world.secrets = FakeSecrets({"Name": "x", "DeletedDate": "2026-12-01"})
    world.east2.add_stack(world.stack("root"), "ROLLBACK_COMPLETE")
    world.deployer().deploy(recover=True)
    assert world.secrets.forced == ["sm-useast2-oecalc-auth-app-client-dev"]
    assert world.east2.created[0]["ChangeSetType"] == "CREATE"


def test_recovery_leaves_an_active_secret_alone(world: World) -> None:
    world.secrets = FakeSecrets({"Name": "x"})
    world.east2.add_stack(world.stack("root"), "ROLLBACK_COMPLETE")
    world.deployer().deploy(recover=True)
    assert world.secrets.forced == []


def test_recovery_in_prod_never_reaches_the_secret() -> None:
    world = World("prod")
    world.secrets = FakeSecrets({"Name": "x", "DeletedDate": "2026-12-01"})
    world.east2.add_stack(world.stack("root"), "ROLLBACK_COMPLETE")
    with pytest.raises(cfn_deploy.DeployError):
        world.deployer().deploy(recover=True)
    assert world.secrets.forced == []


def test_review_only_refuses_recovery(world: World) -> None:
    with pytest.raises(cfn_deploy.DeployError, match="cannot be combined"):
        world.deployer().deploy(recover=True, review_only=True)


@pytest.mark.parametrize(
    "status",
    [
        "CREATE_IN_PROGRESS",
        "DELETE_FAILED",
        "DELETE_IN_PROGRESS",
        "ROLLBACK_COMPLETE",
        "ROLLBACK_FAILED",
        "UPDATE_IN_PROGRESS",
        "UPDATE_ROLLBACK_FAILED",
    ],
)
def test_bad_root_status_is_refused_before_packaging(world: World, status: str) -> None:
    world.east2.add_stack(world.stack("root"), status)
    with pytest.raises(cfn_deploy.DeployError, match=status):
        world.deployer().deploy()
    assert ("package",) not in world.log


def test_prod_prints_a_drift_report_of_an_existing_root_and_dev_does_not(
    capsys: pytest.CaptureFixture[str],
) -> None:
    prod = World("prod")
    prod.deploy_root_now()
    prod.east2.drift = [
        {
            "LogicalResourceId": "AuthStack",
            "ResourceType": "AWS::CloudFormation::Stack",
            "StackResourceDriftStatus": "MODIFIED",
        }
    ]
    prod.deployer().deploy()
    assert "drift report, 1 resources drifted" in capsys.readouterr().out
    dev = World()
    dev.deploy_root_now()
    dev.deployer().deploy()
    assert "drift" not in capsys.readouterr().out
    assert dev.operations("detect_stack_drift") == []


# Evidence mode (A19) --------------------------------------------------------------------------
def test_evidence_prints_the_od10_1_evidence_and_never_executes(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.deployer().deploy(review_only=True, evidence=True)
    out = capsys.readouterr().out
    assert "root change set status: CREATE_COMPLETE" in out
    for logical in ("AuthStack", "AuthBffStack", "FrontendStack"):
        assert f"{logical} change set status: CREATE_COMPLETE" in out
    assert "AWS::Lambda::Function" in out and "integrity: ok" in out
    assert world.operations("execute_change_set") == []
    assert world.operations("delete_change_set") == [world.stack("root")]
    assert world.operations("delete_stack") == [world.stack("root")]


def test_evidence_prints_status_and_reason_of_each_nested_set_and_says_when_one_is_not_listed(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.east2.nested_status["AuthStack"] = "FAILED"
    world.east2.nested_reason["AuthStack"] = "The submitted information didn't contain changes."
    world.east2.unlisted = {"FrontendStack"}
    with pytest.raises(cfn_deploy.DeployError):
        world.deployer().deploy(review_only=True, evidence=True)
    out = capsys.readouterr().out
    assert "AuthStack change set status: FAILED (The submitted information didn't" in out
    assert "AuthBffStack change set status: CREATE_COMPLETE" in out
    assert "FrontendStack change set: not listed in the root change set" in out


def test_evidence_waits_for_a_pending_nested_set_before_reporting_it(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.east2.nested_pending = {"AuthBffStack": 2}
    world.deployer().deploy(review_only=True, evidence=True)
    assert "AuthBffStack change set status: CREATE_COMPLETE" in capsys.readouterr().out


def test_evidence_uses_a_placeholder_certificate_arn_and_skips_the_fail_fast_check(
    world: World,
) -> None:
    world.east1.stacks.clear()
    world.deployer().deploy(review_only=True, evidence=True)
    assert "acm_describe" not in [entry[0] for entry in world.log]
    parameters = {
        p["ParameterKey"]: p["ParameterValue"] for p in world.east2.created[0]["Parameters"]
    }
    arn = parameters["CertificateArn"]
    assert arn.startswith("arn:aws:acm:us-east-1:123456789012:certificate/")
    assert arn != CERT_ARN


def test_evidence_is_refused_for_prod_and_without_review_only() -> None:
    prod = World("prod")
    with pytest.raises(cfn_deploy.DeployError, match="only allowed in dev"):
        prod.deployer().deploy(review_only=True, evidence=True)
    assert prod.log == []
    dev = World()
    with pytest.raises(cfn_deploy.DeployError, match="needs --review-only"):
        dev.deployer().deploy(evidence=True)
    assert dev.log == []


def test_evidence_without_a_lambda_function_in_the_processed_template_is_red(
    world: World,
) -> None:
    nested = world.east2.nested_id("AuthBffStack")
    world.east2.templates[(nested, "Processed")] = json.dumps(
        {"Resources": {"Role": {"Type": "AWS::IAM::Role"}}}
    )
    with pytest.raises(cfn_deploy.DeployError, match="OD10-1"):
        world.deployer().deploy(review_only=True, evidence=True)
    assert world.operations("execute_change_set") == []
    assert world.operations("delete_stack") == [world.stack("root")]


def test_evidence_with_a_failed_nested_change_set_is_red_and_cleans_up(world: World) -> None:
    world.east2.nested_status["AuthBffStack"] = "FAILED"
    with pytest.raises(cfn_deploy.DeployError):
        world.deployer().deploy(review_only=True, evidence=True)
    assert world.operations("execute_change_set") == []
    assert world.stack("root") not in world.east2.stacks


# Waits and failures --------------------------------------------------------------------------
def test_change_set_that_never_finishes_times_out(world: World) -> None:
    world.east2.change_set_state[world.stack("root")] = ("CREATE_IN_PROGRESS", "")
    with pytest.raises(cfn_deploy.DeployError, match="timed out"):
        world.deployer().deploy()


def test_failed_change_set_other_than_no_changes_stops_the_run_and_deletes_the_shell(
    world: World,
) -> None:
    world.east2.change_set_state[world.stack("root")] = ("FAILED", "template error")
    with pytest.raises(cfn_deploy.DeployError, match="failed"):
        world.deployer().deploy()
    assert world.operations("execute_change_set") == []
    assert world.operations("delete_stack") == [world.stack("root")]


def test_stack_that_never_finishes_times_out(world: World) -> None:
    world.east2.stuck.add(world.stack("root"))
    with pytest.raises(cfn_deploy.DeployError, match="timed out"):
        world.deployer().deploy()


@pytest.mark.parametrize("existing", [True, False])
def test_deploy_waits_for_the_execution_not_for_a_stale_status(
    world: World, existing: bool
) -> None:
    world.east2.lag_polls = 3
    if existing:
        world.deploy_root_now()
    world.deployer().deploy()
    assert world.east2.stale_served == 0
    assert len(world.operations("execute_change_set")) == 1


def test_execution_wait_uses_the_change_set_id_so_a_consumed_create_still_resolves(
    world: World,
) -> None:
    world.deployer().deploy()
    assert world.east2.consumed
    with pytest.raises(ClientError, match="ChangeSetNotFoundException"):
        world.east2.describe_change_set(
            StackName=world.stack("root"), ChangeSetName=world.east2.created[0]["ChangeSetName"]
        )


@pytest.mark.parametrize(
    ("kind", "status", "passes"),
    [
        ("CREATE", "CREATE_COMPLETE", True),
        ("CREATE", "CREATE_IN_PROGRESS", True),
        ("CREATE", "ROLLBACK_COMPLETE", False),
        ("UPDATE", "UPDATE_COMPLETE", False),
    ],
)
def test_change_set_gone_during_the_execution_wait(
    world: World, monkeypatch: pytest.MonkeyPatch, kind: str, status: str, passes: bool
) -> None:
    entry = world.deployer().entry_of("root")
    world.east2.add_stack(entry["stack"], status)
    world.east2.change_set_ids["gone"] = (entry["stack"], "x")
    world.east2.consumed.add(entry["stack"])

    def missing(**_: str) -> dict[str, str]:
        raise client_error("ChangeSetNotFoundException")

    monkeypatch.setattr(world.east2, "describe_change_set", missing)
    deployer = world.deployer()
    if passes:
        deployer.wait_execution(entry, "gone", 60, kind)
    else:
        with pytest.raises(cfn_deploy.DeployError, match="cannot read the execution"):
            deployer.wait_execution(entry, "gone", 60, kind)


# Input validation -----------------------------------------------------------------------------
def with_config(world: World, edit: Callable[[dict[str, Any]], object]) -> cfn_deploy.Deployer:
    def files(path: Path) -> str:
        text = world.files(path)
        if path.name != "dev-us-east-2.json":
            return text
        config = json.loads(text)
        edit(config)
        return json.dumps(config)

    deployer = world.deployer()
    deployer.files = files
    return deployer


@pytest.mark.parametrize("tag", ["team-owner", "project-name", "app-name", "repo-name", "env-type"])
def test_missing_mandatory_tag_is_named(world: World, tag: str) -> None:
    deployer = with_config(world, lambda config: config["Tags"].pop(tag))
    with pytest.raises(cfn_deploy.DeployError, match=tag):
        deployer.deploy()
    assert world.log == []


def test_tag_env_type_must_match_the_environment(world: World) -> None:
    deployer = with_config(world, lambda config: config["Tags"].update({"env-type": "prod"}))
    with pytest.raises(cfn_deploy.DeployError, match="env-type"):
        deployer.deploy()


@pytest.mark.parametrize("key", ["DomainName", "RegionCode", "Context", "PermissionsBoundaryName"])
def test_missing_required_parameter_is_named(world: World, key: str) -> None:
    deployer = with_config(world, lambda config: config["Parameters"].pop(key))
    with pytest.raises(cfn_deploy.DeployError, match=key):
        deployer.deploy()
    assert world.log == []


def test_parameter_file_of_another_environment_is_refused(world: World) -> None:
    deployer = with_config(world, lambda config: config["Parameters"].update({"EnvType": "prod"}))
    with pytest.raises(cfn_deploy.DeployError, match="EnvType"):
        deployer.deploy()


@pytest.mark.parametrize("missing", ["SUPPORT_EMAIL"])
def test_missing_variable_is_named_and_stops_before_any_call(world: World, missing: str) -> None:
    environ = world.environ()
    del environ[missing]
    with pytest.raises(cfn_deploy.DeployError, match=missing):
        world.deployer(environ).deploy()
    assert world.log == []


def test_prod_requires_the_web_acl_variable() -> None:
    world = World("prod")
    environ = world.environ()
    del environ["WAF_WEB_ACL_ARN"]
    with pytest.raises(cfn_deploy.DeployError, match="WAF_WEB_ACL_ARN"):
        world.deployer(environ).deploy()
    assert world.log == []


# Review only and parameters-env ---------------------------------------------------------------
def test_dev_rehearsal_with_prod_values_uses_them_and_never_executes(world: World) -> None:
    """Needs `world.acm.domain = PROD_DOMAIN`: a real dev certificate covers the dev domain only,
    so with a real dev account the pair (dev, prod) passes the certificate check only through
    `--evidence`, which uses a placeholder certificate."""
    environ = {**world.environ(), "WAF_WEB_ACL_ARN": WAF}
    world.acm.domain = PROD_DOMAIN
    world.deployer(environ, "prod").deploy(review_only=True)
    created = {p["ParameterKey"]: p["ParameterValue"] for p in world.east2.created[0]["Parameters"]}
    assert created["EnvType"] == "prod" and created["WebAclArn"] == WAF
    assert world.operations("execute_change_set") == []


def test_dev_with_prod_values_requires_review_only(world: World) -> None:
    environ = {**world.environ(), "WAF_WEB_ACL_ARN": WAF}
    with pytest.raises(cfn_deploy.DeployError, match="needs --review-only"):
        world.deployer(environ, "prod").deploy()


def test_prod_with_dev_values_is_refused() -> None:
    with pytest.raises(cfn_deploy.DeployError, match="not allowed"):
        World("prod").deployer(parameters_env="dev")


def test_parameters_env_equal_to_env_is_the_default(world: World) -> None:
    world.deployer(parameters_env="dev").deploy(review_only=True)
    first = {p["ParameterKey"]: p["ParameterValue"] for p in world.east2.created[0]["Parameters"]}
    assert first["EnvType"] == "dev"


# Command line ---------------------------------------------------------------------------------
def test_main_deploy_returns_0_and_1_on_refusal(world: World) -> None:
    assert run_main(world, ["deploy", "--env", "dev"]) == 0
    refused = World()
    refused.east2.nested_changes["AuthStack"] = [add_change("Remove")]
    assert run_main(refused, ["deploy", "--env", "dev"]) == 1


def test_main_review_only_and_evidence(world: World) -> None:
    assert run_main(world, ["deploy", "--env", "dev", "--review-only", "--evidence"]) == 0
    assert world.operations("execute_change_set") == []
    assert run_main(World("prod"), ["deploy", "--env", "prod", "--review-only", "--evidence"]) == 1


def test_main_error_line_hides_the_support_email(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.package_error = cfn_package.PackageError(f"failed for {EMAIL}")
    assert run_main(world, ["deploy", "--env", "dev"]) == 1
    assert EMAIL not in capsys.readouterr().out


def test_the_profile_is_appended_to_every_sam_command_and_never_changes_without_one() -> None:
    sam: list[list[str]] = []

    class FakePackager:
        hidden = ("hidden-bucket",)

        def __init__(self, env: str, factory: Any, runner: Any, environ: Any, **_: Any) -> None:
            self.runner = runner

        def package(self) -> Any:
            self.runner(["sam", "build"])
            self.runner(["sam", "package"])
            raise cfn_package.PackageError("stop here")

    def run_sam(profile: str | None) -> cfn_deploy.Deployer:
        world = World()
        deployer = world.deployer()
        deployer.profile = profile

        def record(command: list[str]) -> subprocess.CompletedProcess[str]:
            sam.append(command)
            return world.runner(command)

        deployer.runner = record
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(cfn_package, "Packager", FakePackager)
            with pytest.raises(cfn_package.PackageError):
                deployer.default_package()
        return deployer

    deployer = run_sam("rehearsal")
    assert sam == [
        ["sam", "build", "--profile", "rehearsal"],
        ["sam", "package", "--profile", "rehearsal"],
    ]
    assert deployer.hidden_extra == ("hidden-bucket",)
    sam.clear()
    run_sam(None)
    assert sam == [["sam", "build"], ["sam", "package"]]


def test_the_web_acl_and_certificate_arns_are_hidden_in_error_text() -> None:
    world = World("prod")
    deployer = world.deployer()
    deployer.hidden_arns = (CERT_ARN,)
    text = deployer.redact(f"bad {WAF} and {CERT_ARN}")
    assert WAF not in text and CERT_ARN not in text


def test_unknown_profile_exits_1_with_a_message(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(profile: str | None) -> Any:
        raise ProfileNotFound(profile=str(profile))

    monkeypatch.setattr(cfn_deploy, "make_client_factory", broken)
    assert cfn_deploy.main(["deploy", "--env", "dev", "--profile", "nope"]) == 1
    assert "AWS configuration error" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 3.10 Post-steps: prod hardening, alias publication, outputs
# ---------------------------------------------------------------------------
ROOT_POLICY = json.loads((REPO / "templates" / "stack-policy-root-prod.json").read_text("utf-8"))
AUTH_POLICY = json.loads((REPO / "templates" / "stack-policy-auth-prod.json").read_text("utf-8"))
FRONTEND_POLICY = json.loads(
    (REPO / "templates" / "stack-policy-frontend-prod.json").read_text("utf-8")
)


def test_prod_hardening_runs_after_the_execute_and_in_order() -> None:
    world = World("prod")
    world.deployer().deploy()
    root = world.stack("root")
    hardening = [e for e in world.log if e[0] in ("termination_protection", "set_stack_policy")]
    assert hardening == [
        ("termination_protection", root, "True"),
        ("set_stack_policy", root),
        ("set_stack_policy", world.nested_physical("AuthStack")),
        ("set_stack_policy", world.nested_physical("FrontendStack")),
    ]
    names = [e[0] for e in world.log]
    assert names.index("execute_change_set") < names.index("termination_protection")
    assert json.loads(world.east2.policies[root]) == ROOT_POLICY
    assert json.loads(world.east2.policies[world.nested_physical("AuthStack")]) == AUTH_POLICY
    assert (
        json.loads(world.east2.policies[world.nested_physical("FrontendStack")]) == FRONTEND_POLICY
    )
    assert world.nested_physical("AuthBffStack") not in world.east2.policies


def test_dev_has_no_hardening(world: World) -> None:
    world.deployer().deploy()
    assert world.operations("termination_protection") == []
    assert world.operations("set_stack_policy") == []


def test_review_only_in_prod_hardens_nothing() -> None:
    world = World("prod")
    world.deployer().deploy(review_only=True)
    assert world.operations("termination_protection") == []


def test_refused_nested_policy_is_a_warning_naming_ad_p1_and_the_run_continues(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = World("prod")
    world.east2.refused_policies = {world.nested_physical("AuthStack")}
    world.deployer().deploy()
    out = capsys.readouterr().out
    assert "AD-P1 applies" in out and "AuthStack" in out
    assert world.nested_physical("FrontendStack") in world.east2.policies
    assert f"COGNITO_USER_POOL_ID={POOL}" in out
    assert world.ssm.parameters


def test_nested_policy_that_cannot_be_read_back_is_also_ad_p1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = World("prod")
    world.east2.ignored_policies = {world.nested_physical("FrontendStack")}
    world.deployer().deploy()
    out = capsys.readouterr().out
    assert "AD-P1 applies" in out and "FrontendStack" in out
    assert world.ssm.parameters


NESTED_POLICY_FAILURES = [
    client_error("Throttling", "Rate exceeded", "SetStackPolicy"),
    client_error("AccessDenied", "denied for 123456789012", "SetStackPolicy"),
    client_error("ValidationError", "Template format error: unrelated", "SetStackPolicy"),
    client_error("ValidationError", "the stack policy is malformed", "SetStackPolicy"),
    BotoCoreError(),
]


@pytest.mark.parametrize("error", NESTED_POLICY_FAILURES, ids=lambda e: type(e).__name__)
def test_a_nested_policy_error_that_is_not_the_refusal_fails_the_prod_run(
    error: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World("prod")
    world.east2.policy_errors = {world.nested_physical("AuthStack"): error}
    with pytest.raises(cfn_deploy.DeployError, match="AuthStack") as raised:
        world.deployer().deploy()
    assert "AD-P1" not in capsys.readouterr().out
    assert "123456789012" not in str(raised.value)
    assert world.ssm.parameters == {}


def test_a_nested_policy_read_back_that_fails_fails_the_prod_run() -> None:
    world = World("prod")
    auth = world.nested_physical("AuthStack")
    world.east2.read_errors = {auth: client_error("AccessDenied", "no", "GetStackPolicy")}
    with pytest.raises(cfn_deploy.DeployError, match="AuthStack"):
        world.deployer().deploy()


def test_a_broken_nested_policy_file_fails_the_prod_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = World("prod")

    def files(path: Path) -> str:
        if path.name == "stack-policy-auth-prod.json":
            return json.dumps({"Statement": []})
        return world.files(path)

    deployer = world.deployer()
    deployer.files = files
    with pytest.raises(cfn_deploy.DeployError, match="must hold one Allow"):
        deployer.deploy()
    assert "AD-P1" not in capsys.readouterr().out


def test_root_policy_refusal_is_a_failure_and_nothing_is_published() -> None:
    world = World("prod")
    world.east2.refused_policies = {world.stack("root")}
    with pytest.raises(cfn_deploy.DeployError, match="cannot protect"):
        world.deployer().deploy()
    assert world.ssm.parameters == {}


def test_root_policy_that_is_not_read_back_is_a_failure() -> None:
    world = World("prod")
    world.east2.ignored_policies = {world.stack("root")}
    with pytest.raises(cfn_deploy.DeployError, match="read back"):
        world.deployer().deploy()
    assert world.ssm.parameters == {}


def test_the_alias_kind_is_published_from_the_root_output_after_success(world: World) -> None:
    world.deployer().deploy()
    base = "/oecalc/dev/dns-contract/webpage"
    assert sorted(world.ssm.parameters) == [
        f"{base}/manifests/alias",
        f"{base}/records/alias-web-a",
        f"{base}/records/alias-web-aaaa",
    ]
    record = json.loads(world.ssm.parameters[f"{base}/records/alias-web-a"])
    assert record["alias"]["dns_name"] == DISTRIBUTION and record["name"] == DEV_DOMAIN


def test_the_alias_is_published_even_when_the_root_had_no_changes(world: World) -> None:
    world.deploy_root_now()
    world.east2.no_changes.add(world.stack("root"))
    world.deployer().deploy()
    assert "/oecalc/dev/dns-contract/webpage/manifests/alias" in world.ssm.parameters


@pytest.mark.parametrize("failure", ["guard", "execution", "sha"])
def test_the_alias_is_never_published_after_a_failure(failure: str) -> None:
    world = World()
    if failure == "guard":
        world.east2.nested_changes["AuthStack"] = [add_change("Remove")]
    elif failure == "execution":
        world.east2.failed_execution.add(world.stack("root"))
    else:
        world.lambda_.sha = "other"
    with pytest.raises(cfn_deploy.DeployError):
        world.deployer().deploy()
    assert world.ssm.parameters == {} and world.ssm.calls == []


def test_a_failed_publication_fails_the_run(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.ssm.errors[("put_parameter", "/oecalc/dev/dns-contract/webpage/records/alias-web-a")] = (
        client_error("AccessDenied")
    )
    with pytest.raises(cfn_deploy.DeployError, match="alias contract"):
        world.deployer().deploy()
    assert "COGNITO_USER_POOL_ID" not in capsys.readouterr().out


def test_the_contract_table_and_document_go_to_the_files_named_by_the_environment(
    world: World, tmp_path: Path
) -> None:
    summary, document = tmp_path / "summary.md", tmp_path / "contract.json"
    environ = {
        **world.environ(),
        "GITHUB_STEP_SUMMARY": str(summary),
        "CONTRACT_DOCUMENT": str(document),
    }
    world.deployer(environ).deploy()
    text = summary.read_text(encoding="utf-8")
    assert "alias-web-aaaa" in text and "contract changed, apply the DNS repository" in text
    body = json.loads(document.read_text(encoding="utf-8"))
    assert body["manifests"]["alias"]["kind"] == "alias"
    assert "123456789012" not in text + document.read_text(encoding="utf-8")


def test_summary_has_the_three_cognito_names_last_and_no_arn_or_bucket(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.deployer().deploy()
    out = capsys.readouterr().out
    assert out.splitlines()[-3:] == [
        f"COGNITO_USER_POOL_ID={POOL}",
        f"COGNITO_APP_CLIENT_ID={CLIENT}",
        f"COGNITO_PUBLIC_APP_CLIENT_ID={PUBLIC_CLIENT}",
    ]
    assert "ISSUER_URL=https://cognito-idp.us-east-2.amazonaws.com/" in out
    assert "arn:" not in out and "web-bucket" not in out and CERT_ARN not in out
    assert EMAIL not in out


def test_summary_fails_naming_the_output_when_the_public_client_output_is_missing(
    world: World,
) -> None:
    del world.east2.outputs_on_create[world.stack("root")]["PublicAppClientId"]
    with pytest.raises(cfn_deploy.DeployError, match="PublicAppClientId"):
        world.deployer().deploy()


def test_an_arn_in_an_output_is_never_printed(world: World) -> None:
    world.east2.outputs_on_create[world.stack("root")]["IssuerUrl"] = "arn:aws:x:::leak"
    with pytest.raises(cfn_deploy.DeployError, match="IssuerUrl"):
        world.deployer().deploy()


def test_output_command_reads_root_outputs(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    run_main(world, ["deploy", "--env", "dev"])
    capsys.readouterr()
    for key, value in (("UserPoolId", POOL), ("WebBucketName", "web-bucket")):
        assert run_main(world, ["output", "--env", "dev", "--key", key]) == 0
        assert capsys.readouterr().out.strip() == value
    assert run_main(world, ["output", "--env", "dev", "--key", "Nope"]) == 1
    assert (
        run_main(world, ["output", "--env", "dev", "--unit", "cert", "--key", "CertificateArn"])
        == 0
    )


def test_the_policy_files_deny_replace_and_delete_of_the_protected_resources() -> None:
    expected = {
        "root": (ROOT_POLICY, {"AuthStack", "AuthBffStack", "FrontendStack"}),
        "auth": (AUTH_POLICY, {"UserPoolProd", "AppClient", "PublicAppClient", "AppClientSecret"}),
        "frontend": (FRONTEND_POLICY, {"Distribution", "WebBucket"}),
    }
    for policy, resources in expected.values():
        allow, deny = policy["Statement"]
        assert allow["Effect"] == "Allow" and allow["Action"] == "Update:*"
        assert deny["Effect"] == "Deny"
        assert set(deny["Action"]) == {"Update:Replace", "Update:Delete"}
        assert {r.split("/")[1] for r in deny["Resource"]} == resources


# check-nested-policy -----------------------------------------------------------------------------
ALLOW_ALL = {
    "Statement": [{"Effect": "Allow", "Action": "Update:*", "Principal": "*", "Resource": "*"}]
}


def test_nested_policy_check_sets_the_prod_policies_reads_them_back_and_restores(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.deploy_root_now()
    world.deployer().check_nested_policy()
    auth, frontend = world.nested_physical("AuthStack"), world.nested_physical("FrontendStack")
    calls = [e for e in world.log if e[0] == "set_stack_policy"]
    assert calls == [
        ("set_stack_policy", auth),
        ("set_stack_policy", auth),
        ("set_stack_policy", frontend),
        ("set_stack_policy", frontend),
    ]
    assert json.loads(world.east2.policies[auth]) == ALLOW_ALL
    assert json.loads(world.east2.policies[frontend]) == ALLOW_ALL
    assert capsys.readouterr().out.count("set and read back") == 2
    assert world.stack("root") not in world.east2.policies


def test_nested_policy_check_reports_a_refusal_and_continues_with_the_next_stack(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.deploy_root_now()
    auth = world.nested_physical("AuthStack")
    world.east2.refuse_first = {auth}
    world.deployer().check_nested_policy()
    out = capsys.readouterr().out
    assert "AD-P1 applies" in out and "AuthStack" in out
    assert auth not in world.east2.policies
    assert json.loads(world.east2.policies[world.nested_physical("FrontendStack")]) == ALLOW_ALL


def test_nested_policy_check_with_a_policy_that_is_not_kept_is_ad_p1_and_restores(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.deploy_root_now()
    frontend = world.nested_physical("FrontendStack")
    world.east2.ignore_first = {frontend}
    world.deployer().check_nested_policy()
    out = capsys.readouterr().out
    assert "AD-P1 applies" in out and "FrontendStack" in out
    assert json.loads(world.east2.policies[frontend]) == ALLOW_ALL


def test_nested_policy_check_with_an_unsure_set_tries_the_restore_and_names_the_stack(
    world: World,
) -> None:
    world.deploy_root_now()
    auth = world.nested_physical("AuthStack")
    world.east2.policy_errors = {auth: BotoCoreError()}
    with pytest.raises(cfn_deploy.DeployError, match="AuthStack.*by hand") as exc:
        world.deployer().check_nested_policy()
    assert "stack policy" in str(exc.value)


def test_nested_policy_check_with_an_unsure_set_restores_when_it_can(world: World) -> None:
    world.deploy_root_now()
    auth = world.nested_physical("AuthStack")
    world.east2.policy_errors = {auth: BotoCoreError()}
    original = world.east2.set_stack_policy
    attempts: list[str] = []

    def set_policy(StackName: str, StackPolicyBody: str) -> dict[str, Any]:
        attempts.append(StackName)
        if len(attempts) == 2:
            world.east2.policy_errors.clear()
        return original(StackName, StackPolicyBody)

    world.east2.set_stack_policy = set_policy  # type: ignore[method-assign]
    with pytest.raises(cfn_deploy.DeployError, match="AuthStack: nested stack policy failed"):
        world.deployer().check_nested_policy()
    assert json.loads(world.east2.policies[auth]) == ALLOW_ALL


@pytest.mark.parametrize(
    "error", [e for e in NESTED_POLICY_FAILURES if isinstance(e, ClientError)], ids=str
)
def test_nested_policy_check_fails_on_an_error_that_is_not_the_refusal_without_a_restore(
    world: World, error: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    world.deploy_root_now()
    auth = world.nested_physical("AuthStack")
    world.east2.policy_errors = {auth: error}
    with pytest.raises(cfn_deploy.DeployError, match="AuthStack") as exc:
        world.deployer().check_nested_policy()
    assert "restored" not in str(exc.value)
    assert "AD-P1" not in capsys.readouterr().out
    assert auth not in world.east2.policies
    assert world.nested_physical("FrontendStack") not in world.east2.policies


def test_nested_policy_that_was_set_and_cannot_be_restored_is_an_error(world: World) -> None:
    world.deploy_root_now()
    auth = world.nested_physical("AuthStack")
    original = world.east2.set_stack_policy
    attempts: list[str] = []

    def set_policy(StackName: str, StackPolicyBody: str) -> dict[str, Any]:
        attempts.append(StackName)
        if len(attempts) == 2:
            raise client_error("AccessDenied", "denied", "SetStackPolicy")
        return original(StackName, StackPolicyBody)

    world.east2.set_stack_policy = set_policy  # type: ignore[method-assign]
    with pytest.raises(cfn_deploy.DeployError, match="could not be restored"):
        world.deployer().check_nested_policy()
    assert attempts == [auth, auth]


def test_nested_policy_check_with_a_refusal_changes_nothing_and_does_not_restore(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.deploy_root_now()
    auth = world.nested_physical("AuthStack")
    world.east2.refused_policies = {auth}
    world.deployer().check_nested_policy()
    out = capsys.readouterr().out
    assert "AD-P1 applies" in out and "AuthStack" in out
    assert ("set_stack_policy", auth) not in world.log
    assert auth not in world.east2.policies
    assert json.loads(world.east2.policies[world.nested_physical("FrontendStack")]) == ALLOW_ALL


def test_nested_policy_check_denied_set_reports_the_denial_not_a_failed_restore(
    world: World,
) -> None:
    world.deploy_root_now()
    auth = world.nested_physical("AuthStack")
    world.east2.policy_errors = {auth: client_error("AccessDenied", "denied", "SetStackPolicy")}
    with pytest.raises(cfn_deploy.DeployError, match="AuthStack: nested stack policy failed") as e:
        world.deployer().check_nested_policy()
    assert "restored" not in str(e.value) and "by hand" not in str(e.value)
    assert ("set_stack_policy", auth) not in world.log
    assert auth not in world.east2.policies


def record_policy_bodies(world: World) -> dict[str, list[dict[str, Any]]]:
    bodies: dict[str, list[dict[str, Any]]] = {}
    original = world.east2.set_stack_policy

    def set_policy(StackName: str, StackPolicyBody: str) -> dict[str, Any]:
        bodies.setdefault(StackName, []).append(json.loads(StackPolicyBody))
        return original(StackName, StackPolicyBody)

    world.east2.set_stack_policy = set_policy  # type: ignore[method-assign]
    return bodies


def test_nested_policy_check_uses_the_dev_logical_ids_of_the_stateful_resources(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.deploy_root_now()
    bodies = record_policy_bodies(world)
    world.deployer().check_nested_policy()
    auth = world.nested_physical("AuthStack")
    denied = bodies[auth][0]["Statement"][1]["Resource"]
    assert "LogicalResourceId/UserPoolNonProd" in denied
    assert "LogicalResourceId/UserPoolProd" not in denied
    assert "LogicalResourceId/AppClient" in denied
    frontend = world.nested_physical("FrontendStack")
    assert bodies[frontend][0]["Statement"][1]["Resource"] == [
        "LogicalResourceId/Distribution",
        "LogicalResourceId/WebBucket",
    ]
    assert capsys.readouterr().out.count("set and read back") == 2


def test_nested_policy_check_names_the_ids_missing_from_the_nested_stack_before_setting(
    world: World,
) -> None:
    world.deploy_root_now()
    world.east2.nested_resources["AuthStack"] = ["UserPoolNonProd", "AppClient"]
    with pytest.raises(cfn_deploy.DeployError, match="AuthStack") as exc:
        world.deployer().check_nested_policy()
    assert "PublicAppClient" in str(exc.value) and "AppClientSecret" in str(exc.value)
    assert "restored" not in str(exc.value)
    assert [e for e in world.log if e[0] == "set_stack_policy"] == []


def test_nested_policy_error_message_is_included_and_masked(world: World) -> None:
    world.deploy_root_now()
    auth = world.nested_physical("AuthStack")
    world.east2.policy_errors = {
        auth: client_error("ValidationError", "Invalid policy for 123456789012 " + "x" * 400, "S")
    }
    with pytest.raises(cfn_deploy.DeployError, match="AuthStack") as exc:
        world.deployer().check_nested_policy()
    text = str(exc.value)
    assert "ValidationError" in text and "Invalid policy" in text
    assert "123456789012" not in text and len(text) < 400


def test_nested_policy_check_reads_every_page_of_the_nested_stack_resources(
    world: World,
) -> None:
    world.deploy_root_now()
    world.east2.nested_page_size = 1
    world.deployer().check_nested_policy()
    assert [e for e in world.log if e[0] == "set_stack_policy"].count(
        ("set_stack_policy", world.nested_physical("AuthStack"))
    ) == 2


def test_nested_policy_check_accepts_a_single_string_resource(world: World) -> None:
    world.deploy_root_now()
    bodies = record_policy_bodies(world)
    deployer = world.deployer()
    original = deployer.files

    def files(path: Path) -> str:
        text = original(path)
        if path.name != "stack-policy-frontend-prod.json":
            return text
        policy = json.loads(text)
        policy["Statement"][1]["Resource"] = "LogicalResourceId/Distribution"
        return json.dumps(policy)

    deployer.files = files
    deployer.check_nested_policy()
    frontend = world.nested_physical("FrontendStack")
    assert bodies[frontend][0]["Statement"][1]["Resource"] == ["LogicalResourceId/Distribution"]


def test_nested_policy_error_message_cannot_start_a_workflow_command(world: World) -> None:
    world.deploy_root_now()
    auth = world.nested_physical("AuthStack")
    world.east2.policy_errors = {
        auth: client_error("ValidationError", "bad policy\n::warning::injected", "S")
    }
    with pytest.raises(cfn_deploy.DeployError) as exc:
        world.deployer().check_nested_policy()
    assert "\n" not in str(exc.value) and "bad policy ::warning::injected" in str(exc.value)


def test_nested_policy_check_is_dev_only_and_needs_a_deployed_root() -> None:
    prod = World("prod")
    prod.deploy_root_now()
    with pytest.raises(cfn_deploy.DeployError, match="only allowed in dev"):
        prod.deployer().check_nested_policy()
    assert prod.log == []
    dev = World()
    with pytest.raises(cfn_deploy.DeployError, match="does not exist"):
        dev.deployer().check_nested_policy()


def test_main_check_nested_policy(world: World) -> None:
    world.deploy_root_now()
    assert run_main(world, ["check-nested-policy", "--env", "dev"]) == 0
    with pytest.raises(SystemExit) as exc:
        run_main(world, ["check-nested-policy", "--env", "prod"])
    assert exc.value.code == 2


# ---------------------------------------------------------------------------
# 3.12 Destroy (dev only): root with nested stacks, certificate stack, contract cleanup last
# ---------------------------------------------------------------------------
CONTRACT = "/oecalc/dev/dns-contract/webpage"
OTHER_CONTRACT = "/oecalc/dev/dns-contract/other-producer/records/alias-other"
FOREIGN_PARAMETER = "/oecalc/dev/dns-contract/webpage-extra/records/alias-extra"


def deployed_world() -> World:
    world = World()
    world.deploy_root_now("CREATE_COMPLETE")
    world.s3.versions = [{"Key": "index.html", "VersionId": "v1"}]
    world.secrets = FakeSecrets({"Name": "x", "DeletedDate": "2026-10-24"})
    world.ssm = FakeSsm(
        {
            f"{CONTRACT}/records/validation-web": "{}",
            f"{CONTRACT}/records/alias-web": "{}",
            f"{CONTRACT}/manifests/validation": "{}",
            f"{CONTRACT}/manifests/alias": "{}",
            OTHER_CONTRACT: "{}",
            FOREIGN_PARAMETER: "{}",
        }
    )
    return world


def trace_writes(world: World) -> None:
    """Record every write of the destroy in the shared log, in call order."""
    delete_objects, delete_parameter = world.s3.delete_objects, world.ssm.delete_parameter
    delete_secret = world.secrets.delete_secret

    def objects(Bucket: str, Delete: dict[str, Any]) -> dict[str, Any]:
        world.log.append(("empty_bucket", Bucket))
        return delete_objects(Bucket=Bucket, Delete=Delete)

    def parameter(**kwargs: Any) -> dict[str, Any]:
        world.log.append(("delete_parameter", kwargs["Name"]))
        return delete_parameter(**kwargs)

    def secret(SecretId: str, ForceDeleteWithoutRecovery: bool) -> dict[str, Any]:
        world.log.append(("delete_secret", SecretId))
        return delete_secret(SecretId=SecretId, ForceDeleteWithoutRecovery=True)

    world.s3.delete_objects = objects  # type: ignore[method-assign]
    world.ssm.delete_parameter = parameter  # type: ignore[method-assign]
    world.secrets.delete_secret = secret  # type: ignore[method-assign]


def test_destroy_runs_in_the_specified_order() -> None:
    world = deployed_world()
    trace_writes(world)
    world.deployer().destroy("destroy")
    kinds = [entry[0] for entry in world.log if entry[0] != "list_user_pools"]
    assert kinds == [
        "empty_bucket",
        "delete_stack",
        "delete_stack",
        "delete_secret",
        *["delete_parameter"] * 4,
    ]
    assert world.operations("delete_stack") == [world.stack("root"), world.stack("cert")]
    assert world.s3.deleted == [[{"Key": "index.html", "VersionId": "v1"}]]
    assert world.east2.stacks == {} and world.east1.stacks == {}


def test_contract_deletion_is_limited_to_the_webpage_sub_path() -> None:
    world = deployed_world()
    world.deployer().destroy("destroy")
    assert set(world.ssm.parameters) == {OTHER_CONTRACT, FOREIGN_PARAMETER}
    deleted = [name for op, name in world.ssm.calls if op == "delete_parameter"]
    assert len(deleted) == 4 and all(name.startswith(f"{CONTRACT}/") for name in deleted)


def test_contract_is_not_deleted_when_a_stack_deletion_fails() -> None:
    world = deployed_world()
    world.east1.delete_stack = failing  # type: ignore[method-assign]
    with pytest.raises(cfn_deploy.DeployError, match="AccessDenied"):
        world.deployer().destroy("destroy")
    assert [op for op, _ in world.ssm.calls if op == "delete_parameter"] == []
    assert world.secrets.forced == []


def test_contract_cleanup_failure_is_a_deploy_error() -> None:
    world = deployed_world()
    world.ssm.errors[("delete_parameter", f"{CONTRACT}/records/alias-web")] = client_error(
        "AccessDenied"
    )
    with pytest.raises(cfn_deploy.DeployError, match="contract"):
        world.deployer().destroy("destroy")


def test_destroy_with_nothing_left_still_cleans_the_contract() -> None:
    world = deployed_world()
    world.east2.stacks.clear()
    world.east1.stacks.clear()
    world.deployer().destroy("destroy")
    assert world.operations("delete_stack") == [] and world.s3.deleted == []
    assert set(world.ssm.parameters) == {OTHER_CONTRACT, FOREIGN_PARAMETER}


def test_retry_after_a_failed_contract_cleanup_finishes_the_job() -> None:
    world = deployed_world()
    name = f"{CONTRACT}/records/alias-web"
    world.ssm.errors[("delete_parameter", name)] = client_error("AccessDenied")
    with pytest.raises(cfn_deploy.DeployError, match="contract"):
        world.deployer().destroy("destroy")
    assert world.east2.stacks == {} and world.east1.stacks == {}
    del world.ssm.errors[("delete_parameter", name)]
    world.deployer().destroy("destroy")
    assert set(world.ssm.parameters) == {OTHER_CONTRACT, FOREIGN_PARAMETER}


def test_the_cloudformation_destroy_is_unconditional_and_guarded_by_the_owner_step() -> None:
    text = (REPO / ".github" / "workflows" / "destroy-dev.yml").read_text(encoding="utf-8")
    step = text.split("- name: CloudFormation destroy (plan or destroy)")[1].split("- name:")[0]
    assert "if:" not in step
    assert text.index("- name: Detect the owning tool") < text.index(
        "- name: CloudFormation destroy"
    )
    assert "Show the number of users" not in text


def test_destroy_with_only_the_certificate_stack_present() -> None:
    world = deployed_world()
    world.east2.stacks.clear()
    world.deployer().destroy("destroy")
    assert world.operations("delete_stack") == [world.stack("cert")]
    assert world.s3.deleted == [] and world.east1.stacks == {}


def test_a_missing_bucket_is_not_an_error_when_emptying() -> None:
    world = deployed_world()

    def missing(Bucket: str, **kwargs: Any) -> dict[str, Any]:
        raise client_error("NoSuchBucket")

    world.s3.list_object_versions = missing  # type: ignore[method-assign]
    world.deployer().destroy("destroy")
    assert world.east2.stacks == {}


def test_a_root_without_the_bucket_output_logs_that_nothing_was_emptied(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = deployed_world()
    del world.east2.stacks[world.stack("root")]["outputs"]["WebBucketName"]
    world.deployer().destroy("destroy")
    assert "no WebBucketName output" in capsys.readouterr().out
    assert world.s3.deleted == []


def test_a_contract_read_failure_stops_before_anything_is_deleted() -> None:
    world = deployed_world()
    world.ssm.errors[("get_parameters_by_path", CONTRACT)] = client_error("AccessDenied")
    for mode in ("plan", "destroy"):
        with pytest.raises(cfn_deploy.DeployError, match="contract"):
            world.deployer().destroy(mode)
    assert world.operations("delete_stack") == [] and world.s3.deleted == []


def test_bucket_is_emptied_before_the_root_stack_is_deleted() -> None:
    world = deployed_world()
    seen: list[int] = []
    original = world.east2.delete_stack

    def spy(StackName: str) -> dict[str, Any]:
        seen.append(len(world.s3.deleted))
        return original(StackName=StackName)

    world.east2.delete_stack = spy  # type: ignore[method-assign]
    world.deployer().destroy("destroy")
    assert seen == [1]


def test_destroy_is_refused_for_prod_before_any_call() -> None:
    prod = World("prod")
    with pytest.raises(cfn_deploy.DeployError, match="dev"):
        prod.deployer().destroy("destroy")
    assert prod.log == [] and prod.s3.deleted == [] and prod.ssm.calls == []


def test_empty_bucket_helper_refuses_other_environments() -> None:
    prod = World("prod")
    with pytest.raises(cfn_deploy.DeployError):
        prod.deployer().empty_bucket("web-bucket")
    assert prod.s3.deleted == []


def test_pending_deletion_secret_is_force_deleted_after_the_stacks() -> None:
    world = deployed_world()
    world.deployer().destroy("destroy")
    assert world.secrets.forced == ["sm-useast2-oecalc-auth-app-client-dev"]


@pytest.mark.parametrize("secret", [None, {"Name": "x"}])
def test_secret_that_is_absent_or_active_is_not_force_deleted(
    secret: dict[str, Any] | None,
) -> None:
    world = deployed_world()
    world.secrets = FakeSecrets(secret)
    world.deployer().destroy("destroy")
    assert world.secrets.forced == []


def test_destroy_plan_lists_everything_and_changes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = deployed_world()
    world.east2.stacks[world.stack("root")]["protection"] = True
    world.deployer().destroy("plan")
    assert world.log == []
    assert world.s3.deleted == [] and world.secrets.forced == []
    assert [op for op, _ in world.ssm.calls if op != "get_parameters_by_path"] == []
    assert len(world.ssm.parameters) == 6
    assert world.east2.stacks[world.stack("root")]["protection"] is True
    out = capsys.readouterr().out
    for expected in (world.stack("root"), world.stack("cert"), *FakeRootCfn.NESTED):
        assert expected in out
    assert "7" in out and "users" in out.lower()
    assert f"{CONTRACT}/records/alias-web" in out
    assert OTHER_CONTRACT not in out and "web-bucket" not in out


def test_destroy_turns_termination_protection_off() -> None:
    world = deployed_world()
    world.east2.stacks[world.stack("root")]["protection"] = True
    world.east1.stacks[world.stack("cert")]["protection"] = True
    world.deployer().destroy("destroy")
    assert ("termination_protection", world.stack("root"), "False") in world.log
    assert ("termination_protection", world.stack("cert"), "False") in world.log


def test_destroy_stops_when_the_bucket_cannot_be_emptied() -> None:
    world = deployed_world()
    world.s3.delete_errors = [{"Key": "index.html", "Code": "AccessDenied", "Message": "no"}]
    with pytest.raises(cfn_deploy.DeployError, match="empty"):
        world.deployer().destroy("destroy")
    assert world.operations("delete_stack") == []
    assert [op for op, _ in world.ssm.calls if op == "delete_parameter"] == []


@pytest.mark.parametrize("unit", ["root", "cert"])
def test_destroy_refuses_a_stack_in_progress(unit: str) -> None:
    world = deployed_world()
    world.cfn_of(unit).stacks[world.stack(unit)]["status"] = "UPDATE_IN_PROGRESS"
    with pytest.raises(cfn_deploy.DeployError, match="IN_PROGRESS"):
        world.deployer().destroy("destroy")
    assert world.operations("delete_stack") == [] and world.s3.deleted == []


def test_main_destroy_only_accepts_dev(world: World) -> None:
    with pytest.raises(SystemExit) as exc:
        run_main(world, ["destroy", "--env", "prod", "--mode", "plan"])
    assert exc.value.code == 2


def test_main_destroy_dev_runs() -> None:
    world = deployed_world()
    assert run_main(world, ["destroy", "--env", "dev", "--mode", "destroy"]) == 0
    assert world.east2.stacks == {} and world.east1.stacks == {}


def test_destroy_waits_for_the_delete_not_for_a_stale_status() -> None:
    world = deployed_world()
    world.east2.delete_lag = 2
    world.east1.delete_lag = 2
    world.deployer().destroy("destroy")
    assert world.east2.stacks == {} and world.east1.stacks == {}
    assert world.east2.stale_served >= 1


def test_delete_that_stays_in_a_stale_state_fails_after_the_grace_period() -> None:
    world = deployed_world()
    world.east2.delete_lag = 10_000
    with pytest.raises(cfn_deploy.DeployError, match="ended in"):
        world.deployer().destroy("destroy")
    assert world.operations("delete_stack") == [world.stack("root")]
    assert [op for op, _ in world.ssm.calls if op == "delete_parameter"] == []


@pytest.mark.parametrize("call", ["update_termination_protection", "delete_stack"])
def test_destroy_aws_errors_are_deploy_errors(call: str) -> None:
    world = deployed_world()
    world.east2.stacks[world.stack("root")]["protection"] = True
    setattr(world.east2, call, failing)
    with pytest.raises(cfn_deploy.DeployError, match="AccessDenied"):
        world.deployer().destroy("destroy")


# Exposure -----------------------------------------------------------------------
def test_destroy_does_not_print_the_bucket_name(capsys: pytest.CaptureFixture[str]) -> None:
    world = deployed_world()
    world.deployer().destroy("destroy")
    out = capsys.readouterr().out
    assert "web-bucket" not in out
    assert "1 versions removed" in out
