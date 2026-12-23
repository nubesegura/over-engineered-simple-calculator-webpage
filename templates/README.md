# CloudFormation and SAM templates of the infrastructure

The webpage infrastructure is deployed with **CloudFormation/SAM** (the templates in this folder, driven by
`scripts/cfn_deploy.py` and `scripts/cert_stack.py`). The **Terraform** code (Terragrunt units under `environments/`,
modules under `modules/`) describes the same resources with the same names and tags and is only validated offline in
CI; the workflows no longer deploy with it (spec 010, [ADR 0008](../docs/adr/0008-dual-iac-terraform-and-cloudformation.md)).
Only one tool may own an environment at a time (owner guard). The GitHub variable `IAC_TOOL` must be
`cloudformation` (the default when unset); `terraform` and any other value fail the workflow in its first step.

## Layout

```
templates/stacks.json                    stacks per environment (root and cert), region, SAM flag, legacy stacks, SSM parameter names (read by the scripts)
templates/root.yaml                      root stack, us-east-2: nests auth, auth-bff and frontend; holds no other resource
templates/auth.yaml                      nested: Cognito user pool (two conditional pools), confidential and public app clients, client secret in Secrets Manager
templates/auth-bff.yaml                  nested, SAM: BFF function, function URL, role (with the baseline permissions boundary), log group, alert topic, alarms
templates/frontend.yaml                  nested: web bucket, OACs, headers policy, distribution, invoke permissions (no DNS records)
templates/cert.yaml                      certificate stack, us-east-1: ACM certificate, web alert topic, two expiry alarms
templates/stack-policy-root-prod.json    prod stack policy of the root stack
templates/stack-policy-auth-prod.json    prod stack policy of the nested auth stack
templates/stack-policy-frontend-prod.json  prod stack policy of the nested frontend stack
templates/stack-policy-cert-prod.json    prod stack policy of the certificate stack
parameters/<env>-us-east-2.json          environment values (Parameters) and the five mandatory tags (Tags); dev and prod
samconfig.toml                           SAM build and package settings, one [dev] and one [prod] section
src/auth_bff/Makefile                    sam build target: handler.py and the auth_bff package at the zip root
```

Templates are environment-agnostic: no environment name, account ID or secret inside. Each prod-only
setting has its own parameter (`UserPoolDeletionProtection`, `LogRetentionDays`, `TracingMode`,
`PriceClass`, `WebAclArn`) and a `Rules` block in the root and in the children refuses prod stacks that break the
prod invariants (`ACTIVE`, `Active`, `365`, a web ACL ARN). `DeletionPolicy: Delete` is explicit on the
stateful resources and the nested stacks; prod is protected by user pool deletion protection (the prod pool has `Retain`), termination
protection and the stack policies.

## Stacks and deploy order

| Stack (dev; prod ends in `-prod`) | Region | Template | Content |
|---|---|---|---|
| `stk-useast1-oecalc-web-cert-dev` | us-east-1 | `cert.yaml`, sent as `TemplateBody` (never packaged) | ACM certificate, web alert topic, certificate expiry alarms |
| `stk-useast2-oecalc-web-dev` (root) | us-east-2 | `root.yaml`, packaged with SAM | nested stacks `AuthStack` (`auth.yaml`), `AuthBffStack` (`auth-bff.yaml`), `FrontendStack` (`frontend.yaml`), created in that order |

Run order of the workflows (the DNS records are applied by the DNS repository from the published contract, see
[`docs/dns-contract.md`](../docs/dns-contract.md)):

1. **Certificate** (`certificate-dev.yml`, `certificate-prod.yml`, both calling `certificate.yml`): creates or updates
   the certificate stack, publishes the validation record as the `validation` contract kind and waits for the
   certificate. A first run ends red on purpose.
2. The DNS repository applies the validation record.
3. **Certificate** again, until it is green (certificate `ISSUED`; prod then gets termination protection and the stack policy).
4. **Deploy** (`deploy-dev.yml`, `deploy-prod.yml`, both calling `deploy.yml`): front checks, then the root stack
   change set (which includes the nested change sets), contract publication, page build and publish and smoke tests.
   The deploy stops if the certificate is missing or not `ISSUED`.
5. The DNS repository applies the alias records published by the deploy.

Value flow: the certificate ARN comes from the certificate stack (checked by the deploy) and is a root parameter.
Between nested stacks only values that are not create-only properties pass as outputs (`AppClientId`,
`ClientSecretArn`, `BffFunctionUrlHost`); create-only inputs (secret name, BFF function name) are rebuilt in the
consumer from the naming parameters. There is no `Export`/`Fn::ImportValue`. Destroy (dev only) removes the root and
then the certificate stack.

The stacks of the old four-stack layout (`stk-useast2-oecalc-auth-<env>`, `stk-useast1-oecalc-cert-<env>`,
`stk-useast2-oecalc-auth-bff-<env>`, `stk-useast2-oecalc-frontend-<env>`) are listed under `legacyStacks` in
`stacks.json`; a front check stops the deploy if any of them exists.

## Stack policies (prod)

All four files allow `Update:*` on everything and deny `Update:Replace` and `Update:Delete` on:

| File | Stack | Protected logical IDs |
|---|---|---|
| `stack-policy-root-prod.json` | root | `AuthStack`, `AuthBffStack`, `FrontendStack` |
| `stack-policy-auth-prod.json` | nested auth | `UserPoolProd`, `AppClient`, `PublicAppClient`, `AppClientSecret` |
| `stack-policy-frontend-prod.json` | nested frontend | `Distribution`, `WebBucket` |
| `stack-policy-cert-prod.json` | certificate | `Certificate` |

`cfn_deploy.py` sets termination protection on the root and sets the root and nested policies after a prod deploy,
reading each one back; `cert_stack.py` does the same for the certificate stack when it is green.

## Change-set guard

`cfn_deploy.py` executes a change set only if every change, including the changes of every nested change set the
root change set points to, is an `Add` or a `Modify` with `Replacement` explicitly `False`. A removal, import,
dynamic or conditional change, a replacement, an unknown action, a missing nested change set id or a nested change
set below a nested one refuses the whole change set, which is deleted. The allow-list of exceptions is empty
(`scripts/cfn_guard.py`). The certificate stack has its own mode of the guard: no removal or replacement of
`Certificate`, its alert topic or its subscription. `cfn_deploy.py` refuses a root stack in a failed or in-progress state (`UPDATE_ROLLBACK_COMPLETE` is accepted). `cert_stack.py` resumes a certificate stack in `CREATE_IN_PROGRESS` or `UPDATE_IN_PROGRESS`, updates one in `CREATE_FAILED` and refuses other failed states. Only dev recovers a `ROLLBACK_COMPLETE` stack. The certificate stack is created with `OnStackFailure=DO_NOTHING` and updated
with rollback disabled; the root stack uses the default rollback.

## Values that do not live in the parameter files

| Parameter | Source | Templates |
|---|---|---|
| `TagTeamOwner`, `TagProjectName`, `TagAppName`, `TagRepoName` | `Tags` of `parameters/<env>-us-east-2.json` (also applied as stack tags) | root, auth |
| `AlertEmail` (`NoEcho`) | GitHub secret `SUPPORT_EMAIL` | cert, root (auth-bff) |
| `WebAclArn` | GitHub variable `WAF_WEB_ACL_ARN` (prod); the files hold an empty placeholder | root (frontend) |
| `CertificateArn` | output of the certificate stack, read by the deploy | root (frontend) |

## SAM packaging

`sam build --config-env <env>` builds `root.yaml` and the BFF function of the nested `auth-bff.yaml` with the
Makefile in `src/auth_bff` (in source, no dependencies to install: the runtime provides boto3). `sam package`
uploads the nested templates and the function code to the shared artifacts bucket of `nube-segura-account-addons`
under the prefix `over-engineered-simple-calculator-webpage/<env>`. The bucket name contains the account ID, so it
is not in `samconfig.toml`: the deploy script reads it from the SSM parameter `/addons/org/sam-artifacts/bucket-name`,
checks its owner, Region and tags, and passes `--s3-bucket`. A missing parameter or bucket stops the deploy;
`resolve_s3` is never used. After the deploy the function `CodeSha256` must equal the uploaded zip. The function
has no `AutoPublishAlias` and no versions.

## Local checks

```
cfn-lint --regions us-east-2 -- templates/root.yaml templates/auth.yaml templates/auth-bff.yaml templates/frontend.yaml
cfn-lint --regions us-east-1 -- templates/cert.yaml
sam validate --lint --region us-east-2 --template-file templates/auth-bff.yaml
sam build --template-file templates/root.yaml --build-dir <temporary folder>
```

`.github/workflows/ci.yml` (job `cloudformation-lint`) is the reference for the exact commands and the pinned tool
versions. Checkov exceptions of the templates are written in each resource `Metadata` with the reason (accepted
gaps G3, G8, CFD-05, ADR 0002 and design decisions).
