#!/usr/bin/env bash
# No Route 53: only the DNS repository changes DNS (spec 010, requirement 2). IAM is not checked here
# (this repository creates the BFF role). Run from the repository root; no network, no AWS.
#
# Broad pattern (any text file, binaries skipped): templates, modules, environments, .github/workflows and
# .github/actions, so ci.yml and the other workflows are scanned too. Narrow pattern (API calls, template
# types, quoted service names, IAM-style actions, the old zone variable): scripts and src/auth_bff. The
# scripts contract field `hosted_zone_id` (CloudFront alias target zone) matches neither pattern.
# Exclusions, scripts only: scripts/tests/ and fixtures (they hold the patterns and the negative test),
# scripts/diagrams/ (labels and icons only) and the exact file scripts/ci/no_route53.sh (it holds the
# patterns). The only other allowed line is the CI call to this script, matched whole (the line may hold
# nothing else).
# Limits of a line grep: a call split over several lines, or a service name built in a variable, can pass.
# Exit code 2 (a missing area or any grep error) fails the step: it cannot pass by searching nothing, so
# removing an area such as .github/actions requires editing this script.
set -euo pipefail

broad='AWS::Route53|aws_route53|route53|ROUTE53_ZONE_ID|HostedZoneId'
narrow='AWS::Route53|aws_route53|aws( +[^ ]+)* +route53|route53:|ChangeResourceRecordSets|['"'"'"]route53(domains)?['"'"'"]|Route53(Domains)?Client|ROUTE53_ZONE_ID'
common=(-rniEI --exclude-dir=.terraform --exclude-dir=__pycache__ --exclude-dir=.pytest_cache)
broad_areas=(templates modules environments .github/workflows .github/actions)
narrow_areas=(scripts src/auth_bff)
all_areas=("${broad_areas[@]}" "${narrow_areas[@]}")

# Output lines look like `file:line:text`. Allowed lines, anchored: anything in the exact file of this
# script, and the CI call to it (`run: bash scripts/ci/no_route53.sh`) with nothing else on the line.
allow='^scripts/ci/no_route53\.sh:[0-9]+:|:[0-9]+:[[:space:]]*(run:[[:space:]]*)?bash scripts/ci/no_route53\.sh[[:space:]]*$'

# hits <pattern> <grep options and paths...>: print the matching lines and return 1 when there are any,
# 0 when clean; a grep error (exit code 2) ends the scan with 2.
hits() {
  local pattern=$1 out rc=0
  shift
  out=$(grep "${common[@]}" -e "$pattern" "$@" 2>&1) || rc=$?
  if [ "$rc" -gt 1 ]; then echo "$out"; exit 2; fi
  out=$(printf '%s\n' "$out" | grep -vE -e '^$' -e "$allow" || true)
  if [ -n "$out" ]; then echo "$out"; return 1; fi
  return 0
}

scan() { # exit 1 when a reference is found, 0 when clean, 2 on a grep error such as a missing path
  local found=0
  hits "$broad" "${broad_areas[@]}" || found=1
  hits "$narrow" --exclude-dir=tests --exclude-dir=fixtures --exclude-dir=diagrams "${narrow_areas[@]}" || found=1
  exit "$found"
}

# expect_exit <wanted> <label>: run the scan in the current directory and require that exit code.
expect_exit() {
  local wanted=$1 label=$2 rc=0
  (scan >/dev/null 2>&1) || rc=$?
  if [ "$rc" -ne "$wanted" ]; then
    echo "::error::Negative test failed for $label (exit code $rc, wanted $wanted)"
    exit 1
  fi
}

negative_test() {
  local probe case_dir area planted content
  probe=$(mktemp -d)
  # planted file -> content; each must be caught (exit 1) alone in an otherwise empty copy
  local -a plants=(
    'templates/x.yaml|Type: AWS::Route53::RecordSet'
    'templates/x.json|{"Type": "AWS::Route53::RecordSet"}'
    'templates/x.tftpl|resource "aws_route53_record" "x" {}'
    'modules/x.tf|resource "aws_route53_record" "x" {}'
    'environments/x.hcl|# ROUTE53_ZONE_ID'
    '.github/workflows/x.yml|run: aws route53 change-resource-record-sets --hosted-zone-id z'
    '.github/actions/x.yml|run: aws --region us-east-1 route53 list-hosted-zones'
    'scripts/x.py|import boto3; boto3.client(service_name="route53")'
    'scripts/x.sh|aws --profile p route53 change-resource-record-sets'
    'scripts/x.txt|"Action": "route53:ChangeResourceRecordSets"'
    'scripts/x.py2|boto3.resource("route53")'
    'scripts/x.mjs|const c = new Route53Client({})'
    '.github/workflows/x2.yml|run: bash scripts/ci/no_route53.sh; aws route53 list-hosted-zones'
    '.github/workflows/x3.yml|run: aws route53 list-hosted-zones # bash scripts/ci/no_route53.sh'
    'scripts/x4.sh|aws route53 list-hosted-zones # scripts/ci/no_route53.sh'
    'scripts/sub/no_route53.sh|aws route53 list-hosted-zones'
    'scripts/ci/other.sh|aws route53 list-hosted-zones'
    'src/auth_bff/x.py|boto3.client("route53")'
  )
  for entry in "${plants[@]}"; do
    planted=${entry%%|*}
    content=${entry#*|}
    case_dir="$probe/case"
    rm -rf "$case_dir"
    for area in "${all_areas[@]}"; do mkdir -p "$case_dir/$area"; done
    mkdir -p "$(dirname "$case_dir/$planted")"
    printf '%s\n' "$content" > "$case_dir/$planted"
    (cd "$case_dir" && expect_exit 1 "$planted")
  done
  # excluded paths and the contract field must stay clean (exit 0)
  rm -rf "$probe/case"
  for area in "${all_areas[@]}"; do mkdir -p "$probe/case/$area"; done
  mkdir -p "$probe/case/scripts/tests/fixtures" "$probe/case/scripts/diagrams"
  printf 'client("route53")\n' > "$probe/case/scripts/tests/x.py"
  printf 'aws route53 list-hosted-zones\n' > "$probe/case/scripts/tests/fixtures/x.sh"
  printf 'label = "Route53"\n' > "$probe/case/scripts/diagrams/x.py"
  printf '"hosted_zone_id": ZONE\n' > "$probe/case/scripts/dns_contract.py"
  (cd "$probe/case" && expect_exit 0 "excluded paths")
  # an empty directory has no area at all: the scan must fail with exit code 2
  rm -rf "$probe/case"
  mkdir -p "$probe/case"
  (cd "$probe/case" && expect_exit 2 "missing paths")
  rm -rf "$probe"
}

negative_test
rc=0
(scan) || rc=$?
if [ "$rc" -eq 2 ]; then
  echo "::error::The Route 53 scan failed (missing path or grep error)"
  exit 1
elif [ "$rc" -ne 0 ]; then
  echo "::error::Route 53 reference found (see the lines above)"
  exit 1
fi
echo "No Route 53 reference in ${all_areas[*]}"
