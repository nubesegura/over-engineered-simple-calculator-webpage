"""Builds docs/workflows-flow-animation.html from stages.py, scenarios.py and engine.html.

Usage (from the repository root):
    python scripts/diagrams/workflows/build.py            write the page
    python scripts/diagrams/workflows/build.py --check    exit 1 when the committed page is stale
    python scripts/diagrams/workflows/build.py --out FILE write the page somewhere else

Before writing, the data is checked against the real .github/workflows files: every job and step
named by a stage must exist, every YAML step must be drawn, and the scenarios must be consistent.
Each task gets the YAML line numbers of its steps. Standard library only: the workflow files are
read line by line (block style, two-space indentation, as every file of this repository is written);
a file in another shape fails the build instead of being misread.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
# scripts/diagrams on the path: the data modules are imported as the package `workflows`, so this
# file and architecture/build.py do not share the module name `build`.
sys.path.insert(0, str(HERE.parent))

from workflows.scenarios import DATA

REPO = HERE.parents[2]
PAGE = REPO / "docs" / "workflows-flow-animation.html"
OUTCOMES = ("succeeded", "failed", "skipped", "rejected", "canceled")
PRIVACY = ((r"(?<!\d)\d{12}(?!\d)", "12-digit number"), (r"[\w.+-]+@[\w-]+\.\w{2,}", "email"))
JOB = re.compile(r"^  ([A-Za-z0-9_-]+):\s*(#.*)?$")
STEP = re.compile(r"^      - (.*)$")
KEY = re.compile(r"^(name|uses):\s*(.+?)\s*$")


def _scalar(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        return text[1:-1]
    return text


def read_workflow(
    text: str, name: str, err: list[str]
) -> tuple[dict[str, dict[str, int]], list[str]]:
    """jobs[job] = {step key: line} for jobs with steps, and the reusable workflows called by the
    file.

    Step key = its name, else its uses before the @, else #n (1-based); a repeated key gets " #n".
    """
    if "\t" in text:
        err.append(f"{name}: tab characters; the reader expects spaces")
    lines = text.splitlines()
    if "jobs:" not in lines:
        err.append(f"{name}: no top-level 'jobs:' line")
        return {}, []
    found: dict[str, list[dict[str, Any]]] = {}  # job -> steps [{line, name, uses}]
    calls: list[str] = []
    callers: set[str] = set()
    job: str | None = None
    in_steps = False
    for n, raw in enumerate(lines[lines.index("jobs:") + 1 :], start=lines.index("jobs:") + 2):
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            break  # the next top-level key
        if m := JOB.match(line):
            job, in_steps = m.group(1), False
            found[job] = []
            continue
        if job is None:
            continue
        if line.startswith("    uses:"):
            calls.append(_scalar(line.split(":", 1)[1]).split("/")[-1])
            callers.add(job)
        elif line.startswith("    steps:"):
            in_steps = True
        elif re.match(r"^    \S", line):
            in_steps = False
        elif in_steps and (s := STEP.match(line)):
            found[job].append({"line": n})
            if k := KEY.match(s.group(1)):
                found[job][-1][k.group(1)] = _scalar(k.group(2))
        elif (
            in_steps
            and found[job]
            and re.match(r"^        \S", line)
            and (k := KEY.match(line[8:]))
        ):
            found[job][-1].setdefault(k.group(1), _scalar(k.group(2)))
    jobs: dict[str, dict[str, int]] = {}
    for j, steps in found.items():
        if j in callers:
            continue
        if not steps:
            err.append(f"{name}: job {j} has neither steps nor uses")
        keys: dict[str, int] = {}
        for i, st in enumerate(steps, start=1):
            key = st.get("name") or (st["uses"].split("@")[0] if st.get("uses") else f"#{i}")
            keys[f"{key} #{i}" if key in keys else key] = st["line"]
        jobs[j] = keys
    return jobs, calls


def read_workflows(
    repo: Path, err: list[str]
) -> tuple[dict[tuple[str, str], dict[str, int]], dict[str, list[str]]]:
    """real[(file, job)] = {step key: line}; calls[file] = reusable workflows called by the file."""
    real: dict[tuple[str, str], dict[str, int]] = {}
    calls: dict[str, list[str]] = {}
    for f in sorted((repo / ".github" / "workflows").glob("*.y*ml")):
        jobs, called = read_workflow(f.read_text(encoding="utf-8"), f.name, err)
        calls[f.name] = called
        for job, steps in jobs.items():
            real[(f.name, job)] = steps
    return real, calls


def check_stages(
    d: dict[str, Any], real: dict[tuple[str, str], dict[str, int]], err: list[str]
) -> None:
    covered: dict[tuple[str, str], set[str]] = {}
    for sid, s in d["stages"].items():
        key = (s["file"], s["job"])
        if key not in real:
            err.append(f"stage {sid}: job {key} not in YAML")
            continue
        if not s.get("summary"):
            err.append(f"stage {sid}: summary missing")
        if len(s["name"]) > 28:
            err.append(f"stage {sid}: name over 28 chars")
        if len(s["tasks"]) > 9:
            err.append(
                f"stage {sid}: {len(s['tasks'])} tasks; split into two stages of the same job (max "
                "9)"
            )
        for t in s["tasks"]:
            if len(t["t"]) > 34:
                err.append(f"stage {sid}: task label over 34 chars: {t['t']}")
            if not t.get("do"):
                err.append(f"stage {sid}: task '{t['t']}' needs 'do'")
            t["lines"] = []
            for st in t["steps"]:
                if st not in real[key]:
                    err.append(
                        f"stage {sid}: step '{st}' not in {key}; available: {list(real[key])}"
                    )
                else:
                    t["lines"].append(real[key][st])
                    covered.setdefault(key, set()).add(st)
    for key, steps in real.items():
        miss = set(steps) - covered.get(key, set())
        if miss:
            err.append(f"{key}: YAML steps not drawn: {sorted(miss)}")
    # Tasks of one job must follow the YAML order across its stages.
    by_job: dict[tuple[str, str], list[int]] = {}
    for s in d["stages"].values():
        for t in s["tasks"]:
            by_job.setdefault((s["file"], s["job"]), []).extend(t["lines"])
    for key, order in by_job.items():
        if order != sorted(order):
            err.append(f"{key}: tasks are not in the YAML step order")


def column(by: dict[str, Any], i: dict[str, Any]) -> int:
    return 1 + max(column(by, by[a]) for a in i["after"]) if i.get("after") else 0


def check_scenario(d: dict[str, Any], sc: dict[str, Any], used: set[str], err: list[str]) -> None:
    n = sc.get("id", "?")
    for k in ("group", "title", "desc", "result", "trigger", "stages"):
        if not sc.get(k):
            err.append(f"scenario {n}: {k} missing")
    if sc["trigger"]["type"] not in ("push", "pr", "manual", "schedule", "call"):
        err.append(f"scenario {n}: bad trigger type")
    if sc["trigger"].get("entry") not in d["files"]:
        err.append(f"scenario {n}: trigger.entry must be a workflow file")
    by = {i["id"]: i for i in sc["stages"]}
    if len(by) != len(sc["stages"]):
        err.append(f"scenario {n}: duplicate instance ids")
    bad = [a for i in sc["stages"] for a in i.get("after", []) if a not in by]
    if bad:
        err.append(f"scenario {n}: unknown after {bad}")
        return
    cells: dict[tuple[int, int], str] = {}
    jobs: dict[tuple[str, str, str], list[tuple[tuple[int, int], str]]] = {}
    for i in sc["stages"]:
        if i["stage"] not in d["stages"]:
            err.append(f"scenario {n}: unknown stage {i['stage']}")
            continue
        used.add(i["stage"])
        s = d["stages"][i["stage"]]
        cell = (column(by, i), i.get("lane", 0))
        if cell in cells:
            err.append(
                f"scenario {n}: {i['id']} and {cells[cell]} share column {cell[0]} lane {cell[1]}; "
                "change lane"
            )
        cells[cell] = i["id"]
        jobs.setdefault((s["file"], s["job"], i.get("run", "")), []).append((cell, i["id"]))
        o = i.get("outcome", "succeeded")
        if o not in OUTCOMES:
            err.append(f"scenario {n}: {i['id']} bad outcome {o}")
        if o == "failed" and not 0 <= i.get("failAt", -1) < len(s["tasks"]):
            err.append(f"scenario {n}: {i['id']} failed needs failAt (0-based task index)")
        if any(not 0 <= k < len(s["tasks"]) for k in i.get("skip", [])):
            err.append(f"scenario {n}: {i['id']} skip index out of range")
        blocked = any(by[a].get("outcome") in OUTCOMES[1:] for a in i.get("after", []))
        if blocked and o != "skipped" and not i.get("always"):
            err.append(
                f"scenario {n}: {i['id']} runs after a failed/skipped stage; set outcome skipped "
                "or always:true"
            )
    for job, lst in jobs.items():
        if len(lst) > 1:
            xs, ys = [c[0] for c, _ in lst], [c[1] for c, _ in lst]
            for c, iid in cells.items():
                if (
                    min(xs) <= c[0] <= max(xs)
                    and min(ys) <= c[1] <= max(ys)
                    and iid not in [z for _, z in lst]
                ):
                    err.append(
                        f"scenario {n}: {iid} sits inside the frame of job {job}; change lane"
                    )


def render(repo: Path) -> tuple[bytes, list[str], str]:
    """Returns the page, the list of errors and a one-line summary."""
    d: dict[str, Any] = json.loads(
        json.dumps(DATA)
    )  # a private copy: the checks add line numbers to it
    err: list[str] = []
    real, calls = read_workflows(repo, err)
    if set(d["files"]) != set(calls):
        err.append(
            f"files differ: data-only {set(d['files']) - set(calls)}, yaml-only "
            f"{set(calls) - set(d['files'])}"
        )
    for f, x in d["files"].items():
        x["calls"] = list(dict.fromkeys(calls.get(f, [])))
        if not x.get("role") or not x.get("triggers"):
            err.append(f"{f}: role and triggers required")
    check_stages(d, real, err)
    used: set[str] = set()
    for sc in d["scenarios"]:
        check_scenario(d, sc, used, err)
    unused = set(d["stages"]) - used
    if unused:
        err.append(f"stages never used in a scenario: {sorted(unused)}")
    txt = json.dumps(d, ensure_ascii=False, indent=1)
    for pattern, what in PRIVACY:
        found = re.search(pattern, txt)
        if found:
            err.append(f"privacy: {what} found: {found.group()}")
    html = (HERE / "engine.html").read_text(encoding="utf-8")
    html = html.replace("__TITLE__", d["title"]).replace("/*DATA*/null", txt.replace("</", "<\\/"))
    summary = (
        f"files={len(calls)} jobs={len(real)} steps={sum(map(len, real.values()))} "
        f"stages={len(d['stages'])} scenarios={len(d['scenarios'])}"
    )
    return html.replace("\r\n", "\n").encode("utf-8"), err, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--out", type=Path, default=PAGE, help="where to write the page (default: %(default)s)"
    )
    parser.add_argument(
        "--check", action="store_true", help="compare with the committed page instead of writing"
    )
    args = parser.parse_args(argv)
    page, err, summary = render(REPO)
    if err:
        print("\n".join("FAIL " + e for e in err))
        return 1
    if args.check:
        if PAGE.is_file() and PAGE.read_bytes() == page:
            print(f"OK {PAGE.relative_to(REPO)} is up to date ({summary})")
            return 0
        print(
            f"FAIL {PAGE.relative_to(REPO)} is stale: run python "
            "scripts/diagrams/workflows/build.py"
        )
        return 1
    args.out.write_bytes(page)
    print(f"OK {args.out} {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
