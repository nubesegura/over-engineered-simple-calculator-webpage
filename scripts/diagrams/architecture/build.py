"""Builds docs/architecture-scenarios.html from scenes, stacks, layout, icons/ and engine.html.

Usage (from the repository root):
    python scripts/diagrams/architecture/build.py            write the page
    python scripts/diagrams/architecture/build.py --check    exit 1 when the committed page is stale
    python scripts/diagrams/architecture/build.py --out FILE write the page somewhere else

Before writing, the data is checked against the real templates: every resource of every template in
templates/stacks.json and of every nested stack of a root template must have one row in stacks.py
(and no row may name a resource that does not exist), the values passed between stacks are read
from the root template (nested parameters with !GetAtt, and root parameters the deploy script fills
from the output of another stack; the templates have no exports), and the scenes must be
consistent (nodes and edges of the scene, at most 14 visible nodes and 9 steps, known icons, no
private data). Standard library only: the templates are read line by line (block style, two-space
indentation); a template in another shape fails the build instead of being misread.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
# scripts/diagrams on the path: the data modules are imported as the package `architecture`, so this
# file and workflows/build.py do not share the module name `build`.
sys.path.insert(0, str(HERE.parent))

from architecture.layout import NODE, SIZE, ZONES
from architecture.scenes import EDGES, NODES, SCENES
from architecture.stacks import LINKS, OTHER, RESOURCES, STEPS, UNITS

REPO = HERE.parents[2]
PAGE = REPO / "docs" / "architecture-scenarios.html"
SCRIPT = "scripts/diagrams/architecture/build.py"
AS_OF = "2026-12-11"
SOURCES = (
    "templates/*.yaml and stacks.json, parameters/, src/auth_bff, src/calculator_app/lib, "
    "scripts/cfn_deploy.py, cert_stack.py, contract_publisher.py, docs/dns-contract.md, "
    ".github/workflows/certificate*.yml and deploy*.yml, docs/architecture.md, docs/technical.md"
)
LIMITS = {"nodes": 14, "steps": 9, "title": 18}
PRIVACY = (
    (r"(?<!\d)\d{12}(?!\d)", "12-digit number"),
    (r"[\w.+-]+@[\w-]+\.\w{2,}", "email"),
    (r"arn:aws[\w-]*:[\w-]*:[\w-]*:\d+", "ARN with an account"),
)
KINDS = {
    "call": "synchronous call",
    "event": "event, trust or configuration",
    "data": "data copy, log or metric",
    "control": "deployment or operator action",
    "alert": "alert",
}
ICON_BY_TYPE = {
    "AWS::Cognito::UserPool": "cognito",
    "AWS::Cognito::UserPoolClient": "cognito",
    "AWS::SecretsManager::Secret": "secrets-manager",
    "AWS::SecretsManager::ResourcePolicy": "secrets-manager",
    "AWS::CertificateManager::Certificate": "certificate-manager",
    "AWS::SNS::Topic": "sns-topic",
    "AWS::SNS::TopicPolicy": "sns-topic",
    "AWS::SNS::Subscription": "sns-email-notification",
    "AWS::CloudWatch::Alarm": "cw-alarm",
    "AWS::Logs::LogGroup": "cw-logs",
    "AWS::IAM::Role": "iam-role",
    "AWS::IAM::RolePolicy": "iam-role",
    "AWS::Serverless::Function": "lambda-function",
    "AWS::Lambda::Url": "lambda-function",
    "AWS::Lambda::Permission": "lambda-function",
    "AWS::S3::Bucket": "s3-bucket",
    "AWS::S3::BucketPolicy": "s3-bucket",
    "AWS::CloudFront::OriginAccessControl": "cloudfront",
    "AWS::CloudFront::ResponseHeadersPolicy": "cloudfront",
    "AWS::CloudFront::Distribution": "cloudfront",
    "AWS::CloudFormation::Stack": "cfn-stack",
}
GROUP_BY_SERVICE = {
    "Cognito": "Cognito",
    "SecretsManager": "Secrets Manager",
    "CertificateManager": "Certificate Manager",
    "SNS": "SNS",
    "CloudWatch": "CloudWatch alarms",
    "Logs": "CloudWatch Logs",
    "IAM": "IAM",
    "Serverless": "Lambda",
    "Lambda": "Lambda",
    "S3": "S3",
    "CloudFront": "CloudFront",
    "CloudFormation": "Nested stacks",
}
NAME_KEYS = (
    "UserPoolName",
    "ClientName",
    "Name",
    "RoleName",
    "PolicyName",
    "BucketName",
    "AlarmName",
    "LogGroupName",
    "FunctionName",
    "TopicName",
)
RESOURCE = re.compile(r"^  ([A-Za-z0-9]+):\s*$")
TYPE = re.compile(r"^    Type:\s*(\S+)\s*$")
SUB = re.compile(r'^\s+(?:- )?(\w+):\s*!Sub\s+"([^"]+)"\s*$')
TAG_NAME = re.compile(r"^\s+- Key:\s*Name\s*$")
TAG_VALUE = re.compile(r'^\s+Value:\s*!Sub\s+"([^"]+)"\s*$')


# ---------------------------------------------------------------- templates
def read_template(text: str, name: str, err: list[str]) -> dict[str, dict[str, str]]:
    """{logical id: {"type": ..., "name": raw !Sub name or ""}} of the Resources section."""
    if "\t" in text:
        err.append(f"{name}: tab characters; the reader expects spaces")
    lines = text.splitlines()
    if "Resources:" not in lines:
        err.append(f"{name}: no top-level 'Resources:' line")
        return {}
    out: dict[str, dict[str, str]] = {}
    current: str | None = None
    tag = False
    for line in lines[lines.index("Resources:") + 1 :]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            break  # the next top-level key (Outputs)
        if m := RESOURCE.match(line):
            current = m.group(1)
            out[current] = {"type": "", "name": ""}
            continue
        if current is None:
            err.append(f"{name}: unexpected line before the first resource: {line.strip()}")
            continue
        if t := TYPE.match(line):
            out[current]["type"] = t.group(1)
        elif out[current]["name"]:
            continue
        elif (s := SUB.match(line)) and s.group(1) in NAME_KEYS:
            out[current]["name"] = s.group(2)
        elif TAG_NAME.match(line):
            tag = True
            continue
        elif tag and (v := TAG_VALUE.match(line)):
            out[current]["name"] = v.group(1)
        tag = False
    for logical, r in out.items():
        if not r["type"]:
            err.append(f"{name}: resource {logical} has no Type line at four spaces")
    return out


NESTED_TYPE = "AWS::CloudFormation::Stack"
TEMPLATE_URL = re.compile(r"^      TemplateURL:\s*(\S+)\s*$")
GETATT = re.compile(r"^        (\w+):\s*!GetAtt\s+(\w+)\.Outputs\.(\w+)\s*$")
REF = re.compile(r"^        (\w+):\s*!Ref\s+(\w+)\s*$")
OUTPUT = re.compile(r"^  (\w+):\s*$")


def read_outputs(text: str) -> set[str]:
    """Names of the Outputs section of a template."""
    lines = text.splitlines()
    if "Outputs:" not in lines:
        return set()
    out: set[str] = set()
    for line in lines[lines.index("Outputs:") + 1 :]:
        if line.strip() and not line.startswith(" ") and not line.startswith("#"):
            break
        if m := OUTPUT.match(line):
            out.add(m.group(1))
    return out


def read_nested(text: str) -> list[dict[str, Any]]:
    """Nested stacks of a root template: logical id, TemplateURL and the parameters passed to each.

    params[name] = ("getatt", sibling logical id, output) or ("ref", root parameter).
    """
    lines = text.splitlines()
    found: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in lines[lines.index("Resources:") + 1 :] if "Resources:" in lines else []:
        if line.strip() and not line.startswith(" ") and not line.lstrip().startswith("#"):
            break
        if m := RESOURCE.match(line):
            current = {"logical": m.group(1), "type": "", "url": "", "params": {}}
            found.append(current)
        elif current is None:
            continue
        elif t := TYPE.match(line):
            current["type"] = t.group(1)
        elif u := TEMPLATE_URL.match(line):
            current["url"] = u.group(1)
        elif g := GETATT.match(line):
            current["params"][g.group(1)] = ("getatt", g.group(2), g.group(3))
        elif r := REF.match(line):
            current["params"][r.group(1)] = ("ref", r.group(2))
    return [n for n in found if n["type"] == NESTED_TYPE]


def read_templates(
    repo: Path, err: list[str]
) -> tuple[
    list[dict[str, Any]],
    dict[str, dict[str, dict[str, str]]],
    dict[str, str],
    dict[tuple[str, str], list[str]],
]:
    """Stacks of the page (stacks.json entries for dev plus the nested stacks of a root), the
    resources per unit, the naming values of the dev parameter file, and the links between
    stacks: (producer, consumer) -> parameters passed (empty for a root and its nested child)."""
    stacks = json.loads((repo / "templates" / "stacks.json").read_text(encoding="utf-8"))
    entries: list[dict[str, Any]] = stacks["environments"]["dev"]
    prod = stacks["environments"]["prod"]
    if [(e["unit"], e["template"]) for e in prod] != [(e["unit"], e["template"]) for e in entries]:
        err.append(
            "stacks.json: dev and prod list different units or templates; the page assumes one list"
        )
    deploy_script = (repo / "scripts" / "cfn_deploy.py").read_text(encoding="utf-8")
    texts = {e["unit"]: (repo / e["template"]).read_text(encoding="utf-8") for e in entries}
    units: list[dict[str, Any]] = []
    templates: dict[str, dict[str, dict[str, str]]] = {}
    links: dict[tuple[str, str], list[str]] = {}
    for e in entries:
        u = e["unit"]
        stack = e["stack"].removesuffix("-dev") + "-<env>"
        templates[u] = read_template(texts[u], e["template"], err)
        nested = read_nested(texts[u])
        units.append(
            {
                "unit": u,
                "stack": stack,
                "region": e["region"],
                "template": e["template"],
                "sam": e["sam"],
                "role": "root" if nested else "stack",
            }
        )
        by_logical: dict[str, str] = {}
        for n in nested:
            child = Path(n["url"]).stem
            template = f"templates/{n['url']}"
            path = repo / template
            if not n["url"] or not path.is_file():
                err.append(f"{e['template']}: nested stack {n['logical']} has no local TemplateURL")
                continue
            text = path.read_text(encoding="utf-8")
            by_logical[n["logical"]] = child
            templates[child] = read_template(text, template, err)
            units.append(
                {
                    "unit": child,
                    "stack": f"{stack}-{n['logical']}-<id>",
                    "region": e["region"],
                    "template": template,
                    "sam": "Transform: AWS::Serverless" in text,
                    "role": "nested",
                    "parent": u,
                    "logical": n["logical"],
                }
            )
            links[(u, child)] = []
        for n in nested:
            if n["logical"] not in by_logical:
                continue
            child = by_logical[n["logical"]]
            for name, source in n["params"].items():
                if source[0] == "getatt":
                    if source[1] not in by_logical:
                        err.append(f"{e['template']}: {n['logical']} reads unknown {source[1]}")
                        continue
                    links.setdefault((by_logical[source[1]], child), []).append(name)
                    continue
                # A root parameter filled by the deploy script from the output of another stack.
                for other in entries:
                    if other["unit"] != u and source[1] in read_outputs(texts[other["unit"]]):
                        if f'"{source[1]}"' not in deploy_script:
                            err.append(f"scripts/cfn_deploy.py never names {source[1]}")
                        links.setdefault((other["unit"], child), []).append(name)
    root_region = next((e["region"] for e in entries if e["unit"] == "root"), "us-east-2")
    params = json.loads(
        (repo / "parameters" / f"dev-{root_region}.json").read_text(encoding="utf-8")
    )["Parameters"]
    values = {"RegionCode": params["RegionCode"], "Context": params["Context"]}
    return units, templates, values, links


def resource_name(raw: str, stack: str, region: str, values: dict[str, str]) -> str:
    """Deployed name with <env> and <account-id>, or "" when the template lets the service choose
    it."""
    if not raw:
        return ""
    subs = {
        "RegionCode": values["RegionCode"],
        "Context": values["Context"],
        "EnvType": "<env>",
        "AWS::AccountId": "<account-id>",
        "AWS::Region": region,
        "AWS::Partition": "aws",
        "AWS::StackName": stack,
    }
    name = re.sub(r"\$\{([^}]+)\}", lambda m: subs.get(m.group(1), m.group(0)), raw)
    return "" if "${" in name else name


# ---------------------------------------------------------------- stacks scene and table
def build_stacks(
    found: list[dict[str, Any]],
    templates: dict[str, dict[str, dict[str, str]]],
    links: dict[tuple[str, str], list[str]],
    values: dict[str, str],
    err: list[str],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Nodes, edges and the scene of the Stacks tab, and the STACKS table."""
    if {s["unit"] for s in found} != set(UNITS):
        err.append(
            "stacks.py UNITS differ from stacks.json and the nested stacks: "
            f"{sorted({s['unit'] for s in found} ^ set(UNITS))}"
        )
        return {}, {}, {}, []
    by_unit = {s["unit"]: s for s in found}
    units = list(UNITS)  # page order: deploy order, checked below
    entries = [by_unit[u] for u in units]
    nodes: dict[str, Any] = {}
    edges: dict[str, Any] = {}
    for e in entries:
        u = e["unit"]
        if e["role"] == "root":
            sub, badge = "root stack, SAM", "ROOT"
        elif e["role"] == "nested":
            sub, badge = ("nested stack, SAM" if e["sam"] else "nested stack"), "NESTED"
        else:
            sub, badge = ("SAM stack" if e["sam"] else "CloudFormation stack"), "CFN"
        nodes[f"s_{u}"] = {
            **UNITS[u]["slot"],
            "kind": "ops",
            "icon": "cfn-stack",
            "title": u,
            "sub": sub,
            "detail": (
                f"{e['stack']} ({e['region']})\n{UNITS[u]['desc']}\nTemplate: {e['template']}."
            ),
            "badge": badge,
            "bk": "info",
            "scene": "stacks",
        }
    for nid, o in OTHER.items():
        nodes[nid] = {**o["slot"], "kind": "client", "icon": o["icon"], "scene": "stacks"}
        nodes[nid].update({k: o[k] for k in ("title", "sub", "detail")})

    deps: dict[str, dict[str, list[str]]] = {u: {} for u in units}  # consumer -> producer -> params
    for (producer, consumer), parameters in links.items():
        if units.index(producer) > units.index(consumer):
            err.append(f"stack {consumer} reads {producer}, which is deployed after it")
        deps[consumer][producer] = parameters
    if set(links) != set(LINKS):
        err.append(f"stacks.py LINKS differ from the templates: {sorted(set(links) ^ set(LINKS))}")
    for (p, c), sides in LINKS.items():
        if (p, c) in links:
            edges[f"s_{p}__{c}"] = {
                "from": f"s_{p}",
                "to": f"s_{c}",
                "kind": "event",
                "scene": "stacks",
                "state": "off",
                **sides,
            }

    steps: list[dict[str, Any]] = []
    lit: list[str] = []
    covered: list[str] = []
    for st in STEPS:
        group = units if st["units"] == "all" else st["units"]
        delta: dict[str, Any] = {
            "title": st["title"],
            "text": st["text"],
            "edges": dict.fromkeys(lit, "off"),
        }
        mine = [f"s_{p}__{u}" for u in group for p in deps[u]] if st["units"] != "all" else []
        if mine:
            names = "; ".join(
                f"from {p}: {', '.join(ps)}" for u in group for p, ps in deps[u].items() if ps
            )
            if names:
                delta["text"] += f" Inputs {names}."
            delta["edges"].update(dict.fromkeys(mine, "on"))
            delta["flow"] = [mine]
        elif st["units"] == "all":
            delta["edges"].update(dict.fromkeys(edges, "on"))
        delta["pulse"] = (
            [f"s_{u}" for u in group]
            + (list(OTHER) if st["units"] == "all" else [])
            + st.get("pulse", [])
        )
        steps.append(delta)
        lit = mine
        covered += [u for u in group if st["units"] != "all"]
    if covered != units:
        err.append(f"stacks.py STEPS must walk every unit once, in deploy order: {covered}")
    scene = {
        "id": "stacks",
        "tab": "9. Stacks",
        "desc": (
            "What is deployed: the certificate stack (us-east-1, Certificate workflow) and the "
            "root stack (us-east-2) with its three nested stacks, in deploy order. The dashed "
            "lines are the values passed between them (through the root, and the certificate ARN "
            "through the deploy script); the table below lists every resource."
        ),
        "steps": steps,
        "late": [],
        "startDelta": {},
    }

    table: list[dict[str, Any]] = []
    for e in entries:
        u = e["unit"]
        res = templates[u]
        described = RESOURCES.get(u, {})
        missing, extra = sorted(set(res) - set(described)), sorted(set(described) - set(res))
        if missing:
            err.append(
                f"stacks.py RESOURCES[{u}] lacks {missing}: describe every resource of "
                f"{e['template']}"
            )
        if extra:
            err.append(
                f"stacks.py RESOURCES[{u}] names resources that are not in {e['template']}: {extra}"
            )
        rows: list[dict[str, Any]] = []
        for logical, body in res.items():
            if logical not in described:
                continue
            rtype = body["type"]
            desc, where = described[logical]
            icon = ICON_BY_TYPE.get(rtype)
            if not icon:
                err.append(f"{u}.{logical}: no icon for type {rtype}; add it to ICON_BY_TYPE")
                continue
            row: dict[str, Any] = {
                "group": GROUP_BY_SERVICE.get(rtype.split("::")[1], rtype.split("::")[1]),
                "icon": icon,
                "logical": logical,
                "type": rtype,
                "desc": desc,
            }
            name = resource_name(body["name"], e["stack"], e["region"], values)
            if name:
                row["name"] = name
            if where.startswith("zone:"):
                row["zone"] = where.split(":", 1)[1]
            elif where:
                row["node"] = where
            rows.append(row)
        order = list(dict.fromkeys(r["group"] for r in rows))
        rows.sort(key=lambda r: order.index(r["group"]))
        tool = "SAM" if e["sam"] else "CFN"
        table.append(
            {
                "id": f"stk-{u}",
                "title": u if e["role"] != "nested" else f"{u} (nested)",
                "tool": tool,
                "icon": "cfn-stack",
                "name": f"{e['stack']} ({e['region']})",
                "desc": UNITS[u]["desc"],
                "node": f"s_{u}",
                "scene": "stacks",
                "resources": rows,
            }
        )
    return nodes, edges, scene, table


# ---------------------------------------------------------------- scenes
def check_and_states(
    nodes: dict[str, Any],
    edges: dict[str, Any],
    scenes: list[dict[str, Any]],
    table: list[dict[str, Any]],
    err: list[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Validates the scenes and returns STATES and the SCENES of the page (without build-only
    keys)."""
    zones = {z["id"] for z in ZONES}
    for nid, n in nodes.items():
        w = n.get("w", NODE[0])
        room = w - (58 if n.get("icon") else 20)
        if len(n["title"]) > LIMITS["title"] or len(n["title"]) * 7.8 > room:
            err.append(
                f"node {nid}: title '{n['title']}' does not fit a {w} wide box; shorten it or "
                "widen the box"
            )
        for line in str(n.get("sub", "")).split("\n"):
            if len(line) * 6.6 > room:
                err.append(f"node {nid}: sub '{line}' does not fit a {w} wide box")
        if n.get("zone") and n["zone"] not in zones:
            err.append(f"node {nid}: unknown zone {n['zone']}")
        if not n.get("detail"):
            err.append(f"node {nid}: detail missing")
    for eid, e in edges.items():
        for end in ("from", "to"):
            if e[end] not in nodes:
                err.append(f"edge {eid}: {end} {e[end]} is not a node")
            elif nodes[e[end]]["scene"] != e["scene"]:
                err.append(f"edge {eid}: {end} {e[end]} belongs to another scene")
        if e["kind"] not in KINDS:
            err.append(f"edge {eid}: unknown kind {e['kind']}")
    states: dict[str, Any] = {}
    out: list[dict[str, Any]] = []
    ids = [s["id"] for s in scenes]
    if len(set(ids)) != len(ids):
        err.append(f"duplicate scene ids: {ids}")
    for sc in scenes:
        sid = sc["id"]
        mine_n = {k for k, n in nodes.items() if n["scene"] == sid}
        mine_e = {k for k, e in edges.items() if e["scene"] == sid}
        if len(sc["steps"]) > LIMITS["steps"]:
            err.append(f"scene {sid}: {len(sc['steps'])} steps (limit {LIMITS['steps']})")
        if len(mine_n) > LIMITS["nodes"]:
            err.append(f"scene {sid}: {len(mine_n)} nodes (limit {LIMITS['nodes']})")
        start: dict[str, Any] = {
            "nodes": {k: {"mode": "hidden"} for k in nodes if k not in mine_n},
            "edges": {k: "off" for k in edges if k not in mine_e or k in sc["late"]},
            "labels": {},
        }
        for k, v in sc["startDelta"].get("nodes", {}).items():
            start["nodes"][k] = {**start["nodes"].get(k, {}), **v}
        start["edges"].update(sc["startDelta"].get("edges", {}))
        states[sid] = start
        used: set[str] = set()
        for i, st in enumerate(sc["steps"]):
            tag = f"scene {sid} step {i + 1}"
            refs_n = set(st.get("nodes", {})) | set(st.get("pulse", [])) | set(st.get("alarm", []))
            refs_e = set(st.get("edges", {})) | set(st.get("labels", {}))
            for item in st.get("flow", []):
                for raw in item if isinstance(item, list) else [item]:
                    refs_e.add(raw.lstrip("~!"))
            for k in refs_n - mine_n:
                err.append(f"{tag}: node {k} is not a node of this scene")
            for k in refs_e - mine_e:
                err.append(f"{tag}: edge {k} is not an edge of this scene")
            used |= refs_e
            if not st.get("title") or not st.get("text"):
                err.append(f"{tag}: title and text are required")
        for k in sorted(mine_e - used):
            err.append(f"scene {sid}: edge {k} is never used by a step")
        out.append(
            {k: v for k, v in sc.items() if k not in ("late", "startDelta")} | {"start": sid}
        )
    first_scene: dict[str, str] = {}
    for sc in scenes:
        for k, n in nodes.items():
            if n["scene"] == sc["id"]:
                first_scene.setdefault(k, sc["id"])
    for st in table:
        for r in st["resources"]:
            if r.get("node"):
                if r["node"] not in nodes:
                    err.append(f"table {st['id']}.{r['logical']}: node {r['node']} does not exist")
                else:
                    r["scene"] = first_scene[r["node"]]
            elif r.get("zone") and r["zone"] not in zones:
                err.append(f"table {st['id']}.{r['logical']}: zone {r['zone']} does not exist")
    return states, out


# ---------------------------------------------------------------- output
def js(value: Any) -> str:
    """JavaScript literal: identifier keys unquoted (so the checker sees `icon:"key"`), JSON
    values."""
    if isinstance(value, dict):
        parts = []
        for k, v in value.items():
            key = k if re.fullmatch(r"[A-Za-z_$][\w$]*", k) else json.dumps(k)
            parts.append(f"{key}:{js(v)}")
        return "{" + ", ".join(parts) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(js(v) for v in value) + "]"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return json.dumps(value, ensure_ascii=False)


def block(name: str, value: dict[str, Any] | list[Any]) -> str:
    items = value.items() if isinstance(value, dict) else enumerate(value)
    lines = []
    for k, v in items:
        lines.append(f"  {js(v)}," if isinstance(value, list) else f"  {js({k: v})[1:-1]},")
    o, c = ("[", "]") if isinstance(value, list) else ("{", "}")
    return f"const {name} = {o}\n" + "\n".join(lines) + f"\n{c};\n"


def render(repo: Path) -> tuple[bytes, list[str], str]:
    err: list[str] = []
    found, templates, values, links = read_templates(repo, err)
    s_nodes, s_edges, s_scene, table = build_stacks(found, templates, links, values, err)
    nodes = {**NODES, **s_nodes}
    edges = {**EDGES, **s_edges}
    scenes = [*SCENES, s_scene] if s_scene else list(SCENES)
    states, page_scenes = check_and_states(nodes, edges, scenes, table, err)

    used_icons = {n["icon"] for n in nodes.values()} | {z["icon"] for z in ZONES if z.get("icon")}
    used_icons |= {st["icon"] for st in table} | {
        r["icon"] for st in table for r in st["resources"]
    }
    icons: dict[str, str] = {}
    for key in sorted(used_icons):
        f = HERE / "icons" / f"{key}.svg"
        if not f.is_file():
            err.append(
                f"icon {key}: {f.relative_to(repo)} missing (copy it from the official pack, see "
                "README)"
            )
            continue
        icons[key] = "data:image/svg+xml;base64," + base64.b64encode(f.read_bytes()).decode("ascii")
    extra = sorted(p.stem for p in (HERE / "icons").glob("*.svg") if p.stem not in used_icons)
    if extra:
        err.append(f"icons not used by the page (remove them): {extra}")

    meta = {
        "title": "Calculator web page: scenarios",
        "subtitle": (
            "How the page, the sign-in, the calls to the backends of other repositories, the "
            "certificate and a "
            "release travel through what this repository builds. GitHub, the backends and the "
            "command-line tool "
            "have no official AWS icon: generic AWS icons are used and named in each box."
        ),
        "asOf": AS_OF,
        "source": SOURCES,
        "envs": ["dev", "prod"],
        "size": SIZE,
        "node": NODE,
    }
    data = "".join(
        [
            block("META", meta),
            block("ICONS", icons),
            block(
                "KINDS",
                {k: v for k, v in KINDS.items() if any(e["kind"] == k for e in edges.values())},
            ),
            block("ZONES", ZONES),
            block(
                "NODES", {k: {a: b for a, b in v.items() if a != "scene"} for k, v in nodes.items()}
            ),
            block(
                "EDGES", {k: {a: b for a, b in v.items() if a != "scene"} for k, v in edges.items()}
            ),
            block("STATES", states),
            block("SCENES", page_scenes),
            block("STACKS", table),
        ]
    )
    text_only = data.split("const ICONS", 1)[0] + data.split("const KINDS", 1)[1]
    for pattern, what in PRIVACY:
        hit = re.search(pattern, text_only)
        if hit:
            err.append(f"privacy: {what} found: {hit.group()}")

    engine = (HERE / "engine.html").read_text(encoding="utf-8")
    start = engine.index("\nconst META = {") + 1
    end = engine.index("/* =====", engine.index("// STACKS (optional)"))
    head = engine[:start].replace(
        "<title>Scenario animation</title>", f"<title>{meta['title']}</title>"
    )
    note = f"// Generated by {SCRIPT} from scenes.py, stacks.py and the templates.\n"
    html = head + note + data + "\n" + engine[end:]
    summary = (
        f"scenes={len(page_scenes)} steps={sum(len(s['steps']) for s in page_scenes)} "
        f"nodes={len(nodes)} "
        f"edges={len(edges)} stacks={len(table)} "
        f"resources={sum(len(s['resources']) for s in table)} icons={len(icons)}"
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
        print(f"FAIL {PAGE.relative_to(REPO)} is stale: run python {SCRIPT}")
        return 1
    args.out.write_bytes(page)
    print(f"OK {args.out} {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
