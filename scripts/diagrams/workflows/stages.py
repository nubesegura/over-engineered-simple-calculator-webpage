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


DM = "ubuntu-latest, 90 min, environment: dev|prod, concurrency iac-<env> (queued, never cancelled; shared with the Certificate workflow and, in dev, Destroy DEV)"
XM = "ubuntu-latest, 120 min, environment: dev, concurrency iac-dev (shared with Deploy DEV and Certificate DEV)"
CM = "ubuntu-latest, 60 min, environment: dev|prod, concurrency iac-<env> (queued, never cancelled; shared with the deployment and, in dev, Destroy DEV); skipped when the repository variable RUN_CI_ON_GITHUB is 'false'"
DEPLOY = "mode is deploy"
NOCHECK = "mode is not check-nested-policy"
CFD = "CloudFormation deploy"
CFX = "CloudFormation destroy (plan or destroy)"
CERT = "Certificate stack"
FRONT = "Composite action front-checks, in this order: branch (dev only from develop, prod only from main), configuration names (AWS_REGION, ROLE_ARN, AWS_ACCOUNT_ID{extra}; no value is printed), OIDC login for one hour, account check (masked), then front_checks.py: well-formed web domain, no stack of the old four-stack layout, the baseline permissions boundary exists{checks}. Read-only."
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
        "IaC format and standards",
        "ubuntu-latest, Terraform 1.16.2, Terragrunt 1.1.5 (checksum verified), actionlint 1.7.12 (SHA-256 pinned)",
        "Format and team standards of the Terraform code (validated offline only), then the repository-wide checks: no Route 53, no identifiers, actionlint.",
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
                "Check the block pins",
                "scripts/block_pins.py: every module source is local or a central block at a tag, and every tag in block-pins.txt still points to the recorded commit.",
                "Check the block pins",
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
            task(
                "Check no Route 53",
                "scripts/ci/no_route53.sh: templates, modules, environments, workflows, actions, scripts and the BFF must not create or call Route 53 (only the DNS repository changes DNS); the script runs its own negative test first.",
                "No Route 53",
            ),
            task(
                "Check no identifiers",
                "scripts/ci/no_identifiers.sh: no account id, ARN value or bucket name in versioned files; with its own negative test.",
                "No identifiers",
            ),
            task(
                "Run actionlint",
                "Installs the pinned actionlint (tarball checked against the pinned SHA-256) and lints every workflow; shellcheck runs on each run block.",
                "actionlint (with shellcheck)",
            ),
        ],
    ),
    "ci_tfv": stage(
        "ci.yml",
        "terraform-validate",
        "Terraform validate and test",
        "ubuntu-latest, no credentials",
        "Validates every unit of dev and prod and tests the components that have tests, without a backend and without calling AWS. Terraform is checked offline only: no workflow plans or applies it.",
        [
            task(
                "Check out, install tools",
                "Gets the code and the pinned Terraform and Terragrunt.",
                ["Checkout Repository", "Setup IaC Tooling"],
            ),
            task(
                "Validate every unit",
                "terragrunt validate in each unit of dev and prod, with mocked dependencies and a placeholder bucket name.",
                "Validate every unit",
            ),
            task(
                "Test the components",
                "init -backend=false and terraform test, with simulated providers, in each module that has tests.",
                "Test the components",
            ),
        ],
    ),
    "ci_cfn": stage(
        "ci.yml",
        "cloudformation-lint",
        "CloudFormation lint",
        "ubuntu-latest, 15 min, Python 3.14, cfn-lint 1.48.1, SAM CLI 1.158.0, checkov 3.3.17",
        "Checks the five templates of the CloudFormation path: the root, its three nested children and the certificate stack.",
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
                "Run sam build of the root",
                "sam build of templates/root.yaml with its nested children into the runner temp folder: no upload, no credentials.",
                "SAM Build (root template)",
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
                "Check out, install tools",
                "Gets the code, the pinned Terraform and Terragrunt (the Terraform guard tests run them offline) and Python 3.14.",
                ["Checkout Repository", "Setup IaC Tooling", "Setup Python"],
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
    # ------------------------------------------------------------------ certificate.yml (one job, two parts)
    "c_guard": stage(
        "certificate.yml",
        "certificate",
        "Guards and AWS login",
        CM,
        "Every check that can fail before anything changes: tool, branch, configuration, account and owner. Installs run before the AWS credentials exist.",
        [
            task(
                "Reject the Terraform path",
                "IAC_TOOL unset or cloudformation passes; terraform fails with 'not supported by this workflow (spec 010)', any other value fails too. No credential exists yet.",
                "Reject the Terraform path",
            ),
            task("Check out the code", "actions/checkout of the commit.", "Checkout Repository"),
            task(
                "Install Python script deps",
                "Python 3.14 and scripts/requirements-dev.txt (boto3) for the certificate runner.",
                ["Setup Python", "Install script dependencies"],
            ),
            task(
                "Run the front checks",
                FRONT.format(
                    extra="", checks="; no bucket check: the certificate stack is never packaged"
                )
                + " Also records the credential issue time that bounds the wait.",
                "Front checks",
            ),
            task(
                "Run the owner guard",
                "iac_owner_guard.py check: exit 0 free or owned by CloudFormation; 2 owned by Terraform; 3 both; 4 not determined. Read-only.",
                "Owner guard",
            ),
        ],
    ),
    "c_cert": stage(
        "certificate.yml",
        "certificate",
        "Certificate and contract",
        CM,
        "scripts/cert_stack.py run: the us-east-1 certificate stack, its validation record as the validation kind of the DNS contract, and the wait for ACM. A first run ends red on purpose: the DNS repository applies the record, then the workflow runs again.",
        [
            task(
                "Create or update cert stack",
                "Stack missing: change set CREATE; settled: change set UPDATE; in progress: resume without a change set; ROLLBACK_COMPLETE: dev deletes and recreates, prod stops. The certificate guard (cfn_guard.py) refuses a removal or replacement of the certificate and deletes that change set.",
                CERT,
            ),
            task(
                "Publish the validation record",
                "Reads the validation CNAME from ACM and publishes it, before any wait, as the validation kind of the DNS contract (contract_publisher.py, SSM in us-east-2, webpage sub-path only). The summary shows the contract table and hash. No DNS record is written here.",
                CERT,
            ),
            task(
                "Wait for DNS, then for ACM",
                "Record not in public DNS yet: waits 2 minutes and ends red (apply the DNS repository, then run again). Record present: polls ACM until ISSUED or the deadline (credential issue time plus one hour minus 5 minutes, capped by CERT_WAIT_MINUTES, default 45).",
                CERT,
            ),
            task(
                "Harden prod",
                "Green in prod only: termination protection and the certificate stack policy.",
                CERT,
                "prod and the certificate is ISSUED",
            ),
            task(
                "Upload the contract document",
                "Artifact dns-contract-validation-<env> (names and targets of public records only), kept 7 days; nothing to upload is not an error.",
                "Upload the contract document",
                "not cancelled (also after a red step)",
                always=True,
            ),
        ],
    ),
    # ------------------------------------------------------------------ deploy.yml (one job, three parts)
    "d_guard": stage(
        "deploy.yml",
        "deploy",
        "Guards and AWS login",
        DM,
        "Every check that can fail before anything changes: tool, mode, build inputs, branch, configuration, account and owner. Installs run before the AWS credentials exist.",
        [
            task(
                "Reject the Terraform path",
                "IAC_TOOL unset or cloudformation passes; terraform fails with 'not supported by this workflow (spec 010)', any other value fails too. No credential exists yet.",
                "Reject the Terraform path",
            ),
            task(
                "Check out the code",
                "actions/checkout of the commit.",
                "Checkout Repository",
            ),
            task(
                "Check the mode",
                "deploy (default), review-only, evidence or check-nested-policy; the last three exist for dev only.",
                "Validate the mode",
            ),
            task(
                "Check the build inputs",
                "prod refuses WS_BASE_URL, EVENTS_* and GRAPHQL_URL and an AI address with .dev.; an AI address, when set, must be https without spaces. Names only, never values.",
                "Validate build inputs",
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
                NOCHECK,
            ),
            task(
                "Run the front checks",
                FRONT.format(
                    extra="; prod also WAF_WEB_ACL_ARN",
                    checks=", the SAM artifacts bucket named by SSM is the account add-on bucket and, in prod, the web ACL is a CloudFront web ACL of the account",
                ),
                "Front checks",
            ),
            task(
                "Run the owner guard",
                "iac_owner_guard.py check: exit 0 free or owned by CloudFormation; 2 owned by Terraform; 3 both; 4 not determined. Read-only.",
                "Owner guard",
            ),
        ],
    ),
    "d_iac": stage(
        "deploy.yml",
        "deploy",
        "Root and nested stacks",
        DM,
        "scripts/cfn_deploy.py deploy, one step in this order: certificate check, packaging, one root change set with the nested change sets, guard, execute, prod hardening, alias contract; then the contract document is uploaded. Mode check-nested-policy (dev) runs only the nested stack policy check instead.",
        [
            task(
                "Check certificate, root, pool",
                "SUPPORT_EMAIL (and in prod WAF_WEB_ACL_ARN) must be set. The CertificateArn output of the us-east-1 certificate stack must name an ISSUED certificate for the web domain; otherwise stop and run the Certificate workflow first. Mode evidence uses a placeholder ARN of the right shape instead. Then the root stack status (ROLLBACK_COMPLETE is deleted and recreated only with --recover-rollback, dev deploy mode); prod adds a read-only drift report; a user pool with the environment's name that is not the root stack's pool stops the run.",
                CFD,
                NOCHECK,
            ),
            task(
                "Package with SAM",
                "cfn_package.py: sam build and sam package of templates/root.yaml; the nested templates and the BFF code go to the account add-on artifacts bucket named by SSM.",
                CFD,
                NOCHECK,
            ),
            task(
                "Create the nested change set",
                "One CreateChangeSet on the root stack with IncludeNestedStacks (auth, auth-bff, frontend), then an integrity check of every nested template.",
                CFD,
                NOCHECK,
            ),
            task(
                "Guard the change sets",
                "cfn_guard.py refuses any replacement or removal in the root and nested change sets; a refused change set is deleted, and so is the empty root a first create leaves. Modes review-only and evidence stop here (evidence prints the OD10-1 evidence).",
                CFD,
                NOCHECK,
            ),
            task(
                "Execute the root change set",
                "Executes the root change set and waits for the root stack; a change set without changes is left alone.",
                CFD,
                DEPLOY,
            ),
            task(
                "Harden prod",
                "Termination protection, the root stack policy and the nested stack policies, each read back; a refused nested policy is only a warning.",
                CFD,
                "prod, mode deploy",
            ),
            task(
                "Publish the alias contract",
                "The deployed CodeSha256 must equal the uploaded zip; then the A and AAAA alias records of the web domain are published as the alias kind of the DNS contract (SSM, us-east-2) from DistributionDomainName, with the table, the hash and 'contract changed, apply the DNS repository' in the job summary. The DNS repository applies them; this repository writes no DNS record.",
                CFD,
                DEPLOY,
            ),
            task(
                "Check nested stack policies",
                "cfn_deploy.py check-nested-policy (dev only, root stack must be deployed): for each nested stack sets the prod nested stack policy with the deploy role, reads it back and restores allow-all (only after a successful set); a refusal or an empty read-back is a warning (AD-P1), any other error fails. The job summary always gets the outcome per nested stack.",
                ["Check the nested stack policies", "Nested policy summary"],
                "mode is check-nested-policy (summary also after a red step)",
            ),
            task(
                "Upload the contract document",
                "Artifact dns-contract-alias-<env> (names and targets of public records only), kept 7 days; nothing to upload is not an error.",
                "Upload the contract document",
                "not cancelled (also after a red step), mode is not check-nested-policy",
                always=True,
            ),
        ],
    ),
    "d_web": stage(
        "deploy.yml",
        "deploy",
        "Hand-off, publish, smoke",
        DM,
        "Hands the Cognito identifiers to the owner, builds the page with the environment values, uploads it behind CloudFront and checks the page and the login function from outside. Every step needs mode deploy.",
        [
            task(
                "Publish Cognito hand-off",
                "Writes the user pool ID and both app client IDs to the job summary, for the owner to copy into the backend repositories. Identifiers, not secrets.",
                "Hand-off values for the backends",
                DEPLOY,
            ),
            task("Install Flutter", "Pinned Flutter SDK with its cache.", "Setup Flutter", DEPLOY),
            task(
                "Build the web app",
                "flutter build web with the optional API_BASE_URL and AI_API_BASE_URL (https only); dev also passes WS_BASE_URL, EVENTS_* and GRAPHQL_URL; prod fails if any dev-only value is set.",
                "Build Flutter Web",
                DEPLOY,
            ),
            task(
                "Upload, invalidate cache",
                "Reads bucket, distribution and URL from the root stack outputs, runs aws s3 sync --delete and a /* CloudFront invalidation.",
                "Publish web page",
                DEPLOY,
            ),
            task(
                "Smoke test the page",
                "curl with retries for DNS and the invalidation; the page title must be Over-Engineered Calculator.",
                "Smoke test",
                DEPLOY,
            ),
            task(
                "Smoke test the BFF",
                "POST /auth/refresh without a cookie must answer 401 JSON (up to 10 attempts, 15 s apart).",
                "Smoke test BFF",
                DEPLOY,
            ),
        ],
    ),
    # ------------------------------------------------------------------ destroy-dev.yml (one job, three parts)
    "x_check": stage(
        "destroy-dev.yml",
        "destroy",
        "Checks and AWS login",
        XM,
        "Refuses the run unless the tool is CloudFormation, it comes from develop and, for mode destroy, the repository name was typed.",
        [
            task(
                "Reject the Terraform path",
                "IAC_TOOL unset or cloudformation passes; terraform fails with 'not supported by this workflow (spec 010)', any other value fails too.",
                "Reject the Terraform path",
            ),
            task("Check out the code", "actions/checkout.", "Checkout Repository"),
            task(
                "Check branch and confirm",
                "Only refs/heads/develop; mode destroy needs confirm equal to the repository name.",
                "Validate the request",
            ),
            task(
                "Install Python script deps",
                "Python 3.14 and scripts/requirements-dev.txt.",
                ["Setup Python", "Install script dependencies"],
            ),
            task(
                "Run the front checks",
                FRONT.format(extra="", checks="; no bucket check: nothing is packaged"),
                "Front checks",
            ),
        ],
    ),
    "x_owner": stage(
        "destroy-dev.yml",
        "destroy",
        "Find the owning tool",
        XM,
        "Reads who owns dev. Only CloudFormation (or nobody) is accepted. Read-only so far.",
        [
            task(
                "Detect the owning tool",
                "iac_owner_guard.py detect prints owner=terraform|cloudformation|none. Terraform (exit 5: destroy it by hand with Terragrunt), both (exit 3) or unknown (exit 4) stop the job.",
                "Detect the owning tool",
            ),
            task(
                "Say nothing to destroy",
                "Notice only: no tool owns stacks in dev; the contract and secret cleanup and the leftover check still run in mode destroy.",
                "Nothing to destroy",
                "owner is none",
            ),
        ],
    ),
    "x_run": stage(
        "destroy-dev.yml",
        "destroy",
        "Destroy and verify",
        XM,
        "scripts/cfn_deploy.py destroy, one step: plan only lists; destroy deletes the root stack (nested stacks included), then the certificate stack, then the DNS contract of this repository. Then the leftover check.",
        [
            task(
                "Plan: list what would go",
                "Lists the root stack, its nested stacks, the certificate stack, the Cognito user count and the DNS contract parameter names in the job summary. Changes nothing.",
                CFX,
                "mode is plan",
            ),
            task(
                "Empty bucket, delete root",
                "Empties the web bucket (all versions), then deletes the root stack, which deletes auth, auth-bff and frontend with it. All dev users go with the pool.",
                CFX,
                "mode is destroy",
            ),
            task(
                "Delete the certificate stack",
                "Then the us-east-1 certificate stack, with its alert topic and expiry alarms.",
                CFX,
                "mode is destroy",
            ),
            task(
                "Force-delete pending secret",
                "A client secret left pending deletion is deleted for good, because a pending secret keeps its name.",
                CFX,
                "mode is destroy",
            ),
            task(
                "Delete the DNS contract",
                "Last: contract_publisher.py delete-all removes the webpage sub-path of the DNS contract (dev), never the parameters of other producers. The DNS repository then removes the records. The packaging bucket is not touched.",
                CFX,
                "mode is destroy",
            ),
            task(
                "Verify nothing is left",
                "post_destroy_check.py --strict-secrets: tagged resources, untagged kinds, the stacks (root, nested, certificate) and the contract sub-path; 4 retries 60 s apart; exit 1 when something of the repository is left.",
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
    # ------------------------------------------------------------------ security-scan.yml (four parallel jobs; Snyk after pip-audit)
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
                "Install Python and generator",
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
            task(
                "Report that Snyk is skipped",
                "A notice in the log and the job summary: Snyk is skipped until the repository variable SKIP_SNYK is set to 'false'.",
                "Report that Snyk is skipped",
                "SKIP_SNYK is not 'false'",
            ),
        ],
    ),
    "ss_snyk": stage(
        "security-scan.yml",
        "snyk",
        "Snyk Open Source",
        "ubuntu-latest, 45 min, Python 3.14; needs pip-audit; opt-in: runs only when the repository variable SKIP_SNYK is 'false' (unset means skipped)",
        "Snyk Open Source test of every manifest, only after pip-audit passes, so a failing audit spends no Snyk test. Without the secret SNYK_TOKEN it only warns.",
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
        "role": "Quality gates: Flutter page, auth BFF, IaC format and standards (no Route 53, no identifiers, actionlint), Terraform validated offline, the CloudFormation templates and the deploy scripts. It never touches AWS.",
        "triggers": [
            "pull request to develop or main",
            "called by deploy-dev.yml and deploy-prod.yml",
        ],
    },
    "certificate-dev.yml": {
        "role": "Entry point of the dev certificate: requests (or finds) the CloudFront certificate and publishes its validation record. Run it, apply the DNS repository, run it again until green, then run Deploy DEV.",
        "triggers": ["manual (no inputs), from develop; skipped when RUN_CI_ON_GITHUB is 'false'"],
    },
    "certificate-prod.yml": {
        "role": "Entry point of the prod certificate, same sequence as dev: run, apply the DNS repository, run again until green, then run Deploy PROD.",
        "triggers": ["manual (no inputs), from main; skipped when RUN_CI_ON_GITHUB is 'false'"],
    },
    "certificate.yml": {
        "role": "The reusable certificate run for dev and prod (one job): CloudFormation only (IAC_TOOL=terraform fails in the first step), the us-east-1 certificate stack, the validation kind of the DNS contract and the wait for ACM.",
        "triggers": ["called by certificate-dev.yml and certificate-prod.yml (input environment)"],
    },
    "deploy-dev.yml": {
        "role": "Entry point of dev: runs CI, then the deployment of dev. Both jobs run on a manual run, or on a push only when the repository variable DEPLOY_ON_PUSH is 'true' (false today): otherwise a push runs no job at all, not even CI.",
        "triggers": [
            "push to develop (no job while DEPLOY_ON_PUSH is not 'true')",
            "manual, input mode = deploy (default), review-only, evidence or check-nested-policy: always runs CI, then the deployment",
        ],
    },
    "deploy-prod.yml": {
        "role": "Entry point of prod: runs CI, then the deployment of prod. Both jobs run on a manual run, or on a push only when the repository variable DEPLOY_ON_PUSH is 'true' (false today): otherwise a push runs no job at all, not even CI.",
        "triggers": [
            "push to main (no job while DEPLOY_ON_PUSH is not 'true')",
            "manual (no inputs; always runs CI, then deploys; the branch check accepts only main)",
        ],
    },
    "deploy.yml": {
        "role": "The reusable deployment for dev and prod (one job): CloudFormation only (IAC_TOOL=terraform fails in the first step), one root stack with nested stacks, the alias kind of the DNS contract, then build, publish and smoke tests.",
        "triggers": [
            "called by deploy-dev.yml and deploy-prod.yml (inputs environment and mode), on a manual run or a push with DEPLOY_ON_PUSH = 'true'"
        ],
    },
    "custom-rules-scan.yml": {
        "role": "Organization custom Checkov rules on the infrastructure code, run with the tool of the private repository nubesegura-checkov-custom-rules at a pinned commit (v1.2.1); the shared workflow of that repository cannot be called from this public repository. A separate workflow: no deployment waits for it; it blocks a merge only if it is made a required status check of the branch.",
        "triggers": [
            "pull request to develop or main, only when templates, modules, environments, parameters, workflows or actions change (a newer run of the same pull request cancels the older)",
            "push to develop or main, same paths",
        ],
    },
    "security-scan.yml": {
        "role": "Security scan of the dependencies and the history: template drift, pip-audit, Snyk Open Source (opt-in through SKIP_SNYK, after pip-audit), gitleaks and the Dependabot coverage check. Generated from the shared template; separate from CI and the deploys, nothing waits for it.",
        "triggers": [
            "pull request to develop or main",
            "push to develop or main",
            "weekly schedule (Monday 06:00 UTC, runs from the default branch)",
            "manual",
        ],
    },
    "destroy-dev.yml": {
        "role": "Manual teardown of dev with CloudFormation only: plan by default, typed confirmation to destroy; the root stack, then the certificate stack, then the DNS contract of this repository. prod has no destroy workflow.",
        "triggers": ["manual (inputs mode = plan|destroy, confirm), from develop only"],
    },
}
