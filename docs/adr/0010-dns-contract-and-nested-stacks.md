# ADR 0010: DNS contract, nested stacks and a conditional prod user pool

- Status: Accepted (owner approval 2026-12-08, spec 010). Implemented and deployed in dev (2026-12-12) and prod (2026-12-15).

## Context

DNS records for the web page (certificate validation, `A` and `AAAA` aliases) used to be created by this repository in a Route 53 zone of the same account, which tied every deploy to a zone ID. DNS is now managed centrally by a separate repository. The four independent stacks of spec 006 also needed a single change set that the guard can inspect, and the prod user pool needed protection against deletion that dev does not need.

## Decision

- **DNS out of this repository.** The templates contain no Route 53 resource and no workflow needs a zone ID; CI refuses any such resource (`scripts/ci/no_route53.sh`). The repository publishes a DNS contract in SSM Parameter Store (us-east-2, schema version 2, producer `webpage`): the validation record, the two alias records and manifests with a hash per kind, in canonical JSON. The DNS repository reads it and applies the records. Details: [dns-contract.md](../dns-contract.md).
- **Two stacks per environment.** A root stack in us-east-2 packaged with SAM nests `auth`, `auth-bff` and `frontend`; the certificate stack stays separate in us-east-1 because CloudFront certificates and the ACM expiry metric live there. The certificate has its own Certificate workflow: it publishes the validation record and waits until the certificate is issued, so a first run ends red on purpose and is repeated after the DNS repository applies the record. Create-only values between nested stacks are rebuilt from the naming parameters instead of being read from sibling outputs.
- **One guarded change set.** The change-set guard follows the nested change sets of the root change set and refuses any removal, replacement, import or unknown change. The certificate stack has its own guard mode.
- **Conditional user pool.** The template has two conditional pool resources: a non-prod pool with `Delete` and a prod pool with `Retain`, plus deletion protection in prod.
- **Prod protection.** Termination protection and four stack policies (root, nested auth, nested frontend, certificate) deny replacement or deletion of the stateful resources; the first three are set and read back by the prod deploy, the certificate one by the prod Certificate workflow.
- **CloudFormation only in the workflows.** The Terraform code is kept and validated offline; moving prod from Terraform (B003) was dropped because prod was created directly with CloudFormation ([ADR 0008](0008-dual-iac-terraform-and-cloudformation.md)).
- **Account baseline reused.** The BFF role carries the account baseline permissions boundary, the packaging bucket is the shared artifacts bucket read from SSM, and prod uses the shared web ACL passed as `WAF_WEB_ACL_ARN` (validated for scope and account).

## Consequences

- A deploy needs a prior Certificate run and a DNS apply; the DNS repository must read the contract before the page answers on its domain.
- Layout changes of the nested stacks are refused by the guard when they replace or remove resources; they need a manual change set with the owner's authorization.
- Stacks of the old four-stack layout must not exist in an account; a front check stops the deploy if they do.
- A parity test between the Terraform code and the CloudFormation templates was deferred (backlog); the Terraform side remains offline-validated only.
