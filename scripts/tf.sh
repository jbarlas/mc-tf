#!/usr/bin/env bash
# Run terraform with credentials from ONE gcloud configuration only (default:
# "personal"), without touching application-default credentials or the active
# gcloud configuration of other shells.
#
#   ./scripts/tf.sh init -backend-config=backend.hcl
#   ./scripts/tf.sh plan
#
# The access token lives only in this process's environment and expires after
# about an hour; just rerun.
set -euo pipefail

CONFIG="${MC_GCLOUD_CONFIG:-personal}"

if ! gcloud config configurations describe "$CONFIG" >/dev/null 2>&1; then
  echo "gcloud configuration '$CONFIG' not found. See README > Credentials." >&2
  exit 1
fi

# Never let other credential sources leak in.
unset GOOGLE_APPLICATION_CREDENTIALS GOOGLE_CREDENTIALS GOOGLE_CLOUD_KEYFILE_JSON \
  GOOGLE_IMPERSONATE_SERVICE_ACCOUNT GOOGLE_PROJECT GOOGLE_CLOUD_PROJECT CLOUDSDK_CORE_PROJECT

export CLOUDSDK_ACTIVE_CONFIG_NAME="$CONFIG"
ACCOUNT="$(gcloud config get account 2>/dev/null)"
PROJECT="$(gcloud config get project 2>/dev/null)"
echo "tf.sh: gcloud configuration '$CONFIG' (account ${ACCOUNT:-?}, project ${PROJECT:-?})" >&2

GOOGLE_OAUTH_ACCESS_TOKEN="$(gcloud auth print-access-token)"
export GOOGLE_OAUTH_ACCESS_TOKEN

cd "$(dirname "$0")/.."
exec terraform "$@"
