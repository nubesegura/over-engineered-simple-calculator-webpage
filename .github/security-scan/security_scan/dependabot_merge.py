"""Merge the discovered folders and the D7 policy into an existing ``dependabot.yml`` without dropping its entries."""

import copy
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from security_scan.common import ScanError, glob_match
from security_scan.dependabot_check import (
    D7_INTERVAL,
    D7_LIMIT,
    D7_PREFIX,
    D7_TARGET_BRANCH,
    ECOSYSTEMS,
    SCAN_WORKFLOW,
    entry_directories,
    has_minor_patch_group,
    normalise,
    tracked_directories,
)

_GROUP = {"patterns": ["*"], "update-types": ["minor", "patch"]}
_COMMENT = re.compile(r"\s*#")


class _IndentedDumper(yaml.SafeDumper):
    """Dump block sequences indented under their key, as Dependabot files are usually written."""

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        super().increase_indent(flow, False)


def _dump(data: object) -> str:
    return yaml.dump(
        data, Dumper=_IndentedDumper, sort_keys=False, default_flow_style=False, width=120, allow_unicode=True
    )


def _as_dict(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def apply_policy(entry: dict[str, Any]) -> None:
    """Apply the D7 fields to one update entry, keeping every other key."""
    if entry.get("package-ecosystem") == "github-actions" and "." in entry_directories(entry):
        excluded = [str(path) for path in entry.get("exclude-paths") or []]
        if SCAN_WORKFLOW not in {path.lstrip("/") for path in excluded}:
            entry["exclude-paths"] = [*excluded, SCAN_WORKFLOW]
    entry["schedule"] = {**_as_dict(entry.get("schedule")), "interval": D7_INTERVAL}
    entry["target-branch"] = D7_TARGET_BRANCH
    entry["open-pull-requests-limit"] = D7_LIMIT
    entry["commit-message"] = {**_as_dict(entry.get("commit-message")), "prefix": D7_PREFIX}
    if not has_minor_patch_group(entry):
        entry["groups"] = {**_as_dict(entry.get("groups")), "minor-and-patch": copy.deepcopy(_GROUP)}


def _spelled(folder: str) -> str:
    return "/" if folder == "." else "/" + folder


def _add_directories(entry: dict[str, Any], folders: Sequence[str]) -> dict[str, Any]:
    """Return the entry with the folders added to its directories (a single ``directory`` becomes a list)."""
    added = [_spelled(folder) for folder in folders]
    if isinstance(entry.get("directories"), list):
        entry["directories"] = [*entry["directories"], *added]
        return entry
    single = entry.get("directory")
    rebuilt: dict[str, Any] = {}
    for key, value in entry.items():
        if key == "directory":
            rebuilt["directories"] = [value, *added]
        else:
            rebuilt[key] = value
    if single is None:
        rebuilt["directories"] = added
    return rebuilt


def _comments(text: str, count: int) -> tuple[list[str], list[list[str]]]:
    """Return the leading file comments and the comment block above each update entry (empty when unsure)."""
    lines = text.splitlines()
    head: list[str] = []
    for line in lines:
        if not line.strip() or _COMMENT.match(line):
            head.append(line.strip())
        else:
            break
    while head and not head[-1]:
        head.pop()
    start = next((index for index, line in enumerate(lines) if line.rstrip() == "updates:"), None)
    if start is None:
        return head, [[] for _ in range(count)]
    marker = next((re.match(r"(\s*)- ", line) for line in lines[start + 1 :] if re.match(r"\s*- ", line)), None)
    if marker is None:
        return head, [[] for _ in range(count)]
    entry_start = re.compile(re.escape(marker.group(1)) + r"- ")
    blocks: list[list[str]] = []
    for index in range(start + 1, len(lines)):
        if entry_start.match(lines[index]):
            above: list[str] = []
            cursor = index - 1
            while cursor > start and _COMMENT.match(lines[cursor]):
                above.insert(0, lines[cursor].strip())
                cursor -= 1
            blocks.append(above)
    return head, blocks if len(blocks) == count else [[] for _ in range(count)]


def merge_dependabot(
    existing: str, folders: Mapping[str, Sequence[str]], tracked: Sequence[str]
) -> tuple[str, list[str]]:
    """Return the merged file text and the notes about configured directories that no longer exist."""
    try:
        data = yaml.safe_load(existing)
    except yaml.YAMLError as error:
        raise ScanError(f"existing dependabot file: invalid YAML: {error}") from error
    if not isinstance(data, dict):
        raise ScanError("existing dependabot file: expected a mapping")
    raw_updates = data.get("updates") or []
    if not isinstance(raw_updates, list) or not all(isinstance(item, dict) for item in raw_updates):
        raise ScanError("existing dependabot file: 'updates' must be a list of mappings")
    updates: list[dict[str, Any]] = list(raw_updates)
    head, blocks = _comments(existing, len(updates))
    existing_folders = tracked_directories(tracked)
    notes: list[str] = []
    covered: dict[str, list[str]] = {}
    for position, entry in enumerate(updates, start=1):
        ecosystem = str(entry.get("package-ecosystem"))
        for directory in entry_directories(entry):
            covered.setdefault(ecosystem, []).append(directory)
            if not any(glob_match(directory, folder) for folder in existing_folders):
                notes.append(f"update entry {position} ({ecosystem}): configured directory does not exist: {directory}")
    for ecosystem in ECOSYSTEMS:
        missing = [
            folder
            for folder in sorted(folders.get(ecosystem, ()))
            if not any(glob_match(pattern, normalise(folder)) for pattern in covered.get(ecosystem, []))
        ]
        if not missing:
            continue
        found = next((i for i, entry in enumerate(updates) if entry.get("package-ecosystem") == ecosystem), None)
        if found is None:
            updates.append({"package-ecosystem": ecosystem, "directories": []})
            blocks.append([])
            found = len(updates) - 1
        updates[found] = _add_directories(updates[found], missing)
    for entry in updates:
        apply_policy(entry)
    top = {key: value for key, value in data.items() if key not in ("version", "updates")}
    parts = [*head, *([""] if head else [])]
    parts.append(_dump({"version": data.get("version", 2), **top}).rstrip("\n"))
    rendered = []
    for entry, block in zip(updates, blocks, strict=True):
        body = "\n".join("  " + line for line in _dump([entry]).rstrip("\n").split("\n"))
        rendered.append("\n".join([*("  " + line for line in block), body]))
    parts.append("updates:\n" + "\n\n".join(rendered))
    return "\n".join(parts) + "\n", notes


def read_existing(target: Path, candidates: Sequence[str]) -> tuple[Path, str] | None:
    """Return the path and text of the first existing Dependabot file of the target."""
    for candidate in candidates:
        path = target / candidate
        if path.is_file():
            return path, path.read_text(encoding="utf-8")
    return None
