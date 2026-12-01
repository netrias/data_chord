#!/usr/bin/env bash
set -Eeuo pipefail

TEST_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_SCRIPT="$TEST_DIR/../scripts/deploy.sh"
FULL_DEPLOY_SCRIPT="$DEPLOY_SCRIPT"
CUSTOMER_DEPLOY_SCRIPT="$TEST_DIR/../scripts/customer-platform-deploy.sh"
JUSTFILE="$TEST_DIR/../../Justfile"
BUILDSPEC="$TEST_DIR/../buildspec.yml"
TEST_ROOT="$(mktemp -d)"
MOCK_BIN="$TEST_ROOT/bin"
MOCK_COMMIT="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
mkdir -p "$MOCK_BIN"

fail_test() {
  printf 'FAIL: %s\n' "$1" >&2
  exit 1
}

assert_contains() {
  grep -Fq -- "$2" "$1" || fail_test "Expected '$2' in $1"
}

assert_absent() {
  if grep -Fq -- "$2" "$1"; then
    fail_test "Did not expect '$2' in $1"
  fi
}

assert_before() {
  local first second
  first="$(grep -nF -- "$2" "$1" | head -n 1 | cut -d: -f1 || true)"
  second="$(grep -nF -- "$3" "$1" | head -n 1 | cut -d: -f1 || true)"
  [[ -n "$first" && -n "$second" && "$first" -lt "$second" ]] ||
    fail_test "Expected '$2' before '$3' in $1"
}

cat >"$MOCK_BIN/git" <<'MOCK_GIT'
#!/usr/bin/env bash
set -Eeuo pipefail
[[ "${1:-}" == "-C" ]] && shift 2
printf 'git %s\n' "$*" >>"$MOCK_CALLS"
case "${1:-}" in
  rev-parse) printf '%s\n' "$MOCK_COMMIT" ;;
  status) ;;
  ls-files) ;;
  ls-remote)
    printf '%s\trefs/heads/test\n' "$MOCK_COMMIT"
    if [[ "${MOCK_LS_REMOTE_TRAILING_REFS:-0}" == "1" ]]; then
      for ((reference = 0; reference < 20000; reference++)); do
        printf '%040d\trefs/heads/trailing-%05d\n' "$reference" "$reference"
      done
    fi
    ;;
  *) exit 2 ;;
esac
MOCK_GIT

cat >"$MOCK_BIN/aws" <<'MOCK_AWS'
#!/usr/bin/env bash
set -Eeuo pipefail
printf 'aws %s\n' "$*" >>"$MOCK_CALLS"
case "${1:-} ${2:-}" in
  "sts get-caller-identity")
    if [[ "${MOCK_ALREADY_DEPLOYER:-0}" == "1" || "${AWS_ACCESS_KEY_ID:-}" == "ASIATEST" ]]; then
      printf '%s\tarn:aws:sts::%s:assumed-role/%s/test\n' "$MOCK_ACCOUNT" "$MOCK_ACCOUNT" "$MOCK_ROLE_NAME"
    else
      printf '111111111111\tarn:aws:iam::111111111111:user/operator\n'
    fi
    ;;
  "sts assume-role") printf 'ASIATEST\tsecret\ttoken\t2099-01-01T00:00:00Z\n' ;;
  "iam get-role")
    printf '/foundation/\t%s\n' "$MOCK_DEPLOYER_BOUNDARY_ARN"
    ;;
  "iam get-policy")
    printf '%s\n' "$MOCK_APPLICATION_BOUNDARY_ARN"
    ;;
  "s3api put-object")
    body_path=""
    while (($#)); do
      if [[ "$1" == "--body" ]]; then
        body_path="${2:-}"
        break
      fi
      shift
    done
    [[ -f "$body_path" ]] || {
      printf 'Blob values must be a path to a regular file.\n' >&2
      exit 252
    }
    if [[ -n "${MOCK_SELECTED_ROOT:-}" ]]; then
      printf 'PreconditionFailed: root selection exists\n' >&2
      exit 254
    fi
    printf '{}\n'
    ;;
  "s3api head-object")
    if [[ "$*" == *"root-selection/tofu.tfstate"* && -n "${MOCK_SELECTED_ROOT:-}" ]]; then
      printf '%s\n' "$MOCK_SELECTED_ROOT"
      exit 0
    fi
    if [[ "${MOCK_FULL_STATE:-0}" == "1" ]]; then
      printf '{}\n'
      exit 0
    fi
    printf 'An error occurred (404) when calling the HeadObject operation: Not Found\n' >&2
    exit 254
    ;;
  "ecr describe-images")
    if [[ -f "$MOCK_IMAGE_FILE" ]]; then
      if [[ "$*" == *imageDetails* ]]; then
        printf 'sha256:%064d\n' 1
      else
        printf '{}\n'
      fi
    else
      printf 'ImageNotFoundException\n' >&2
      exit 254
    fi
    ;;
  "ecr describe-image-scan-findings")
    timestamp="$(python3 -c 'from datetime import datetime, timezone; print(datetime.now(timezone.utc).isoformat())')"
    printf '{"imageId":{"imageDigest":"sha256:%064d"},"imageScanStatus":{"status":"COMPLETE"},"imageScanFindings":{"imageScanCompletedAt":"%s","findingSeverityCounts":{"CRITICAL":%s,"HIGH":7}}}\n' \
      1 "$timestamp" "${MOCK_SCAN_CRITICAL:-0}"
    ;;
  "codebuild start-build")
    if [[ "${MOCK_CODEBUILD_START_FAILURE:-0}" == "1" ]]; then
      printf 'AccessDenied: cannot start build\n' >&2
      exit 254
    fi
    [[ "${MOCK_CODEBUILD_FAILURE:-0}" == "1" ]] || touch "$MOCK_IMAGE_FILE"
    printf 'build-1\n'
    ;;
  "codebuild batch-get-builds")
    if [[ "${MOCK_CODEBUILD_STATUS_FAILURE:-0}" == "1" ]]; then
      printf 'ServiceUnavailable: cannot inspect build\n' >&2
      exit 254
    fi
    if [[ "$*" == *"builds[0].[buildStatus,currentPhase]"* ]]; then
      if [[ "${MOCK_CODEBUILD_FAILURE:-0}" == "1" ]]; then
        printf 'FAILED\tCOMPLETED\n'
      else
        printf 'SUCCEEDED\tCOMPLETED\n'
      fi
      exit 0
    fi
    if [[ "${MOCK_CODEBUILD_NOT_FOUND:-0}" == "1" ]]; then
      printf '{"builds":[],"buildsNotFound":["build-1"]}\n'
    elif [[ "${MOCK_CODEBUILD_WRONG_ID:-0}" == "1" ]]; then
      printf '%s\n' '{"builds":[{"id":"another-build","buildStatus":"SUCCEEDED","currentPhase":"COMPLETED","phases":[]}],"buildsNotFound":[]}'
    elif [[ "${MOCK_CODEBUILD_MISSING_STATUS:-0}" == "1" ]]; then
      printf '%s\n' '{"builds":[{"id":"build-1","currentPhase":"DOWNLOAD_SOURCE","phases":[]}],"buildsNotFound":[]}'
    elif [[ "${MOCK_CODEBUILD_FAILURE:-0}" == "1" ]]; then
      if [[ "${MOCK_CODEBUILD_MALFORMED_PHASE:-0}" == "1" ]]; then
        printf '%s\n' '{"builds":[{"id":"build-1","buildStatus":"FAILED","currentPhase":"COMPLETED","phases":["invalid-phase"]}],"buildsNotFound":[]}'
      elif [[ "${MOCK_CODEBUILD_NO_CONTEXT:-0}" == "1" ]]; then
        printf '%s\n' '{"builds":[{"id":"build-1","buildStatus":"FAILED","currentPhase":"COMPLETED","phases":[{"phaseType":"DOWNLOAD_SOURCE","phaseStatus":"FAILED","contexts":[]}]}],"buildsNotFound":[]}'
      else
        printf '%s\n' '{"builds":[{"id":"build-1","buildStatus":"FAILED","currentPhase":"COMPLETED","phases":[{"phaseType":"DOWNLOAD_SOURCE","phaseStatus":"FAILED","contexts":[{"message":"Access denied to connection test-connection"}]}]}],"buildsNotFound":[]}'
      fi
    else
      printf '%s\n' '{"builds":[{"id":"build-1","buildStatus":"SUCCEEDED","currentPhase":"COMPLETED","phases":[]}],"buildsNotFound":[]}'
    fi
    ;;
  "ecs describe-services")
    state=COMPLETED
    revision=42
    if [[ "${MOCK_ROLLBACK:-0}" == 1 ]]; then
      if [[ -f "$MOCK_CALLS.ecs" ]]; then
        revision=41
      else
        state=IN_PROGRESS
        touch "$MOCK_CALLS.ecs"
      fi
    fi
    printf '%s\t1\t1\t0' "$state"
    if [[ "$*" == *taskDefinition* ]]; then
      printf '\tarn:aws:ecs:us-east-2:123456789012:task-definition/data-chord:%s' "$revision"
    fi
    printf '\n'
    ;;
  "elbv2 describe-target-health") printf '%s\n' "$MOCK_TARGET_STATES" ;;
  *) printf 'Unexpected AWS call: %s\n' "$*" >&2; exit 2 ;;
esac
MOCK_AWS

cat >"$MOCK_BIN/tofu" <<'MOCK_TOFU'
#!/usr/bin/env bash
set -Eeuo pipefail
printf 'tofu %s\n' "$*" >>"$MOCK_CALLS"
arguments=" $* "
case "$arguments" in
  *" init "*) ;;
  *" state list "*)
    address='module.data_plane.aws_s3_bucket_versioning.workflow'
    if [[ "${MOCK_MOVED_VERSIONING:-0}" == 1 && ! -f "$MOCK_CALLS.versioning-moved" ]]; then
      printf '%s\n' "$address"
    elif [[ "${!#}" == "$address" ]]; then
      printf '%s\n' 'Unknown resource' >&2
      exit 1
    fi
    ;;
  *" state pull "*)
    if [[ "${MOCK_EMPTY_STATE:-0}" != "1" ]]; then
      serial="${MOCK_STATE_SERIAL:-1}"
      if [[ "${MOCK_STATE_CHANGE_AFTER_PULL:-0}" == "1" ]]; then
        pulls=0
        [[ -f "$MOCK_STATE_COUNTER_FILE" ]] && pulls="$(<"$MOCK_STATE_COUNTER_FILE")"
        pulls=$((pulls + 1))
        printf '%s\n' "$pulls" >"$MOCK_STATE_COUNTER_FILE"
        if ((pulls > 1)); then
          serial=2
        fi
      fi
      printf '{"lineage":"lineage-1","serial":%s}\n' "$serial"
    fi
    ;;
  *" plan "*)
    if [[ "${MOCK_MOVED_VERSIONING:-0}" == 1 && "$arguments" == *prerequisites.tfplan* &&
      ( "$arguments" != *" -target=module.data_plane.aws_s3_bucket_versioning.workflow "* ||
        "$arguments" != *" -target=aws_s3_bucket_versioning.managed_workflow "* ) ]]; then
      printf '%s\n' 'Moved resource instances excluded by targeting' >&2
      exit 1
    fi
    for argument in "$@"; do
      if [[ "$argument" == -out=* ]]; then
        : >"${argument#-out=}"
      fi
    done
    if [[ "$arguments" == *" -detailed-exitcode "* ]]; then
      if [[ "${MOCK_CONVERGENCE_AWS_FAILURE:-0}" == "1" ]]; then
        exit 1
      fi
      if [[ "${MOCK_CONVERGENCE_FAILURE:-0}" == "1" ]]; then
        exit 2
      fi
      attempts=0
      [[ -s "$MOCK_CONVERGENCE_COUNTER_FILE" ]] && attempts="$(<"$MOCK_CONVERGENCE_COUNTER_FILE")"
      attempts=$((attempts + 1))
      printf '%s\n' "$attempts" >"$MOCK_CONVERGENCE_COUNTER_FILE"
      if ((attempts <= MOCK_CONVERGENCE_REMAINING)); then
        exit 2
      fi
    fi
    ;;
  *" show "*)
    plan_file="${!#}"
    if [[ "$arguments" == *" -json "* ]]; then
      case "$plan_file" in
        *forecast.tfplan) printf '%s\n' "$MOCK_FORECAST_JSON" ;;
        *prerequisites.tfplan) printf '%s\n' "$MOCK_PREREQUISITE_JSON" ;;
        *application.tfplan) printf '%s\n' "$MOCK_APPLICATION_JSON" ;;
        *) exit 2 ;;
      esac
    else
      printf 'Displayed %s\n' "$plan_file"
    fi
    ;;
  *" apply "*)
    if [[ "${MOCK_APPLY_FAIL:-0}" == "1" && "$arguments" == *" prerequisites.tfplan "* ]]; then
      exit 23
    fi
    if [[ "${MOCK_MOVED_VERSIONING:-0}" == 1 && "$arguments" == *prerequisites.tfplan* ]]; then
      touch "$MOCK_CALLS.versioning-moved"
    fi
    ;;
  *" output "*)
    if [[ "$arguments" == *" -json "* ]]; then
      printf '%s\n' '{"runtime_environment":{"value":{"DATA_CHORD_PROFILE":"hosted"}},"runtime_data_policy_json":{"value":"{}"}}'
    else
      case "${!#}" in
        reference_data_table) printf 'data-chord-staging-reference-data\n' ;;
        ecr_repository_url) printf '945365518758.dkr.ecr.us-east-2.amazonaws.com/data-chord-staging\n' ;;
        codebuild_project_name) printf 'data-chord-staging-image\n' ;;
        application_task_definition_arn) printf 'arn:aws:ecs:us-east-2:123456789012:task-definition/data-chord:42\n' ;;
        ecs_cluster_name | ecs_service_name) printf 'data-chord-staging\n' ;;
        target_group_arn) printf 'arn:aws:elasticloadbalancing:us-east-2:945365518758:targetgroup/app/1\n' ;;
        app_url) printf 'https://data-chord-staging.apps.netrias.com\n' ;;
        *) exit 2 ;;
      esac
    fi
    ;;
  *) printf 'Unexpected OpenTofu call: %s\n' "$*" >&2; exit 2 ;;
esac
MOCK_TOFU

cat >"$MOCK_BIN/uv" <<'MOCK_UV'
#!/usr/bin/env bash
set -Eeuo pipefail
printf 'uv %s\n' "$*" >>"$MOCK_CALLS"
MOCK_UV

cat >"$MOCK_BIN/sleep" <<'MOCK_SLEEP'
#!/usr/bin/env bash
set -Eeuo pipefail
printf 'sleep %s\n' "$*" >>"$MOCK_CALLS"
MOCK_SLEEP

chmod +x "$MOCK_BIN/git" "$MOCK_BIN/aws" "$MOCK_BIN/tofu" "$MOCK_BIN/uv" "$MOCK_BIN/sleep"

safe_plan='{"resource_changes":[{"address":"aws_ecr_repository.app","change":{"actions":["create"]}},{"address":"module.data_plane.aws_dynamodb_table.cde_recommendation_cache","change":{"actions":["create"]}},{"address":"module.data_plane.aws_dynamodb_table.harmonization_cache","change":{"actions":["create"]}},{"address":"module.data_plane.aws_dynamodb_table.reference_data","change":{"actions":["create"]}},{"address":"module.data_plane.aws_s3_bucket.workflow","change":{"actions":["create"]}}]}'
prerequisite_plan='{"resource_changes":[{"address":"aws_ecr_repository.app","change":{"actions":["create"]}},{"address":"module.data_plane.aws_s3_bucket.workflow","change":{"actions":["create"]}}]}'
application_plan='{"resource_changes":[{"address":"module.data_plane.aws_dynamodb_table.cde_recommendation_cache","change":{"actions":["create"]}},{"address":"module.data_plane.aws_dynamodb_table.harmonization_cache","change":{"actions":["create"]}},{"address":"module.data_plane.aws_dynamodb_table.reference_data","change":{"actions":["create"]}}]}'

run_command() {
  local calls="$1"
  shift
  : >"$calls"
  : >"$calls.state-pulls"
  : >"$calls.convergence"
  PATH="$MOCK_BIN:/usr/bin:/bin" \
    MOCK_CALLS="$calls" \
    MOCK_ACCOUNT="${MOCK_ACCOUNT:-945365518758}" \
    MOCK_ROLE_NAME="${MOCK_ROLE_NAME:-datachord-deployer}" \
    MOCK_DEPLOYER_BOUNDARY_ARN="${MOCK_DEPLOYER_BOUNDARY_ARN:-arn:aws:iam::945365518758:policy/datachord-deployer-boundary}" \
    MOCK_APPLICATION_BOUNDARY_ARN="${MOCK_APPLICATION_BOUNDARY_ARN:-arn:aws:iam::945365518758:policy/datachord-application-role-boundary}" \
    MOCK_COMMIT="$MOCK_COMMIT" \
    MOCK_IMAGE_FILE="$TEST_ROOT/image" \
    MOCK_LS_REMOTE_TRAILING_REFS="${MOCK_LS_REMOTE_TRAILING_REFS:-0}" \
    MOCK_EMPTY_STATE="${MOCK_EMPTY_STATE:-0}" \
    MOCK_ALREADY_DEPLOYER="${MOCK_ALREADY_DEPLOYER:-0}" \
    MOCK_FULL_STATE="${MOCK_FULL_STATE:-0}" \
    MOCK_SELECTED_ROOT="${MOCK_SELECTED_ROOT:-}" \
    MOCK_STATE_CHANGE_AFTER_PULL="${MOCK_STATE_CHANGE_AFTER_PULL:-0}" \
    MOCK_MOVED_VERSIONING="${MOCK_MOVED_VERSIONING:-0}" \
    MOCK_CODEBUILD_FAILURE="${MOCK_CODEBUILD_FAILURE:-0}" \
    MOCK_CODEBUILD_NOT_FOUND="${MOCK_CODEBUILD_NOT_FOUND:-0}" \
    MOCK_CODEBUILD_NO_CONTEXT="${MOCK_CODEBUILD_NO_CONTEXT:-0}" \
    MOCK_CODEBUILD_MALFORMED_PHASE="${MOCK_CODEBUILD_MALFORMED_PHASE:-0}" \
    MOCK_CODEBUILD_MISSING_STATUS="${MOCK_CODEBUILD_MISSING_STATUS:-0}" \
    MOCK_CODEBUILD_START_FAILURE="${MOCK_CODEBUILD_START_FAILURE:-0}" \
    MOCK_CODEBUILD_STATUS_FAILURE="${MOCK_CODEBUILD_STATUS_FAILURE:-0}" \
    MOCK_CODEBUILD_WRONG_ID="${MOCK_CODEBUILD_WRONG_ID:-0}" \
    MOCK_CONVERGENCE_AWS_FAILURE="${MOCK_CONVERGENCE_AWS_FAILURE:-0}" \
    MOCK_CONVERGENCE_FAILURE="${MOCK_CONVERGENCE_FAILURE:-0}" \
    MOCK_CONVERGENCE_REMAINING="${MOCK_CONVERGENCE_REMAINING:-0}" \
    MOCK_TARGET_STATES="${MOCK_TARGET_STATES:-healthy}" \
    MOCK_CONVERGENCE_COUNTER_FILE="$calls.convergence" \
    MOCK_STATE_COUNTER_FILE="$calls.state-pulls" \
    AWS_CREDENTIAL_EXPIRATION="${MOCK_CREDENTIAL_EXPIRATION:-}" \
    MOCK_FORECAST_JSON="${MOCK_FORECAST_JSON_OVERRIDE:-$safe_plan}" \
    MOCK_PREREQUISITE_JSON="${MOCK_PREREQUISITE_JSON_OVERRIDE:-$prerequisite_plan}" \
    MOCK_APPLICATION_JSON="${MOCK_APPLICATION_JSON_OVERRIDE:-$application_plan}" \
    DATA_CHORD_PLAN_ROOT="$TEST_ROOT/receipts" \
    DATA_CHORD_BUILD_ROOT="$TEST_ROOT/build" \
    DATA_CHORD_BUILD_WAIT_SECONDS="${DATA_CHORD_BUILD_WAIT_SECONDS:-3900}" \
    "$DEPLOY_SCRIPT" "$@" </dev/null
}

# Given BDF development has no environment file.
bdf_calls="$TEST_ROOT/bdf-calls"
: >"$bdf_calls"
# When the plan command selects the missing BDF development environment.
if PATH="$MOCK_BIN:/usr/bin:/bin" MOCK_CALLS="$bdf_calls" "$DEPLOY_SCRIPT" bdf dev plan >/dev/null 2>&1; then
  fail_test "Missing BDF development plan succeeded"
fi
# Then it stops before AWS and OpenTofu.
[[ ! -s "$bdf_calls" ]] || fail_test "Missing BDF development reached an external command"

# Given BDF production is preparing its separate catalog.
prepare_calls="$TEST_ROOT/prepare-prod-calls"
prepare_output="$TEST_ROOT/prepare-prod-output"
prepare_repo="$TEST_ROOT/prepare-prod"
mkdir -p "$prepare_repo/infra/scripts" "$prepare_repo/environments/bdf"
cp "$TEST_DIR/../scripts/"{deploy.sh,lib.sh,environment.py} "$prepare_repo/infra/scripts/"
python3 - "$TEST_DIR/../../environments/bdf/prod.json" "$prepare_repo/environments/bdf/prod.json" <<'PYTHON'
import json
import sys
from pathlib import Path

environment = json.loads(Path(sys.argv[1]).read_text())
environment["reference_catalog"] = "prepare_flat"
Path(sys.argv[2]).write_text(json.dumps(environment))
PYTHON
: >"$prepare_calls"
# When an operator tries a normal production application deploy.
if PATH="$MOCK_BIN:/usr/bin:/bin" MOCK_CALLS="$prepare_calls" "$prepare_repo/infra/scripts/deploy.sh" bdf prod deploy >"$prepare_output" 2>&1; then
  fail_test "Production deployed while preparing the catalog"
fi
# Then it points to the table-only command and stops before AWS and OpenTofu.
assert_contains "$prepare_output" "prepare-bdf-prod-catalog.sh"
[[ ! -s "$prepare_calls" ]] || fail_test "Production deploy reached an external command during catalog preparation"

# Given BDF production retains its network and uses the current foundation.
bdf_prod_calls="$TEST_ROOT/bdf-prod-calls"
# When the normal plan command selects production.
MOCK_ACCOUNT=084828580051 \
  MOCK_ROLE_NAME=bdf-datachord-deployer \
  MOCK_DEPLOYER_BOUNDARY_ARN=arn:aws:iam::084828580051:policy/bdf-datachord-deployer-boundary \
  MOCK_APPLICATION_BOUNDARY_ARN=arn:aws:iam::084828580051:policy/bdf-datachord-application-role-boundary \
  MOCK_EMPTY_STATE=1 \
  run_command "$bdf_prod_calls" bdf prod plan >/dev/null
# Then it selects the canonical production state and never applies infrastructure.
assert_contains "$bdf_prod_calls" "key=datachord/bdf/prod/tofu.tfstate"
assert_contains "$bdf_prod_calls" "--role-arn arn:aws:iam::084828580051:role/foundation/bdf-datachord-deployer"
assert_absent "$bdf_prod_calls" " apply "

# Given BDF staging has a new isolated foundation configuration.
bdf_staging_calls="$TEST_ROOT/bdf-staging-calls"
# When the new plan command selects BDF staging.
MOCK_ACCOUNT=084828580051 \
  MOCK_ROLE_NAME=bdf-datachord-deployer \
  MOCK_DEPLOYER_BOUNDARY_ARN=arn:aws:iam::084828580051:policy/bdf-datachord-deployer-boundary \
  MOCK_APPLICATION_BOUNDARY_ARN=arn:aws:iam::084828580051:policy/bdf-datachord-application-role-boundary \
  MOCK_EMPTY_STATE=1 \
  run_command "$bdf_staging_calls" bdf staging plan >/dev/null
# Then it assumes and verifies the new role and initializes only the new state location.
assert_contains "$bdf_staging_calls" "--role-arn arn:aws:iam::084828580051:role/foundation/bdf-datachord-deployer"
assert_contains "$bdf_staging_calls" "iam get-role --role-name bdf-datachord-deployer"
assert_contains "$bdf_staging_calls" "-backend-config=bucket=bdf-datachord-state-084828580051-us-east-2"
assert_contains "$bdf_staging_calls" "-backend-config=key=datachord/bdf/staging/tofu.tfstate"

# Given a new backend returns success with an empty state body.
empty_calls="$TEST_ROOT/empty-state-calls"
# When the first plan runs, then its receipt records an absent state instead of parsing empty JSON.
MOCK_EMPTY_STATE=1 run_command "$empty_calls" netrias staging plan >/dev/null
python3 - "$TEST_ROOT/receipts/netrias-staging.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as receipt_file:
    assert json.load(receipt_file)["state"] == {"kind": "absent"}
PY

# Given one clean pushed commit appears before many other remote refs.
plan_calls="$TEST_ROOT/plan-calls"
# When plan runs without stdin.
MOCK_LS_REMOTE_TRAILING_REFS=1 run_command "$plan_calls" netrias staging plan >/dev/null
# Then it assumes and checks the foundation role, creates a lock-free forecast, and makes no resource write.
assert_contains "$plan_calls" "aws sts assume-role"
assert_contains "$plan_calls" "--duration-seconds 3600"
assert_contains "$plan_calls" "git ls-remote https://github.com/netrias/data_chord.git"
assert_contains "$plan_calls" "tofu -chdir="
assert_contains "$plan_calls" "-lock=false"
assert_absent "$plan_calls" " apply "
assert_absent "$plan_calls" "aws codebuild start-build"
assert_absent "$plan_calls" "uv run"
[[ -f "$TEST_ROOT/receipts/netrias-staging.json" ]] || fail_test "Plan receipt was not saved"

# Given the exact plan receipt still matches code, config, account, and state.
deploy_calls="$TEST_ROOT/deploy-calls"
# When deploy runs without stdin.
MOCK_CONVERGENCE_REMAINING=4 \
  MOCK_TARGET_STATES=$'healthy\tdraining' \
  run_command "$deploy_calls" netrias staging deploy >/dev/null
# Then the policy is applied and converges before CodeBuild, saved plans apply,
# the workflow bucket needs no versioning wait, no data import runs, and the
# healthy new target is accepted while the old target drains.
assert_contains "$deploy_calls" "prerequisites.tfplan"
assert_contains "$deploy_calls" "-target=aws_iam_role_policy.application_build"
assert_contains "$deploy_calls" "-target=aws_s3_bucket.workflow"
assert_contains "$deploy_calls" "-target=module.data_plane.aws_s3_bucket.workflow"
assert_contains "$deploy_calls" "-target=aws_s3_bucket_public_access_block.workflow"
assert_contains "$deploy_calls" "-target=module.data_plane.aws_s3_bucket_public_access_block.workflow"
assert_contains "$deploy_calls" "-target=aws_dynamodb_table.reference_data"
assert_contains "$deploy_calls" "-target=module.data_plane.aws_dynamodb_table.reference_data"
assert_contains "$deploy_calls" "-target=aws_dynamodb_table.harmonization_cache"
assert_contains "$deploy_calls" "-target=module.data_plane.aws_dynamodb_table.harmonization_cache"
assert_contains "$deploy_calls" "-target=aws_dynamodb_table.cde_recommendation_cache"
assert_contains "$deploy_calls" "-target=module.data_plane.aws_dynamodb_table.cde_recommendation_cache"
assert_contains "$deploy_calls" "-detailed-exitcode"
assert_before "$deploy_calls" " apply -input=false" " -detailed-exitcode"
assert_before "$deploy_calls" " -detailed-exitcode" "aws codebuild start-build"
[[ "$(<"$deploy_calls.convergence")" == "5" ]] ||
  fail_test "Deploy did not wait for the prerequisite policy to converge"
assert_contains "$deploy_calls" "--duration-seconds 14400"
assert_contains "$deploy_calls" "application.tfplan"
assert_contains "$deploy_calls" "aws codebuild start-build"
assert_contains "$deploy_calls" "--environment-variables-override name=APP_SOURCE_COMMIT,value=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa,type=PLAINTEXT"
assert_absent "$deploy_calls" "--source-version"
assert_contains "$deploy_calls" "sleep "
assert_contains "$deploy_calls" "aws elbv2 describe-target-health"
assert_absent "$deploy_calls" "aws_s3_bucket_versioning.workflow"
assert_absent "$deploy_calls" "-target=aws_s3_bucket_versioning.managed_workflow"
assert_absent "$deploy_calls" "sleep 900"
assert_absent "$deploy_calls" "-auto-approve"
assert_absent "$deploy_calls" "uv run"
assert_absent "$deploy_calls" "aws ecr describe-image-scan-findings"

run_bdf_staging() {
  MOCK_ACCOUNT=084828580051 \
    MOCK_ROLE_NAME=bdf-datachord-deployer \
    MOCK_DEPLOYER_BOUNDARY_ARN=arn:aws:iam::084828580051:policy/bdf-datachord-deployer-boundary \
    MOCK_APPLICATION_BOUNDARY_ARN=arn:aws:iam::084828580051:policy/bdf-datachord-application-role-boundary \
    run_command "$1" bdf staging "$2"
}

# Given an existing BDF staging image has high findings and zero critical findings.
bdf_scan_calls="$TEST_ROOT/bdf-scan-calls"
run_bdf_staging "$bdf_scan_calls" plan >/dev/null
# When the operator deploys the commit with the existing image.
run_bdf_staging "$bdf_scan_calls" deploy >/dev/null
# Then the exact digest is checked before OpenTofu plans the application, and ECS uses that digest.
expected_digest="$(printf 'sha256:%064d' 1)"
assert_absent "$bdf_scan_calls" "aws codebuild start-build"
assert_before "$bdf_scan_calls" "aws ecr describe-image-scan-findings" "application.tfplan"
assert_contains "$bdf_scan_calls" "--image-id imageDigest=$expected_digest"
assert_contains "$bdf_scan_calls" "-var=image_digest=$expected_digest"

# Given an existing BDF staging image has a critical finding.
run_bdf_staging "$bdf_scan_calls" plan >/dev/null
# When the operator tries to deploy that commit.
if MOCK_SCAN_CRITICAL=1 run_bdf_staging "$bdf_scan_calls" deploy >"$TEST_ROOT/bdf-scan-failure.log" 2>&1; then
  fail_test "BDF staging accepted an image with a critical finding"
fi
# Then the deploy reports the finding and never plans or applies an application change.
assert_contains "$TEST_ROOT/bdf-scan-failure.log" "1 critical"
assert_absent "$bdf_scan_calls" "application.tfplan"

# Given a stable ECS service has no healthy load-balancer target.
run_command "$plan_calls" netrias staging plan >/dev/null
draining_calls="$TEST_ROOT/draining-calls"
draining_output="$TEST_ROOT/draining-output"
# When deploy finds only a draining target, then it reports that no healthy target exists.
if MOCK_TARGET_STATES=draining \
  run_command "$draining_calls" netrias staging deploy >"$draining_output" 2>&1; then
  fail_test "Deploy accepted a target group with no healthy target"
fi
assert_contains "$draining_output" "The load balancer has no healthy targets."

# Given an image with a passing scan is planned for BDF staging task revision 42.
rollback_calls="$TEST_ROOT/rollback"
run_bdf_staging "$rollback_calls" plan >/dev/null
# When the deploy starts ECS revision 42 and ECS rolls back to healthy revision 41.
if MOCK_ROLLBACK=1 run_bdf_staging "$rollback_calls" deploy >"$TEST_ROOT/rollback.log" 2>&1; then
  fail_test "A rolled-back release reported success"
fi
# Then the checked digest reaches ECS and the rollout leaves an incomplete receipt.
assert_before "$rollback_calls" "aws ecr describe-image-scan-findings" "application.tfplan"
assert_contains "$rollback_calls" "-var=image_digest=$expected_digest"
assert_contains "$TEST_ROOT/rollback.log" "rolled back"
assert_absent "$rollback_calls" "aws elbv2 describe-target-health"
python3 -c 'import json,sys; assert json.load(open(sys.argv[1]))["status"] == "in_progress"' "$TEST_ROOT/receipts/bdf-staging.json"

# Given an existing deployment manages workflow bucket versioning and runs an older app revision.
versioning_handoff='{"resource_changes":[{"address":"aws_ecs_service.app","change":{"actions":["update"]}},{"address":"aws_ecs_task_definition.application","change":{"actions":["delete","create"]}},{"address":"aws_s3_bucket_versioning.workflow","change":{"actions":["forget"]}}]}'
migration_plan_calls="$TEST_ROOT/migration-plan-calls"
MOCK_FORECAST_JSON_OVERRIDE="$versioning_handoff" \
  run_command "$migration_plan_calls" netrias staging plan >/dev/null
migration_deploy_calls="$TEST_ROOT/migration-deploy-calls"
# When the normal deploy command applies the approved ownership handoff.
MOCK_FORECAST_JSON_OVERRIDE="$versioning_handoff" \
  MOCK_PREREQUISITE_JSON_OVERRIDE='{"resource_changes":[]}' \
  MOCK_APPLICATION_JSON_OVERRIDE="$versioning_handoff" \
  run_command "$migration_deploy_calls" netrias staging deploy >/dev/null
# Then OpenTofu applies the handoff without targeting versioning or waiting 15 minutes.
assert_contains "$migration_deploy_calls" "application.tfplan"
assert_absent "$migration_deploy_calls" "-target=aws_s3_bucket_versioning.workflow"
assert_absent "$migration_deploy_calls" "sleep 900"

# Given the full-deployment state still owns versioning at the shared module address.
run_command "$plan_calls" netrias staging plan >/dev/null
versioning_move_calls="$TEST_ROOT/versioning-move"
state_only_move='{"resource_changes":[{"address":"aws_s3_bucket_versioning.managed_workflow","previous_address":"module.data_plane.aws_s3_bucket_versioning.workflow","change":{"actions":["no-op"]}}]}'
# When deployment creates and applies its targeted prerequisite plan.
MOCK_MOVED_VERSIONING=1 MOCK_PREREQUISITE_JSON_OVERRIDE="$state_only_move" \
  run_command "$versioning_move_calls" netrias staging deploy >/dev/null
# Then OpenTofu accepts both ends of the state move and deployment checks the new target.
[[ -f "$versioning_move_calls.versioning-moved" ]] || fail_test "Versioning state move was not applied"
assert_before "$versioning_move_calls" " apply -input=false" "aws elbv2 describe-target-health"
python3 -c 'import json,sys; assert json.load(open(sys.argv[1]))["status"] == "complete"' \
  "$TEST_ROOT/receipts/netrias-staging.json"

# Given the saved prerequisite apply returns but the live policy stays stale.
run_command "$plan_calls" netrias staging plan >/dev/null
convergence_calls="$TEST_ROOT/convergence-calls"
convergence_output="$TEST_ROOT/convergence-output"
# When deploy checks convergence, then it stops before CodeBuild and gives one safe next action.
if MOCK_CONVERGENCE_FAILURE=1 run_command "$convergence_calls" netrias staging deploy >"$convergence_output" 2>&1; then
  fail_test "Deploy accepted a stale prerequisite policy"
fi
assert_absent "$convergence_calls" "aws codebuild start-build"
assert_contains "$convergence_output" "The prerequisite IAM policy was not applied."
assert_contains "$convergence_output" "The current plan cannot be reused. Next: just plan netrias staging"

# Given AWS prevents OpenTofu from inspecting the prerequisite policy.
run_command "$plan_calls" netrias staging plan >/dev/null
convergence_aws_calls="$TEST_ROOT/convergence-aws-calls"
convergence_aws_output="$TEST_ROOT/convergence-aws-output"
# When convergence cannot be checked, then deploy stops before CodeBuild and reports the failed check.
if MOCK_CONVERGENCE_AWS_FAILURE=1 run_command "$convergence_aws_calls" netrias staging deploy >"$convergence_aws_output" 2>&1; then
  fail_test "Deploy ignored a prerequisite inspection failure"
fi
assert_absent "$convergence_aws_calls" "aws codebuild start-build"
assert_contains "$convergence_aws_output" "Could not verify the prerequisite IAM policy."
assert_contains "$convergence_aws_output" "OpenTofu returned no error message"
assert_contains "$convergence_aws_output" "The current plan cannot be reused. Next: just plan netrias staging"

# Given AWS accepts the prerequisite policy but CodeBuild fails to download source.
run_command "$plan_calls" netrias staging plan >/dev/null
mv "$TEST_ROOT/image" "$TEST_ROOT/image-from-success"
codebuild_failure_calls="$TEST_ROOT/codebuild-failure-calls"
codebuild_failure_output="$TEST_ROOT/codebuild-failure-output"
# When deploy observes the terminal build, then it shows the build, phase, AWS message, and next action.
if MOCK_CODEBUILD_FAILURE=1 run_command "$codebuild_failure_calls" netrias staging deploy >"$codebuild_failure_output" 2>&1; then
  fail_test "Deploy accepted a failed CodeBuild run"
fi
assert_contains "$codebuild_failure_output" "CodeBuild build-1 failed in DOWNLOAD_SOURCE."
assert_contains "$codebuild_failure_output" "AWS: Access denied to connection test-connection"
assert_contains "$codebuild_failure_output" "The current plan cannot be reused. Next: just plan netrias staging"

# Given AWS rejects the request to start CodeBuild.
run_command "$plan_calls" netrias staging plan >/dev/null
start_failure_calls="$TEST_ROOT/start-failure-calls"
start_failure_output="$TEST_ROOT/start-failure-output"
# When deploy requests a build, then it reports that no build ID exists and gives the safe next action.
if MOCK_CODEBUILD_START_FAILURE=1 run_command "$start_failure_calls" netrias staging deploy >"$start_failure_output" 2>&1; then
  fail_test "Deploy ignored a CodeBuild start failure"
fi
assert_contains "$start_failure_output" "CodeBuild did not start. Build ID: not created."
assert_contains "$start_failure_output" "AWS: AccessDenied: cannot start build"
assert_contains "$start_failure_output" "The current plan cannot be reused. Next: just plan netrias staging"

# Given CodeBuild starts but AWS rejects the status request.
run_command "$plan_calls" netrias staging plan >/dev/null
status_failure_calls="$TEST_ROOT/status-failure-calls"
status_failure_output="$TEST_ROOT/status-failure-output"
# When deploy inspects the build, then it reports the build ID and AWS error.
if MOCK_CODEBUILD_STATUS_FAILURE=1 run_command "$status_failure_calls" netrias staging deploy >"$status_failure_output" 2>&1; then
  fail_test "Deploy ignored a CodeBuild status failure"
fi
assert_contains "$status_failure_output" "Could not inspect CodeBuild build-1. Status: UNKNOWN. Phase: UNKNOWN."
assert_contains "$status_failure_output" "AWS: ServiceUnavailable: cannot inspect build"
assert_contains "$status_failure_output" "The current plan cannot be reused. Next: just plan netrias staging"
mv "$TEST_ROOT/image" "$TEST_ROOT/image-from-status-failure"

# Given AWS cannot find the build ID it just returned.
run_command "$plan_calls" netrias staging plan >/dev/null
not_found_calls="$TEST_ROOT/not-found-calls"
not_found_output="$TEST_ROOT/not-found-output"
# When deploy reads the response, then it reports the missing build and safe next action.
if MOCK_CODEBUILD_NOT_FOUND=1 run_command "$not_found_calls" netrias staging deploy >"$not_found_output" 2>&1; then
  fail_test "Deploy ignored a missing CodeBuild record"
fi
assert_contains "$not_found_output" "Could not inspect CodeBuild build-1. Status: UNKNOWN. Phase: UNKNOWN."
assert_contains "$not_found_output" "AWS: the requested build build-1 was not returned"
assert_contains "$not_found_output" "The current plan cannot be reused. Next: just plan netrias staging"
mv "$TEST_ROOT/image" "$TEST_ROOT/image-from-not-found"

# Given a failed build has no AWS context message.
run_command "$plan_calls" netrias staging plan >/dev/null
no_context_calls="$TEST_ROOT/no-context-calls"
no_context_output="$TEST_ROOT/no-context-output"
# When deploy reports the failure, then it keeps the phase and states that the message is absent.
if MOCK_CODEBUILD_FAILURE=1 MOCK_CODEBUILD_NO_CONTEXT=1 run_command "$no_context_calls" netrias staging deploy >"$no_context_output" 2>&1; then
  fail_test "Deploy ignored a failed build without context"
fi
assert_contains "$no_context_output" "CodeBuild build-1 failed in DOWNLOAD_SOURCE. Status: FAILED."
assert_contains "$no_context_output" "AWS: no failure message was returned"
assert_contains "$no_context_output" "The current plan cannot be reused. Next: just plan netrias staging"

# Given AWS returns a build record without its status.
run_command "$plan_calls" netrias staging plan >/dev/null
missing_status_calls="$TEST_ROOT/missing-status-calls"
missing_status_output="$TEST_ROOT/missing-status-output"
# When deploy reads the record, then it stops with the build ID, phase, and next action.
if MOCK_CODEBUILD_MISSING_STATUS=1 run_command "$missing_status_calls" netrias staging deploy >"$missing_status_output" 2>&1; then
  fail_test "Deploy accepted a CodeBuild record without status"
fi
assert_contains "$missing_status_output" "CodeBuild build-1 returned no status. Phase: DOWNLOAD_SOURCE."
assert_contains "$missing_status_output" "The current plan cannot be reused. Next: just plan netrias staging"
mv "$TEST_ROOT/image" "$TEST_ROOT/image-from-missing-status"

# Given AWS returns a different build than the one that deploy started.
run_command "$plan_calls" netrias staging plan >/dev/null
wrong_id_calls="$TEST_ROOT/wrong-id-calls"
wrong_id_output="$TEST_ROOT/wrong-id-output"
# When deploy reads the record, then it rejects it as an unusable status response.
if MOCK_CODEBUILD_WRONG_ID=1 run_command "$wrong_id_calls" netrias staging deploy >"$wrong_id_output" 2>&1; then
  fail_test "Deploy accepted a different CodeBuild record"
fi
assert_contains "$wrong_id_output" "AWS: the requested build build-1 was not returned"
assert_contains "$wrong_id_output" "The current plan cannot be reused. Next: just plan netrias staging"
mv "$TEST_ROOT/image" "$TEST_ROOT/image-from-wrong-id"

# Given a failed build contains an invalid phase record.
run_command "$plan_calls" netrias staging plan >/dev/null
malformed_phase_calls="$TEST_ROOT/malformed-phase-calls"
malformed_phase_output="$TEST_ROOT/malformed-phase-output"
# When deploy reads the failure, then it gives a structured error and no traceback.
if MOCK_CODEBUILD_FAILURE=1 MOCK_CODEBUILD_MALFORMED_PHASE=1 run_command "$malformed_phase_calls" netrias staging deploy >"$malformed_phase_output" 2>&1; then
  fail_test "Deploy accepted an invalid CodeBuild phase"
fi
assert_contains "$malformed_phase_output" "CodeBuild build-1 failed. Status: FAILED. Phase: COMPLETED."
assert_contains "$malformed_phase_output" "AWS returned no valid CodeBuild phase"
assert_absent "$malformed_phase_output" "Traceback"

# Given CodeBuild does not finish before the local wait limit.
run_command "$plan_calls" netrias staging plan >/dev/null
timeout_calls="$TEST_ROOT/timeout-calls"
timeout_output="$TEST_ROOT/timeout-output"
# When the wait expires, then deploy reports the build, unknown state, and next action.
if DATA_CHORD_BUILD_WAIT_SECONDS=0 run_command "$timeout_calls" netrias staging deploy >"$timeout_output" 2>&1; then
  fail_test "Deploy accepted a timed-out CodeBuild wait"
fi
assert_contains "$timeout_output" "CodeBuild build-1 did not finish within 65 minutes. Status: UNKNOWN. Phase: UNKNOWN."
assert_contains "$timeout_output" "The current plan cannot be reused. Next: just plan netrias staging"
mv "$TEST_ROOT/image" "$TEST_ROOT/image-from-timeout"

# Given a new plan receipt was created for state serial one.
run_command "$plan_calls" netrias staging plan >/dev/null
# When remote state changes before deploy, then deploy stops before its first apply.
changed_calls="$TEST_ROOT/changed-calls"
: >"$changed_calls"
if PATH="$MOCK_BIN:/usr/bin:/bin" \
  MOCK_CALLS="$changed_calls" \
  MOCK_COMMIT="$MOCK_COMMIT" \
  MOCK_IMAGE_FILE="$TEST_ROOT/image" \
  MOCK_STATE_SERIAL=2 \
  MOCK_FORECAST_JSON="$safe_plan" \
  MOCK_PREREQUISITE_JSON="$prerequisite_plan" \
  MOCK_APPLICATION_JSON="$application_plan" \
  DATA_CHORD_PLAN_ROOT="$TEST_ROOT/receipts" \
  DATA_CHORD_BUILD_ROOT="$TEST_ROOT/build" \
  "$DEPLOY_SCRIPT" netrias staging deploy </dev/null >/dev/null 2>&1; then
  fail_test "Deploy accepted changed state"
fi
assert_absent "$changed_calls" " apply "

# Given CI already has the deployer role but does not provide its expiry.
run_command "$plan_calls" netrias staging plan >/dev/null
# When deploy cannot prove that three hours remain, then it stops before apply.
active_role_calls="$TEST_ROOT/active-role-calls"
MOCK_ALREADY_DEPLOYER=1
if run_command "$active_role_calls" netrias staging deploy >/dev/null 2>&1; then
  fail_test "Deploy accepted an active role with an unknown expiry"
fi
unset MOCK_ALREADY_DEPLOYER
assert_absent "$active_role_calls" " apply "

# Given state still matches when deploy starts and changes while the prerequisite plan is created.
run_command "$plan_calls" netrias staging plan >/dev/null
# When deploy rechecks state before its first apply, then it rejects the stale saved plan.
race_calls="$TEST_ROOT/state-race-calls"
MOCK_STATE_CHANGE_AFTER_PULL=1
if run_command "$race_calls" netrias staging deploy >/dev/null 2>&1; then
  fail_test "Deploy accepted a state change after prerequisite planning"
fi
unset MOCK_STATE_CHANGE_AFTER_PULL
assert_contains "$race_calls" "prerequisites.tfplan"
assert_absent "$race_calls" " apply "

# Given a fresh receipt allows only the forecasted prerequisite resources.
run_command "$plan_calls" netrias staging plan >/dev/null
MOCK_PREREQUISITE_JSON_OVERRIDE='{"resource_changes":[{"address":"aws_vpc.app","change":{"actions":["create"]}}]}'
# When the prerequisite plan adds another resource, then deploy stops before apply.
unexpected_calls="$TEST_ROOT/unexpected-calls"
if run_command "$unexpected_calls" netrias staging deploy >/dev/null 2>&1; then
  fail_test "Deploy accepted an unexpected prerequisite resource"
fi
assert_absent "$unexpected_calls" " apply "

# Given deployment has one supported operator interface.
# When the Justfile is inspected, then it exposes only plan and deploy with target and stage.
assert_contains "$JUSTFILE" "plan target stage:"
assert_contains "$JUSTFILE" "deploy target stage:"
assert_absent "$JUSTFILE" "status target stage"
assert_absent "$JUSTFILE" "plan target stage profile"

# Given bootstrap schema v2 identifies one customer account foundation.
handoff="$TEST_ROOT/foundation-handoff.json"
python3 - "$handoff" <<'PY'
import json
import sys

role = "arn:aws:iam::945365518758:role/foundation/datachord-deployer"
document = {
    "schema_version": 2,
    "target": "netrias",
    "account_id": "945365518758",
    "partition": "aws",
    "region": "us-east-2",
    "state_bucket_name": "netrias-datachord-state-945365518758-us-east-2",
    "protected_state_bucket_name": None,
    "state_key_prefix": "datachord/netrias/",
    "deployer_role_arn": role,
    "deployer_boundary_arn": "arn:aws:iam::945365518758:policy/datachord-deployer-boundary",
    "application_role_boundary_arn": "arn:aws:iam::945365518758:policy/datachord-application-role-boundary",
    "application_role_path": "/application/",
    "assume_role_policy_statement": {
        "Effect": "Allow",
        "Action": "sts:AssumeRole",
        "Resource": role,
    },
}
with open(sys.argv[1], "w", encoding="utf-8") as stream:
    json.dump(document, stream)
PY
customer_plan='{"resource_changes":[{"address":"module.data_plane.aws_dynamodb_table.cde_recommendation_cache","change":{"actions":["create"]}},{"address":"module.data_plane.aws_dynamodb_table.harmonization_cache","change":{"actions":["create"]}},{"address":"module.data_plane.aws_dynamodb_table.reference_data","change":{"actions":["create"]}},{"address":"module.data_plane.aws_s3_bucket.workflow","change":{"actions":["create"]}},{"address":"module.data_plane.aws_s3_bucket_public_access_block.workflow","change":{"actions":["create"]}}]}'
DEPLOY_SCRIPT="$CUSTOMER_DEPLOY_SCRIPT"
customer_calls="$TEST_ROOT/customer-calls"

# When customer platform is planned and deployed, then it applies only the five data-plane resources.
MOCK_FORECAST_JSON_OVERRIDE="$customer_plan" run_command \
  "$customer_calls" netrias staging plan "$handoff" >/dev/null
MOCK_FORECAST_JSON_OVERRIDE="$customer_plan" \
  MOCK_APPLICATION_JSON_OVERRIDE="$customer_plan" \
  run_command "$customer_calls" netrias staging deploy "$handoff" >/dev/null
assert_contains "$customer_calls" "customer-platform/tofu.tfstate"
assert_contains "$customer_calls" "infra/customer-platform apply"
assert_absent "$customer_calls" "codebuild"
assert_absent "$customer_calls" " ecr "
assert_absent "$customer_calls" "iam get-policy"
assert_contains "$TEST_ROOT/receipts/netrias-staging-customer-platform-outputs.json" '"DATA_CHORD_PROFILE":"hosted"'

# Given full deployment wins the atomic root selection.
# When customer deployment starts, then it stops before apply.
selected_customer_calls="$TEST_ROOT/selected-customer-calls"
MOCK_FORECAST_JSON_OVERRIDE="$customer_plan" run_command \
  "$selected_customer_calls" netrias staging plan "$handoff" >/dev/null
if MOCK_SELECTED_ROOT=full MOCK_FORECAST_JSON_OVERRIDE="$customer_plan" \
  MOCK_APPLICATION_JSON_OVERRIDE="$customer_plan" \
  run_command "$selected_customer_calls" netrias staging deploy "$handoff" >/dev/null 2>&1; then
  fail_test "Customer platform replaced the atomic full-root selection"
fi
assert_absent "$selected_customer_calls" " apply "

# Given full deployment state exists for the same target and stage.
# When customer platform plans, then it stops before OpenTofu initialization.
blocked_customer_calls="$TEST_ROOT/blocked-customer-calls"
if MOCK_FULL_STATE=1 MOCK_FORECAST_JSON_OVERRIDE="$customer_plan" run_command \
  "$blocked_customer_calls" netrias staging plan "$handoff" >/dev/null 2>&1; then
  fail_test "Customer platform accepted an existing full deployment state"
fi
assert_absent "$blocked_customer_calls" " tofu init "
DEPLOY_SCRIPT="$FULL_DEPLOY_SCRIPT"

# Given customer-platform state exists for the same target and stage.
# When full deployment plans, then it stops before OpenTofu initialization.
blocked_full_calls="$TEST_ROOT/blocked-full-calls"
if MOCK_FULL_STATE=1 run_command "$blocked_full_calls" netrias staging plan >/dev/null 2>&1; then
  fail_test "Full deployment accepted existing customer-platform state"
fi
assert_absent "$blocked_full_calls" " tofu init "

# Given the deploy command uses a full commit image tag.
# When the CodeBuild recipe is inspected, then it keeps the same full commit.
assert_contains "$BUILDSPEC" 'export IMAGE_TAG="$SOURCE_TAG"'
assert_absent "$BUILDSPEC" "cut -c1-12"

printf 'Deployment flow behavior tests passed.\n'
