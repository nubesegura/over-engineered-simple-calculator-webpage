# ruff: noqa: E501 - page text: each sentence stays on one line so a change shows as one line in a diff
"""Scenarios of the pipeline page: which stages run, in which order and how each one ends, per trigger.

Failure scenarios are deduced from the YAML and the scripts it calls, not observed in a run.
"""

from typing import Any

from workflows.stages import files, stages

sc: list[dict[str, Any]] = []

CI_JOBS = (
    ("flutter", "ci_flutter"),
    ("bff", "ci_bff"),
    ("iac", "ci_iac"),
    ("tfv", "ci_tfv"),
    ("cfn", "ci_cfn"),
    ("scr", "ci_scr"),
)
CI_IDS = [i for i, _ in CI_JOBS]
GATE_NOTE = "Skipped: on a push the deploy job runs only when the repository variable DEPLOY_ON_PUSH is 'true' (if: workflow_dispatch or DEPLOY_ON_PUSH == 'true')."
PUSH_OFF = "DEPLOY_ON_PUSH (repository variable) = false, as today"
PUSH_ON = "DEPLOY_ON_PUSH (repository variable) = true"
APPROVAL = "Required reviewers of the prod GitHub environment, only if they are configured (deploy-prod.yml: none today)"


def ci(
    via: str, fail: str | None = None, at: int | None = None, note: str | None = None
) -> list[dict[str, Any]]:
    """The six CI jobs, in parallel (no needs between them): a failure in one does not stop the others."""
    out: list[dict[str, Any]] = []
    for lane, (i, s) in enumerate(CI_JOBS):
        d: dict[str, Any] = {"id": i, "stage": s, "lane": lane, "via": via}
        if i == fail:
            d.update(outcome="failed", failAt=at, note=note)
        out.append(d)
    return out


def dep(
    via: str,
    tool: str = "cloudformation",
    part: str | None = None,
    at: int | None = None,
    note: str | None = None,
    blocked: bool = False,
    notes: dict[str, str] | None = None,
    approval: bool = False,
    gate: bool = False,
) -> list[dict[str, Any]]:
    """The three parts of the deploy job of deploy.yml, after every CI job. part/at = where it fails.

    gate = a push while DEPLOY_ON_PUSH is not 'true': the if of the deploy job is false and nothing of it runs.
    """
    out: list[dict[str, Any]] = []
    prev = list(CI_IDS)
    dead = blocked or gate
    skips = {
        "guard": [5] if tool == "terraform" else [],
        "iac": [3] if tool == "terraform" else [0, 1, 2],
        "web": [],
    }
    for n in ("guard", "iac", "web"):
        d: dict[str, Any] = {"id": "d" + n, "stage": "d_" + n, "lane": 0, "after": prev, "via": via}
        if skips[n]:
            d["skip"] = skips[n]
        if n == "guard" and approval and not dead:
            d["approval"] = APPROVAL
        if notes and n in notes:
            d["note"] = notes[n]
        if dead:
            d["outcome"] = "skipped"
            d["note"] = (
                GATE_NOTE
                if gate
                else "Skipped: a CI job failed."
                if blocked
                else "Not reached: the job stopped earlier."
            )
            d.pop("skip", None)
        elif part == n:
            d.update(outcome="failed", failAt=at, note=note)
            dead = True
        out.append(d)
        prev = [d["id"]]
    if not blocked and part:
        # The three parts are one job: after a failed step nothing else of the job runs.
        for d in out:
            if d.get("note") == "Not reached: the job stopped earlier.":
                d["note"] = "Not run: an earlier step of the same job failed."
    return out


def add(
    id: str,
    group: str,
    title: str,
    desc: str,
    res: str,
    ttype: str,
    tt: str,
    ref: str,
    inputs: list[str],
    entry: str,
    st: list[dict[str, Any]],
) -> None:
    sc.append(
        dict(
            id=id,
            group=group,
            title=title,
            desc=desc,
            result=res,
            trigger=dict(type=ttype, title=tt, ref=ref, inputs=inputs, entry=entry),
            stages=st,
        )
    )


# ---------------------------------------------------------------------------------------------- CI
def c(id: str, title: str, desc: str, res: str, st: list[dict[str, Any]]) -> None:
    add(
        id,
        "Pull requests (CI)",
        title,
        desc,
        res,
        "pr",
        "Pull request",
        "to develop or main",
        [],
        "ci.yml",
        st,
    )


c(
    "ci-pr",
    "Pull request, all green",
    "A pull request to develop or main. A pull request to any other branch does not start CI, and a push alone does not run ci.yml: it runs inside Deploy DEV and Deploy PROD.",
    "Six green checks. Nothing is deployed.",
    ci("ci.yml"),
)
c(
    "ci-flutter",
    "Page test fails",
    "flutter analyze finds an issue or a Flutter test fails.",
    "The run is red; the other five jobs still finish.",
    ci("ci.yml", "flutter", 3, "A widget or unit test of the page fails."),
)
c(
    "ci-bff",
    "BFF test or coverage fails",
    "A BFF test fails or the coverage of auth_bff and handler drops under 85 percent.",
    "Red; the other jobs still finish.",
    ci("ci.yml", "bff", 5, "pytest fails, or --cov-fail-under=85 is not met."),
)
c(
    "ci-tags",
    "Mandatory tag missing",
    "environments/root.hcl lacks one of the five mandatory tags, or repo-name differs from the repository name.",
    "Red, with an error annotation on root.hcl.",
    ci("ci.yml", "iac", 3, "The tag check exits 1 and names the missing tag."),
)
c(
    "ci-tfv",
    "Terraform module invalid",
    "A module under modules/ no longer validates.",
    "Red; nothing was sent to AWS (validate never calls it).",
    ci("ci.yml", "tfv", 1, "terraform validate fails for a module."),
)
c(
    "ci-cfn",
    "Template breaks a rule",
    "A template under templates/ breaks a cfn-lint rule (checkov and sam validate fail the same way).",
    "Red; the other jobs still finish.",
    ci("ci.yml", "cfn", 2, "cfn-lint reports an error."),
)
c(
    "ci-scr",
    "Deploy script tests fail",
    "A test in scripts/tests fails, or the coverage of scripts/ drops under 85 percent.",
    "Red; the other jobs still finish.",
    ci("ci.yml", "scr", 4, "pytest scripts/tests fails."),
)


# ---------------------------------------------------------------------------------------------- Deploy DEV
def dv(
    id: str,
    title: str,
    desc: str,
    res: str,
    st: list[dict[str, Any]],
    manual: bool = True,
    ref: str = "develop",
    inputs: list[str] | None = None,
) -> None:
    add(
        id,
        "Deploy DEV",
        title,
        desc,
        res,
        "manual" if manual else "push",
        "Run Deploy DEV" if manual else "Push to develop",
        ref,
        inputs or ["IAC_TOOL (dev environment) unset = cloudformation"],
        "deploy-dev.yml",
        st,
    )


DEV = "deploy-dev.yml"
dv(
    "dev-push",
    "Push to develop, CI only",
    "Every push to develop (a merged pull request included) while DEPLOY_ON_PUSH is not 'true', which is the case today.",
    "CI green; the deploy job is skipped by its if, so AWS is not touched. Run Deploy DEV by hand to deploy.",
    ci(DEV) + dep(DEV, gate=True),
    manual=False,
    inputs=[PUSH_OFF],
)
dv(
    "dev-push-on",
    "Push to develop, deploy on",
    "A push to develop after the owner sets the repository variable DEPLOY_ON_PUSH to 'true'.",
    "Same as a manual run: dev updated, page published, smoke tests green.",
    ci(DEV) + dep(DEV),
    manual=False,
    inputs=[PUSH_ON, "IAC_TOOL (dev environment) unset = cloudformation"],
)
dv(
    "dev-manual",
    "Manual run, CloudFormation",
    "Run workflow on develop (no inputs). A manual run always deploys, whatever DEPLOY_ON_PUSH says. dev is owned by CloudFormation, the default tool.",
    "dev updated: four stacks, the page uploaded and invalidated, both smoke tests green. The job summary holds the Cognito hand-off values.",
    ci(DEV)
    + dep(
        DEV,
        notes={
            "iac": "Change sets with only additions or in-place changes are executed; a stack without changes is left alone."
        },
    ),
)
dv(
    "dev-tf",
    "Manual run, Terraform",
    "IAC_TOOL = terraform in the dev environment, and dev is free or owned by Terraform.",
    "dev updated by Terragrunt (plan, then apply of the three units); page published, smoke tests green.",
    ci(DEV)
    + dep(
        DEV,
        tool="terraform",
        notes={"iac": "The apply plans again: the plan shown before is not a saved plan."},
    ),
    inputs=["IAC_TOOL = terraform"],
)
dv(
    "dev-ci",
    "CI fails, nothing deployed",
    "Any of the six CI jobs fails on the commit of the run (manual, or a push with DEPLOY_ON_PUSH = 'true').",
    "Red. The deploy job does not start; AWS is not touched.",
    ci(DEV, "flutter", 3, "A test of the page fails.") + dep(DEV, blocked=True),
)
dv(
    "dev-branch",
    "Manual run from another branch",
    "Deploy DEV is started by hand from a feature branch. CI runs on that branch first.",
    "Red before any AWS call: dev deploys only from develop.",
    ci(DEV) + dep(DEV, part="guard", at=2, note="refs/heads/<branch> cannot deploy dev."),
    manual=True,
    ref="any branch but develop",
)
dv(
    "dev-tool",
    "Unknown IAC_TOOL value",
    "IAC_TOOL holds anything but terraform or cloudformation.",
    "Red at the second step; nothing else runs.",
    ci(DEV)
    + dep(DEV, part="guard", at=1, note="The value is printed in the error and the job stops."),
    inputs=["IAC_TOOL = something else"],
)
dv(
    "dev-conf",
    "Missing variable or secret",
    "A variable (AWS_REGION, ROUTE53_ZONE_ID) or secret (ROLE_ARN, AWS_ACCOUNT_ID, SUPPORT_EMAIL) is not set in the dev environment.",
    "Red before AWS; every missing name is listed, no value is printed.",
    ci(DEV) + dep(DEV, part="guard", at=3, note="One error line per missing name."),
)
dv(
    "dev-acct",
    "Wrong AWS account",
    "ROLE_ARN points to a role of another account.",
    "Red after the login and before any change.",
    ci(DEV)
    + dep(
        DEV,
        part="guard",
        at=7,
        note="The caller account differs from AWS_ACCOUNT_ID; the error line prints the actual account number (the expected one is a secret, masked by GitHub; Destroy DEV masks both).",
    ),
)
dv(
    "dev-owner",
    "dev owned by the other tool",
    "The owner guard finds the stacks of the other tool (exit 2), resources of both tools (exit 3) or cannot read the owner (exit 4).",
    "Red, nothing changed. Destroy with the owning tool first, or set IAC_TOOL to it.",
    ci(DEV)
    + dep(DEV, part="guard", at=8, note="The guard fails closed and prints which case it is."),
    inputs=["IAC_TOOL = the tool that does not own dev"],
)
dv(
    "dev-guard",
    "Change set refused",
    "A change set would replace or remove a resource (or import, or an unknown action).",
    "Red. The refused change set is printed in full and deleted; the stacks deployed before it in this run stay updated.",
    ci(DEV)
    + dep(
        DEV,
        part="iac",
        at=3,
        note="The change-set guard of cfn_deploy.py refuses it; no exception list exists.",
    ),
)
dv(
    "dev-recover",
    "Stack left in ROLLBACK_COMPLETE",
    "A first create of a dev stack failed earlier and left it in ROLLBACK_COMPLETE.",
    "Green: dev only, that stack is deleted and created again (--recover-rollback). Other failed states stop the run.",
    ci(DEV)
    + dep(
        DEV,
        notes={
            "iac": "cfn_deploy.py deletes the ROLLBACK_COMPLETE stack, then creates it with a new change set."
        },
    ),
)
dv(
    "dev-smoke",
    "Login function smoke test fails",
    "POST /auth/refresh does not answer 401 JSON: for example 200 HTML (fell through to the page) or 403 (CloudFront may not invoke the function URL).",
    "Red, but the infrastructure and the new page are already live: there is no rollback step.",
    ci(DEV)
    + dep(DEV, part="web", at=4, note="Ten attempts, 15 seconds apart, then the step fails."),
)


# ---------------------------------------------------------------------------------------------- Deploy PROD
def pv(
    id: str,
    title: str,
    desc: str,
    res: str,
    st: list[dict[str, Any]],
    inputs: list[str],
    manual: bool = True,
    ref: str = "main",
) -> None:
    add(
        id,
        "Deploy PROD",
        title,
        desc,
        res,
        "manual" if manual else "push",
        "Run Deploy PROD" if manual else "Push to main",
        ref,
        inputs,
        "deploy-prod.yml",
        st,
    )


PROD = "deploy-prod.yml"
TFI = ["IAC_TOOL (prod environment) = terraform"]
pv(
    "prod-push",
    "Push to main, CI only",
    "A merge to main while DEPLOY_ON_PUSH is not 'true', which is the case today.",
    "CI green; the deploy job is skipped by its if, so prod is not touched and no approval is asked. Run Deploy PROD by hand from main to deploy.",
    ci(PROD) + dep(PROD, gate=True),
    [PUSH_OFF],
    manual=False,
)
pv(
    "prod-tf",
    "Manual run, Terraform",
    "Run workflow on main. A manual run always deploys (a push does too when DEPLOY_ON_PUSH is 'true'). prod is owned by Terraform today (docs/architecture.md), so IAC_TOOL must be terraform in the prod environment.",
    "prod updated by Terragrunt; page published; smoke tests green. If reviewers are configured, the job waits for them before it starts.",
    ci(PROD)
    + dep(
        PROD,
        tool="terraform",
        approval=True,
        notes={
            "iac": "Plan and apply run back to back in the same job: an approval, if any, happens before the job, never between plan and apply."
        },
    ),
    TFI,
)
pv(
    "prod-default",
    "IAC_TOOL unset in prod",
    "The prod environment has no IAC_TOOL, so the default cloudformation applies, but prod is owned by Terraform.",
    "Red, nothing changed: the owner guard exits 2 (documented in docs/technical.md).",
    ci(PROD) + dep(PROD, part="guard", at=8, approval=True, note="prod belongs to the other tool."),
    ["IAC_TOOL unset = cloudformation"],
)
pv(
    "prod-waf",
    "Web ACL not configured",
    "WAF_WEB_ACL_ARN is empty in the prod environment.",
    "Red before AWS: prod must sit behind the existing shared web ACL.",
    ci(PROD)
    + dep(
        PROD,
        tool="terraform",
        part="guard",
        at=3,
        approval=True,
        note="The prod-only check of WAF_WEB_ACL_ARN fails.",
    ),
    TFI,
)
pv(
    "prod-devvar",
    "Dev-only value set for prod",
    "WS_BASE_URL, EVENTS_REALTIME_DOMAIN, EVENTS_HTTP_DOMAIN or GRAPHQL_URL is visible to prod (environment or repository scope), AI_API_BASE_URL contains .dev., or AI_API_BASE_URL is not a plain https address.",
    "Red before AWS; the build step would refuse it again.",
    ci(PROD)
    + dep(
        PROD,
        tool="terraform",
        part="guard",
        at=3,
        approval=True,
        note="Real-time mode and live history are dev only.",
    ),
    TFI,
)
pv(
    "prod-branch",
    "Manual run from develop",
    "Deploy PROD is started by hand from develop (or any branch but main).",
    "Red before any AWS call: prod deploys only from main.",
    ci(PROD)
    + dep(
        PROD,
        tool="terraform",
        part="guard",
        at=2,
        approval=True,
        note="refs/heads/develop cannot deploy prod.",
    ),
    TFI,
    manual=True,
    ref="any branch but main",
)
pv(
    "prod-reject",
    "Approval rejected",
    "Only if required reviewers are configured in the prod environment (recommended by deploy-prod.yml, none today): a reviewer rejects the run.",
    "The deploy job never starts; CI stays green.",
    ci(PROD)
    + [
        {
            "id": "dguard",
            "stage": "d_guard",
            "lane": 0,
            "after": list(CI_IDS),
            "via": PROD,
            "approval": APPROVAL,
            "outcome": "rejected",
            "note": "Rejected before the job starts.",
        },
        {
            "id": "diac",
            "stage": "d_iac",
            "lane": 0,
            "after": ["dguard"],
            "via": PROD,
            "outcome": "skipped",
            "note": "Not run.",
        },
        {
            "id": "dweb",
            "stage": "d_web",
            "lane": 0,
            "after": ["diac"],
            "via": PROD,
            "outcome": "skipped",
            "note": "Not run.",
        },
    ],
    TFI,
)


# ---------------------------------------------------------------------------------------------- Destroy DEV
def xv(
    id: str,
    title: str,
    desc: str,
    res: str,
    mode: str,
    owner: str,
    fail: tuple[str, int, str] | None = None,
    confirm: bool = True,
) -> None:
    run_skip = {
        ("cloudformation", "plan"): [0, 1, 2, 4],
        ("cloudformation", "destroy"): [0, 1, 2],
        ("terraform", "plan"): [2, 3, 4],
        ("terraform", "destroy"): [3],
        ("none", "plan"): [0, 1, 2, 3, 4],
        ("none", "destroy"): [0, 1, 2, 3],
    }
    owner_skip = {"cloudformation": [1, 2, 3], "terraform": [1], "none": [2, 3, 4]}
    parts = [
        ("check", "x_check", []),
        ("owner", "x_owner", owner_skip[owner]),
        ("run", "x_run", run_skip[(owner, mode)]),
    ]
    st: list[dict[str, Any]] = []
    prev: list[str] = []
    dead = False
    for n, s, skip in parts:
        d: dict[str, Any] = {"id": "x" + n, "stage": s, "lane": 0, "via": "destroy-dev.yml"}
        if prev:
            d["after"] = prev
        if dead:
            d.update(outcome="skipped", note="Not run: an earlier step of the same job failed.")
        else:
            if skip:
                d["skip"] = skip
            if fail and fail[0] == n:
                d.update(outcome="failed", failAt=fail[1], note=fail[2])
                d.pop("skip", None)
                dead = True
        st.append(d)
        prev = [d["id"]]
    inputs = [f"mode = {mode}"] + (
        ["confirm = <repository name>"] if mode == "destroy" and confirm else []
    )
    if mode == "destroy" and not confirm:
        inputs.append("confirm = anything else")
    add(
        id,
        "Destroy DEV",
        title,
        desc,
        res,
        "manual",
        "Run Destroy DEV",
        "develop",
        inputs,
        "destroy-dev.yml",
        st,
    )


xv(
    "x-plan-cfn",
    "Plan only, CloudFormation",
    "The default mode. dev is owned by CloudFormation.",
    "Lists the stacks present and the Cognito user count in the job summary. Nothing is deleted.",
    "plan",
    "cloudformation",
)
xv(
    "x-destroy-cfn",
    "Destroy, CloudFormation",
    "mode destroy with the repository name typed in confirm.",
    "Stacks deleted in reverse order (frontend, auth-bff, cert, auth), web bucket emptied, a pending client secret force-deleted, leftover check green. All dev users are deleted with the pool.",
    "destroy",
    "cloudformation",
)
xv(
    "x-plan-tf",
    "Plan only, Terraform",
    "mode plan while dev is owned by Terraform.",
    "The destroy plan of the three units is in the job summary. Nothing is deleted.",
    "plan",
    "terraform",
)
xv(
    "x-destroy-tf",
    "Destroy, Terraform",
    "mode destroy with the name typed, dev owned by Terraform.",
    "Terragrunt destroys the units in reverse dependency order; leftover check green.",
    "destroy",
    "terraform",
)
xv(
    "x-none",
    "Nothing to destroy",
    "Neither tool owns resources in dev, mode destroy.",
    "Only the leftover check runs. In mode plan nothing runs after the detection.",
    "destroy",
    "none",
)
xv(
    "x-confirm",
    "Wrong confirmation text",
    "mode destroy, but confirm is empty or not the repository name.",
    "Red at the first check; nothing touched.",
    "destroy",
    "cloudformation",
    fail=("check", 1, "The name typed does not match the repository name."),
    confirm=False,
)
xv(
    "x-branch",
    "Run from another branch",
    "Destroy DEV started from any branch but develop.",
    "Red at the first check; nothing touched.",
    "plan",
    "cloudformation",
    fail=("check", 1, "Only develop can destroy dev."),
)
xv(
    "x-both",
    "Both tools own resources",
    "Stacks and Terraform state with resources exist together in dev (exit 3), or the owner cannot be read (exit 4).",
    "Red, nothing deleted: fix by hand.",
    "destroy",
    "cloudformation",
    fail=("owner", 0, "The guard fails closed."),
)
xv(
    "x-left",
    "Something is left behind",
    "After the destroy the leftover check still finds a resource tagged with this repository, or a secret pending deletion.",
    "Red; the report is in the job summary. The destroy itself already ran.",
    "destroy",
    "cloudformation",
    fail=("run", 4, "post_destroy_check.py exits 1 after 4 retries."),
)


# ---------------------------------------------------------------------------------------------- Custom rules scan
RS = "custom-rules-scan.yml"
READ_INPUT = "CHECKOV_RULES_READ_TOKEN set (read-only token)"


def rs(
    id: str,
    title: str,
    desc: str,
    res: str,
    ttype: str,
    ref: str,
    inputs: list[str],
    note: str | None = None,
    at: int | None = None,
) -> None:
    """One run of the custom rules scan; at = 0-based task where it fails."""
    d: dict[str, Any] = {"id": "scan", "stage": "rs_scan", "lane": 0, "via": RS}
    if at is not None:
        d.update(outcome="failed", failAt=at)
    if note:
        d["note"] = note
    tt = "Pull request" if ttype == "pr" else f"Push to {ref}"
    add(id, "Custom rules scan", title, desc, res, ttype, tt, ref, inputs, RS, [d])


rs(
    "rs-pr-dev",
    "Pull request to develop, passed",
    "A pull request to develop. The target branch decides the environment: dev, so only SC-AWS-S3-001 and SC-AWS-S3-003 run. CI runs at the same time as a separate workflow.",
    "Green. A local run of the develop tree on 2026-12-02 (Checkov 3.4.12, rules v1.2.1) counted PASSED 3, FAILED 0. Nothing is deployed.",
    "pr",
    "to develop",
    [READ_INPUT],
    note="Environment dev (target branch develop): two controls; the summary shows PASSED 3, FAILED 0, EXCEPTED 0, REJECTED-SKIP 0.",
)
rs(
    "rs-push-main",
    "Push to main, prod controls",
    "A push to main (a merged pull request). The pushed branch decides the environment: prod, so SC-AWS-S3-001 to SC-AWS-S3-004 run.",
    "Green. The same local run counted PASSED 6, FAILED 0 for prod. Deploy PROD starts from the same push and does not wait for this scan.",
    "push",
    "main",
    [READ_INPUT],
    note="Environment prod (pushed branch main): four controls; the summary shows PASSED 6, FAILED 0, EXCEPTED 0, REJECTED-SKIP 0.",
)
rs(
    "rs-blocked",
    "Failed control, no exception",
    "A pull request adds an S3 bucket without a full public access block (SC-AWS-S3-001), and exceptions.yaml of the rules repository has no valid entry for it (it is empty today). An inline checkov:skip does not help: it counts as REJECTED-SKIP and blocks the same way.",
    "Red; the summary lists the control and the resource. It blocks the merge only if the owner makes this check required; no deployment depends on it. Deduced from the workflow and the rules tool, not observed.",
    "pr",
    "to develop or main",
    [READ_INPUT],
    note="FAILED 1 without a valid exception: the scan step exits 1 after writing the summary.",
    at=5,
)
rs(
    "rs-expired",
    "Exception has expired",
    "A failure was accepted by an entry of exceptions.yaml in the rules repository (taken into account only from a release that holds it, once the pin here moves to it), and its expiry date has passed.",
    "Red again, with a note naming the expiry date; renew the exception or fix the code. Deduced, not observed.",
    "push",
    "develop",
    [READ_INPUT],
    note="The expired entry no longer applies: the row counts as FAILED and blocks.",
    at=5,
)
rs(
    "rs-token",
    "Read token missing",
    "The secret CHECKOV_RULES_READ_TOKEN is not set in this repository, has expired, or cannot read the private rules repository.",
    "Red at the rules checkout; nothing is scanned. Deduced, not observed.",
    "pr",
    "to develop or main",
    ["CHECKOV_RULES_READ_TOKEN missing or invalid"],
    note="The checkout of the private rules repository fails without a working token.",
    at=1,
)
rs(
    "rs-parse",
    "File Checkov cannot parse",
    "A broken .tf file or template is in the scanned tree.",
    "Red: the scan fails closed instead of passing, so an unreadable file cannot hide a failure. Deduced, not observed.",
    "pr",
    "to develop or main",
    [READ_INPUT],
    note="The scan stops with an error before any decision.",
    at=5,
)

# ---------------------------------------------------------------------------------------------- Security scan
SS = "security-scan.yml"
SS_JOBS = (
    ("drift", "ss_drift"),
    ("pip", "ss_pip"),
    ("snyk", "ss_snyk"),
    ("leaks", "ss_gitleaks"),
    ("dep", "ss_dep"),
)


def ss(
    id: str,
    title: str,
    desc: str,
    res: str,
    ttype: str,
    ref: str,
    inputs: list[str],
    fail: str | None = None,
    at: int | None = None,
    note: str | None = None,
) -> None:
    """One run of the security scan: five parallel jobs; fail/at = the job that fails and its 0-based task."""
    out: list[dict[str, Any]] = []
    for lane, (i, st) in enumerate(SS_JOBS):
        d: dict[str, Any] = {"id": i, "stage": st, "lane": lane, "via": SS}
        if i == fail:
            d.update(outcome="failed", failAt=at, note=note)
        out.append(d)
    tt = "Pull request" if ttype == "pr" else f"Push to {ref}"
    add(id, "Security scan", title, desc, res, ttype, tt, ref, inputs, SS, out)


ss(
    "ss-pr",
    "Pull request, all green",
    'A pull request to develop or main. The five jobs run in parallel. Without SNYK_TOKEN the Snyk job writes the warning "SNYK_TOKEN is not set" and passes; gitleaks scans only the commits of the pull request.',
    "Five green checks. Nothing is deployed.",
    "pr",
    "to develop or main",
    ["CHECKOV_RULES_READ_TOKEN set", "SNYK_TOKEN not set (warning only)"],
)
ss(
    "ss-leak",
    "Secret in a commit",
    "A commit of the pull request contains something gitleaks recognises as a secret and the allowlist of .github/security-scan/.gitleaks.toml has no entry for it.",
    "Red; the job summary lists file, line, commit and rule, never the value. Rotate the secret, then clean the history or add a reasoned allowlist entry if it is a false positive. Deduced, not observed.",
    "pr",
    "to develop or main",
    ["CHECKOV_RULES_READ_TOKEN set"],
    "leaks",
    2,
    "gitleaks exits 1 with at least one finding.",
)
ss(
    "ss-pip",
    "Vulnerable Python dependency",
    "pip-audit finds a known vulnerability in a package of a manifest (src/auth_bff, scripts or scripts/e2e) and the ignore list has no valid entry for it.",
    "Red until the package is updated or a reviewed, expiring ignore entry is added; the other jobs still finish. Deduced, not observed.",
    "pr",
    "to develop or main",
    ["CHECKOV_RULES_READ_TOKEN set"],
    "pip",
    2,
    "pip-audit reports a vulnerability that is not ignored.",
)
ss(
    "ss-drift",
    "Generated files edited by hand",
    "A pull request changes the workflow or the helper package under .github/security-scan so that it no longer equals the template output at the pinned commit.",
    "Red; the summary lists the files that differ. Regenerate from the template instead of editing. Deduced, not observed.",
    "pr",
    "to develop or main",
    ["CHECKOV_RULES_READ_TOKEN set"],
    "drift",
    3,
    "generate --check finds a difference.",
)
ss(
    "ss-dependabot",
    "Pull request from Dependabot",
    "Dependabot pull requests have no access to the Actions secrets, so the rules token is empty.",
    "The drift job warns in its summary and skips its checks (they run again after the merge); the other four jobs run as usual.",
    "pr",
    "to develop",
    ["CHECKOV_RULES_READ_TOKEN not available (Dependabot or fork)"],
)

DATA: dict[str, Any] = {
    "title": "Web page: GitHub Actions pipelines",
    "subtitle": "Seven workflows: CI, Deploy DEV, Deploy PROD, the reusable deployment, Destroy DEV, the custom rules scan and the security scan",
    "asOf": "2026-12-04",
    "source": ".github/workflows/*.yml, .github/actions/setup-iac and scripts/ (working tree, develop); the scan tool of nubesegura-checkov-custom-rules at v1.2.1; the security-scan template of the same repository at commit c39cd671908760a22695152bf11cb70718078bfc",
    "files": files,
    "stages": stages,
    "scenarios": sc,
}
