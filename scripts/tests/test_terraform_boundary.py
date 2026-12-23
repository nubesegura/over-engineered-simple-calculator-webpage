"""Every role of the Terraform modules carries the baseline permissions boundary (13.2).

Once set, the boundary cannot be removed (the baseline denies DeleteRolePermissionsBoundary), so
a role without it fails to create and dropping it later fails the update. Text scan only.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

MODULES = Path(__file__).resolve().parents[2] / "modules"
ROLE_START = re.compile(r'^resource\s+"aws_iam_role"\s+"([^"]+)"\s*\{', re.MULTILINE)
BOUNDARY = re.compile(r"^\s*permissions_boundary\s*=\s*(\S.*)$", re.MULTILINE)


def _block(text: str, start: int) -> str:
    """Body of the block whose opening brace ends at `start` (braces in strings are balanced)."""
    depth = 1
    pos = start
    while depth and pos < len(text):
        depth += {"{": 1, "}": -1}.get(text[pos], 0)
        pos += 1
    return text[start:pos]


def check_roles(files: dict[str, str]) -> tuple[list[str], int]:
    """(problems, number of roles found) for {file name: Terraform text}."""
    problems: list[str] = []
    found = 0
    for name, text in sorted(files.items()):
        for match in ROLE_START.finditer(text):
            found += 1
            body = _block(text, match.end())
            boundary = BOUNDARY.search(body)
            label = f"{name}: aws_iam_role.{match.group(1)}"
            if boundary is None:
                problems.append(f"{label} has no permissions_boundary")
            elif "permissions_boundary_arn" not in boundary.group(1):
                problems.append(f"{label} permissions_boundary ignores the module variable")
    return problems, found


def _real() -> dict[str, str]:
    # .terraform holds the downloaded blocks: they are checked in their own repository.
    return {
        str(p.relative_to(MODULES)): p.read_text(encoding="utf-8")
        for p in MODULES.rglob("*.tf")
        if ".terraform" not in p.parts
    }


def test_every_role_in_modules_has_the_boundary() -> None:
    problems, _ = check_roles(_real())
    assert problems == []


def test_the_bff_passes_the_boundary_to_the_function_block() -> None:
    # The role of the function is declared by the lambda-function block.
    main = (MODULES / "auth-bff" / "main.tf").read_text(encoding="utf-8")
    assert re.search(
        r"^\s*permissions_boundary_name\s*=\s*var\.permissions_boundary_name$", main, re.MULTILINE
    )


def test_the_boundary_name_variable_is_declared_and_set_once_in_root_hcl() -> None:
    variables = (MODULES / "auth-bff" / "variables.tf").read_text(encoding="utf-8")
    root = (MODULES.parent / "environments" / "root.hcl").read_text(encoding="utf-8")
    assert 'variable "permissions_boundary_name"' in variables
    assert len(re.findall(r"^\s*permissions_boundary_name\s*=", root, re.MULTILINE)) == 1


HEAD = 'resource "aws_iam_role" "x" {\n'
GOOD = HEAD + '  name = "n"\n  permissions_boundary = local.permissions_boundary_arn\n}\n'

PLANTED = {
    "role without boundary": HEAD + '  name = "n"\n}\n',
    "hardcoded boundary": HEAD + '  permissions_boundary = "arn:aws:iam::1:policy/p"\n}\n',
    "boundary only in a comment": HEAD
    + "  # permissions_boundary = local.permissions_boundary_arn\n}\n",
    "second role without boundary": GOOD + 'resource "aws_iam_role" "y" {\n  name = "m"\n}\n',
}


def test_good_fixture_passes() -> None:
    assert check_roles({"good.tf": GOOD}) == ([], 1)


@pytest.mark.parametrize("name", sorted(PLANTED))
def test_planted_defect_is_caught(name: str) -> None:
    problems, found = check_roles({"bad.tf": PLANTED[name]})
    assert found >= 1
    assert problems, name
