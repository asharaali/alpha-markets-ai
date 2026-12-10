#!/usr/bin/env bash
# Alpha Markets — one-time (idempotent) server setup for Ubuntu 24.04.
#
#   sudo bash deploy/vultr/setup.sh [ref]                      # from a checkout
#   sudo bash /tmp/setup.sh [ref]                              # standalone copy
#   curl -fsSL <raw setup.sh URL> | sudo bash -s -- [ref]      # piped
#
# Installs Caddy (official apt repo), python3-venv, git, sqlite3; creates the `alpha` system
# user; clones the repo to /opt/alpha-markets if absent; creates /var/lib/alpha-markets;
# installs /etc/alpha-markets.env ONLY if missing; installs the systemd unit and Caddyfile;
# enables both services; then runs deploy.sh [ref]. Safe to re-run.
#
# Standalone / piped: if the sibling files (unit, Caddyfile, env example, deploy.sh) aren't
# next to this script, it first makes sure /opt/alpha-markets is a checkout that has them
# (cloning it if absent; ref = the argument, else main, else deploy/vultr if main doesn't
# carry deploy/vultr yet) and re-execs the copy in the checkout with the same arguments.
set -euo pipefail

REPO_URL=https://github.com/asharaali/alpha-markets-ai.git
APP_DIR=/opt/alpha-markets
DATA_DIR=/var/lib/alpha-markets
ENV_FILE=/etc/alpha-markets.env
UNIT=/etc/systemd/system/alpha-markets.service
CADDYFILE=/etc/caddy/Caddyfile
SIBLINGS=(alpha-markets.service Caddyfile alpha-markets.env.example deploy.sh)
FALLBACK_REF=deploy/vultr
# Piped into bash, BASH_SOURCE[0] is unset/"bash": treat that as "no siblings here".
_self="${BASH_SOURCE[0]:-}"
if [[ -n "$_self" && -f "$_self" ]]; then
  SRC="$(cd "$(dirname "$_self")" && pwd)"
else
  SRC=""
fi

log() { printf '\n==> %s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

have_siblings() {
  local dir="$1" f
  [[ -n "$dir" ]] || return 1
  for f in "${SIBLINGS[@]}"; do [[ -f "$dir/$f" ]] || return 1; done
}

# Check out <ref> in APP_DIR without ever discarding local changes: a branch is checked out
# fast-forward-only from origin, anything else (tag/SHA) detached.
checkout_in_app_dir() {
  local ref="$1" branch="${1#origin/}"
  if git -C "$APP_DIR" show-ref --verify --quiet "refs/remotes/origin/$branch"; then
    if git -C "$APP_DIR" show-ref --verify --quiet "refs/heads/$branch"; then
      git -C "$APP_DIR" checkout -q "$branch"
      git -C "$APP_DIR" merge -q --ff-only "origin/$branch" \
        || die "local $branch has diverged from origin/$branch in $APP_DIR; resolve by hand"
    else
      git -C "$APP_DIR" checkout -q -b "$branch" --track "origin/$branch"
    fi
  else
    git -C "$APP_DIR" rev-parse --verify --quiet "$ref^{commit}" >/dev/null \
      || die "unknown ref: $ref"
    git -C "$APP_DIR" checkout -q --detach "$ref"
  fi
}

# Standalone mode: get a checkout with deploy/vultr into APP_DIR, then re-exec from it.
bootstrap_checkout() {
  local ref="${1:-}" target="$APP_DIR/deploy/vultr"
  [[ -z "${ALPHA_SETUP_REEXEC:-}" ]] \
    || die "re-exec'd from $target but its sibling files are still missing"

  if ! command -v git >/dev/null 2>&1; then
    log "Installing git (needed to fetch the deploy files)"
    DEBIAN_FRONTEND=noninteractive apt-get update -q
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q git ca-certificates
  fi

  if [[ ! -d "$APP_DIR/.git" ]]; then
    [[ ! -e "$APP_DIR" ]] || [[ -z "$(ls -A "$APP_DIR")" ]] \
      || die "$APP_DIR exists but is not a git checkout; move it aside first"
    log "Sibling files not next to this script — cloning $REPO_URL to $APP_DIR"
    git clone -q "$REPO_URL" "$APP_DIR"
  else
    log "Sibling files not next to this script — using the checkout in $APP_DIR"
    git -C "$APP_DIR" fetch -q --prune --tags origin
  fi

  if ! have_siblings "$target"; then
    [[ -z "$(git -C "$APP_DIR" status --porcelain --untracked-files=no)" ]] \
      || die "$APP_DIR has local changes and lacks deploy/vultr; resolve by hand"
    if [[ -n "$ref" ]]; then
      log "Checking out $ref in $APP_DIR"
      checkout_in_app_dir "$ref"
    else
      log "Checking out main in $APP_DIR"
      checkout_in_app_dir main
      if ! have_siblings "$target" \
         && git -C "$APP_DIR" show-ref --verify --quiet "refs/remotes/origin/$FALLBACK_REF"; then
        log "main has no deploy/vultr yet — checking out $FALLBACK_REF"
        checkout_in_app_dir "$FALLBACK_REF"
      fi
    fi
  fi
  have_siblings "$target" \
    || die "the checkout in $APP_DIR has no deploy/vultr files at $(git -C "$APP_DIR" rev-parse --short HEAD); pass a ref that has them (e.g. $FALLBACK_REF)"

  log "Re-running from $target/setup.sh"
  ALPHA_SETUP_REEXEC=1 exec bash "$target/setup.sh" "$@"
}

# True if the installed Caddyfile is byte-identical to ANY committed version of ours, i.e.
# it was never hand-edited, so replacing it with the current version loses nothing.
caddyfile_is_ours_unmodified() {
  local c
  cmp -s "$SRC/Caddyfile" "$CADDYFILE" && return 0
  [[ -d "$APP_DIR/.git" ]] || return 1
  for c in $(git -C "$APP_DIR" log --format=%H --all -- deploy/vultr/Caddyfile 2>/dev/null); do
    if git -C "$APP_DIR" show "$c:deploy/vultr/Caddyfile" 2>/dev/null | cmp -s - "$CADDYFILE"; then
      return 0
    fi
  done
  return 1
}

main() {
  [[ $EUID -eq 0 ]] || die "run as root (sudo)"
  if ! have_siblings "$SRC"; then
    bootstrap_checkout "$@"   # execs; never returns
  fi
  export DEBIAN_FRONTEND=noninteractive

  log "Installing base packages"
  apt-get update -q
  apt-get install -y -q ca-certificates curl gnupg debian-keyring debian-archive-keyring \
    apt-transport-https python3-venv git sqlite3

  if [[ ! -f /etc/apt/sources.list.d/caddy-stable.list ]]; then
    log "Adding the official Caddy apt repository"
    curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
      | gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
      > /etc/apt/sources.list.d/caddy-stable.list
    chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg \
      /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -q
  fi
  apt-get install -y -q caddy

  if ! id alpha >/dev/null 2>&1; then
    log "Creating system user alpha"
    useradd --system --user-group --home-dir "$DATA_DIR" --no-create-home \
      --shell /usr/sbin/nologin alpha
  fi

  if [[ ! -d "$APP_DIR/.git" ]]; then
    log "Cloning $REPO_URL to $APP_DIR"
    git clone "$REPO_URL" "$APP_DIR"
  fi

  log "Preparing $DATA_DIR"
  install -d -o alpha -g alpha -m 750 "$DATA_DIR"

  if [[ ! -f "$ENV_FILE" ]]; then
    log "Installing $ENV_FILE from the example (edit secrets with: sudo nano $ENV_FILE)"
    install -o root -g root -m 600 "$SRC/alpha-markets.env.example" "$ENV_FILE"
  else
    log "$ENV_FILE exists — left untouched"
    chown root:root "$ENV_FILE"; chmod 600 "$ENV_FILE"
  fi

  log "Installing systemd unit"
  install -o root -g root -m 644 "$SRC/alpha-markets.service" "$UNIT"
  systemctl daemon-reload

  # Only replace Caddy's stock config or an unmodified copy of any version of ours; a
  # hand-edited Caddyfile is kept.
  if [[ ! -f "$CADDYFILE" ]] || ! grep -q "Alpha Markets" "$CADDYFILE" \
     || caddyfile_is_ours_unmodified; then
    log "Installing Caddyfile"
    [[ -f "$CADDYFILE" ]] && ! grep -q "Alpha Markets" "$CADDYFILE" \
      && cp "$CADDYFILE" "$CADDYFILE.dist.bak"
    install -o root -g root -m 644 "$SRC/Caddyfile" "$CADDYFILE"
  else
    log "$CADDYFILE was edited on this box — left untouched (compare with $SRC/Caddyfile)"
  fi
  caddy validate --config "$CADDYFILE" --adapter caddyfile

  if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
    log "ufw is active — allowing 80/tcp and 443/tcp"
    ufw allow 80/tcp
    ufw allow 443/tcp
  fi

  log "Enabling services"
  systemctl enable caddy alpha-markets
  systemctl reload-or-restart caddy

  log "Running deploy.sh ${1:-}"
  bash "$SRC/deploy.sh" "$@"

  cat <<EOF

Setup complete.
  Secrets:  sudo nano $ENV_FILE && sudo systemctl restart alpha-markets
  Logs:     journalctl -u alpha-markets -f
  Account:  see deploy/vultr/README.md ("Create your login")
EOF
}

main "$@"
exit $?
