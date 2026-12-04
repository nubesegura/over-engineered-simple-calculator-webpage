"""Dependabot coverage check: every manifest folder is covered, every configured folder exists, entries follow D7."""

import fnmatch
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from security_scan.common import ScanError, glob_match, md_cell, write_summary
from security_scan.config import Limitation
from security_scan.manifests import Manifest

ECOSYSTEMS = ("pip", "docker", "terraform", "github-actions")
CONFIG_PATHS = (".github/dependabot.yml", ".github/dependabot.yaml")
D7_INTERVAL = "weekly"
D7_LIMIT = 5
D7_TARGET_BRANCH = "develop"
D7_PREFIX = "deps"
SCAN_WORKFLOW = ".github/workflows/security-scan.yml"
_TERRAFORM_PROVIDER = re.compile(r"required_providers|^\s*provider\s+\"", re.MULTILINE)


@dataclass
class CheckResult:
    """Failures and the folders skipped as known limitations."""

    errors: list[str] = field(default_factory=list)
    known_limitations: list[str] = field(default_factory=list)


def _folder(name: str) -> str:
    return str(PurePosixPath(name).parent)


def _declares_providers(path: Path) -> bool:
    try:
        return bool(_TERRAFORM_PROVIDER.search(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError):
        return False


def discover(root: Path, tracked: Sequence[str], manifests: Sequence[Manifest]) -> dict[str, set[str]]:
    """Return, per ecosystem, the folders (``.`` is the root) that carry a manifest."""
    found: dict[str, set[str]] = {ecosystem: set() for ecosystem in ECOSYSTEMS}
    found["pip"] = {manifest.directory for manifest in manifests}
    for name in tracked:
        base = PurePosixPath(name).name
        if fnmatch.fnmatchcase(base, "Dockerfile*"):
            found["docker"].add(_folder(name))
        if base == ".terraform.lock.hcl" or (base.endswith(".tf") and _declares_providers(root / name)):
            found["terraform"].add(_folder(name))
        if name.startswith(".github/workflows/"):
            found["github-actions"].add(".")
    return found


def normalise(directory: str) -> str:
    stripped = directory.strip().strip("/")
    return stripped or "."


def load_config(root: Path) -> dict[str, Any]:
    """Read ``.github/dependabot.yml``; a missing or malformed file is an error."""
    for candidate in CONFIG_PATHS:
        path = root / candidate
        if path.is_file():
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
            except yaml.YAMLError as error:
                raise ScanError(f"{candidate}: invalid YAML: {error}") from error
            if not isinstance(data, dict):
                raise ScanError(f"{candidate}: expected a mapping")
            return data
    raise ScanError("no .github/dependabot.yml found")


def entry_directories(entry: dict[str, Any]) -> list[str]:
    directories = [str(item) for item in entry.get("directories") or []]
    if entry.get("directory") is not None:
        directories.append(str(entry["directory"]))
    return [normalise(directory) for directory in directories]


def tracked_directories(tracked: Sequence[str]) -> set[str]:
    folders = {"."}
    for name in tracked:
        folders.update(str(parent) for parent in PurePosixPath(name).parents if str(parent) != ".")
    return folders


def has_minor_patch_group(entry: dict[str, Any]) -> bool:
    """Return whether the entry has a group covering the minor and patch update types."""
    groups = entry.get("groups")
    return isinstance(groups, dict) and any(
        isinstance(group, dict) and {"minor", "patch"} <= set(group.get("update-types") or [])
        for group in groups.values()
    )


def _d7_problems(label: str, entry: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    schedule = entry.get("schedule")
    if not isinstance(schedule, dict) or schedule.get("interval") != D7_INTERVAL:
        problems.append(f"{label}: schedule must be {D7_INTERVAL}")
    if not has_minor_patch_group(entry):
        problems.append(f"{label}: needs a group with the minor and patch update types")
    if entry.get("open-pull-requests-limit") != D7_LIMIT:
        problems.append(f"{label}: open-pull-requests-limit must be {D7_LIMIT}")
    if entry.get("target-branch") != D7_TARGET_BRANCH:
        problems.append(f"{label}: target-branch must be {D7_TARGET_BRANCH}")
    if entry.get("package-ecosystem") == "github-actions" and "." in entry_directories(entry):
        excluded = {str(path).lstrip("/") for path in entry.get("exclude-paths") or []}
        if SCAN_WORKFLOW not in excluded:
            problems.append(f"{label}: exclude-paths must contain {SCAN_WORKFLOW} (its pins are bumped centrally)")
    commit = entry.get("commit-message")
    if not isinstance(commit, dict) or commit.get("prefix") != D7_PREFIX:
        problems.append(f"{label}: commit-message prefix must be {D7_PREFIX}")
    return problems


def limitation_applies(item: Limitation, ecosystem: str, folder: str) -> bool:
    return item.ecosystem in ("", ecosystem) and glob_match(normalise(item.path), folder)


def check_coverage(
    config: dict[str, Any],
    discovered: dict[str, set[str]],
    tracked: Sequence[str],
    limitations: Sequence[Limitation],
) -> CheckResult:
    """Compare the configuration with the discovered folders and the D7 settings."""
    result = CheckResult()
    updates = [entry for entry in config.get("updates") or [] if isinstance(entry, dict)]
    existing = tracked_directories(tracked)
    covered: dict[str, list[str]] = {}
    for position, entry in enumerate(updates, start=1):
        ecosystem = str(entry.get("package-ecosystem"))
        label = f"update entry {position} ({ecosystem})"
        result.errors.extend(_d7_problems(label, entry))
        for directory in entry_directories(entry):
            covered.setdefault(ecosystem, []).append(directory)
            if not any(glob_match(directory, folder) for folder in existing):
                result.errors.append(f"{label}: configured directory does not exist: {directory}")
    for ecosystem in ECOSYSTEMS:
        for folder in sorted(discovered.get(ecosystem, ())):
            if any(glob_match(pattern, folder) for pattern in covered.get(ecosystem, [])):
                continue
            limitation = next((item for item in limitations if limitation_applies(item, ecosystem, folder)), None)
            if limitation:
                result.known_limitations.append(f"{ecosystem} {folder}: known limitation ({limitation.reason})")
            else:
                result.errors.append(f"{ecosystem}: folder with a manifest is not covered by dependabot.yml: {folder}")
    for item in limitations:
        if not any(
            limitation_applies(item, ecosystem, folder)
            for ecosystem, folders in discovered.items()
            for folder in folders
        ):
            result.errors.append(f"known limitation matches no manifest folder: {item.path}")
    return result


def render_report(result: CheckResult) -> str:
    """Return the Markdown report of the check."""
    lines = ["### Dependabot coverage", ""]
    lines += [f"- Error: {md_cell(error)}" for error in result.errors]
    lines += [f"- {md_cell(note)}" for note in result.known_limitations]
    if not result.errors:
        lines.append("Every manifest folder is covered and every configured directory exists.")
    return "\n".join(lines)


def run_check(
    root: Path, manifests: Sequence[Manifest], tracked: Sequence[str], limitations: Sequence[Limitation]
) -> int:
    """Run the check; return 1 when it finds any error."""
    try:
        config = load_config(root)
    except ScanError as error:
        write_summary(f"### Dependabot coverage\n\n- Error: {md_cell(str(error))}")
        return 1
    result = check_coverage(config, discover(root, tracked, manifests), tracked, limitations)
    write_summary(render_report(result))
    return 1 if result.errors else 0
