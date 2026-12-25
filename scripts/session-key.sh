#!/usr/bin/env bash
# Store a new random key for the start page's 24-hour sign-in sessions, in Secret Manager.
#
#   $(./scripts/tf.sh output -raw session_key_cmd)
#   # which is: ./scripts/session-key.sh --project PROJECT --configuration CONFIG [--yes]
#
# Run it once after setting up Google sign-in (Terraform creates the secret mc-session-key
# empty), and again whenever you want to SIGN EVERYBODY OUT: a new key makes every session
# the old one signed worthless. The page picks the new key up within about 5 minutes
# (a sign-in made 30 seconds or more after the rotation already gets the new one).
#
# The key is 48 random bytes from Python's `secrets` module, written as 64 URL-safe
# characters straight into gcloud's standard input. It is never printed, never in a
# variable, an argument, a file or shell history, and never in Terraform state.
# Afterwards every older version is destroyed (so it can't be switched back on, and the
# secret stays at one active version: within Secret Manager's free tier).
#
# Needs gcloud and python3. Makes Google API calls in the project you pass, as the account
# of the gcloud configuration you pass; nothing else.
set -euo pipefail
set +x

SECRET=mc-session-key
PROJECT="" CONFIG="" YES=""
die() { echo "session-key.sh: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --project) PROJECT="${2:-}"; shift 2 ;;
    --configuration) CONFIG="${2:-}"; shift 2 ;;
    --yes) YES=1; shift ;;
    -h|--help) sed -n '2,19p' "$0"; exit 0 ;;
    *) die "unknown argument: $1 (see --help)" ;;
  esac
done
[ -n "$PROJECT" ] && [ -n "$CONFIG" ] || die "pass --project and --configuration (./scripts/tf.sh output -raw session_key_cmd prints them)"
command -v gcloud >/dev/null || die "gcloud not found"
python3 -c 'import secrets' 2>/dev/null || die "python3 not found (it makes the key)"

g() { gcloud --project "$PROJECT" --configuration "$CONFIG" "$@"; }

g secrets describe "$SECRET" --format='value(name)' >/dev/null \
  || die "secret $SECRET not found: set up Google sign-in (google_oauth_client_id) and apply first"

OLD="$(g secrets versions list "$SECRET" --filter='state!=DESTROYED' --format='value(name.basename())')"
if [ -n "$OLD" ] && [ -z "$YES" ]; then
  [ -t 0 ] || die "a session key exists; replacing it signs everybody out. Run it in a terminal, or pass --yes"
  read -r -p "A session key exists. Replacing it signs EVERYBODY out (you too). Continue? [y/N] " ANSWER || ANSWER=""
  case "$ANSWER" in y|Y|yes|YES) ;; *) echo "Nothing changed."; exit 1 ;; esac
fi

NEW="$(python3 -c 'import secrets, sys; sys.stdout.write(secrets.token_urlsafe(48))' \
  | g secrets versions add "$SECRET" --data-file=- --format='value(name.basename())')"
[ -n "$NEW" ] || die "no new version was created (the old key, if any, is untouched)"
STATE="$(g secrets versions describe "$NEW" --secret "$SECRET" --format='value(state)')"
[ "$STATE" = "ENABLED" ] || die "new version $NEW is $STATE, not ENABLED; old versions were left alone"
echo "Stored a new session key (version $NEW). The value was not shown and is not kept anywhere else."

for v in $OLD; do
  [ "$v" = "$NEW" ] && continue
  g secrets versions destroy "$v" --secret "$SECRET" --quiet >/dev/null
  echo "Destroyed old version $v."
done
[ -z "$OLD" ] || echo "Everybody signed in with the old key is signed out within about 5 minutes."
