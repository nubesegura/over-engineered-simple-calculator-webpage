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
GATE_NOTE = "Skipped: on a push both jobs of the entry workflow (ci and deploy) run only when the repository variable DEPLOY_ON_PUSH is 'true' (if: workflow_dispatch or DEPLOY_ON_PUSH == 'true')."
PUSH_OFF = "DEPLOY_ON_PUSH (repository variable) = false, as today"
PUSH_ON = "DEPLOY_ON_PUSH (repository variable) = true"
APPROVAL = "Required reviewers of the prod GitHub environment, only if they are configured (deploy-prod.yml: none today)"
STOPPED = "Not run: an earlier step of the same job failed."
CFN_IN = "IAC_TOOL ({env} environment) unset = cloudformation"


def ci(
    via: str,
    fail: str | None = None,
    at: int | None = None,
    note: str | None = None,
    gate: bool = False,
) -> list[dict[str, Any]]:
    """The six CI jobs, in parallel (no needs between them): a failure in one does not stop the others.

    gate = a push while DEPLOY_ON_PUSH is not 'true': the if of the ci job is false and nothing runs.
    """
    out: list[dict[str, Any]] = []
    for lane, (i, s) in enumerate(CI_JOBS):
        d: dict[str, Any] = {"id": i, "stage": s, "lane": lane, "via": via}
        if gate:
            d.update(outcome="skipped", note=GATE_NOTE)
        elif i == fail:
            d.update(outcome="failed", failAt=at, note=note)
        out.append(d)
    return out


def dep(
    via: str,
    part: str | None = None,
    at: int | None = None,
    note: str | None = None,
    blocked: bool = False,
    notes: dict[str, str] | None = None,
    approval: bool = False,
    gate: bool = False,
    prod: bool = False,
    review: bool = False,
    check: bool = False,
) -> list[dict[str, Any]]:
    """The three parts of the deploy job of deploy.yml, after every CI job. part/at = where it fails.

    review = mode review-only or evidence (dev): the change set is guarded, never executed.
    check = mode check-nested-policy (dev): only the nested stack policy check runs.
    """
    out: list[dict[str, Any]] = []
    prev = list(CI_IDS)
    dead = blocked or gate
    iac = [0, 1, 2, 3, 4, 5, 6, 8] if check else [4, 5, 6, 7] if review else [7] if prod else [5, 7]
    skips = {"guard": [5] if check else [], "iac": iac, "web": []}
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
            d["note"] = GATE_NOTE if gate else "Skipped: a CI job failed." if blocked else STOPPED
            d.pop("skip", None)
        elif part == n:
            d.update(outcome="failed", failAt=at, note=note)
            d.pop("skip", None)
            dead = True
        elif n == "web" and (review or check):
            d.update(outcome="skipped", note="Skipped: every step needs mode deploy.")
        out.append(d)
        prev = [d["id"]]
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
    "ci-r53",
    "Route 53 reference added",
    "A template, module, environment file, workflow, action or script would create or call Route 53. Only the DNS repository changes DNS.",
    "Red; the script prints every matching file and line.",
    ci("ci.yml", "iac", 5, "no_route53.sh exits 1 and lists the lines."),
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
    "A template under templates/ breaks a cfn-lint rule (sam validate, sam build of the root and checkov fail the same way).",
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


# ---------------------------------------------------------------------------------------------- Certificate
def cv(
    id: str,
    title: str,
    desc: str,
    res: str,
    env: str = "dev",
    fail: tuple[str, int, str] | None = None,
    notes: dict[str, str] | None = None,
    inputs: list[str] | None = None,
    off: bool = False,
    ref: str | None = None,
) -> None:
    """One run of Certificate DEV or PROD: the two parts of the certificate job."""
    entry = f"certificate-{env}.yml"
    st: list[dict[str, Any]] = []
    prev: list[str] = []
    dead = False
    for n, s, skip in (("guard", "c_guard", []), ("cert", "c_cert", [3] if env == "dev" else [])):
        d: dict[str, Any] = {"id": "c" + n, "stage": s, "lane": 0, "via": entry}
        if prev:
            d["after"] = prev
        if off:
            d.update(
                outcome="skipped",
                note="Skipped: the repository variable RUN_CI_ON_GITHUB is 'false'.",
            )
        elif dead:
            d.update(outcome="skipped", note=STOPPED)
        else:
            if skip:
                d["skip"] = skip
            if notes and n in notes:
                d["note"] = notes[n]
            if fail and fail[0] == n:
                d.update(outcome="failed", failAt=fail[1], note=fail[2])
                d.pop("skip", None)
                dead = True
        st.append(d)
        prev = [d["id"]]
    add(
        id,
        "Certificate",
        title,
        desc,
        res,
        "manual",
        f"Run Certificate {env.upper()}",
        ref or ("develop" if env == "dev" else "main"),
        inputs or [CFN_IN.format(env=env)],
        entry,
        st,
    )


cv(
    "cert-first",
    "First run: record published",
    "Certificate DEV on develop, before the certificate exists. The stack is created and the validation record is published to the DNS contract, but nobody has applied it to DNS yet.",
    "Red on purpose after a 2-minute wait: apply the DNS repository, then run the workflow again. The contract document is uploaded anyway.",
    fail=("cert", 2, "The validation record does not resolve in public DNS yet."),
)
cv(
    "cert-second",
    "Second run: ISSUED",
    "Certificate DEV again, after the DNS repository applied the validation record. The stack is still in progress, so the runner resumes without a new change set.",
    "Green: ACM issued the certificate within the wait. Deploy DEV can run now.",
    notes={
        "cert": "The stack is resumed (CREATE_IN_PROGRESS); the contract is published again, unchanged."
    },
)
cv(
    "cert-prod",
    "Certificate PROD, ISSUED",
    "Certificate PROD on main, after the DNS repository applied the prod validation record.",
    "Green, with termination protection and the stack policy on the prod certificate stack.",
    env="prod",
)
cv(
    "cert-wait",
    "ACM does not issue in time",
    "The record resolves in public DNS, but ACM has not issued the certificate before the deadline (credential time limit or CERT_WAIT_MINUTES).",
    "Red; run the workflow again later. Deduced from scripts/cert_stack.py, not observed.",
    fail=("cert", 2, "The deadline passed while the certificate was PENDING_VALIDATION."),
)
cv(
    "cert-tf",
    "IAC_TOOL = terraform",
    "The environment variable IAC_TOOL is terraform (or any value but cloudformation).",
    "Red at the first step, before any credential or AWS call: this spec deploys with CloudFormation only.",
    fail=("guard", 0, "IAC_TOOL=terraform is not supported by this workflow (spec 010)."),
    inputs=["IAC_TOOL (dev environment) = terraform"],
)
cv(
    "cert-branch",
    "Run from another branch",
    "Certificate DEV started from a branch other than develop.",
    "Red in the front checks, before the AWS login.",
    fail=("guard", 3, "The branch check of the front-checks action refuses the pair."),
    ref="any branch but develop",
)
cv(
    "cert-off",
    "GitHub runs switched off",
    "The owner set the repository variable RUN_CI_ON_GITHUB to 'false' (runs happen locally).",
    "No job runs.",
    off=True,
    inputs=["RUN_CI_ON_GITHUB (repository variable) = false"],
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
        inputs or ["mode = deploy", CFN_IN.format(env="dev")],
        "deploy-dev.yml",
        st,
    )


DEV = "deploy-dev.yml"
dv(
    "dev-push",
    "Push to develop, no job",
    "Every push to develop (a merged pull request included) while DEPLOY_ON_PUSH is not 'true', which is the case today.",
    "No job runs, not even CI (the pull request already ran it); AWS is not touched. Run Deploy DEV by hand to deploy.",
    ci(DEV, gate=True) + dep(DEV, gate=True),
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
    inputs=[PUSH_ON, CFN_IN.format(env="dev")],
)
dv(
    "dev-manual",
    "Manual run, deploy",
    "Run workflow on develop, mode deploy. The certificate of dev is ISSUED (Certificate DEV ran green) and dev is free or owned by CloudFormation.",
    "dev updated: root stack with its nested stacks, alias contract published for the DNS repository, page uploaded and invalidated, both smoke tests green. The job summary holds the contract table and the Cognito hand-off values.",
    ci(DEV)
    + dep(
        DEV,
        notes={
            "iac": "A change set with only additions or in-place changes is executed; a root without changes is left alone."
        },
    ),
)
dv(
    "dev-review",
    "Manual run, review-only",
    "Run workflow on develop with mode review-only (or evidence, which also prints the OD10-1 evidence with a placeholder certificate ARN).",
    "Green when the guard accepts: the root change set is shown and deleted, nothing is executed, no contract is published and no page is built.",
    ci(DEV) + dep(DEV, review=True),
    inputs=["mode = review-only or evidence", CFN_IN.format(env="dev")],
)
dv(
    "dev-nested-policy",
    "Manual run, nested policy check",
    "Run workflow on develop with mode check-nested-policy; the dev root stack is deployed. No SAM setup, no change set, no build.",
    "Green: each prod nested stack policy is set on its dev nested stack, read back and replaced by allow-all again; a refusal is a warning (AD-P1). The job summary lists the outcome per nested stack.",
    ci(DEV) + dep(DEV, check=True),
    inputs=["mode = check-nested-policy", CFN_IN.format(env="dev")],
)
dv(
    "dev-cert",
    "Certificate not issued",
    "Deploy DEV before Certificate DEV ran green: the certificate stack is missing, or its certificate is not ISSUED or not for the web domain.",
    "Red before any change set; run Certificate DEV and the DNS repository first.",
    ci(DEV)
    + dep(
        DEV,
        part="iac",
        at=0,
        note="The fail-fast certificate check of cfn_deploy.py stops the run.",
    ),
)
dv(
    "dev-tf",
    "IAC_TOOL = terraform",
    "IAC_TOOL is terraform in the dev environment (or any value but cloudformation).",
    "Red at the first step, before any credential or AWS call: Terraform is only validated offline in CI.",
    ci(DEV)
    + dep(
        DEV,
        part="guard",
        at=0,
        note="IAC_TOOL=terraform is not supported by this workflow (spec 010).",
    ),
    inputs=["IAC_TOOL (dev environment) = terraform"],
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
    ci(DEV)
    + dep(
        DEV,
        part="guard",
        at=6,
        note="refs/heads/<branch> cannot run dev (branch check of the front checks).",
    ),
    ref="any branch but develop",
)
dv(
    "dev-conf",
    "Missing variable or secret",
    "AWS_REGION, ROLE_ARN or AWS_ACCOUNT_ID is not set in the dev environment. (A missing SUPPORT_EMAIL stops the CloudFormation deploy step instead.)",
    "Red before AWS; every missing name is listed, no value is printed.",
    ci(DEV) + dep(DEV, part="guard", at=6, note="One error line per missing name."),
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
        at=6,
        note="The caller account differs from AWS_ACCOUNT_ID; both numbers are masked in the log.",
    ),
)
dv(
    "dev-old",
    "Old four-stack layout found",
    "A stack of the old layout (auth, cert, auth-bff or frontend as separate stacks) still exists in the dev account.",
    "Red, nothing changed: remove the old stacks first.",
    ci(DEV)
    + dep(
        DEV,
        part="guard",
        at=6,
        note="front_checks.py names the next step; no stack name with an account is printed.",
    ),
)
dv(
    "dev-owner",
    "dev owned by Terraform",
    "The owner guard finds Terraform state with resources (exit 2), resources of both tools (exit 3) or cannot read the owner (exit 4).",
    "Red, nothing changed. This repository destroys a Terraform environment only by hand.",
    ci(DEV)
    + dep(DEV, part="guard", at=7, note="The guard fails closed and prints which case it is."),
)
dv(
    "dev-guard",
    "Change set refused",
    "The root change set or one of its nested change sets would replace or remove a resource (or import, or an unknown action).",
    "Red. The refused change set is printed and deleted; nothing was executed.",
    ci(DEV) + dep(DEV, part="iac", at=3, note="cfn_guard.py refuses it; no exception list exists."),
)
dv(
    "dev-recover",
    "Root left in ROLLBACK_COMPLETE",
    "A first create of the dev root stack failed earlier and left it in ROLLBACK_COMPLETE.",
    "Green: dev only, the root is deleted and created again (--recover-rollback). Other failed states stop the run.",
    ci(DEV)
    + dep(
        DEV,
        notes={
            "iac": "cfn_deploy.py deletes the ROLLBACK_COMPLETE root, then creates it with a new change set."
        },
    ),
)
dv(
    "dev-smoke",
    "Login function smoke test fails",
    "POST /auth/refresh does not answer 401 JSON: for example 200 HTML (fell through to the page) or 403 (CloudFront may not invoke the function URL).",
    "Red, but the infrastructure, the contract and the new page are already live: there is no rollback step.",
    ci(DEV)
    + dep(DEV, part="web", at=5, note="Ten attempts, 15 seconds apart, then the step fails."),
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
CFI = [CFN_IN.format(env="prod")]
pv(
    "prod-push",
    "Push to main, no job",
    "A merge to main while DEPLOY_ON_PUSH is not 'true', which is the case today.",
    "No job runs, not even CI; prod is not touched and no approval is asked. Run Deploy PROD by hand from main to deploy.",
    ci(PROD, gate=True) + dep(PROD, gate=True),
    [PUSH_OFF],
    manual=False,
)
pv(
    "prod-manual",
    "Manual run, deploy",
    "Run workflow on main. Certificate PROD ran green and prod is free or owned by CloudFormation.",
    "prod updated: root and nested stacks, prod hardening read back, alias contract published, page published, smoke tests green. If reviewers are configured, the job waits for them before it starts.",
    ci(PROD) + dep(PROD, prod=True, approval=True),
    CFI,
)
pv(
    "prod-owned-tf",
    "Terraform state found in the target account",
    "The target account already holds Terraform-managed resources (for example a hand-made Terragrunt apply). New accounts start empty; the old accounts are not touched by this repository.",
    "Red, nothing changed: the owner guard exits 2.",
    ci(PROD)
    + dep(
        PROD,
        prod=True,
        part="guard",
        at=7,
        approval=True,
        note="The target account belongs to the other tool.",
    ),
    CFI,
)
pv(
    "prod-tf",
    "IAC_TOOL = terraform",
    "IAC_TOOL is still terraform in the prod environment.",
    "Red at the first step, before any credential or AWS call.",
    ci(PROD)
    + dep(
        PROD,
        prod=True,
        part="guard",
        at=0,
        approval=True,
        note="IAC_TOOL=terraform is not supported by this workflow (spec 010).",
    ),
    ["IAC_TOOL (prod environment) = terraform"],
)
pv(
    "prod-waf",
    "Web ACL not configured",
    "WAF_WEB_ACL_ARN is empty in the prod environment, or is not a CloudFront web ACL of the account.",
    "Red before any change: prod must sit behind the existing shared web ACL.",
    ci(PROD)
    + dep(
        PROD,
        prod=True,
        part="guard",
        at=6,
        approval=True,
        note="The prod-only web ACL check of the front checks fails.",
    ),
    CFI,
)
pv(
    "prod-devvar",
    "Dev-only value set for prod",
    "WS_BASE_URL, EVENTS_REALTIME_DOMAIN, EVENTS_HTTP_DOMAIN or GRAPHQL_URL is visible to prod (environment or repository scope), AI_API_BASE_URL contains .dev., or AI_API_BASE_URL is not a plain https address.",
    "Red before AWS; the build step would refuse it again.",
    ci(PROD)
    + dep(
        PROD,
        prod=True,
        part="guard",
        at=3,
        approval=True,
        note="Real-time mode and live history are dev only.",
    ),
    CFI,
)
pv(
    "prod-branch",
    "Manual run from develop",
    "Deploy PROD is started by hand from develop (or any branch but main).",
    "Red before any AWS call: prod deploys only from main.",
    ci(PROD)
    + dep(
        PROD,
        prod=True,
        part="guard",
        at=6,
        approval=True,
        note="refs/heads/develop cannot run prod.",
    ),
    CFI,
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
    CFI,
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
    inputs: list[str] | None = None,
) -> None:
    run_skip = {"plan": [1, 2, 3, 4, 5], "destroy": [0]}
    owner_skip = {"cloudformation": [1], "none": []}
    parts = [
        ("check", "x_check", []),
        ("owner", "x_owner", owner_skip[owner]),
        ("run", "x_run", run_skip[mode]),
    ]
    st: list[dict[str, Any]] = []
    prev: list[str] = []
    dead = False
    for n, s, skip in parts:
        d: dict[str, Any] = {"id": "x" + n, "stage": s, "lane": 0, "via": "destroy-dev.yml"}
        if prev:
            d["after"] = prev
        if dead:
            d.update(outcome="skipped", note=STOPPED)
        else:
            if skip:
                d["skip"] = skip
            if fail and fail[0] == n:
                d.update(outcome="failed", failAt=fail[1], note=fail[2])
                d.pop("skip", None)
                dead = True
        st.append(d)
        prev = [d["id"]]
    base = [f"mode = {mode}"] + (
        ["confirm = <repository name>"] if mode == "destroy" and confirm else []
    )
    if mode == "destroy" and not confirm:
        base.append("confirm = anything else")
    add(
        id,
        "Destroy DEV",
        title,
        desc,
        res,
        "manual",
        "Run Destroy DEV",
        "develop",
        base + (inputs or []),
        "destroy-dev.yml",
        st,
    )


xv(
    "x-plan-cfn",
    "Plan only",
    "The default mode. dev is owned by CloudFormation.",
    "Lists the root stack, its nested stacks, the certificate stack, the Cognito user count and the DNS contract parameter names in the job summary. Nothing is deleted.",
    "plan",
    "cloudformation",
)
xv(
    "x-destroy-cfn",
    "Destroy",
    "mode destroy with the repository name typed in confirm.",
    "Web bucket emptied, root stack deleted (nested stacks with it), then the certificate stack, a pending client secret force-deleted and the DNS contract of this repository deleted last; leftover check green. All dev users are deleted with the pool. The DNS repository then removes the records.",
    "destroy",
    "cloudformation",
)
xv(
    "x-none",
    "Nothing to destroy",
    "No tool owns stacks in dev, mode destroy (for example a rerun after a failed cleanup).",
    "The destroy step still runs the secret and contract cleanup, then the leftover check.",
    "destroy",
    "none",
)
xv(
    "x-tf",
    "IAC_TOOL = terraform",
    "IAC_TOOL is terraform in the dev environment.",
    "Red at the first step, before any credential or AWS call.",
    "plan",
    "cloudformation",
    fail=("check", 0, "IAC_TOOL=terraform is not supported by this workflow (spec 010)."),
    inputs=["IAC_TOOL (dev environment) = terraform"],
)
xv(
    "x-confirm",
    "Wrong confirmation text",
    "mode destroy, but confirm is empty or not the repository name.",
    "Red at the request check; nothing touched.",
    "destroy",
    "cloudformation",
    fail=("check", 2, "The name typed does not match the repository name."),
    confirm=False,
)
xv(
    "x-branch",
    "Run from another branch",
    "Destroy DEV started from any branch but develop.",
    "Red at the request check; nothing touched.",
    "plan",
    "cloudformation",
    fail=("check", 2, "Only develop can destroy dev."),
)
xv(
    "x-owner",
    "Terraform or both own dev",
    "Terraform state with resources exists in dev (exit 5), together with stacks (exit 3), or the owner cannot be read (exit 4).",
    "Red, nothing deleted: a Terraform environment is destroyed by hand with Terragrunt.",
    "destroy",
    "cloudformation",
    fail=("owner", 0, "The guard fails closed."),
)
xv(
    "x-left",
    "Something is left behind",
    "After the destroy the leftover check still finds a resource tagged with this repository, a stack, a contract parameter or a secret pending deletion.",
    "Red; the report is in the job summary. The destroy itself already ran.",
    "destroy",
    "cloudformation",
    fail=("run", 5, "post_destroy_check.py exits 1 after 4 retries."),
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
    snyk: bool = False,
) -> None:
    """One run of the security scan: four parallel jobs and Snyk after pip-audit.

    fail/at = the job that fails and its 0-based task; snyk = SKIP_SNYK is 'false' (Snyk opted in).
    """
    out: list[dict[str, Any]] = []
    for lane, (i, st) in enumerate(SS_JOBS):
        d: dict[str, Any] = {"id": i, "stage": st, "lane": lane, "via": SS}
        if i == fail:
            d.update(outcome="failed", failAt=at, note=note)
        if i == "snyk":
            d["after"] = ["pip"]
            if not snyk:
                d.update(outcome="skipped", note="Skipped: SKIP_SNYK is not 'false'.")
            elif fail == "pip":
                d.update(outcome="skipped", note="Skipped: pip-audit failed.")
        out.append(d)
    tt = "Pull request" if ttype == "pr" else f"Push to {ref}"
    add(id, "Security scan", title, desc, res, ttype, tt, ref, inputs, SS, out)


ss(
    "ss-pr",
    "Pull request, all green",
    "A pull request to develop or main. Four jobs run in parallel; gitleaks scans only the commits of the pull request. SKIP_SNYK is not 'false', so pip-audit writes a notice and the Snyk job is skipped.",
    "Four green checks and Snyk skipped. Nothing is deployed.",
    "pr",
    "to develop or main",
    ["CHECKOV_RULES_READ_TOKEN set", "SKIP_SNYK unset or not 'false'"],
)
ss(
    "ss-snyk",
    "Snyk opted in",
    "The repository variable SKIP_SNYK is 'false'. Snyk Open Source starts only after pip-audit passes. Without SNYK_TOKEN the Snyk job writes the warning \"SNYK_TOKEN is not set\" and passes.",
    "Five green checks. Nothing is deployed.",
    "pr",
    "to develop or main",
    ["CHECKOV_RULES_READ_TOKEN set", "SKIP_SNYK = 'false'", "SNYK_TOKEN not set (warning only)"],
    snyk=True,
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
    "Red until the package is updated or a reviewed, expiring ignore entry is added; the other jobs still finish and Snyk does not start. Deduced, not observed.",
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
    "The drift job warns in its summary and skips its checks (they run again after the merge); the other jobs run as usual.",
    "pr",
    "to develop",
    ["CHECKOV_RULES_READ_TOKEN not available (Dependabot or fork)"],
)

DATA: dict[str, Any] = {
    "title": "Web page: GitHub Actions pipelines",
    "subtitle": "Ten workflows: CI, Certificate DEV and PROD with the reusable certificate run, Deploy DEV and PROD with the reusable deployment, Destroy DEV, the custom rules scan and the security scan",
    "asOf": "2026-12-12",
    "source": ".github/workflows/*.yml, .github/actions/front-checks and setup-iac, and scripts/ (working tree of spec 010); the scan tool of nubesegura-checkov-custom-rules at v1.2.1; the security-scan template of the same repository at commit fadc158a8d7f50960af79728287fe3b2be4857a6",
    "files": files,
    "stages": stages,
    "scenarios": sc,
}
