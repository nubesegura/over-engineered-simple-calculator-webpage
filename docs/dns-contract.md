# DNS contract of the webpage (producer `webpage`, schema version 2)

> **Status:** final for schema version 2. It matches the publisher code (`scripts/dns_contract.py`, `scripts/contract_publisher.py`) and the contract published by the dev and prod deployments of spec 010 ([ADR 0010](adr/0010-dns-contract-and-nested-stacks.md)).

This repository creates no DNS record and calls no DNS service. Everything the DNS needs from the webpage is published as SSM parameters of its own account, and the DNS repository reads them and applies the records. This page describes what is published, when, and what a reader must check.

## Where the contract lives

SSM Parameter Store, Region `us-east-2` (also when the publisher runs from the `us-east-1` certificate workflow), type `String`, tier `Standard`, one value per parameter, each under 4096 bytes:

```
/oecalc/<env>/dns-contract/webpage/records/<record id>
/oecalc/<env>/dns-contract/webpage/manifests/<kind>
```

- `<env>` is `dev` or `prod`.
- Records: `validation-web` (kind `validation`), `alias-web-a` and `alias-web-aaaa` (kind `alias`).
- Manifests: `validation` and `alias`, one per kind.
- The publisher writes and deletes only names that match this layout. It never touches the parameters of other producers (for example `/oecalc/<env>/dns-contract/records/...` of the shared-resources repository).

## Difference from schema version 1

Version 1 is the shared-resources producer (API, WebSocket and AI hosts). Version 2, used here, differs in four points:

1. Record type `AAAA` exists next to `A` (kind `alias`).
2. The alias name is the apex, the web domain itself.
3. The alias zone is the fixed CloudFront alias zone (not a regional API zone).
4. Routing is `simple` only: no weights, no set identifiers.

The canonical form is identical to version 1: JSON with sorted keys, compact separators and ASCII output. The `sha256` of a kind is the SHA-256 of the canonical JSON of that kind's records, listed in `id` order.

## Fields

### Record of kind `validation`

| Field | Value |
|---|---|
| `id` | `validation-web` |
| `kind` | `validation` |
| `name` | `_<32 hex>.<web domain>`, lowercase, no trailing dot |
| `type` | `CNAME` |
| `value` | `_<token>.<label>.acm-validations.aws`, no trailing dot |
| `ttl` | `300` |
| `validates` | the web domain |
| `permanent` | `true` |

### Record of kind `alias`

An `alias` record is an alias `A` or `AAAA` record of the DNS provider (not a CNAME): `dns_name` is its target and `hosted_zone_id` is the hosted zone of that target.

| Field | Value |
|---|---|
| `id` | `alias-web-a` or `alias-web-aaaa` |
| `kind` | `alias` |
| `name` | the web domain (apex) |
| `type` | `A` or `AAAA` |
| `alias.dns_name` | `d<id>.cloudfront.net`, lowercase, no trailing dot |
| `alias.hosted_zone_id` | `Z2FDTNDATAQYW2`, the fixed hosted zone ID of every CloudFront alias target (the same for every distribution) |
| `alias.evaluate_target_health` | `false` |
| `routing` | `simple` |

Alias records carry no `ttl`.

### Manifest

| Field | Value |
|---|---|
| `schema_version` | `2` |
| `producer` | `webpage` |
| `environment` | `dev` or `prod` |
| `web_domain` | the web domain of the environment, equal to the `DomainName` of its parameter file |
| `kind` | `validation` or `alias` |
| `record_ids` | the ids of the kind, sorted |
| `sha256` | digest of the canonical JSON of the kind's records |

## Example with placeholders

```json
{"id":"validation-web","kind":"validation","name":"_<token>.example.test","type":"CNAME","value":"_<token>.<label>.acm-validations.aws","ttl":300,"validates":"example.test","permanent":true}
{"id":"alias-web-a","kind":"alias","name":"example.test","type":"A","alias":{"dns_name":"d<id>.cloudfront.net","hosted_zone_id":"Z2FDTNDATAQYW2","evaluate_target_health":false},"routing":"simple"}
{"schema_version":2,"producer":"webpage","environment":"dev","web_domain":"example.test","kind":"alias","record_ids":["alias-web-a","alias-web-aaaa"],"sha256":"<64 hex>"}
```

## Sequence (two phases)

1. The certificate workflow creates the certificate request and publishes the `validation` kind (record and manifest) before it waits.
2. The DNS repository applies the validation record. The certificate workflow is run again and ends green when the certificate is issued.
3. The deploy workflow builds the root stack with the issued certificate and, after the stack completes, publishes the `alias` kind from the `DistributionDomainName` output.
4. The DNS repository applies the alias records.

Each publish writes only the records that changed, deletes stale ids of its own kind and writes the manifest last. When a manifest hash changes, the job summary says "contract changed, apply the DNS repository". A failure in any SSM call fails the run and nothing more is written.

## What a reader must enforce

- **Pinned web domain.** The reader holds the expected web domain of each environment and rejects a manifest or record whose `web_domain`, `name` or `validates` differs.
- **Names.** The only names accepted are the apex (`<web domain>`) and `_<token>.<web domain>` with a 32-hex token.
- **Alias records.** `A` and `AAAA` aliases only, only to the CloudFront alias zone `Z2FDTNDATAQYW2`, and only with a `*.cloudfront.net` target.
- **Validation records.** `CNAME` values only under `*.acm-validations.aws`.
- **Violation.** Any violation rejects the whole producer set: nothing of this producer is applied.
- **Permanent validation record (rule M5).** Once applied, the validation record never changes name or value without a manual approval in the DNS repository, and any attempted change raises an alert (job failure plus notification). Without this rule, a principal with write access to the contract could publish the validation record of another account and obtain a certificate for the web domain, which would make taking over the alias feasible.

## What the publisher refuses

Before any write, the builder checks the names, the record values, the alias zone, the CloudFront target pattern and the web domain against the parameter file, and refuses (naming the field): the account id of the verified caller, any `arn:`, any `@`, and any run of 12 digits in fields that are not random identifiers (ACM tokens, CloudFront ids and digests are exempt from the last check only). The published values contain no account id, ARN, email address or secret.
