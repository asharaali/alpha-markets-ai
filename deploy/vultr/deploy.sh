#!/usr/bin/env bash
# Alpha Markets — deploy a git ref to this box.
#
#   sudo bash /opt/alpha-markets/deploy/vultr/deploy.sh [ref]
#
# ref: a branch name (main, terminal, origin/terminal), a tag, or a commit SHA.
#      Default: the branch the checkout is currently on, fast-forwarded to origin.
#
# Never force-pushes, never resets: branches are fast-forward only, tags/SHAs are checked
# out detached. A dirty working tree aborts the deploy rather than being overwritten.
set -euo pipefail

APP_DIR=/opt/alpha-markets
VENV=/opt/alpha-markets/venv
SERVICE=alpha-markets
HEALTH_URL=http://127.0.0.1:8000/api/health
HEALTH_TIMEOUT=90

log() { printf '\n==> %s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

checkout_ref() {
  local ref="$1" branch
  git -C "$APP_DIR" fetch --prune --tags origin

  if [[ -z "$ref" ]]; then
    branch=$(git -C "$APP_DIR" symbolic-ref --short -q HEAD) \
      || die "checkout is detached; pass a ref explicitly (e.g. deploy.sh main)"
  else
    branch="${ref#origin/}"
    if ! git -C "$APP_DIR" show-ref --verify --quiet "refs/remotes/origin/$branch"; then
      branch=""
    fi
  fi

  if [[ -n "$branch" ]]; then
    log "Deploying branch $branch (fast-forward to origin/$branch)"
    if git -C "$APP_DIR" show-ref --verify --quiet "refs/heads/$branch"; then
      git -C "$APP_DIR" checkout "$branch"
    else
      git -C "$APP_DIR" checkout -b "$branch" --track "origin/$branch"
    fi
    git -C "$APP_DIR" merge --ff-only "origin/$branch" \
      || die "local $branch has diverged from origin/$branch; resolve by hand"
  else
    git -C "$APP_DIR" rev-parse --verify --quiet "$ref^{commit}" >/dev/null \
      || die "unknown ref: $ref"
    log "Deploying $ref (detached)"
    git -C "$APP_DIR" checkout --detach "$ref"
  fi
}

main() {
  [[ $EUID -eq 0 ]] || die "run as root (sudo)"
  [[ -d "$APP_DIR/.git" ]] || die "$APP_DIR is not a git checkout; run setup.sh first"

  if [[ -n "$(git -C "$APP_DIR" status --porcelain --untracked-files=no)" ]]; then
    git -C "$APP_DIR" status --short --untracked-files=no
    die "working tree in $APP_DIR has local changes; refusing to deploy over them"
  fi

  checkout_ref "${1:-}"

  if [[ ! -x "$VENV/bin/python" ]]; then
    log "Creating venv at $VENV"
    python3 -m venv "$VENV"
  fi
  log "Installing Python dependencies"
  "$VENV/bin/pip" install --quiet --disable-pip-version-check --upgrade pip
  "$VENV/bin/pip" install --quiet --disable-pip-version-check -r "$APP_DIR/backend/requirements.txt"

  log "Restarting $SERVICE"
  systemctl restart "$SERVICE"

  log "Waiting for $HEALTH_URL (up to ${HEALTH_TIMEOUT}s)"
  local deadline=$((SECONDS + HEALTH_TIMEOUT)) ok=""
  while (( SECONDS < deadline )); do
    if curl -fsS --max-time 5 "$HEALTH_URL" >/dev/null 2>&1; then ok=1; break; fi
    sleep 2
  done

  echo
  systemctl --no-pager --lines=0 status "$SERVICE" || true
  echo
  echo "Deployed: $(git -C "$APP_DIR" log -1 --format='%h %s')"
  if [[ -n "$ok" ]]; then
    echo "Health:   OK  ($(curl -fsS --max-time 5 "$HEALTH_URL"))"
  else
    echo "Health:   FAILED after ${HEALTH_TIMEOUT}s — check: journalctl -u $SERVICE -n 100 --no-pager"
    exit 1
  fi
}

# Wrapped in main and exited explicitly: bash reads scripts lazily, and the checkout above
# can rewrite this very file mid-run.
main "$@"
exit $?
