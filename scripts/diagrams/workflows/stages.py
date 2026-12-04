# ruff: noqa: E501 - page text: each sentence stays on one line so a change shows as one line in a diff
"""Workflow files and stages of the pipeline page: one stage is one job of .github/workflows (or a part of a long job).

Each task names the YAML steps it covers; build.py checks them against the real workflow files.
"""

from typing import Any


def task(
    t: str, do: str, steps: str | list[str], i: str | None = None, always: bool = False
) -> dict[str, Any]:
    d: dict[str, Any] = {"t": t, "do": do, "steps": steps if isinstance(steps, list) else [steps]}
    if i:
        d["if"] = i
    if always:
        d["always"] = True
    return d


def stage(
    file: str, job: str, name: str, meta: str, summary: str, tasks: list[dict[str, Any]]
) -> dict[str, Any]:
    return dict(file=file, job=job, name=name, meta=meta, summary=summary, tasks=tasks)


DM = "ubuntu-latest, 90 min, environment: dev|prod, concurrency deploy-<env> (queued, never cancelled; dev: shared with Destroy DEV)"
XM = "ubuntu-latest, 120 min, environment: dev, concurrency deploy-dev (shared with Deploy DEV)"
CFN = "IAC_TOOL is cloudformation (the default when unset)"
TF = "IAC_TOOL is terraform"
OTF = "the owning tool is terraform"
stages = {
    # ------------------------------------------------------------------ ci.yml (six parallel jobs, no needs)
    "ci_flutter": stage(
        "ci.yml",
        "flutter",
        "Flutter app",
        "ubuntu-latest, Flutter 3.47.5 (stable, cached), working directory src/calculator_app",
        "Checks and builds the Flutter web page. No AWS access.",
        [
            task(
                "Check out, set up Flutter",
                "Gets the code and the pinned Flutter SDK with its cache.",
                ["Checkout Repository", "Setup Flutter"],
            ),
            task("Get packages", "flutter pub get.", "Install Dependencies"),
            task(
                "Run flutter analyze",
                "Static analysis of the Dart code; any issue fails the job.",
                "Analyze",
            ),
            task("Run flutter test", "Runs the widget and unit tests of the page.", "Test"),
            task(
                "Build the web app",
                "flutter build web --release --no-web-resources-cdn: the same build command the deployment uses, without the environment values.",
                "Build Web",
            ),
        ],
    ),
    "ci_bff": stage(
        "ci.yml",
        "auth-bff",
        "Auth BFF",
        "ubuntu-latest, Python 3.14 (pip cache), working directory src/auth_bff",
        "Checks the login function (backend for frontend) that runs in Lambda. No AWS access.",
        [
            task(
                "Check out, set up Python",
                "Gets the code and Python 3.14.",
                ["Checkout Repository", "Setup Python"],
            ),
            task(
                "Install pinned packages",
                "Installs the fully pinned requirements-dev.txt and the package itself without dependencies.",
                "Install Dependencies",
            ),
            task(
                "Run ruff lint and format",
                "Lint, then format check of the BFF code.",
                ["Ruff Lint", "Ruff Format"],
            ),
            task("Run mypy", "Type check of src and handler.py.", "Mypy"),
            task(
                "Check layering",
                "lint-imports fails when a layer imports one it must not (domain, application, adapters).",
                "Import Linter",
            ),
            task(
                "Run tests",
                "pytest with coverage of auth_bff and handler; under 85 percent fails.",
                "Test",
            ),
        ],
    ),
    "ci_iac": stage(
        "ci.yml",
        "iac",
        "Terraform format, tags",
        "ubuntu-latest, Terraform 1.16.2, Terragrunt 1.1.5 (checksum verified)",
        "Format and team standards of the Terraform path (modules/ and environments/). Runs whatever IAC_TOOL is.",
        [
            task(
                "Check out, install tools",
                "Gets the code; the composite action setup-iac installs Terraform and Terragrunt (SHA-256 checked).",
                ["Checkout Repository", "Setup IaC Tooling"],
            ),
            task(
                "Check Terraform format",
                "terraform fmt -check -recursive modules.",
                "Terraform Format",
            ),
            task(
                "Check Terragrunt format",
                "terragrunt hcl fmt --check in environments/.",
                "Terragrunt HCL Format",
            ),
            task(
                "Check mandatory tags",
                "root.hcl must list the five mandatory tags and repo-name must equal the repository name.",
                "Validate mandatory tags in root.hcl",
            ),
            task(
                "Check S3 remote state",
                'root.hcl must keep backend = "s3".',
                "Validate S3 remote state",
            ),
        ],
    ),
    "ci_tfv": stage(
        "ci.yml",
        "terraform-validate",
        "Terraform validate",
        "ubuntu-latest, no credentials",
        "terraform validate of the three modules, without a backend and without calling AWS.",
        [
            task(
                "Check out, install tools",
                "Gets the code and the pinned Terraform and Terragrunt.",
                ["Checkout Repository", "Setup IaC Tooling"],
            ),
            task(
                "Validate auth and auth-bff",
                "init -backend=false and validate for modules/auth and modules/auth-bff.",
                "Validate Modules",
            ),
            task(
                "Validate the frontend module",
                "Writes a throwaway root in the runner temp folder with both provider aliases and placeholder inputs, then init and validate.",
                "Validate Frontend Module",
            ),
        ],
    ),
    "ci_cfn": stage(
        "ci.yml",
        "cloudformation-lint",
        "CloudFormation lint",
        "ubuntu-latest, 15 min, Python 3.14, cfn-lint 1.48.1, SAM CLI 1.158.0, checkov 3.3.17",
        "Checks the four templates of the CloudFormation path. Runs whatever IAC_TOOL is.",
        [
            task(
                "Check out, set up Python",
                "Gets the code and Python 3.14.",
                ["Checkout Repository", "Setup Python"],
            ),
            task(
                "Install pinned tools",
                "Two virtual environments: cfn-lint with SAM CLI, and checkov (their boto3 pins clash).",
                "Install Pinned Tools",
            ),
            task(
                "Run cfn-lint",
                "cert.yaml against us-east-1 rules, the other templates against us-east-2.",
                "cfn-lint",
            ),
            task(
                "Run sam validate",
                "sam validate --lint of templates/auth-bff.yaml (the only SAM template).",
                "SAM Validate (lint)",
            ),
            task(
                "Run checkov",
                "Security scan of templates/; the skips are declared in each resource Metadata with a reason.",
                "Checkov",
            ),
        ],
    ),
    "ci_scr": stage(
        "ci.yml",
        "scripts",
        "Deploy scripts",
        "ubuntu-latest, 15 min, Python 3.14 (pip cache)",
        "Checks the deploy and guard scripts in scripts/ with fake AWS clients: no credentials and no network.",
        [
            task(
                "Check out, set up Python",
                "Gets the code and Python 3.14.",
                ["Checkout Repository", "Setup Python"],
            ),
            task(
                "Install pinned packages",
                "pip install -r scripts/requirements-dev.txt.",
                "Install Dependencies",
            ),
            task(
                "Run ruff lint and format",
                "Lint, then format check of everything under scripts/.",
                ["Ruff Lint", "Ruff Format"],
            ),
            task(
                "Run mypy strict", "Strict type check of scripts/ (scripts/pyproject.toml).", "Mypy"
            ),
            task(
                "Run tests",
                "pytest scripts/tests: deploy driver, owner guard, leftover check, parameters and e2e tools; coverage under 85 percent fails.",
                "Test",
            ),
        ],
    ),
    # ------------------------------------------------------------------ deploy.yml (one job, three parts)
    "d_guard": stage(
        "deploy.yml",
        "deploy",
        "Guards and AWS login",
        DM,
        "Every check that can fail before anything changes: tool, branch, configuration, account and owner. Installs run before the AWS credentials exist.",
        [
            task(
                "Check out the code",
                "actions/checkout of the pushed commit.",
                "Checkout Repository",
            ),
            task(
                "Check the IAC_TOOL value",
                "Only terraform or cloudformation pass; unset means cloudformation.",
                "Validate IAC_TOOL",
            ),
            task(
                "Check branch matches env",
                "dev only from develop, prod only from main; any other pair fails.",
                "Validate branch for the environment",
            ),
            task(
                "Check variables and secrets",
                "AWS_REGION, ROUTE53_ZONE_ID, ROLE_ARN, AWS_ACCOUNT_ID and SUPPORT_EMAIL must be set; prod also needs WAF_WEB_ACL_ARN and refuses the dev-only build variables and a dev AI address.",
                "Validate environment configuration",
            ),
            task(
                "Install Python script deps",
                "Python 3.14 and scripts/requirements-dev.txt (boto3) for the deploy scripts.",
                ["Setup Python", "Install script dependencies"],
            ),
            task(
                "Install SAM CLI",
                "SAM CLI in its own virtual environment; only the sam command goes on the PATH.",
                "Setup SAM CLI",
                CFN,
            ),
            task(
                "Sign in to AWS with OIDC",
                "Assumes the ROLE_ARN role of the environment with a short-lived GitHub token.",
                "Configure AWS Credentials",
            ),
            task(
                "Verify the AWS account",
                "sts get-caller-identity must return AWS_ACCOUNT_ID.",
                "Verify target AWS account",
            ),
            task(
                "Run the owner guard",
                "iac_owner_guard.py check: exit 0 free or owned by IAC_TOOL; 2 owned by the other tool; 3 both; 4 not determined. Read-only.",
                "Owner guard",
            ),
        ],
    ),
    "d_iac": stage(
        "deploy.yml",
        "deploy",
        "Infrastructure",
        DM,
        "Applies the infrastructure with the chosen tool, then publishes the Cognito identifiers the backends need.",
        [
            task(
                "Install Terraform, Terragrunt",
                "Composite action setup-iac (pinned, checksum verified).",
                "Setup IaC Tooling",
                TF,
            ),
            task(
                "Run Terragrunt plan",
                "terragrunt run --all plan in environments/<env> (auth, auth-bff, frontend).",
                "Terragrunt Plan",
                TF,
            ),
            task(
                "Run Terragrunt apply",
                "terragrunt run --all apply, non-interactive; it plans again (no saved plan).",
                "Terragrunt Apply",
                TF,
            ),
            task(
                "Deploy the four stacks",
                "cfn_deploy.py deploy: auth, cert, auth-bff (SAM package to the shared artifacts bucket), frontend; each change set is guarded (no replace, no remove). dev adds --recover-rollback.",
                "CloudFormation deploy",
                CFN,
            ),
            task(
                "Publish Cognito hand-off",
                "Writes the user pool ID and both app client IDs to the job summary, for the owner to copy into the backend repositories. Identifiers, not secrets.",
                "Hand-off values for the backends",
            ),
        ],
    ),
    "d_web": stage(
        "deploy.yml",
        "deploy",
        "Build, publish, smoke test",
        DM,
        "Builds the page with the environment values, uploads it behind CloudFront and checks the page and the login function from outside.",
        [
            task("Install Flutter", "Pinned Flutter SDK with its cache.", "Setup Flutter"),
            task(
                "Build the web app",
                "flutter build web with the optional API_BASE_URL and AI_API_BASE_URL (https only); dev also passes WS_BASE_URL, EVENTS_* and GRAPHQL_URL; prod fails if any dev-only value is set.",
                "Build Flutter Web",
            ),
            task(
                "Upload, invalidate cache",
                "Reads bucket, distribution and URL from the outputs, runs aws s3 sync --delete and a /* CloudFront invalidation.",
                "Publish web page",
            ),
            task(
                "Smoke test the page",
                "curl with retries for DNS and the invalidation; the page title must be Over-Engineered Calculator.",
                "Smoke test",
            ),
            task(
                "Smoke test the BFF",
                "POST /auth/refresh without a cookie must answer 401 JSON (up to 10 attempts, 15 s apart).",
                "Smoke test BFF",
            ),
        ],
    ),
    # ------------------------------------------------------------------ destroy-dev.yml (one job, three parts)
    "x_check": stage(
        "destroy-dev.yml",
        "destroy",
        "Checks and AWS login",
        XM,
        "Refuses the run unless it comes from develop and, for mode destroy, the repository name was typed.",
        [
            task("Check out the code", "actions/checkout.", "Checkout Repository"),
            task(
                "Check branch and confirm",
                "Only refs/heads/develop; mode destroy needs confirm equal to the repository name.",
                "Validate the request",
            ),
            task(
                "Check variables and secrets",
                "AWS_REGION, ROLE_ARN and AWS_ACCOUNT_ID must be set in the dev environment.",
                "Validate environment configuration",
            ),
            task(
                "Install Python script deps",
                "Python 3.14 and scripts/requirements-dev.txt.",
                ["Setup Python", "Install script dependencies"],
            ),
            task(
                "Sign in to AWS with OIDC",
                "Assumes the dev ROLE_ARN role.",
                "Configure AWS Credentials",
            ),
            task(
                "Verify the AWS account",
                "The caller account is masked in the log and must equal AWS_ACCOUNT_ID.",
                "Verify target AWS account",
            ),
        ],
    ),
    "x_owner": stage(
        "destroy-dev.yml",
        "destroy",
        "Find the owning tool",
        XM,
        "Destroys with the tool that created dev, whatever IAC_TOOL says. Read-only so far.",
        [
            task(
                "Detect the owning tool",
                "iac_owner_guard.py detect prints owner=terraform|cloudformation|none; both (exit 3) or unknown (exit 4) stop the job.",
                "Detect the owning tool",
            ),
            task(
                "Say nothing to destroy",
                "Notice only: neither tool owns resources in dev.",
                "Nothing to destroy",
                "owner is none",
            ),
            task(
                "Check the Terraform region",
                "AWS_REGION must equal aws_region in environments/dev/env.hcl.",
                "Check the Terraform region",
                OTF,
            ),
            task(
                "Install Terraform, Terragrunt",
                "Composite action setup-iac.",
                "Setup IaC Tooling",
                OTF,
            ),
            task(
                "Count users to be deleted",
                "Reads the estimated number of users of the dev pool; informational, a failure does not stop the job.",
                "Show the number of users that would be deleted",
                "owner is not none (continue-on-error)",
            ),
        ],
    ),
    "x_run": stage(
        "destroy-dev.yml",
        "destroy",
        "Destroy and verify",
        XM,
        "Plan mode only shows what would go; destroy mode deletes it and then checks that nothing of this repository is left.",
        [
            task(
                "Plan the destruction",
                "terragrunt run --all plan -destroy; output kept for the summary.",
                "Plan the destruction",
                OTF,
            ),
            task(
                "Summarize the plan",
                "Writes the plan lines and the first 150 resources to the job summary.",
                "Summary of what would be destroyed",
                OTF,
            ),
            task(
                "Destroy with Terragrunt",
                "terragrunt run --all destroy -auto-approve.",
                "Destroy",
                "owner is terraform and mode is destroy",
            ),
            task(
                "CloudFormation plan or delete",
                "cfn_deploy.py destroy: plan lists the stacks and the user count; destroy empties the web bucket, deletes frontend, auth-bff, cert, auth and force-deletes a client secret left pending deletion.",
                "CloudFormation destroy (plan or destroy)",
                "the owning tool is cloudformation",
            ),
            task(
                "Verify nothing is left",
                "post_destroy_check.py: tagged resources and untagged kinds, 4 retries 60 s apart; exit 1 when something of the repository is left.",
                "Verify nothing is left behind",
                "mode is destroy",
            ),
        ],
    ),
    # ------------------------------------------------------------------ custom-rules-scan.yml (one job)
    "rs_scan": stage(
        "custom-rules-scan.yml",
        "custom-rules-scan",
        "Custom rules scan",
        "ubuntu-latest, 15 min; rules repository nubesegura-checkov-custom-rules at a pinned commit (v1.2.1), scan directory '.'",
        "Runs only the organization custom Checkov controls of the target environment over the Terraform (modules/, environments/) and CloudFormation (templates/) code, with the tool of the private rules repository. No AWS access; nothing waits for it.",
        [
            task(
                "Check out this repository",
                "actions/checkout of the commit into the folder app/, without keeping the credentials.",
                "Check out this repository",
            ),
            task(
                "Check out the private rules",
                "Checks out nubesegura-checkov-custom-rules at the pinned commit of v1.2.1 with the secret CHECKOV_RULES_READ_TOKEN (read-only token); without a working token this step fails.",
                "Check out the rules",
            ),
            task(
                "Set up Python 3.12",
                "Python 3.12 with the pip cache of the rules requirements.",
                "Set up Python",
            ),
            task(
                "Install Checkov",
                "pip install of the requirements.txt of the rules repository (Checkov 3.4.12 at v1.2.1).",
                "Install Checkov",
            ),
            task(
                "Resolve the environment",
                "Pull request: the target branch decides; push: the pushed branch. develop = dev, main = prod; another branch would give dev with a notice (the triggers only allow develop and main).",
                "Resolve the environment",
            ),
            task(
                "Scan with the custom controls",
                "Checkov runs only the custom controls of the environment (dev: SC-AWS-S3-001 and 003; prod: SC-AWS-S3-001 to 004), never its built-in checks. The job summary counts PASSED, FAILED, EXCEPTED and REJECTED-SKIP; any FAILED or REJECTED-SKIP (an inline checkov:skip) without a valid exception in exceptions.yaml of the rules repository fails the job. A file Checkov cannot parse stops the scan with an error.",
                "Scan with the custom rules",
            ),
        ],
    ),
    # ------------------------------------------------------------------ security-scan.yml (five parallel jobs)
    "ss_drift": stage(
        "security-scan.yml",
        "drift",
        "Template drift",
        "ubuntu-latest, 10 min; rules repository at a pinned commit (RULES_COMMIT)",
        "Checks that the generated security-scan files of this repository equal the output of the shared template at the pinned commit.",
        [
            task(
                "Check the rules token",
                "Token present: continue. Missing on a pull request (Dependabot or fork): a warning in the job summary and the next steps are skipped. Missing on a push, the schedule or a manual run: the job fails.",
                "Check that the rules token is available",
            ),
            task(
                "Check out both repositories",
                "This repository, and nubesegura-checkov-custom-rules at the pinned commit with the read-only token.",
                ["Check out the repository", "Check out the rules at the pinned commit"],
                "the token is available",
            ),
            task(
                "Set up Python, install generator",
                "Python 3.14 and the hash-pinned generator dependencies.",
                ["Set up Python", "Install the generator dependencies"],
                "the token is available",
            ),
            task(
                "Compare with the template",
                "generate --check lists every generated file that differs, is missing or is unexpected; any difference fails the job.",
                "Compare this copy with the template output",
                "the token is available",
            ),
        ],
    ),
    "ss_pip": stage(
        "security-scan.yml",
        "pip-audit",
        "pip-audit",
        "ubuntu-latest, 30 min, Python 3.14",
        "Audits every Python dependency manifest of the repository (auth BFF, scripts, e2e).",
        [
            task(
                "Check out, set up Python",
                "Gets the code and Python 3.14.",
                ["Check out the repository", "Set up Python"],
            ),
            task(
                "Install the scan tools",
                "pip install --require-hashes of pip-audit and PyYAML.",
                "Install the scan tools",
            ),
            task(
                "Audit every manifest",
                "pip-audit over each manifest found; any known vulnerability not in the reviewed ignore list (reason and expiry of at most 90 days) fails the job.",
                "Audit every dependency manifest",
            ),
        ],
    ),
    "ss_snyk": stage(
        "security-scan.yml",
        "snyk",
        "Snyk Open Source",
        "ubuntu-latest, 45 min, Python 3.14; public repository: runs on every event",
        "Snyk Open Source test of every manifest. Without the secret SNYK_TOKEN it only warns.",
        [
            task(
                "Check out, set up Python",
                "Gets the code with full history and Python 3.14.",
                ["Check out the repository", "Set up Python"],
            ),
            task(
                "Install the scan tools",
                "pip install --require-hashes of pip-audit and PyYAML.",
                "Install the scan tools",
            ),
            task(
                "Test every manifest",
                "Downloads the pinned Snyk CLI (SHA-256 checked) and tests each manifest. No SNYK_TOKEN: a warning in the job summary and the job passes. High, critical or unknown severity fails the job; medium and low are only listed.",
                "Test every dependency manifest",
            ),
        ],
    ),
    "ss_gitleaks": stage(
        "security-scan.yml",
        "gitleaks",
        "gitleaks",
        "ubuntu-latest, 20 min, Python 3.14",
        "Scans the commits of the event for secrets with the pinned gitleaks, redacted.",
        [
            task(
                "Check out with history",
                "Gets the code with its full history and Python 3.14.",
                ["Check out the repository with its full history", "Set up Python"],
            ),
            task(
                "Install the scan tools",
                "pip install --require-hashes of pip-audit and PyYAML.",
                "Install the scan tools",
            ),
            task(
                "Scan the commits",
                "Pull request: the commits between base and head; push: before..after (a new branch scans the full history); schedule and manual run: the full history. The report shows file, line, commit and rule, never the value. Any finding fails the job.",
                "Scan the commits of this event",
            ),
        ],
    ),
    "ss_dep": stage(
        "security-scan.yml",
        "dependabot-coverage",
        "Dependabot coverage",
        "ubuntu-latest, 10 min, Python 3.14",
        "Checks that .github/dependabot.yml follows the family rules and covers every manifest folder.",
        [
            task(
                "Check out, set up Python",
                "Gets the code and Python 3.14.",
                ["Check out the repository", "Set up Python"],
            ),
            task(
                "Install the scan tools",
                "pip install --require-hashes of pip-audit and PyYAML.",
                "Install the scan tools",
            ),
            task(
                "Check the Dependabot file",
                "Every manifest folder must be covered (or be a listed known limitation: the Terragrunt environment lock files), every directory must exist, and weekly, grouped, limit 5, target develop and prefix deps must be set.",
                "Check the Dependabot configuration",
            ),
        ],
    ),
}

files = {
    "ci.yml": {
        "role": "Quality gates: Flutter page, auth BFF, both IaC paths and the deploy scripts. It never touches AWS.",
        "triggers": [
            "pull request to develop or main",
            "called by deploy-dev.yml and deploy-prod.yml",
        ],
    },
    "deploy-dev.yml": {
        "role": "Entry point of dev: runs CI, then the deployment of dev. The deploy job runs on a manual run, or on a push only when the repository variable DEPLOY_ON_PUSH is 'true' (false today).",
        "triggers": [
            "push to develop (CI only while DEPLOY_ON_PUSH is not 'true')",
            "manual (no inputs): always deploys",
        ],
    },
    "deploy-prod.yml": {
        "role": "Entry point of prod: runs CI, then the deployment of prod. The deploy job runs on a manual run, or on a push only when the repository variable DEPLOY_ON_PUSH is 'true' (false today).",
        "triggers": [
            "push to main (CI only while DEPLOY_ON_PUSH is not 'true')",
            "manual (no inputs; always deploys; the branch check accepts only main)",
        ],
    },
    "deploy.yml": {
        "role": "The reusable deployment for dev and prod (one job): Terraform or CloudFormation by IAC_TOOL, then build, publish and smoke tests.",
        "triggers": [
            "called by deploy-dev.yml and deploy-prod.yml (input environment), on a manual run or a push with DEPLOY_ON_PUSH = 'true'"
        ],
    },
    "custom-rules-scan.yml": {
        "role": "Organization custom Checkov rules on the infrastructure code, run with the tool of the private repository nubesegura-checkov-custom-rules at a pinned commit (v1.2.1); the shared workflow of that repository cannot be called from this public repository. A separate workflow: no deployment waits for it; it blocks a merge only if it is made a required status check of the branch.",
        "triggers": ["pull request to develop or main", "push to develop or main"],
    },
    "security-scan.yml": {
        "role": "Security scan of the dependencies and the history: template drift, pip-audit, Snyk Open Source, gitleaks and the Dependabot coverage check. Generated from the shared template; separate from CI and the deploys, nothing waits for it.",
        "triggers": [
            "pull request to develop or main",
            "push to develop or main",
            "weekly schedule (Monday 06:00 UTC, runs from the default branch)",
            "manual",
        ],
    },
    "destroy-dev.yml": {
        "role": "Manual teardown of dev: plan by default, typed confirmation to destroy. prod has no destroy workflow.",
        "triggers": ["manual (inputs mode = plan|destroy, confirm), from develop only"],
    },
}
