"""Root/child wiring of the CloudFormation templates (YAML only, no cfn-lint, no AWS).

Each rule is a function that returns a list of violations. The real templates must give an empty
list; a planted defect (a mutated copy of the real templates) must give the expected violation.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from cfn_yaml import TEMPLATES_DIR, clone, load_all, references, walk

Templates = dict[str, dict[str, Any]]

NESTED = {
    "AuthStack": "auth.yaml",
    "AuthBffStack": "auth-bff.yaml",
    "FrontendStack": "frontend.yaml",
}
TAG_KEYS = {"team-owner", "project-name", "app-name", "repo-name", "env-type"}
PSEUDO = {"AWS::Region", "AWS::AccountId", "AWS::Partition", "AWS::StackName"}
OUTPUTS_MARK = ".Outputs."

# createOnlyProperties (first path segment) of the resource types used by the children, copied from
# the cfn-lint schemas of the pinned cfn-lint (1.48.1, us-east-2) so the test needs no cfn-lint.
# AWS::Serverless::Function has no schema: it maps to AWS::Lambda::Function.
CREATE_ONLY: dict[str, set[str]] = {
    "AWS::CloudFormation::Stack": set(),
    "AWS::CloudFront::Distribution": set(),
    "AWS::CloudFront::OriginAccessControl": set(),
    "AWS::CloudFront::ResponseHeadersPolicy": set(),
    "AWS::CloudWatch::Alarm": {"AlarmName"},
    "AWS::Cognito::UserPool": set(),
    "AWS::Cognito::UserPoolClient": {"GenerateSecret", "UserPoolId"},
    "AWS::IAM::Role": {"Path", "RoleName"},
    "AWS::IAM::RolePolicy": {"PolicyName", "RoleName"},
    "AWS::Lambda::Function": {"FunctionName", "PackageType", "TenancyConfig"},
    "AWS::Lambda::Permission": {
        "Action",
        "EventSourceToken",
        "FunctionName",
        "FunctionUrlAuthType",
        "InvokedViaFunctionUrl",
        "Principal",
        "PrincipalOrgID",
        "SourceAccount",
        "SourceArn",
    },
    "AWS::Lambda::Url": {"Qualifier", "TargetFunctionArn"},
    "AWS::Logs::LogGroup": {"LogGroupName"},
    "AWS::S3::Bucket": {"BucketName", "BucketNamePrefix", "BucketNamespace"},
    "AWS::S3::BucketPolicy": {"Bucket"},
    "AWS::SNS::Subscription": {"Endpoint", "Protocol", "TopicArn"},
    "AWS::SNS::Topic": {"FifoTopic", "TopicName"},
    "AWS::SNS::TopicPolicy": set(),
    "AWS::SecretsManager::ResourcePolicy": {"SecretId"},
    "AWS::SecretsManager::Secret": {"Name"},
}
TYPE_ALIAS = {"AWS::Serverless::Function": "AWS::Lambda::Function"}

# Properties that `sam package` uploads and rewrites (type -> property).
PACKAGEABLE = {
    "AWS::Serverless::Function": "CodeUri",
    "AWS::Serverless::LayerVersion": "ContentUri",
    "AWS::Serverless::Api": "DefinitionUri",
    "AWS::Serverless::HttpApi": "DefinitionUri",
    "AWS::Serverless::StateMachine": "DefinitionUri",
    "AWS::Serverless::Application": "Location",
    "AWS::Lambda::Function": "Code",
    "AWS::Lambda::LayerVersion": "Content",
    "AWS::CloudFormation::Stack": "TemplateURL",
    "AWS::ApiGateway::RestApi": "BodyS3Location",
    "AWS::ApiGatewayV2::Api": "BodyS3Location",
    "AWS::AppSync::GraphQLSchema": "DefinitionS3Location",
    "AWS::AppSync::Resolver": "RequestMappingTemplateS3Location",
    "AWS::StepFunctions::StateMachine": "DefinitionS3Location",
    "AWS::ElasticBeanstalk::ApplicationVersion": "SourceBundle",
    "AWS::CloudFormation::ModuleVersion": "ModulePackage",
    "AWS::CloudFormation::ResourceVersion": "SchemaHandlerPackage",
}

ROOT_BODY_LIMIT = 45_000  # CreateChangeSet TemplateBody limit is 51,200; keep a margin
CERT_BODY_LIMIT = 45_000
CHILD_LIMIT = 1_048_576  # S3 TemplateURL limit


@pytest.fixture(scope="module")
def real() -> Templates:
    return load_all()


def _root(t: Templates) -> dict[str, Any]:
    return t["root.yaml"]["Resources"]  # type: ignore[no-any-return]


def _params(template: dict[str, Any]) -> dict[str, Any]:
    return template.get("Parameters", {})  # type: ignore[no-any-return]


# ---------------------------------------------------------------- rules


def check_parameters(t: Templates) -> list[str]:
    root_params = set(_params(t["root.yaml"])) | PSEUDO
    problems: list[str] = []
    for logical, file in NESTED.items():
        passed = _root(t)[logical]["Properties"].get("Parameters", {})
        child = _params(t[file])
        for name, spec in child.items():
            if "Default" not in spec and name not in passed:
                problems.append(f"{logical}: required child parameter {name} is not passed")
        for name in passed:
            if name not in child:
                problems.append(f"{logical}: unknown parameter {name} passed")
        for name, value in passed.items():
            for ref in references(value):
                if ref not in root_params and ref not in NESTED:
                    problems.append(f"{logical}: {name} uses undefined root name {ref}")
    return problems


def check_getatt_outputs(t: Templates) -> list[str]:
    problems: list[str] = []
    for item in walk(t["root.yaml"]):
        if not isinstance(item, dict) or not isinstance(item.get("Fn::GetAtt"), str):
            continue
        target = item["Fn::GetAtt"]
        nested, _, rest = target.partition(".")
        if nested not in NESTED:
            problems.append(f"GetAtt {target}: not a nested stack")
        elif not rest.startswith("Outputs."):
            problems.append(f"GetAtt {target}: not an Outputs reference")
        elif rest[len("Outputs.") :] not in t[NESTED[nested]].get("Outputs", {}):
            problems.append(f"GetAtt {target}: output missing in {NESTED[nested]}")
    return problems


def check_tags(t: Templates) -> list[str]:
    problems: list[str] = []
    for logical in NESTED:
        tags = _root(t)[logical]["Properties"].get("Tags", [])
        missing = TAG_KEYS - {tag["Key"] for tag in tags}
        if missing:
            problems.append(f"{logical}: missing tag keys {sorted(missing)}")
    return problems


def check_template_urls(t: Templates) -> list[str]:
    problems: list[str] = []
    for logical, file in NESTED.items():
        url = _root(t)[logical]["Properties"].get("TemplateURL")
        if url != file:
            problems.append(f"{logical}: TemplateURL {url!r} is not the local path {file}")
        elif not (TEMPLATES_DIR / url).is_file():
            problems.append(f"{logical}: TemplateURL {url} is not an existing file")
    return problems


def _tainted(t: Templates, logical: str) -> set[str]:
    """Child parameters whose value in the root comes from a nested stack's outputs."""
    passed = _root(t)[logical]["Properties"].get("Parameters", {})
    return {
        name
        for name, value in passed.items()
        if any(
            isinstance(n, dict)
            and isinstance(n.get("Fn::GetAtt"), str)
            and OUTPUTS_MARK in n["Fn::GetAtt"]
            for n in walk(value)
        )
    }


def check_create_only(t: Templates) -> list[str]:
    problems: list[str] = []
    for logical, file in NESTED.items():
        tainted = _tainted(t, logical)
        for rid, res in t[file].get("Resources", {}).items():
            rtype = TYPE_ALIAS.get(res["Type"], res["Type"])
            if rtype not in CREATE_ONLY:
                problems.append(f"{file}:{rid}: type {res['Type']} has no create-only data")
                continue
            for prop in CREATE_ONLY[rtype] & set(res.get("Properties", {})):
                used = references(res["Properties"][prop]) & tainted
                if used:
                    problems.append(
                        f"{file}:{rid}.{prop} is create-only and fed by nested output via "
                        f"{sorted(used)}"
                    )
    return problems


def check_pools(t: Templates) -> list[str]:
    res = t["auth.yaml"]["Resources"]
    non_prod, prod = res["UserPoolNonProd"], res["UserPoolProd"]
    problems: list[str] = []
    if non_prod["Properties"] != prod["Properties"]:
        diff = sorted(
            k
            for k in set(non_prod["Properties"]) | set(prod["Properties"])
            if non_prod["Properties"].get(k) != prod["Properties"].get(k)
        )
        problems.append(f"pool Properties differ in {diff}")
    for key in ("DeletionPolicy", "UpdateReplacePolicy"):
        if prod.get(key) != "Retain":
            problems.append(f"UserPoolProd {key} is {prod.get(key)!r}, expected Retain")
    return problems


def check_issuer(t: Templates) -> list[str]:
    problems: list[str] = []
    for file, template in t.items():
        for item in walk(template):
            if isinstance(item, str) and "https://https://" in item:
                problems.append(f"{file}: literal https://https://")
    value = t["auth.yaml"]["Outputs"]["IssuerUrl"]["Value"]
    texts = [n for n in walk(value) if isinstance(n, str)]
    if any("https://" in s for s in texts):
        problems.append("auth IssuerUrl prefixes a scheme to ProviderURL")
    attrs = [n["Fn::GetAtt"] for n in walk(value) if isinstance(n, dict) and "Fn::GetAtt" in n]
    if sorted(attrs) != ["UserPoolNonProd.ProviderURL", "UserPoolProd.ProviderURL"]:
        problems.append(f"auth IssuerUrl is not built from ProviderURL only: {attrs}")
    root_value = t["root.yaml"]["Outputs"]["IssuerUrl"]["Value"]
    if root_value != {"Fn::GetAtt": "AuthStack.Outputs.IssuerUrl"}:
        problems.append("root IssuerUrl must pass the child output unchanged")
    for file, template in t.items():
        for item in walk(template):
            sub = item.get("Fn::Sub") if isinstance(item, dict) else None
            if isinstance(sub, str) and "https://${" in sub and "Issuer" in sub:
                problems.append(f"{file}: scheme added in front of an issuer URL")
    return problems


def check_cert_not_packageable(t: Templates) -> list[str]:
    problems: list[str] = []
    for rid, res in t["cert.yaml"].get("Resources", {}).items():
        prop = PACKAGEABLE.get(res["Type"])
        if prop is not None:
            problems.append(f"cert.yaml:{rid}: type {res['Type']} is packageable ({prop})")
        elif any(p in res.get("Properties", {}) for p in ("CodeUri", "TemplateURL", "ContentUri")):
            problems.append(f"cert.yaml:{rid}: has a packageable property")
    return problems


def check_sizes(sizes: dict[str, int]) -> list[str]:
    problems: list[str] = []
    for file, size in sizes.items():
        limit = {"root.yaml": ROOT_BODY_LIMIT, "cert.yaml": CERT_BODY_LIMIT}.get(file, CHILD_LIMIT)
        if size >= limit:
            problems.append(f"{file}: {size} bytes, limit {limit}")
    return problems


# ---------------------------------------------------------------- real templates

RULES: dict[str, Callable[[Templates], list[str]]] = {
    "parameters": check_parameters,
    "getatt_outputs": check_getatt_outputs,
    "tags": check_tags,
    "template_urls": check_template_urls,
    "create_only": check_create_only,
    "pools": check_pools,
    "issuer": check_issuer,
    "cert_not_packageable": check_cert_not_packageable,
}


@pytest.mark.parametrize("rule", sorted(RULES))
def test_real_templates_satisfy_rule(real: Templates, rule: str) -> None:
    assert RULES[rule](real) == []


def test_template_sizes_within_limits() -> None:
    sizes = {p.name: p.stat().st_size for p in TEMPLATES_DIR.glob("*.yaml")}
    assert {"root.yaml", "cert.yaml", *NESTED.values()} <= set(sizes)
    assert check_sizes(sizes) == []


def test_root_wires_values_between_parts_by_the_design(real: Templates) -> None:
    res = _root(real)
    assert res["AuthBffStack"]["Properties"]["Parameters"]["AppClientId"] == {
        "Fn::GetAtt": "AuthStack.Outputs.AppClientId"
    }
    assert res["FrontendStack"]["Properties"]["Parameters"]["BffFunctionUrlHost"] == {
        "Fn::GetAtt": "AuthBffStack.Outputs.FunctionUrlHost"
    }
    assert set(res) == set(NESTED)
    # H2: no BFF function name or secret name crosses stacks
    assert "BffFunctionName" not in _params(real["frontend.yaml"])
    assert "ClientSecretName" not in _params(real["auth-bff.yaml"])


def test_every_child_resource_type_has_create_only_data(real: Templates) -> None:
    used = {
        TYPE_ALIAS.get(r["Type"], r["Type"])
        for file in NESTED.values()
        for r in real[file]["Resources"].values()
    }
    assert used <= set(CREATE_ONLY)


# ---------------------------------------------------------------- planted defects


def _plant_unknown_param(t: Templates) -> None:
    _root(t)["AuthStack"]["Properties"]["Parameters"]["HostedZoneId"] = {"Ref": "EnvType"}


def _plant_missing_param(t: Templates) -> None:
    del _root(t)["FrontendStack"]["Properties"]["Parameters"]["CertificateArn"]


def _plant_undefined_root_name(t: Templates) -> None:
    _root(t)["AuthStack"]["Properties"]["Parameters"]["Context"] = {"Ref": "NoSuchRootParam"}


def _plant_getatt_missing_output(t: Templates) -> None:
    params = _root(t)["AuthBffStack"]["Properties"]["Parameters"]
    params["AppClientId"] = {"Fn::GetAtt": "AuthStack.Outputs.NoSuchOutput"}


def _plant_missing_tag(t: Templates) -> None:
    tags = _root(t)["AuthBffStack"]["Properties"]["Tags"]
    _root(t)["AuthBffStack"]["Properties"]["Tags"] = [k for k in tags if k["Key"] != "env-type"]


def _plant_remote_template_url(t: Templates) -> None:
    _root(t)["FrontendStack"]["Properties"]["TemplateURL"] = "https://bucket.example/frontend.yaml"


def _plant_create_only_from_output(t: Templates) -> None:
    # design H2 defect: a sibling output feeds a create-only property
    _root(t)["FrontendStack"]["Properties"]["Parameters"]["BffFunctionName"] = {
        "Fn::GetAtt": "AuthBffStack.Outputs.FunctionName"
    }
    t["frontend.yaml"]["Parameters"]["BffFunctionName"] = {"Type": "String"}
    perm = t["frontend.yaml"]["Resources"]["BffInvokeFunctionUrlPermission"]["Properties"]
    perm["FunctionName"] = {"Ref": "BffFunctionName"}


def _plant_create_only_via_sub(t: Templates) -> None:
    _root(t)["AuthBffStack"]["Properties"]["Parameters"]["ClientSecretArn"] = {
        "Fn::GetAtt": "AuthStack.Outputs.AppClientSecretArn"
    }
    t["auth-bff.yaml"]["Resources"]["FunctionLogGroup"]["Properties"]["LogGroupName"] = {
        "Fn::Sub": "/aws/${ClientSecretArn}"
    }


def _plant_pool_property_drift(t: Templates) -> None:
    t["auth.yaml"]["Resources"]["UserPoolProd"]["Properties"]["MfaConfiguration"] = "ON"


def _plant_prod_pool_deletes(t: Templates) -> None:
    t["auth.yaml"]["Resources"]["UserPoolProd"]["DeletionPolicy"] = "Delete"


def _plant_prod_pool_replace_policy(t: Templates) -> None:
    del t["auth.yaml"]["Resources"]["UserPoolProd"]["UpdateReplacePolicy"]


def _plant_double_scheme(t: Templates) -> None:
    t["auth.yaml"]["Outputs"]["IssuerUrl"]["Value"] = {
        "Fn::If": [
            "IsProd",
            {"Fn::Sub": "https://${UserPoolProd.ProviderURL}"},
            {"Fn::Sub": "https://${UserPoolNonProd.ProviderURL}"},
        ]
    }


def _plant_cert_with_code(t: Templates) -> None:
    t["cert.yaml"]["Resources"]["Helper"] = {
        "Type": "AWS::Serverless::Function",
        "Properties": {"CodeUri": "../src/x", "Handler": "h.h", "Runtime": "python3.14"},
    }


def _plant_cert_nested_stack(t: Templates) -> None:
    t["cert.yaml"]["Resources"]["Child"] = {
        "Type": "AWS::CloudFormation::Stack",
        "Properties": {"TemplateURL": "auth.yaml"},
    }


PLANTED: list[tuple[str, Callable[[Templates], None], str]] = [
    ("parameters", _plant_unknown_param, "AuthStack: unknown parameter HostedZoneId passed"),
    (
        "parameters",
        _plant_missing_param,
        "FrontendStack: required child parameter CertificateArn is not passed",
    ),
    (
        "parameters",
        _plant_undefined_root_name,
        "AuthStack: Context uses undefined root name NoSuchRootParam",
    ),
    (
        "getatt_outputs",
        _plant_getatt_missing_output,
        "GetAtt AuthStack.Outputs.NoSuchOutput: output missing in auth.yaml",
    ),
    ("tags", _plant_missing_tag, "AuthBffStack: missing tag keys ['env-type']"),
    (
        "template_urls",
        _plant_remote_template_url,
        "FrontendStack: TemplateURL 'https://bucket.example/frontend.yaml' is not the local path "
        "frontend.yaml",
    ),
    (
        "create_only",
        _plant_create_only_from_output,
        "frontend.yaml:BffInvokeFunctionUrlPermission.FunctionName is create-only and fed by "
        "nested output via ['BffFunctionName']",
    ),
    (
        "create_only",
        _plant_create_only_via_sub,
        "auth-bff.yaml:FunctionLogGroup.LogGroupName is create-only and fed by nested output "
        "via ['ClientSecretArn']",
    ),
    ("pools", _plant_pool_property_drift, "pool Properties differ in ['MfaConfiguration']"),
    ("pools", _plant_prod_pool_deletes, "UserPoolProd DeletionPolicy is 'Delete', expected Retain"),
    (
        "pools",
        _plant_prod_pool_replace_policy,
        "UserPoolProd UpdateReplacePolicy is None, expected Retain",
    ),
    ("issuer", _plant_double_scheme, "auth IssuerUrl prefixes a scheme to ProviderURL"),
    (
        "cert_not_packageable",
        _plant_cert_with_code,
        "cert.yaml:Helper: type AWS::Serverless::Function is packageable (CodeUri)",
    ),
    (
        "cert_not_packageable",
        _plant_cert_nested_stack,
        "cert.yaml:Child: type AWS::CloudFormation::Stack is packageable (TemplateURL)",
    ),
]


@pytest.mark.parametrize(
    ("rule", "plant", "expected"),
    PLANTED,
    ids=[p[1].__name__.removeprefix("_plant_") for p in PLANTED],
)
def test_planted_defect_is_caught(
    real: Templates, rule: str, plant: Callable[[Templates], None], expected: str
) -> None:
    broken = clone(real)
    plant(broken)
    assert expected in RULES[rule](broken)
    assert RULES[rule](real) == []  # the shared fixture was not touched


def test_planted_missing_child_file_is_caught(real: Templates) -> None:
    broken = clone(real)
    _root(broken)["AuthStack"]["Properties"]["TemplateURL"] = "no-such-child.yaml"
    assert check_template_urls(broken) == [
        "AuthStack: TemplateURL 'no-such-child.yaml' is not the local path auth.yaml"
    ]


def test_planted_oversized_templates_are_caught() -> None:
    assert check_sizes({"root.yaml": 45_000, "cert.yaml": 44_999, "auth.yaml": 1_048_575}) == [
        "root.yaml: 45000 bytes, limit 45000"
    ]
    assert check_sizes({"cert.yaml": 51_200, "frontend.yaml": 1_048_576}) == [
        "cert.yaml: 51200 bytes, limit 45000",
        "frontend.yaml: 1048576 bytes, limit 1048576",
    ]


def test_unknown_resource_type_in_a_child_forces_create_only_data(real: Templates) -> None:
    broken = clone(real)
    broken["auth.yaml"]["Resources"]["New"] = {"Type": "AWS::Kinesis::Stream", "Properties": {}}
    assert "auth.yaml:New: type AWS::Kinesis::Stream has no create-only data" in check_create_only(
        broken
    )
