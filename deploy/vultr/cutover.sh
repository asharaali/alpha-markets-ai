#!/usr/bin/env bash
# Alpha Markets — move Render's data (/var/data) onto the Vultr VPS.
#
# Run from a WORKSTATION (e.g. the Mac) that can ssh to BOTH Render and the VPS:
#
#   bash deploy/vultr/cutover.sh --yes
#   RENDER_SSH=srv-xxx@ssh.oregon.render.com VPS_SSH=deploy@1.2.3.4 bash deploy/vultr/cutover.sh --yes
#
# The data streams Render -> workstation -> VPS over the two ssh connections; neither
# server needs a key for the other. Nothing is written on the workstation.
#
# Steps:
#   (a) Render: online sqlite backup of /var/data/alpha.db (source opened read-only) into
#       /tmp/amsnap/alpha.db, integrity_check, row counts.
#   (b) Stream tar (snapshot alpha.db + /var/data/feed_cache + /var/data/pnl, never the
#       -wal/-shm files) | gzip -1  into  VPS:/var/lib/alpha-markets-staging.
#   (c) VPS: integrity_check == ok on the staged copy, row counts must equal Render's.
#   (d) VPS: stop the service, move the current alpha.db{,-wal,-shm}, feed_cache, pnl into
#       /var/lib/alpha-markets/pre-cutover-<UTC timestamp>/, copy staging in, chown, start,
#       wait for /api/health, print final row counts. Any failure here rolls back to the
#       pre-cutover files and restarts the service.
#   (e) Render: rm -rf /tmp/amsnap (also on failure / Ctrl-C, via trap).
#
# Never changes Render settings or env vars (it reads JOBS_ENABLED only, to refuse while
# Render's jobs are still on), never prints secrets, never deletes the VPS's old data (it
# is moved to the pre-cutover dir). Re-runnable: each run makes a fresh snapshot, a fresh
# staging dir and a new pre-cutover backup.
#
# Requirements:
#   - ssh to RENDER_SSH works non-interactively (key in your agent / ~/.ssh/config).
#   - ssh to VPS_SSH works non-interactively and that user has passwordless sudo
#     (or use VPS_SSH=root@<ip>).
#   - Render's JOBS_ENABLED is false (README "Cutover" step 1). Override: ALLOW_RENDER_JOBS=1.
#
# Env / args:
#   --yes                    required; without it the script only prints the plan.
#   RENDER_SSH               default srv-dag6mse7bikc738uu4e0@ssh.oregon.render.com
#   VPS_SSH                  default deploy@140.82.9.209
#   RENDER_DATA              default /var/data
#   RENDER_PYTHON            default python3
set -euo pipefail

RENDER_SSH="${RENDER_SSH:-srv-dag6mse7bikc738uu4e0@ssh.oregon.render.com}"
VPS_SSH="${VPS_SSH:-deploy@140.82.9.209}"
RENDER_DATA="${RENDER_DATA:-/var/data}"
RENDER_PYTHON="${RENDER_PYTHON:-python3}"
RENDER_SNAP=/tmp/amsnap
DATA_DIR=/var/lib/alpha-markets
STAGING=/var/lib/alpha-markets-staging
SERVICE=alpha-markets
ENV_FILE=/etc/alpha-markets.env
HEALTH_URL=http://127.0.0.1:8000/api/health
HEALTH_TIMEOUT=120

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=15 -o ServerAliveCountMax=8)

log()  { printf '\n==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

render() { ssh "${SSH_OPTS[@]}" "$RENDER_SSH" "$@"; }
vps()    { ssh "${SSH_OPTS[@]}" "$VPS_SSH" "$@"; }

# ---------------------------------------------------------------------------------------
# Python helpers (sent over ssh stdin; argv carries the parameters)
# ---------------------------------------------------------------------------------------

# Prints "integrity <result>" (if asked) and "count <table> <rows>" for every table.
# Exit 3 if integrity_check isn't "ok". Opens the DB read-only.
# shellcheck disable=SC2016
COUNT_PY='
import sqlite3, sys
path, check = sys.argv[1], sys.argv[2] == "check"
con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=30)
bad = False
if check:
    rows = [r[0] for r in con.execute("PRAGMA integrity_check")]
    res = "ok" if rows == ["ok"] else "; ".join(map(str, rows[:5]))
    print("integrity", res)
    bad = res != "ok"
names = [r[0] for r in con.execute(
    "SELECT name FROM sqlite_master WHERE type = ? AND name NOT LIKE ? ORDER BY name",
    ("table", "sqlite_%"))]
for n in names:
    q = "\"" + n.replace("\"", "\"\"") + "\""
    print("count", n, con.execute("SELECT COUNT(*) FROM " + q).fetchone()[0])
con.close()
sys.exit(3 if bad else 0)
'

# Online backup on Render: read-only source, 2000 pages per step, 20ms pause between steps
# so the live app keeps getting the lock. The snapshot is switched to rollback-journal mode
# so it's a single self-contained file (the app turns WAL back on when it opens it).
# shellcheck disable=SC2016
SNAPSHOT_PY='
import os, shutil, sqlite3, sys, time
src_path, dst_dir = sys.argv[1], sys.argv[2]
dst_path = os.path.join(dst_dir, "alpha.db")
if not os.path.isfile(src_path):
    sys.exit("source DB not found: " + src_path)
need = sum(os.path.getsize(p) for p in (src_path, src_path + "-wal") if os.path.exists(p))
free = shutil.disk_usage(dst_dir).free
print("source  %.1f MB (db+wal), free in %s: %.1f MB" % (need / 1e6, dst_dir, free / 1e6))
if free < need * 1.2 + 50e6:
    sys.exit("not enough free space in " + dst_dir)
for suffix in ("", "-wal", "-shm", "-journal"):
    if os.path.exists(dst_path + suffix):
        os.remove(dst_path + suffix)
t0 = time.time()
src = sqlite3.connect("file:%s?mode=ro" % src_path, uri=True, timeout=30)
dst = sqlite3.connect(dst_path)
src.backup(dst, pages=2000, sleep=0.02)
src.close()
dst.execute("PRAGMA journal_mode=DELETE")
dst.close()
print("backup  %.1f MB in %.1fs -> %s" % (os.path.getsize(dst_path) / 1e6, time.time() - t0, dst_path))
'

# ---------------------------------------------------------------------------------------

usage_plan() {
  cat <<EOF
Alpha Markets cutover: Render -> VPS

  Render:  $RENDER_SSH   (data: $RENDER_DATA, snapshot: $RENDER_SNAP)
  VPS:     $VPS_SSH      (data: $DATA_DIR, staging: $STAGING)

  The VPS service '$SERVICE' is STOPPED for the swap. Its current alpha.db, feed_cache and
  pnl are moved (not deleted) to $DATA_DIR/pre-cutover-<timestamp>/.
  Render is only read from; its settings and env vars are never changed.

Re-run with --yes to do it.
EOF
}

RENDER_SNAP_CREATED=""
cleanup() {
  local rc=$?
  if [[ -n "$RENDER_SNAP_CREATED" ]]; then
    log "(e) Removing $RENDER_SNAP on Render"
    if render "rm -rf $RENDER_SNAP" </dev/null; then
      echo "removed"
    else
      warn "could not remove $RENDER_SNAP on Render; do it by hand: ssh $RENDER_SSH 'rm -rf $RENDER_SNAP'"
    fi
  fi
  if (( rc != 0 )); then
    printf '\nCUTOVER FAILED (exit %d). See the messages above.\n' "$rc" >&2
  fi
  exit "$rc"
}

counts_only() { grep '^count ' || true; }

# ---------------------------------------------------------------------------------------

preflight() {
  log "Preflight: ssh to Render ($RENDER_SSH)"
  render "true" </dev/null \
    || die "can't ssh to $RENDER_SSH non-interactively (BatchMode). Load the key into your agent / ~/.ssh/config."
  # One remote round-trip: tools, data paths, and Render's JOBS_ENABLED (a non-secret flag;
  # nothing else from the environment is read).
  local info
  info=$(render "command -v $RENDER_PYTHON >/dev/null && echo py=yes || echo py=no;
                 tar --version 2>/dev/null | head -n1 | grep -q 'GNU tar' && echo tar=gnu || echo tar=other;
                 command -v gzip >/dev/null && echo gzip=yes || echo gzip=no;
                 test -f $RENDER_DATA/alpha.db && echo db=yes || echo db=no;
                 test -d $RENDER_DATA/feed_cache && echo feed_cache=yes || echo feed_cache=no;
                 test -d $RENDER_DATA/pnl && echo pnl=yes || echo pnl=no;
                 echo jobs=\${JOBS_ENABLED-unset}" </dev/null) \
    || die "preflight command failed on Render"
  grep -qx 'py=yes' <<<"$info"   || die "$RENDER_PYTHON not found on Render"
  grep -qx 'tar=gnu' <<<"$info"  || die "GNU tar not found on Render"
  grep -qx 'gzip=yes' <<<"$info" || die "gzip not found on Render"
  grep -qx 'db=yes' <<<"$info"   || die "$RENDER_DATA/alpha.db not found on Render"
  grep -qx 'feed_cache=yes' <<<"$info" || warn "$RENDER_DATA/feed_cache missing on Render (skipped)"
  grep -qx 'pnl=yes' <<<"$info"        || warn "$RENDER_DATA/pnl missing on Render (skipped)"

  local jobs
  jobs=$(sed -n 's/^jobs=//p' <<<"$info" | tr '[:upper:]' '[:lower:]')
  echo "Render JOBS_ENABLED: $jobs"
  case "$jobs" in
    0|false|no|off) ;;
    *)
      if [[ "${ALLOW_RENDER_JOBS:-}" == 1 ]]; then
        warn "Render's jobs look ON; continuing because ALLOW_RENDER_JOBS=1. Writes on Render after the snapshot are lost."
      else
        die "Render's JOBS_ENABLED is '$jobs' (default is on). Set it to false on Render first (README Cutover step 1), or override with ALLOW_RENDER_JOBS=1."
      fi ;;
  esac

  log "Preflight: ssh to VPS ($VPS_SSH)"
  vps "true" </dev/null || die "can't ssh to $VPS_SSH non-interactively"
  vps "sudo -n true" </dev/null \
    || die "$VPS_SSH has no passwordless sudo; use VPS_SSH=root@<ip> or add a NOPASSWD rule"
  vps "sudo -n bash -c 'id alpha >/dev/null && test -d $DATA_DIR && test -f $ENV_FILE \
        && systemctl cat $SERVICE >/dev/null && command -v python3 >/dev/null && command -v curl >/dev/null'" </dev/null \
    || die "VPS isn't set up (alpha user, $DATA_DIR, $ENV_FILE, $SERVICE unit, python3, curl). Run setup.sh first."
  echo "ok"
}

snapshot_on_render() {
  log "(a) Snapshot on Render: $RENDER_DATA/alpha.db -> $RENDER_SNAP/alpha.db"
  RENDER_SNAP_CREATED=1
  render "rm -rf $RENDER_SNAP && mkdir -m 700 $RENDER_SNAP" </dev/null
  render "$RENDER_PYTHON - $RENDER_DATA/alpha.db $RENDER_SNAP" <<<"$SNAPSHOT_PY"

  local out
  out=$(render "$RENDER_PYTHON - $RENDER_SNAP/alpha.db check" <<<"$COUNT_PY") \
    || { printf '%s\n' "$out"; die "integrity_check FAILED on the Render snapshot"; }
  printf '%s\n' "$out"
  RENDER_COUNTS=$(counts_only <<<"$out")
}

stream_to_vps() {
  log "(b) Streaming snapshot + feed_cache + pnl -> $VPS_SSH:$STAGING"
  # Remote script for Render. Parameters are prepended with printf %q.
  # tar exit 1 = "a file changed while being read" (feed_cache is live): accepted.
  local render_script
  render_script="$(printf 'SNAP=%q\nDATA=%q\n' "$RENDER_SNAP" "$RENDER_DATA")"$'\n'
  render_script+=$(cat <<'EOS'
set -o pipefail
set -- -C "$SNAP" alpha.db
for d in feed_cache pnl; do
  [ -d "$DATA/$d" ] && set -- "$@" -C "$DATA" "$d"
done
{
  tar -cf - --exclude='alpha.db-wal' --exclude='alpha.db-shm' --exclude='*.db-wal' \
      --exclude='*.db-shm' --warning=no-file-changed "$@"
  rc=$?
  [ "$rc" -le 1 ]
} | gzip -1
EOS
)
  local t0=$SECONDS
  render "bash -s" <<<"$render_script" \
    | vps "sudo -n bash -c 'set -euo pipefail; rm -rf $STAGING; install -d -o root -g root -m 700 $STAGING; tar -xzf - -C $STAGING'"
  local secs=$((SECONDS - t0))
  echo "transfer took ${secs}s"
  vps "sudo -n du -sh $STAGING $STAGING/alpha.db" </dev/null || true
  vps "sudo -n bash -c 'ls -A $STAGING'" </dev/null
}

verify_staging() {
  log "(c) Verifying the staged copy on the VPS"
  local out
  out=$(vps "sudo -n python3 - $STAGING/alpha.db check" <<<"$COUNT_PY") \
    || { printf '%s\n' "$out"; die "integrity_check FAILED on the staged copy (VPS data untouched)"; }
  printf '%s\n' "$out"
  grep -qx 'integrity ok' <<<"$out" || die "integrity_check did not return ok"
  STAGED_COUNTS=$(counts_only <<<"$out")
  if [[ "$STAGED_COUNTS" != "$RENDER_COUNTS" ]]; then
    diff <(printf '%s\n' "$RENDER_COUNTS") <(printf '%s\n' "$STAGED_COUNTS") || true
    die "staged row counts differ from the Render snapshot (VPS data untouched)"
  fi
  grep -q '^count users ' <<<"$STAGED_COUNTS" || die "no users table in the snapshot — wrong DB?"
  echo "row counts match Render (main tables):"
  grep -E '^count (users|predictions|positions|parlays|journal|calls|picks) ' <<<"$STAGED_COUNTS" \
    | sed 's/^count /  /' || true
  if grep -qx 'count users 0' <<<"$STAGED_COUNTS"; then
    warn "users table is EMPTY in Render's DB — you'll have to create a login on the VPS"
  fi
}

swap_on_vps() {
  log "(d) Swapping data on the VPS (service is stopped during the swap)"
  local vps_script
  vps_script="$(printf 'DATA=%q\nSTAGING=%q\nSERVICE=%q\nENV_FILE=%q\nHEALTH_URL=%q\nHEALTH_TIMEOUT=%q\n' \
    "$DATA_DIR" "$STAGING" "$SERVICE" "$ENV_FILE" "$HEALTH_URL" "$HEALTH_TIMEOUT")"$'\n'
  vps_script+="COUNT_PY=$(printf '%q' "$COUNT_PY")"$'\n'
  # NOTE: this runs under `bash -s`, i.e. the script itself arrives on stdin, so every
  # command that could read stdin gets </dev/null.
  vps_script+=$(cat <<'EOS'
set -euo pipefail
TS=$(date -u +%Y%m%dT%H%M%SZ)
BACKUP="$DATA/pre-cutover-$TS"
STAGED_ITEMS=()
MOVED=()
STAGE=pre
PYFILE=$(mktemp /tmp/amcount.XXXXXX)
printf '%s' "$COUNT_PY" >"$PYFILE"
chmod 644 "$PYFILE"

[[ -f "$STAGING/alpha.db" ]] || { echo "ERROR: $STAGING/alpha.db missing"; exit 1; }
while IFS= read -r -d '' p; do STAGED_ITEMS+=("$(basename "$p")"); done \
  < <(find "$STAGING" -mindepth 1 -maxdepth 1 -print0)

need_kb=$(du -sk "$STAGING" | cut -f1)
avail_kb=$(df -Pk "$DATA" | awk 'NR==2 {print $4}')
if (( avail_kb < need_kb + need_kb / 5 + 51200 )); then
  echo "ERROR: not enough disk space in $DATA (need ~$((need_kb / 1024)) MB, have $((avail_kb / 1024)) MB)"
  exit 1
fi

rollback() {
  echo
  echo "!!! Swap failed — rolling back to the pre-cutover files in $BACKUP"
  systemctl stop "$SERVICE" </dev/null || true
  local item
  # Before the copy started, everything still in DATA is original data: delete nothing.
  # After it started, remove only what came from staging (plus SQLite side files the app
  # made for the new DB); everything we moved aside comes back below.
  if [[ "$STAGE" != stopped ]]; then
    for item in "${STAGED_ITEMS[@]}" alpha.db-wal alpha.db-shm alpha.db-journal; do
      rm -rf -- "${DATA:?}/$item"
    done
  fi
  for item in "${MOVED[@]}"; do
    mv -- "$BACKUP/$item" "$DATA/$item"
  done
  chown -R alpha:alpha "$DATA"
  systemctl start "$SERVICE" </dev/null || true
  echo "Rolled back. The staged copy is still in $STAGING for another try."
}

on_exit() {
  local rc=$?
  rm -f "$PYFILE"
  if (( rc != 0 )) && [[ "$STAGE" != pre ]]; then rollback || echo "!!! ROLLBACK ALSO FAILED — inspect $DATA and $BACKUP by hand"; fi
  exit "$rc"
}
trap on_exit EXIT

if grep -Eq '^[[:space:]]*SITE_SECRET=[^[:space:]]' "$ENV_FILE"; then SECRET_ENV=set; else SECRET_ENV=empty; fi

echo "stopping $SERVICE"
STAGE=stopped
systemctl stop "$SERVICE" </dev/null

install -d -o root -g root -m 700 "$BACKUP"
for item in alpha.db alpha.db-wal alpha.db-shm alpha.db-journal feed_cache pnl; do
  if [[ -e "$DATA/$item" ]]; then mv -- "$DATA/$item" "$BACKUP/"; MOVED+=("$item"); fi
done
# .secret: the Render data dir has none, so the VPS's own .secret normally stays exactly
# where it is. Only if a .secret WAS staged does it replace the local one (old one backed up).
if [[ -e "$STAGING/.secret" && -e "$DATA/.secret" ]]; then
  mv -- "$DATA/.secret" "$BACKUP/"; MOVED+=(.secret)
  SECRET_SRC="copied from Render (previous VPS .secret in $BACKUP)"
elif [[ -e "$STAGING/.secret" ]]; then
  SECRET_SRC="copied from Render"
elif [[ -e "$DATA/.secret" ]]; then
  SECRET_SRC="kept the VPS's existing .secret"
else
  SECRET_SRC="none yet (the app will generate one)"
fi
echo "moved aside: ${MOVED[*]:-(nothing)} -> $BACKUP"

STAGE=copying
cp -a -- "$STAGING/." "$DATA/"
chown -R alpha:alpha "$DATA"
chmod 750 "$DATA"
chmod 700 "$BACKUP"

echo "starting $SERVICE"
STAGE=started
systemctl start "$SERVICE" </dev/null

echo "waiting for $HEALTH_URL (up to ${HEALTH_TIMEOUT}s)"
deadline=$((SECONDS + HEALTH_TIMEOUT)); ok=""
while (( SECONDS < deadline )); do
  if curl -fsS --max-time 5 "$HEALTH_URL" </dev/null >/dev/null 2>&1; then ok=1; break; fi
  sleep 2
done
if [[ -z "$ok" ]]; then
  echo "ERROR: health check failed after ${HEALTH_TIMEOUT}s. Last log lines:"
  journalctl -u "$SERVICE" -n 40 --no-pager </dev/null || true
  exit 1
fi
STAGE=done
echo "health: OK"

echo "final row counts (live DB, read as alpha):"
runuser -u alpha -- python3 "$PYFILE" "$DATA/alpha.db" nocheck </dev/null
echo
echo "SITE_SECRET in $ENV_FILE: $SECRET_ENV"
echo ".secret: $SECRET_SRC"
if [[ "$SECRET_ENV" == empty ]]; then
  echo "NOTE: SITE_SECRET is empty, so the VPS signs cookies with its own .secret: logins"
  echo "      made on Render are NOT valid here. Set SITE_SECRET to Render's value (README)."
fi
echo "JOBS_ENABLED on the VPS: $(sed -n 's/^[[:space:]]*JOBS_ENABLED=//p' "$ENV_FILE" | tail -n1)"
echo "pre-cutover backup: $BACKUP"
echo "staging (safe to delete once happy): $STAGING"
EOS
)
  local rc=0
  vps "sudo -n bash -s" <<<"$vps_script" || rc=$?
  (( rc == 0 )) || die "swap on the VPS failed (exit $rc); it rolled back — see above"
}

main() {
  local yes=""
  for a in "$@"; do
    case "$a" in
      --yes) yes=1 ;;
      -h|--help) usage_plan; exit 0 ;;
      *) die "unknown argument: $a (only --yes is accepted; configure with env vars)" ;;
    esac
  done
  if [[ -z "$yes" ]]; then usage_plan; exit 1; fi
  [[ $EUID -ne 0 ]] || warn "running as root locally; your ssh keys/agent may not be available"

  trap cleanup EXIT
  trap 'exit 130' INT TERM
  local t0=$SECONDS

  preflight
  snapshot_on_render
  stream_to_vps
  verify_staging
  swap_on_vps

  log "Cutover data copy done in $((SECONDS - t0))s. Next steps: README \"Cutover\" (secrets, JOBS_ENABLED, X routine target, suspend Render last)."
}

main "$@"
exit $?
