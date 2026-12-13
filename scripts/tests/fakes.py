"""Small in-memory stand-ins for boto3 clients, shared by the script tests (no AWS access)."""

from __future__ import annotations

import io
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

# The text this suite uses for the refusal of a stack policy on a nested stack. The real error
# code and text are not verified (task 6.6 records them).
NESTED_POLICY_REFUSAL = "Stack policy is not supported on a nested stack"


def client_error(code: str, message: str = "boom", operation: str = "Op") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, operation)


class FakeFactory:
    """Callable (service, region) -> client; remembers which clients were requested."""

    def __init__(self, clients: dict[tuple[str, str], Any] | None = None) -> None:
        self.clients: dict[tuple[str, str], Any] = clients or {}
        self.requested: list[tuple[str, str]] = []

    def __call__(self, service: str, region: str) -> Any:
        self.requested.append((service, region))
        if (service, region) in self.clients:
            return self.clients[(service, region)]
        return self.clients[(service, "*")]


class Clock:
    """Deterministic time: sleeping only moves the clock forward."""

    def __init__(self) -> None:
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


def resource(
    logical: str, kind: str, physical: str, status: str = "CREATE_COMPLETE"
) -> dict[str, str]:
    return {
        "LogicalResourceId": logical,
        "ResourceType": kind,
        "PhysicalResourceId": physical,
        "ResourceStatus": status,
    }


class FakeCfn:
    """CloudFormation of one Region: stacks, change sets and the calls made, in a shared log."""

    def __init__(self, region: str, log: list[tuple[str, ...]]) -> None:
        self.region = region
        self.log = log
        self.stacks: dict[str, dict[str, Any]] = {}
        self.outputs_on_create: dict[str, dict[str, str]] = {}
        self.scripted_changes: dict[str, list[dict[str, Any]]] = {}
        self.no_changes: set[str] = set()
        self.stuck: set[str] = set()
        self.change_sets: dict[tuple[str, str], dict[str, Any]] = {}
        self.page_size = 2
        self.created: list[dict[str, Any]] = []
        self.policies: dict[str, str] = {}
        self.drift: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.change_set_state: dict[str, tuple[str, str]] = {}
        self.lag_polls = 0
        self.pending: dict[str, int] = {}
        self.stale_status: dict[str, str] = {}
        self.stale_served = 0
        self.executed: set[str] = set()
        self.failed_execution: set[str] = set()
        self.delete_lag = 0
        self.deleting: dict[str, int] = {}
        self.change_set_ids: dict[str, tuple[str, str]] = {}
        self.consumed: set[str] = set()
        self.consume_on_create = True

    def add_stack(self, name: str, status: str, **extra: Any) -> None:
        self.stacks[name] = {"status": status, "outputs": {}, "protection": False, "resources": []}
        self.stacks[name].update(extra)

    def describe_stacks(self, StackName: str) -> dict[str, Any]:
        stack = self.stacks.get(StackName)
        if StackName in self.deleting:
            if self.deleting[StackName] > 0:
                self.deleting[StackName] -= 1
                self.stale_served += 1
            else:
                del self.deleting[StackName]
                stack = self.stacks.pop(StackName, None)
        if stack is None:
            raise client_error("ValidationError", f"Stack with id {StackName} does not exist")
        if self.pending.get(StackName, 0) > 0:
            self.stale_served += 1
            stack = {**stack, "status": self.stale_status[StackName]}
        return {
            "Stacks": [
                {
                    "StackName": StackName,
                    "StackStatus": stack["status"],
                    "EnableTerminationProtection": stack["protection"],
                    "Outputs": [
                        {"OutputKey": k, "OutputValue": v} for k, v in stack["outputs"].items()
                    ],
                }
            ]
        }

    def create_change_set(self, **kwargs: Any) -> dict[str, str]:
        name = kwargs["StackName"]
        self.log.append(("create_change_set", name))
        self.created.append(kwargs)
        if name not in self.stacks:
            self.add_stack(name, "REVIEW_IN_PROGRESS")
        changes = self.scripted_changes.get(
            name,
            [
                {
                    "Type": "Resource",
                    "ResourceChange": {
                        "Action": "Add",
                        "LogicalResourceId": f"R{i}",
                        "ResourceType": "AWS::X::Y",
                    },
                }
                for i in range(3)
            ],
        )
        self.change_sets[(name, kwargs["ChangeSetName"])] = {"changes": changes}
        change_set_id = (
            f"arn:aws:cloudformation:{self.region}:000000000000:"
            f"changeSet/{kwargs['ChangeSetName']}/{name}"
        )
        self.change_set_ids[change_set_id] = (name, kwargs["ChangeSetName"])
        return {"Id": change_set_id, "StackId": f"stack/{name}"}

    def resolve(self, StackName: str | None, ChangeSetName: str) -> tuple[str, str]:
        """An Id (ARN) resolves alone; a name needs the stack, as in CloudFormation."""
        if ChangeSetName in self.change_set_ids:
            return self.change_set_ids[ChangeSetName]
        if StackName is None:
            raise client_error("ValidationError", "StackName is required with a change set name")
        return StackName, ChangeSetName

    def describe_change_set(
        self, ChangeSetName: str, StackName: str | None = None, **kwargs: str
    ) -> dict[str, Any]:
        by_id = ChangeSetName in self.change_set_ids
        stack_name, change_set = self.resolve(StackName, ChangeSetName)
        if not by_id and stack_name in self.consumed:
            raise client_error(
                "ChangeSetNotFoundException", "ChangeSet does not exist", "DescribeChangeSet"
            )
        if stack_name in self.change_set_state:
            status, reason = self.change_set_state[stack_name]
            return {"Status": status, "StatusReason": reason, "Changes": []}
        if stack_name in self.no_changes:
            return {
                "Status": "FAILED",
                "StatusReason": "The submitted information didn't contain changes.",
                "Changes": [],
            }
        changes = self.change_sets[(stack_name, change_set)]["changes"]
        start = int(kwargs.get("NextToken", "0"))
        page: dict[str, Any] = {
            "Status": "CREATE_COMPLETE",
            "ExecutionStatus": self.execution_status(stack_name),
            "Changes": changes[start : start + self.page_size],
        }
        if start + self.page_size < len(changes):
            page["NextToken"] = str(start + self.page_size)
        return page

    def execution_status(self, stack: str) -> str:
        if stack not in self.executed:
            return "AVAILABLE"
        if stack in self.stuck:
            return "EXECUTE_IN_PROGRESS"
        if self.pending.get(stack, 0) > 0:
            self.pending[stack] -= 1
            return "EXECUTE_IN_PROGRESS"
        return "EXECUTE_FAILED" if stack in self.failed_execution else "EXECUTE_COMPLETE"

    def execute_change_set(
        self, ChangeSetName: str, StackName: str | None = None
    ) -> dict[str, Any]:
        stack_name, change_set = self.resolve(StackName, ChangeSetName)
        self.log.append(("execute_change_set", stack_name))
        stack = self.stacks[stack_name]
        created = stack["status"] == "REVIEW_IN_PROGRESS"
        self.executed.add(stack_name)
        if created and self.consume_on_create:
            self.consumed.add(stack_name)
        if stack_name in self.stuck:
            stack["status"] = "UPDATE_IN_PROGRESS"
            return {}
        if stack_name in self.failed_execution:
            stack["status"] = "ROLLBACK_COMPLETE" if created else "UPDATE_ROLLBACK_COMPLETE"
            return {}
        self.stale_status[stack_name] = stack["status"]
        self.pending[stack_name] = self.lag_polls
        stack["status"] = "CREATE_COMPLETE" if created else "UPDATE_COMPLETE"
        stack["outputs"] = dict(self.outputs_on_create.get(stack_name, stack["outputs"]))
        return {}

    def delete_change_set(self, ChangeSetName: str, StackName: str | None = None) -> dict[str, Any]:
        stack_name, change_set = self.resolve(StackName, ChangeSetName)
        self.log.append(("delete_change_set", stack_name))
        self.change_sets.pop((stack_name, change_set), None)
        return {}

    def delete_stack(self, StackName: str) -> dict[str, Any]:
        self.log.append(("delete_stack", StackName))
        if self.delete_lag:
            self.deleting[StackName] = self.delete_lag
        else:
            self.stacks.pop(StackName, None)
        return {}

    def update_termination_protection(
        self, StackName: str, EnableTerminationProtection: bool
    ) -> dict[str, Any]:
        self.log.append(("termination_protection", StackName, str(EnableTerminationProtection)))
        self.stacks[StackName]["protection"] = EnableTerminationProtection
        return {}

    def set_stack_policy(self, StackName: str, StackPolicyBody: str) -> dict[str, Any]:
        self.log.append(("set_stack_policy", StackName))
        self.policies[StackName] = StackPolicyBody
        return {}

    def get_stack_policy(self, StackName: str) -> dict[str, Any]:
        body = self.policies.get(StackName)
        return {"StackPolicyBody": body} if body else {}

    def list_stack_resources(self, StackName: str) -> dict[str, Any]:
        return {"StackResourceSummaries": self.stacks[StackName]["resources"]}

    def describe_stack_events(self, StackName: str) -> dict[str, Any]:
        return {"StackEvents": self.events}

    def detect_stack_drift(self, StackName: str) -> dict[str, str]:
        self.log.append(("detect_stack_drift", StackName))
        return {"StackDriftDetectionId": "d1"}

    def describe_stack_drift_detection_status(self, StackDriftDetectionId: str) -> dict[str, str]:
        return {
            "DetectionStatus": "DETECTION_COMPLETE",
            "StackDriftStatus": "DRIFTED" if self.drift else "IN_SYNC",
        }

    def describe_stack_resource_drifts(self, StackName: str, **kwargs: Any) -> dict[str, Any]:
        return {"StackResourceDrifts": self.drift}


class FakeBody:
    def __init__(self, data: bytes) -> None:
        self._data = io.BytesIO(data)

    def read(self, size: int = -1) -> bytes:
        return self._data.read(size)


class FakeSsm:
    """SSM Parameter Store of one Region: parameters, tags, call log and scripted errors."""

    def __init__(self, parameters: dict[str, str] | None = None) -> None:
        self.parameters: dict[str, str] = dict(parameters or {})
        self.tags: dict[str, dict[str, str]] = {}
        self.calls: list[tuple[str, str]] = []
        self.errors: dict[tuple[str, str], ClientError] = {}
        self.page_size = 2
        self.put_kwargs: dict[str, dict[str, Any]] = {}

    def _call(self, operation: str, name: str) -> None:
        self.calls.append((operation, name))
        if (operation, name) in self.errors:
            raise self.errors[(operation, name)]

    def get_parameters_by_path(self, **kwargs: Any) -> dict[str, Any]:
        path = kwargs["Path"]
        self._call("get_parameters_by_path", path)
        assert kwargs.get("Recursive") is True
        names = sorted(n for n in self.parameters if n.startswith(path + "/"))
        start = int(kwargs.get("NextToken", "0"))
        page: dict[str, Any] = {
            "Parameters": [
                {"Name": n, "Value": self.parameters[n]}
                for n in names[start : start + self.page_size]
            ]
        }
        if start + self.page_size < len(names):
            page["NextToken"] = str(start + self.page_size)
        return page

    def put_parameter(self, **kwargs: Any) -> dict[str, Any]:
        name = kwargs["Name"]
        self._call("put_parameter", name)
        self.put_kwargs[name] = kwargs
        self.parameters[name] = kwargs["Value"]
        if "Tags" in kwargs:
            self.tags[name] = {t["Key"]: t["Value"] for t in kwargs["Tags"]}
        return {"Version": 1}

    def add_tags_to_resource(self, **kwargs: Any) -> dict[str, Any]:
        name = kwargs["ResourceId"]
        self._call("add_tags_to_resource", name)
        self.tags.setdefault(name, {}).update({t["Key"]: t["Value"] for t in kwargs["Tags"]})
        return {}

    def delete_parameter(self, **kwargs: Any) -> dict[str, Any]:
        name = kwargs["Name"]
        self._call("delete_parameter", name)
        if name not in self.parameters:
            raise client_error("ParameterNotFound", "not found", "DeleteParameter")
        del self.parameters[name]
        return {}


class FakeSts:
    """STS answering the verified caller identity."""

    def __init__(self, account: str = "123456789012") -> None:
        self.account = account

    def get_caller_identity(self) -> dict[str, str]:
        return {"Account": self.account, "Arn": "arn:aws:sts::000000000000:assumed-role/x/y"}


class FakeIam:
    """IAM answering get_policy for a set of known policy ARNs."""

    def __init__(self, policies: set[str] | None = None, error: ClientError | None = None) -> None:
        self.policies = policies or set()
        self.error = error
        self.requested: list[str] = []

    def get_policy(self, PolicyArn: str) -> dict[str, Any]:
        self.requested.append(PolicyArn)
        if self.error:
            raise self.error
        if PolicyArn not in self.policies:
            raise client_error("NoSuchEntity", "policy not found", "GetPolicy")
        return {"Policy": {"Arn": PolicyArn}}


class FakeParameterStore:
    """SSM get_parameter over a fixed set of parameters."""

    def __init__(self, parameters: dict[str, str] | None = None) -> None:
        self.parameters = dict(parameters or {})
        self.requested: list[str] = []

    def get_parameter(self, Name: str) -> dict[str, Any]:
        self.requested.append(Name)
        if Name not in self.parameters:
            raise client_error("ParameterNotFound", "not found", "GetParameter")
        return {"Parameter": {"Name": Name, "Value": self.parameters[Name]}}


class FakeBucket:
    """One S3 bucket: owner, Region, tags and default encryption; reads only."""

    def __init__(
        self,
        owner: str = "123456789012",
        region: str = "us-east-2",
        tags: dict[str, str] | None = None,
        encryption: str | None = "AES256",
        missing: bool = False,
    ) -> None:
        self.owner = owner
        self.region = region
        self.tags = {"repo-name": "nube-segura-account-addons"} if tags is None else tags
        self.encryption = encryption
        self.missing = missing
        self.calls: list[str] = []

    def head_bucket(self, Bucket: str, ExpectedBucketOwner: str | None = None) -> dict[str, Any]:
        self.calls.append("head_bucket")
        if self.missing:
            raise client_error("404", "Not Found", "HeadBucket")
        if ExpectedBucketOwner != self.owner:
            raise client_error("403", "Forbidden", "HeadBucket")
        return {}

    def get_bucket_location(self, Bucket: str) -> dict[str, Any]:
        self.calls.append("get_bucket_location")
        return {"LocationConstraint": self.region}

    def get_bucket_tagging(self, Bucket: str) -> dict[str, Any]:
        self.calls.append("get_bucket_tagging")
        if not self.tags:
            raise client_error("NoSuchTagSet", "no tags", "GetBucketTagging")
        return {"TagSet": [{"Key": k, "Value": v} for k, v in self.tags.items()]}

    def get_bucket_encryption(self, Bucket: str) -> dict[str, Any]:
        self.calls.append("get_bucket_encryption")
        if self.encryption is None:
            raise client_error(
                "ServerSideEncryptionConfigurationNotFoundError", "none", "GetBucketEncryption"
            )
        rule = {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": self.encryption}}
        return {"ServerSideEncryptionConfiguration": {"Rules": [rule]}}


class FakeRootCfn(FakeCfn):
    """CloudFormation of a root stack with nested stacks (spec 010).

    The root change set of a new stack lists one `AWS::CloudFormation::Stack` change per nested
    stack, each with a ChangeSetId; the nested change sets, their templates and the events of each
    nested stack are served by id. Stack policies can be refused for chosen stacks.
    """

    NESTED = ("AuthStack", "AuthBffStack", "FrontendStack")

    def __init__(self, region: str, log: list[tuple[str, ...]]) -> None:
        super().__init__(region, log)
        self.nested_changes: dict[str, list[dict[str, Any]]] = {}
        self.nested_status: dict[str, str] = {}
        self.templates: dict[tuple[str, str], Any] = {}
        self.events_by_stack: dict[str, list[dict[str, Any]]] = {}
        self.refused_policies: set[str] = set()
        self.ignored_policies: set[str] = set()
        self.refuse_first: set[str] = set()
        self.ignore_first: set[str] = set()
        self.nested_sets: dict[str, str] = {}
        self.nested_page_size = 0  # 0: one page; otherwise this many resources per page
        # Logical ids of the resources of each nested stack as the dev stacks have them.
        self.nested_resources: dict[str, list[str]] = {
            "AuthStack": ["UserPoolNonProd", "AppClient", "PublicAppClient", "AppClientSecret"],
            "AuthBffStack": ["BffFunction"],
            "FrontendStack": ["Distribution", "WebBucket", "WebBucketPolicy"],
        }
        self.nested_pending: dict[str, int] = {}
        self.nested_reason: dict[str, str] = {}
        self.unlisted: set[str] = set()
        self.policy_errors: dict[str, ClientError | BotoCoreError] = {}
        self.read_errors: dict[str, ClientError | BotoCoreError] = {}

    @staticmethod
    def nested_id(logical: str) -> str:
        return f"arn:aws:cloudformation:us-east-2:000000000000:changeSet/nested-{logical}/uuid"

    @staticmethod
    def nested_stack_id(root: str, logical: str) -> str:
        return f"arn:aws:cloudformation:us-east-2:000000000000:stack/{root}-{logical}-X1/uuid"

    def list_stack_resources(self, StackName: str, NextToken: str = "") -> dict[str, Any]:
        if StackName in self.stacks:
            return super().list_stack_resources(StackName)
        for logical, ids in self.nested_resources.items():
            if f"-{logical}-X1/" in StackName:
                items = [resource(i, "AWS::Test::Resource", f"phys-{i}") for i in ids]
                size = self.nested_page_size or len(items) or 1
                start = int(NextToken or 0)
                page: dict[str, Any] = {"StackResourceSummaries": items[start : start + size]}
                if start + size < len(items):
                    page["NextToken"] = str(start + size)
                return page
        raise client_error("ValidationError", "Stack does not exist", "ListStackResources")

    def create_change_set(self, **kwargs: Any) -> dict[str, str]:
        name = kwargs["StackName"]
        root_changes = []
        for logical in self.NESTED:
            nested_id = self.nested_id(logical)
            self.nested_sets[nested_id] = logical
            if logical in self.unlisted:
                continue
            root_changes.append(
                {
                    "Type": "Resource",
                    "ResourceChange": {
                        "Action": "Add",
                        "LogicalResourceId": logical,
                        "ResourceType": "AWS::CloudFormation::Stack",
                        "Replacement": "False",
                        "ChangeSetId": nested_id,
                    },
                }
            )
        self.scripted_changes.setdefault(name, root_changes)
        created = super().create_change_set(**kwargs)
        self.stacks[name]["resources"] = [
            resource(logical, "AWS::CloudFormation::Stack", self.nested_stack_id(name, logical))
            for logical in self.NESTED
        ]
        return created

    def describe_change_set(
        self, ChangeSetName: str, StackName: str | None = None, **kwargs: str
    ) -> dict[str, Any]:
        logical = self.nested_sets.get(ChangeSetName)
        if logical is None:
            return super().describe_change_set(ChangeSetName, StackName, **kwargs)
        changes = self.nested_changes.get(
            logical,
            [
                {
                    "Type": "Resource",
                    "ResourceChange": {
                        "Action": "Add",
                        "LogicalResourceId": f"{logical}Resource",
                        "ResourceType": "AWS::X::Y",
                    },
                }
            ],
        )
        status = self.nested_status.get(logical, "CREATE_COMPLETE")
        if self.nested_pending.get(logical, 0) > 0:
            self.nested_pending[logical] -= 1
            status = "CREATE_PENDING"
        self.log.append(("describe_nested", logical, status))
        page: dict[str, Any] = {"Status": status, "Changes": changes}
        if logical in self.nested_reason:
            page["StatusReason"] = self.nested_reason[logical]
        return page

    def get_template(self, ChangeSetName: str, TemplateStage: str, **kwargs: Any) -> dict[str, Any]:
        self.log.append(("get_template", self.nested_sets.get(ChangeSetName, "?"), TemplateStage))
        return {"TemplateBody": self.templates[(ChangeSetName, TemplateStage)]}

    def describe_stack_events(self, StackName: str) -> dict[str, Any]:
        return {"StackEvents": self.events_by_stack.get(StackName, self.events)}

    def set_stack_policy(self, StackName: str, StackPolicyBody: str) -> dict[str, Any]:
        if StackName in self.policy_errors:
            raise self.policy_errors[StackName]
        if StackName in self.refused_policies or StackName in self.refuse_first:
            self.refuse_first.discard(StackName)
            raise client_error("ValidationError", NESTED_POLICY_REFUSAL, "SetStackPolicy")
        if StackName in self.ignored_policies or StackName in self.ignore_first:
            self.ignore_first.discard(StackName)
            self.log.append(("set_stack_policy", StackName))
            return {}
        return super().set_stack_policy(StackName, StackPolicyBody)

    def get_stack_policy(self, StackName: str) -> dict[str, Any]:
        if StackName in self.read_errors:
            raise self.read_errors[StackName]
        return super().get_stack_policy(StackName)
