#!/usr/bin/env bash
# Run terraform with credentials from the `personal` gcloud configuration ONLY.
#
#   ./scripts/tf.sh init -backend-config=backend.hcl
#   ./scripts/tf.sh plan
#
# Guards (it refuses to run otherwise):
#   - the gcloud configuration named `personal` exists and has an account;
#   - that configuration's project equals gcp_project in terraform.tfvars.
# Terraform itself then checks the project number (expected_project_number).
#
# The access token is short-lived (~1 h) and lives only in this process's
# environment: TF_VAR_google_access_token for the provider (which never falls
# back to application-default credentials) and GOOGLE_OAUTH_ACCESS_TOKEN for
# the GCS state backend. Other credential variables are cleared.
set -euo pipefail

CONFIG=personal
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TFVARS="$ROOT/terraform.tfvars"

die() { echo "tf.sh: $*" >&2; exit 1; }

gcloud config configurations describe "$CONFIG" >/dev/null 2>&1 \
  || die "gcloud configuration '$CONFIG' not found. See README > Setup > Credentials."

# Never let other credential sources leak in.
unset GOOGLE_APPLICATION_CREDENTIALS GOOGLE_CREDENTIALS GOOGLE_CLOUD_KEYFILE_JSON \
  GCLOUD_KEYFILE_JSON GOOGLE_IMPERSONATE_SERVICE_ACCOUNT GOOGLE_OAUTH_ACCESS_TOKEN \
  GOOGLE_PROJECT GOOGLE_CLOUD_PROJECT GCLOUD_PROJECT CLOUDSDK_CORE_PROJECT \
  CLOUDSDK_CORE_ACCOUNT CLOUDSDK_AUTH_ACCESS_TOKEN_FILE TF_VAR_google_access_token
export CLOUDSDK_ACTIVE_CONFIG_NAME="$CONFIG"

ACTIVE="$(gcloud info --format='value(config.active_config_name)' 2>/dev/null || true)"
[ "$ACTIVE" = "$CONFIG" ] || die "active gcloud configuration is '$ACTIVE', expected '$CONFIG'."

ACCOUNT="$(gcloud config get account 2>/dev/null || true)"
PROJECT="$(gcloud config get project 2>/dev/null || true)"
[ -n "$ACCOUNT" ] || die "configuration '$CONFIG' has no account: gcloud auth login --configuration $CONFIG"
[ -n "$PROJECT" ] || die "configuration '$CONFIG' has no project: gcloud config set project ID --configuration $CONFIG"

[ -f "$TFVARS" ] || die "terraform.tfvars not found (copy terraform.tfvars.example)."
TF_PROJECT="$(sed -nE 's/^[[:space:]]*gcp_project[[:space:]]*=[[:space:]]*"([^"]*)".*/\1/p' "$TFVARS" | tail -n1)"
[ -n "$TF_PROJECT" ] || die "gcp_project not set in terraform.tfvars."
[ "$TF_PROJECT" = "$PROJECT" ] \
  || die "gcp_project in terraform.tfvars ($TF_PROJECT) != project of configuration '$CONFIG' ($PROJECT). Refusing."

echo "tf.sh: configuration '$CONFIG', account $ACCOUNT, project $PROJECT" >&2

TOKEN="$(gcloud auth print-access-token)"
[ -n "$TOKEN" ] || die "could not get an access token for '$CONFIG'."
export TF_VAR_google_access_token="$TOKEN"
export GOOGLE_OAUTH_ACCESS_TOKEN="$TOKEN"

cd "$ROOT"
exec terraform "$@"
