"""Every IAM role created by the templates carries the baseline permissions boundary (req. 13).

Once set, the boundary cannot be removed (the baseline denies DeleteRolePermissionsBoundary), so a
role without it fails to create and dropping it later fails the update. YAML only, no AWS.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from cfn_yaml import clone, load_all

Templates = dict[str, dict[str, Any]]

BOUNDARY_ARN = "arn:${AWS::Partition}:iam::${AWS::AccountId}:policy/${PermissionsBoundaryName}"


def _roles(t: Templates) -> list[tuple[str, str, dict[str, Any]]]:
    """(file, logical id, resource) of every role: AWS::IAM::Role and SAM functions with no Role."""
    found = []
    for file, template in sorted(t.items()):
        for rid, res in template.get("Resources", {}).items():
            if res["Type"] == "AWS::IAM::Role":
                found.append((file, rid, res))
            elif res["Type"] == "AWS::Serverless::Function" and "Role" not in res["Properties"]:
                found.append((file, rid, res))  # SAM would create the role itself
    return found


def check_boundary(t: Templates) -> list[str]:
    problems: list[str] = []
    for file, rid, res in _roles(t):
        value = res.get("Properties", {}).get("PermissionsBoundary")
        if value is None:
            problems.append(f"{file}:{rid}: no PermissionsBoundary")
        elif value != {"Fn::Sub": BOUNDARY_ARN}:
            problems.append(f"{file}:{rid}: PermissionsBoundary is not built from the parameter")
        elif "PermissionsBoundaryName" not in t[file].get("Parameters", {}):
            problems.append(f"{file}:{rid}: parameter PermissionsBoundaryName is not declared")
    return problems


@pytest.fixture(scope="module")
def real() -> Templates:
    return load_all()


def test_every_role_has_the_boundary(real: Templates) -> None:
    assert check_boundary(real) == []


def test_the_bff_role_is_found_so_the_check_is_not_vacuous(real: Templates) -> None:
    assert [(f, r) for f, r, _ in _roles(real)] == [("auth-bff.yaml", "FunctionRole")]


def test_boundary_name_parameter_is_passed_by_the_root(real: Templates) -> None:
    passed = real["root.yaml"]["Resources"]["AuthBffStack"]["Properties"]["Parameters"]
    assert passed["PermissionsBoundaryName"] == {"Ref": "PermissionsBoundaryName"}
    assert "PermissionsBoundaryName" in real["root.yaml"]["Parameters"]


def _plant_role_without_boundary(t: Templates) -> None:
    del t["auth-bff.yaml"]["Resources"]["FunctionRole"]["Properties"]["PermissionsBoundary"]


def _plant_hardcoded_boundary(t: Templates) -> None:
    props = t["auth-bff.yaml"]["Resources"]["FunctionRole"]["Properties"]
    props["PermissionsBoundary"] = "arn:aws:iam::aws:policy/PowerUserAccess"


def _plant_boundary_ignoring_parameter(t: Templates) -> None:
    props = t["auth-bff.yaml"]["Resources"]["FunctionRole"]["Properties"]
    props["PermissionsBoundary"] = {
        "Fn::Sub": "arn:${AWS::Partition}:iam::${AWS::AccountId}:policy/iamp-x-boundary"
    }


def _plant_undeclared_parameter(t: Templates) -> None:
    del t["auth-bff.yaml"]["Parameters"]["PermissionsBoundaryName"]


def _plant_new_role_in_another_template(t: Templates) -> None:
    t["frontend.yaml"]["Resources"]["ExtraRole"] = {
        "Type": "AWS::IAM::Role",
        "Properties": {"AssumeRolePolicyDocument": {}},
    }


def _plant_sam_function_with_implicit_role(t: Templates) -> None:
    t["auth-bff.yaml"]["Resources"]["Second"] = {
        "Type": "AWS::Serverless::Function",
        "Properties": {"Handler": "h.h", "Runtime": "python3.14", "CodeUri": "x"},
    }


PLANTED: list[tuple[Callable[[Templates], None], str]] = [
    (_plant_role_without_boundary, "auth-bff.yaml:FunctionRole: no PermissionsBoundary"),
    (
        _plant_hardcoded_boundary,
        "auth-bff.yaml:FunctionRole: PermissionsBoundary is not built from the parameter",
    ),
    (
        _plant_boundary_ignoring_parameter,
        "auth-bff.yaml:FunctionRole: PermissionsBoundary is not built from the parameter",
    ),
    (
        _plant_undeclared_parameter,
        "auth-bff.yaml:FunctionRole: parameter PermissionsBoundaryName is not declared",
    ),
    (_plant_new_role_in_another_template, "frontend.yaml:ExtraRole: no PermissionsBoundary"),
    (_plant_sam_function_with_implicit_role, "auth-bff.yaml:Second: no PermissionsBoundary"),
]


@pytest.mark.parametrize(
    ("plant", "expected"), PLANTED, ids=[p[0].__name__.removeprefix("_plant_") for p in PLANTED]
)
def test_planted_defect_is_caught(
    real: Templates, plant: Callable[[Templates], None], expected: str
) -> None:
    broken = clone(real)
    plant(broken)
    assert expected in check_boundary(broken)
