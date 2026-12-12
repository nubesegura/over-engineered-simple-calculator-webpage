"""Read-only inventory of the CloudFormation stacks of one environment, without values.

For every stack of templates/stacks.json (the root stack and the certificate stack) it lists status,
termination protection, whether a stack policy is attached, the output keys and the resources
(logical ID, type, status). The nested stacks of the root are found by their parent (the
AWS::CloudFormation::Stack resources of the root), never by a name pattern, and listed as
root/<logical id>. The names of the DNS contract parameters of the webpage sub-path are listed
too. Physical IDs, output values, parameter values and parameters are never included, so the result
can go into the closing documentation or a post-deploy report.

    python scripts/iac_inventory.py --env dev|prod [--format json|markdown] [--output FILE]
    [--profile P]

Without --output the result goes to stdout. Exit codes: 0 done; 1 a stack could not be read (fail
closed); 2 bad arguments. Only describe and list calls are made.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError

import contract_publisher
from iac_common import (
    ENVIRONMENTS,
    ClientFactory,
    ConfigError,
    error_code,
    is_missing_stack,
    load_stacks,
    make_client_factory,
)

STACK_TYPE = "AWS::CloudFormation::Stack"


class InventoryError(Exception):
    """A stack could not be read."""


def stack_resources(client: Any, stack: str) -> list[dict[str, str]]:
    resources: list[dict[str, str]] = []
    token: str | None = None
    while True:
        page = client.list_stack_resources(
            StackName=stack, **({"NextToken": token} if token else {})
        )
        resources.extend(
            {
                "logicalId": item["LogicalResourceId"],
                "type": item["ResourceType"],
                "status": item["ResourceStatus"],
            }
            for item in page["StackResourceSummaries"]
        )
        token = page.get("NextToken")
        if not token:
            return sorted(resources, key=lambda r: r["logicalId"])


def stack_name(stack_id: str) -> str:
    """The name inside a stack id (arn:...:stack/<name>/<uuid>); a bare name stays as it is."""
    parts = stack_id.split("/")
    return parts[1] if len(parts) == 3 else stack_id


def describe_entry(
    entry: dict[str, Any],
    factory: ClientFactory,
    stack_id: str | None = None,
    parent: str | None = None,
) -> dict[str, Any]:
    client = factory("cloudformation", str(entry["region"]))
    target = stack_id or entry["stack"]
    base: dict[str, Any] = {
        "unit": entry["unit"],
        "stack": entry["stack"],
        "region": entry["region"],
        "parent": parent,
    }
    try:
        stack = client.describe_stacks(StackName=target)["Stacks"][0]
        policy = client.get_stack_policy(StackName=target)
        resources = stack_resources(client, target)
    except ClientError as exc:
        if is_missing_stack(exc):
            return {
                **base,
                "status": "ABSENT",
                "terminationProtection": False,
                "stackPolicy": False,
                "outputKeys": [],
                "resources": [],
            }
        raise InventoryError(f"cannot read stack {entry['stack']}: {error_code(exc)}") from exc
    except (BotoCoreError, KeyError, IndexError) as exc:
        raise InventoryError(f"cannot read stack {entry['stack']}: {type(exc).__name__}") from exc
    return {
        **base,
        "status": stack["StackStatus"],
        "terminationProtection": bool(stack.get("EnableTerminationProtection")),
        "stackPolicy": bool(policy.get("StackPolicyBody")),
        "outputKeys": sorted(o["OutputKey"] for o in stack.get("Outputs", [])),
        "resources": resources,
    }


def nested_entries(
    root: dict[str, Any], described: dict[str, Any], factory: ClientFactory
) -> list[dict[str, Any]]:
    """The nested stacks of an existing root, found through its AWS::CloudFormation::Stack
    resources (the parent link), sorted by logical id."""
    client = factory("cloudformation", str(root["region"]))
    try:
        items = client.list_stack_resources(StackName=root["stack"])["StackResourceSummaries"]
    except (ClientError, BotoCoreError, KeyError) as exc:
        label = error_code(exc) if isinstance(exc, ClientError) else type(exc).__name__
        raise InventoryError(f"cannot read the nested stacks of {root['stack']}: {label}") from exc
    nested = sorted(
        (item["LogicalResourceId"], item["PhysicalResourceId"])
        for item in items
        if item.get("ResourceType") == STACK_TYPE and item.get("PhysicalResourceId")
    )
    return [
        describe_entry(
            {
                "unit": f"{root['unit']}/{logical}",
                "stack": stack_name(physical),
                "region": root["region"],
            },
            factory,
            stack_id=physical,
            parent=described["stack"],
        )
        for logical, physical in nested
    ]


def contract_names(env: str, factory: ClientFactory) -> dict[str, Any]:
    """Names (never values) of the DNS contract parameters under the webpage sub-path."""
    path = contract_publisher.base_path(env)
    client = factory("ssm", contract_publisher.SSM_REGION)
    names: list[str] = []
    token: str | None = None
    try:
        while True:
            extra = {"NextToken": token} if token else {}
            page = client.get_parameters_by_path(
                Path=path, Recursive=True, WithDecryption=False, **extra
            )
            names.extend(p["Name"] for p in page.get("Parameters", []))
            token = page.get("NextToken")
            if not token:
                break
    except ClientError as exc:
        raise InventoryError(f"cannot read {path}/: {error_code(exc)}") from exc
    except BotoCoreError as exc:
        raise InventoryError(f"cannot read {path}/: {type(exc).__name__}") from exc
    return {"path": path, "parameters": sorted(names)}


def build_inventory(env: str, factory: ClientFactory) -> dict[str, Any]:
    _, entries = load_stacks(env)
    stacks: list[dict[str, Any]] = []
    for entry in entries:
        described = describe_entry(entry, factory)
        stacks.append(described)
        if entry["unit"] == "root" and described["status"] != "ABSENT":
            stacks.extend(nested_entries(entry, described, factory))
    return {"environment": env, "stacks": stacks, "contract": contract_names(env, factory)}


def render_markdown(inventory: dict[str, Any]) -> str:
    lines = [f"## Stack inventory: {inventory['environment']}", ""]
    for stack in inventory["stacks"]:
        lines.append(f"### {stack['stack']} ({stack['region']})")
        if stack["parent"]:
            lines.append(f"Nested in {stack['parent']}")
        lines.append(
            f"Status {stack['status']}, termination protection {stack['terminationProtection']},"
            f" stack policy {stack['stackPolicy']}, outputs: "
            f"{', '.join(stack['outputKeys']) or 'none'}"
        )
        lines.append("")
        if stack["resources"]:
            lines.extend(["| Logical ID | Type | Status |", "|---|---|---|"])
            lines.extend(
                f"| {r['logicalId']} | {r['type']} | {r['status']} |" for r in stack["resources"]
            )
            lines.append("")
    contract = inventory["contract"]
    lines.append(f"### DNS contract ({contract['path']})")
    lines.append("")
    lines.extend(f"- {name}" for name in contract["parameters"])
    if not contract["parameters"]:
        lines.append("none")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None, client_factory: ClientFactory | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inventory of the stacks of one environment")
    parser.add_argument("--env", required=True, choices=ENVIRONMENTS)
    parser.add_argument("--format", choices=["json", "markdown"], default="json")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--profile", default=None, help="AWS profile (local runs only)")
    args = parser.parse_args(argv)
    try:
        inventory = build_inventory(args.env, client_factory or make_client_factory(args.profile))
    except (InventoryError, ConfigError) as exc:
        print(f"::error::{exc}")
        return 1
    text = (
        json.dumps(inventory, indent=2) if args.format == "json" else render_markdown(inventory)
    ) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
