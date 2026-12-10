#!/usr/bin/env bash
# Alpha Markets — one-time (idempotent) server setup for Ubuntu 24.04.
#
#   sudo bash deploy/vultr/setup.sh [ref]
#
# Installs Caddy (official apt repo), python3-venv, git, sqlite3; creates the `alpha` system
# user; clones the repo to /opt/alpha-markets if absent; creates /var/lib/alpha-markets;
# installs /etc/alpha-markets.env ONLY if missing; installs the systemd unit and Caddyfile;
# enables both services; then runs deploy.sh [ref]. Safe to re-run.
set -euo pipefail

REPO_URL=https://github.com/asharaali/alpha-markets-ai.git
APP_DIR=/opt/alpha-markets
DATA_DIR=/var/lib/alpha-markets
ENV_FILE=/etc/alpha-markets.env
UNIT=/etc/systemd/system/alpha-markets.service
CADDYFILE=/etc/caddy/Caddyfile
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log() { printf '\n==> %s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

main() {
  [[ $EUID -eq 0 ]] || die "run as root (sudo)"
  for f in alpha-markets.service Caddyfile alpha-markets.env.example deploy.sh; do
    [[ -f "$SRC/$f" ]] || die "missing $SRC/$f — run this from a checkout of the repo"
  done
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

  # Only replace Caddy's stock config or our own unmodified copy; a hand-edited Caddyfile
  # (e.g. HTTPS block enabled) is kept.
  if [[ ! -f "$CADDYFILE" ]] || ! grep -q "Alpha Markets" "$CADDYFILE" \
     || cmp -s "$SRC/Caddyfile" "$CADDYFILE"; then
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
