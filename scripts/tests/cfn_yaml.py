"""Offline reader of CloudFormation YAML for the template tests (no cfn-lint, no network).

Short-form tags (!Ref, !Sub, !GetAtt, ...) become the long-form dictionaries, so the tests walk
plain Python data. `!GetAtt A.B.C` is normalised to the string form `{"Fn::GetAtt": "A.B.C"}`.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

TEMPLATES_DIR = Path(__file__).resolve().parents[2] / "templates"
SUB_VARIABLE = re.compile(r"\$\{([A-Za-z0-9:.]+)\}")


class _CfnLoader(yaml.SafeLoader):  # type: ignore[misc]
    """SafeLoader that understands the CloudFormation short-form tags."""


def _construct(loader: _CfnLoader, suffix: str, node: yaml.Node) -> dict[str, Any]:
    value: Any
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    elif isinstance(node, yaml.MappingNode):
        value = loader.construct_mapping(node, deep=True)
    else:
        raise TypeError(type(node))
    if suffix in ("Ref", "Condition"):
        return {suffix: value}
    if suffix == "GetAtt" and isinstance(value, list):
        value = ".".join(value)
    return {f"Fn::{suffix}": value}


_CfnLoader.add_multi_constructor("!", _construct)


def load_text(text: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.load(text, Loader=_CfnLoader)  # noqa: S506 - SafeLoader subclass
    return loaded


def load_template(name: str) -> dict[str, Any]:
    return load_text((TEMPLATES_DIR / name).read_text(encoding="utf-8"))


def load_all() -> dict[str, dict[str, Any]]:
    """Every templates/*.yaml by file name, as freshly loaded (mutable) data."""
    return {p.name: load_template(p.name) for p in sorted(TEMPLATES_DIR.glob("*.yaml"))}


def clone(templates: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return copy.deepcopy(templates)


def walk(node: Any) -> Iterator[Any]:
    """Every node of the tree, the node itself first."""
    yield node
    if isinstance(node, dict):
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def references(node: Any) -> set[str]:
    """Names used by Ref, Fn::Sub variables and Fn::GetAtt (first segment) under `node`."""
    names: set[str] = set()
    for item in walk(node):
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("Ref"), str):
            names.add(item["Ref"])
        sub = item.get("Fn::Sub")
        text = sub[0] if isinstance(sub, list) and sub else sub
        if isinstance(text, str):
            names.update(m.split(".")[0] for m in SUB_VARIABLE.findall(text))
        if isinstance(item.get("Fn::GetAtt"), str):
            names.add(item["Fn::GetAtt"].split(".")[0])
    return names
