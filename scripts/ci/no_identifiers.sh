#!/usr/bin/env bash
# No account ids, ARNs with accounts or concrete bucket names in versioned files (spec 010, task 4.2).
# Run from the repository root; no network, no AWS.
#
# Checks (all text files of the listed areas, binaries skipped, no extension filter):
#   id12    a 12-digit number not glued to digits or hex letters, in every versioned area: templates,
#           parameters, .github, environments, modules, src, docs, scripts, samconfig.toml, README.md.
#           Hex letters are not a boundary because hashes (lock files, pinned requirements) hold long digit
#           runs; a letter glued to the id (`acct123456789012`) is still caught unless it is a-f.
#   arn     an `arn:<partition>:` value that carries a 12-digit account, or an S3 bucket ARN, in the same
#           areas. The partition is `aws`, `aws-*` or `${AWS::Partition}`. Regular expressions that contain
#           the text `[0-9]{12}` (AllowedPattern) are not values.
#   bucket  a literal `bckt-` bucket name in templates, parameters, .github, environments, modules, src,
#           samconfig.toml. The only allowed lines are the repository's own web bucket name, built from
#           parameters in templates/frontend.yaml and from variables in modules/frontend/s3.tf, and, in the test
#           of that component, the same name with the fake account 000000000000.
#   names   `bckt-addons-`, `-baseline-cfnartifacts-` and the old `tf-state-` pattern in scripts,
#           .github/workflows, .github/actions, environments and templates (test directories included).
# Allowed by VALUE, in any directory (tests included): six fake account ids, as exact 12-digit tokens, also
# inside an ARN: 000000000000, 123456789012, 999999999999, 999988887777, 555555555555, 111122223333 (the
# all-zero one is the placeholder of the throwaway Terraform root and the shared Terragrunt inputs). Any
# other 12-digit id or ARN account fails everywhere. For `names`, the only allowed values are the fake test
# buckets `f"bckt-addons-(sam-artifacts|tfstate)-org-{ACCOUNT}-us-east-2-an"` (a Python f-string assigned to
# a constant; the account is the placeholder `{ACCOUNT}`, never a real id).
# Exclusions: no path is exempt except the exact file scripts/ci/no_identifiers.sh (it holds the patterns).
# Tool directories that are not
# versioned (.terraform, .venv, .dart_tool, node_modules, caches) are never read. Every allowance is an
# anchored match on the `file:line:text` output line, never a substring of the line.
# Limits of a line grep: a value split over lines or built from pieces can pass.
# Exit code 2 (a missing area or any grep error) fails the step: it cannot pass by searching nothing.
set -euo pipefail

dir_areas=(templates parameters .github environments modules src docs scripts)
file_areas=(samconfig.toml README.md)
areas=("${dir_areas[@]}" "${file_areas[@]}")
bucket_areas=(templates parameters .github environments modules src samconfig.toml)
name_areas=(scripts .github/workflows .github/actions environments templates)
frontend_bucket='^templates/frontend\.yaml:[0-9]+:[[:space:]]*BucketName: !Sub "bckt-\$\{RegionCode\}-\$\{Context\}-web-\$\{EnvType\}-\$\{AWS::AccountId\}"$'
terraform_bucket='^modules/frontend/s3\.tf:[0-9]+:[[:space:]]*bucket_name = "bckt-\$\{local\.name_mid\}-web-\$\{var\.env_type\}-\$\{data\.aws_caller_identity\.current\.account_id\}"$'
terraform_bucket_test='^modules/frontend/tests/frontend\.tftest\.hcl:[0-9]+:[[:space:]]*condition[[:space:]]*= module\.bucket\.bucket_name == "bckt-useast2-oecalc-web-(dev|prod)-000000000000"( && !module\.bucket\.effective_settings\.force_destroy)?$'

# hits <allow-regex> <grep arguments...>: print matching lines that are not allowed; return 1 when any
# remain, 0 when clean; a grep error (exit code 2) ends the scan with 2.
hits() {
  local allow=$1 out rc=0
  shift
  out=$(grep -rnI --exclude-dir=.terraform --exclude-dir=__pycache__ --exclude-dir=.pytest_cache \
    --exclude-dir=.venv --exclude-dir=.dart_tool --exclude-dir=node_modules "$@" 2>&1) || rc=$?
  if [ "$rc" -gt 1 ]; then echo "$out"; exit 2; fi
  out=$(printf '%s\n' "$out" | grep -vE -e '^$' -e "$allow" || true)
  if [ -n "$out" ]; then echo "$out"; return 1; fi
  return 0
}

scan() { # exit 1 when a reference is found, 0 when clean, 2 on a grep error such as a missing path
  local found=0 own='^scripts/ci/no_identifiers\.sh:[0-9]+:'
  local fake_ids='000000000000|123456789012|999999999999|999988887777|555555555555|111122223333'
  local fake_buckets='^[^:]+:[0-9]+:[A-Z_]+ = f"bckt-addons-(sam-artifacts|tfstate)-org-\{ACCOUNT\}-us-east-2-an"$'
  hits "$own|:($fake_ids)\$" -oiP -e '(?<![0-9a-f])[0-9]{12}(?![0-9a-f])' "${areas[@]}" || found=1
  hits "$own|:($fake_ids):\$" -oiE -e 'arn:(aws[a-z-]*|\$\{AWS::Partition\}):[a-z0-9-]*:[a-z0-9-]*:[0-9]{12}:' \
    -e 'arn:(aws[a-z-]*|\$\{AWS::Partition\}):s3:::[a-z0-9]' "${areas[@]}" || found=1
  hits "$frontend_bucket|$terraform_bucket|$terraform_bucket_test" -iF -e 'bckt-' "${bucket_areas[@]}" || found=1
  hits "$own|$fake_buckets" -iE -e 'bckt-addons-|-baseline-cfnartifacts-|tf-state-' "${name_areas[@]}" || found=1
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

make_case() { # make_case <dir>: an empty copy with every area present
  local dir=$1 area
  rm -rf "$dir"
  for area in "${dir_areas[@]}" .github/workflows .github/actions; do mkdir -p "$dir/$area"; done
  for area in "${file_areas[@]}"; do : > "$dir/$area"; done
}

negative_test() {
  local probe entry planted content
  probe=$(mktemp -d)
  # planted file | content; each must be caught (exit 1) alone in an otherwise empty copy
  # shellcheck disable=SC2016 # the plants are literal template lines, nothing to expand
  local -a plants=(
    'templates/x.yaml|Value: 210987654321'
    'parameters/x.json|{"Account": "210987654321"}'
    '.github/workflows/x.yml|run: echo 210987654321'
    '.github/actions/x.yml|run: echo acct-210987654321'
    'templates/x.template|Resource: arn:aws:iam::210987654321:role/x'
    '.github/workflows/y.yml|role: arn:aws-us-gov:sns:us-east-2:210987654321:t'
    'templates/y.yaml|Resource: arn:aws:s3:::my-bucket'
    'templates/z.yaml|BucketName: bckt-us-east-2-thing-dev'
    'environments/x.hcl|bucket = "bckt-us-east-2-thing-dev"'
    'parameters/y.json|{"Bucket": "bckt-use2-thing"}'
    'scripts/x.sh|B=bckt-addons-sam-artifacts-org-x'
    'scripts/x.py|B = "x-baseline-cfnartifacts-y"'
    '.github/workflows/z.yml|run: echo tf-state-thing'
    '.github/actions/z.yml|run: echo bckt-addons-tfstate'
    'environments/y.hcl|bucket = "tf-state-thing"'
    'templates/w.yaml|Name: bckt-addons-x'
    'scripts/sub/no_identifiers.sh|B=bckt-addons-x'
    'scripts/ci/other.sh|B=tf-state-x'
    'templates/g.yaml|Value: acct210987654321'
    'environments/z.hcl|account = "210987654321"'
    'modules/x.tf|role = "arn:aws:iam::210987654321:role/x"'
    'modules/x.tf|bucket = "bckt-use2-x"'
    'modules/frontend/s3.tf|bucket_name = "bckt-${local.name_mid}-web-${var.env_type}-x"'
    'src/x.py|B = "bckt-use2-x"'
    'src/calculator_app/lib/x.dart|const account = "210987654321";'
    'scripts/x.py|ACCOUNT = "210987654321"'
    'scripts/ci/other.sh|ACCOUNT=210987654321'
    'samconfig.toml|account = "210987654321"'
    'samconfig.toml|bucket = "bckt-use2-x"'
    'docs/x.md|The account is 210987654321.'
    'README.md|Role arn:aws:iam::210987654321:role/x'
    'templates/p.yaml|Resource: !Sub "arn:${AWS::Partition}:s3:::bkt"'
    'templates/q.yaml|Resource: !Sub "arn:${AWS::Partition}:iam::210987654321:role/x"'
    'templates/r.yaml|Resource: arn:aws-cn:s3:::bkt'
    'scripts/tests/x.py|ACCOUNT = "210987654321"'
    'src/calculator_app/test/x.dart|const account = "210987654321";'
    'scripts/tests/x.sh|A=arn:aws:iam::210987654321:role/x'
    'src/calculator_app/test/x.dart|const arn = "arn:aws:sns:us-east-2:210987654321:t";'
    'scripts/tests/x.py|BUCKET = f"bckt-addons-sam-artifacts-org-{ACCOUNT}-us-east-2-an" + "bckt-addons-x"'
    'scripts/tests/y.py|B = "bckt-addons-x-us-east-2"'
    'scripts/tests/fixtures/x.sh|B=bckt-addons-x'
    'scripts/tests/z.py|B = f"bckt-addons-other-org-{ACCOUNT}-us-east-2-an"'
    'scripts/tests/w.py|A = "123456789013"'
    'templates/frontend.yaml|Name: bckt-addons-x # BucketName: !Sub "bckt-${RegionCode}-${Context}-web-${EnvType}-${AWS::AccountId}"'
  )
  for entry in "${plants[@]}"; do
    planted=${entry%%|*}
    content=${entry#*|}
    make_case "$probe/case"
    mkdir -p "$(dirname "$probe/case/$planted")"
    printf '%s\n' "$content" > "$probe/case/$planted"
    (cd "$probe/case" && expect_exit 1 "$planted")
  done
  # allowed or excluded content must stay clean (exit 0)
  make_case "$probe/case"
  printf '%s\n' 'Arn: arn:aws:acm:us-east-1:000000000000:certificate/0' > "$probe/case/.github/workflows/ok.yml"
  printf '%s\n' 'AllowedPattern: "^arn:aws:acm:us-east-1:[0-9]{12}:certificate/x$"' > "$probe/case/templates/ok.yaml"
  # shellcheck disable=SC2016 # the text is a literal template line, nothing to expand
  printf '%s\n' '      BucketName: !Sub "bckt-${RegionCode}-${Context}-web-${EnvType}-${AWS::AccountId}"' \
    > "$probe/case/templates/frontend.yaml"
  mkdir -p "$probe/case/scripts/tests/fixtures" "$probe/case/src/calculator_app/test" "$probe/case/modules/frontend" \
    "$probe/case/scripts/ci"
  printf '%s\n' 'const sub = "555555555555";' > "$probe/case/src/calculator_app/test/ok.dart"
  printf '%s\n' 'A=arn:aws:iam::123456789012:role/x' > "$probe/case/scripts/tests/ok_arn.sh"
  local fake
  for fake in 000000000000 123456789012 999999999999 999988887777 555555555555 111122223333; do
    printf '%s\n' "ID=$fake" "A=arn:aws:iam::$fake:role/x" >> "$probe/case/scripts/tests/ok_fake.sh"
    printf '%s\n' "const id = \"$fake\";" "const a = \"arn:aws:sns:us-east-2:$fake:t\";" >> "$probe/case/src/calculator_app/test/ok_fake.dart"
  done
  printf '%s\n' 'X=123456789012' > "$probe/case/scripts/ci/no_identifiers.sh"
  printf '%s\n' '"zh:2f07ab356718267299e10b6072472ded29d82753883027bf43bcd687ac72feb2",' > "$probe/case/docs/hash.txt"
  # shellcheck disable=SC2016 # the text is a literal Terraform line, nothing to expand
  printf '%s\n' '  bucket_name = "bckt-${local.name_mid}-web-${var.env_type}-${data.aws_caller_identity.current.account_id}"' \
    > "$probe/case/modules/frontend/s3.tf"
  # shellcheck disable=SC2016 # the text is a literal Python line, nothing to expand
  printf '%s\n' 'BUCKET = f"bckt-addons-sam-artifacts-org-{ACCOUNT}-us-east-2-an"' \
    'STATE_BUCKET = f"bckt-addons-tfstate-org-{ACCOUNT}-us-east-2-an"' > "$probe/case/scripts/tests/ok.py"
  (cd "$probe/case" && expect_exit 0 "allowed and excluded content")
  # the web bucket exception is for that exact line only
  printf '%s\n' '      BucketName: "bckt-us-east-2-web-dev-123"' >> "$probe/case/templates/frontend.yaml"
  (cd "$probe/case" && expect_exit 1 "a second bucket name in templates/frontend.yaml")
  sed -i '$d' "$probe/case/templates/frontend.yaml"
  printf '%s\n' 'bucket_name = "bckt-us-east-2-web-dev-123"' >> "$probe/case/modules/frontend/s3.tf"
  (cd "$probe/case" && expect_exit 1 "a second bucket name in modules/frontend/s3.tf")
  sed -i '$d' "$probe/case/modules/frontend/s3.tf"
  mkdir -p "$probe/case/modules/frontend/tests"
  printf '%s\n' '    condition     = module.bucket.bucket_name == "bckt-useast2-oecalc-web-dev-123"' \
    > "$probe/case/modules/frontend/tests/frontend.tftest.hcl"
  (cd "$probe/case" && expect_exit 1 "another bucket name in the frontend test")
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
  echo "::error::The identifier scan failed (missing path or grep error)"
  exit 1
elif [ "$rc" -ne 0 ]; then
  echo "::error::Account id, ARN value or bucket name found (see the lines above)"
  exit 1
fi
echo "No account id, ARN value or bucket name in ${areas[*]}"
