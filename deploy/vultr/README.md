# Vultr VPS deploy (Ubuntu 24.04, systemd + uvicorn + Caddy)

Layout on the box:

| Path | What |
|---|---|
| `/opt/alpha-markets` | git checkout (root-owned, read-only to the app) |
| `/opt/alpha-markets/venv` | Python 3.12 venv |
| `/var/lib/alpha-markets` | `DATA_DIR`: SQLite DB, feed cache, fitted model, `.secret` (owned by `alpha`, 750) |
| `/etc/alpha-markets.env` | config + secrets (root:root 600, read by systemd) |
| `alpha-markets.service` | uvicorn on `127.0.0.1:8000`, **1 worker** (SQLite + in-process jobs) |
| Caddy | `https://terminal.asharali.com` → `127.0.0.1:8000` (Let's Encrypt, automatic); `http://terminal.asharali.com` → redirect to HTTPS; bare-IP `:80` → plain-HTTP proxy for smoke tests |

## First-time setup

The setup files must exist in the checkout you run them from. Until `deploy/vultr` is
merged to `main`, clone that branch (it has to be pushed first):

```bash
sudo git clone --branch deploy/vultr https://github.com/asharaali/alpha-markets-ai.git /opt/alpha-markets
sudo bash /opt/alpha-markets/deploy/vultr/setup.sh            # deploys the current branch
# or: sudo bash /opt/alpha-markets/deploy/vultr/setup.sh main
```

`setup.sh` also works standalone. If the other `deploy/vultr` files aren't next to it, it
clones the repo to `/opt/alpha-markets` (or reuses an existing checkout), checks out the
ref you pass (default `main`, falling back to `deploy/vultr` while `main` doesn't carry these
files) and re-runs itself from there:

```bash
curl -fsSL https://raw.githubusercontent.com/asharaali/alpha-markets-ai/deploy/vultr/deploy/vultr/setup.sh \
  | sudo bash -s -- deploy/vultr
# or download it first: sudo bash /tmp/setup.sh deploy/vultr
```

Re-running `setup.sh` replaces `/etc/caddy/Caddyfile` only if it is Caddy's stock file or a
byte-identical copy of some committed version of ours; a hand-edited one is left alone.

Then smoke-test: `curl http://<server-ip>/api/health`, and open `http://<server-ip>/demo`
(the demo needs no login).

### HTTPS

The Caddyfile serves `terminal.asharali.com` over HTTPS with a certificate Caddy gets and
renews itself (HTTP-01 on port 80). It needs the A record pointed at the VPS and ports
80/443 open. If the record is proxied by Cloudflare (orange cloud): SSL/TLS mode **Full**
or **Full (strict)**, never Flexible (redirect loop), and make sure **Always Use HTTPS**
doesn't intercept the first ACME challenge. Easiest is grey cloud until
`journalctl -u caddy` says `certificate obtained successfully`, then orange again. Details
are in the Caddyfile comments.

### Create your login

Sign-up is closed (`ALLOW_SIGNUP=false`); accounts are made on the box. This runs with the
exact service environment, as the `alpha` user, and prompts for the password:

```bash
sudo systemd-run --pty --uid=alpha --gid=alpha \
  -p EnvironmentFile=/etc/alpha-markets.env -p WorkingDirectory=/opt/alpha-markets/backend \
  /opt/alpha-markets/venv/bin/python -m app.accounts create <username>
```

Don't log in for real over the bare-IP `:80` block — that's plain HTTP. Use
`https://terminal.asharali.com`.

### Fit the model before cutover (jobs off)

With `JOBS_ENABLED=false` the app never auto-fits its model, so a fresh box shows
"calibrating". Either copy Render's data (see Cutover) or fit once by hand (same
`systemd-run` command as above, ending in `-m app.jobs.fit_model`).

## Deploy

```bash
sudo bash /opt/alpha-markets/deploy/vultr/deploy.sh           # current branch, fast-forward
sudo bash /opt/alpha-markets/deploy/vultr/deploy.sh terminal  # switch to a branch
sudo bash /opt/alpha-markets/deploy/vultr/deploy.sh <sha|tag> # pin (detached)
```

`git fetch` → checkout (fast-forward only, refuses a dirty tree) → `pip install -r
backend/requirements.txt` → restart → waits up to 90s for `/api/health`. The frontend is
the committed build in `backend/static/terminal`, so there's no npm step on the server.

Note: if you deploy a ref that doesn't contain `deploy/vultr/`, this script disappears
from the checkout. Deploy branches that have it.

## Secrets / config

```bash
sudo nano /etc/alpha-markets.env
sudo systemctl restart alpha-markets
```

`setup.sh` never overwrites this file. One `KEY=value` per line, comments on their own line.

## Logs and status

```bash
journalctl -u alpha-markets -f          # app
journalctl -u caddy -f                  # proxy / TLS
systemctl status alpha-markets caddy
```

## Cutover

Moves Render's data (`/var/data`: `alpha.db`, `feed_cache/`, `pnl/`) onto the VPS with
`cutover.sh`, then switches traffic and jobs over. Render stays fully working (read-only
to the script) until the very last step, so you can abort at any point before that.

`cutover.sh` runs **from the workstation** (the Mac), not on the VPS: it needs ssh to both
Render and the VPS, and the VPS has no key for Render. The data streams
Render → Mac → VPS over the two ssh connections; nothing is stored on the Mac.

### Before you start

- ssh works non-interactively from the Mac to both:
  `ssh srv-dag6mse7bikc738uu4e0@ssh.oregon.render.com true` and `ssh deploy@140.82.9.209 true`.
- `deploy` on the VPS has passwordless sudo (`ssh deploy@140.82.9.209 sudo -n true`), or
  run with `VPS_SSH=root@140.82.9.209`.
- The VPS is set up (`setup.sh`), healthy, and still has `JOBS_ENABLED=false` and no
  `ODDS_API_KEY`.
- **Render's jobs are off**: set `JOBS_ENABLED=false` in the Render dashboard (it
  redeploys) and wait until it's back up. The script checks this (read-only) and refuses
  otherwise. Anything Render writes after the snapshot is not copied, so this also freezes
  the data.

### Run it

```bash
bash deploy/vultr/cutover.sh            # prints the plan, does nothing
bash deploy/vultr/cutover.sh --yes      # does it
# overrides: RENDER_SSH=... VPS_SSH=... RENDER_DATA=/var/data RENDER_PYTHON=python3
```

What it does:

1. **Preflight**: both ssh connections, tools on each side (Render: python3, GNU tar, gzip;
   VPS: sudo, the `alpha` user, the unit, python3, curl), Render's `JOBS_ENABLED`.
2. **(a) Snapshot on Render**: SQLite online backup of `/var/data/alpha.db` (source opened
   read-only, 2000 pages/step, 20 ms pause between steps so the live app isn't blocked)
   into `/tmp/amsnap/alpha.db`, then `PRAGMA integrity_check` and row counts.
3. **(b) Stream** `tar | gzip -1` of the snapshot + `feed_cache/` + `pnl/` (never
   `-wal`/`-shm` files) into `/var/lib/alpha-markets-staging` on the VPS, timed.
4. **(c) Verify** on the VPS: `integrity_check` must be `ok` and every table's row count
   must equal the Render snapshot's (prints `users`, `predictions`, `positions`, …).
   Nothing live has been touched up to here.
5. **(d) Swap**: stop `alpha-markets`; move the VPS's current `alpha.db{,-wal,-shm}`,
   `feed_cache/`, `pnl/` into `/var/lib/alpha-markets/pre-cutover-<UTC timestamp>/`; copy
   staging in; `chown -R alpha:alpha`; start; wait for `/api/health`; print final row
   counts. The VPS's own `.secret` is left in place (Render's data dir has none). If any of
   this fails — including the health check — it rolls back to the pre-cutover files and
   restarts the service.
6. **(e) Cleanup**: deletes `/tmp/amsnap` on Render, also on failure or Ctrl-C.

It never changes Render settings or env vars and never prints secrets. It's re-runnable:
every run takes a fresh snapshot and makes a new pre-cutover backup.

Afterwards, once you're happy: `sudo rm -rf /var/lib/alpha-markets-staging` and, after a
few days, the `pre-cutover-*` directory.

### After the data copy — in this order

1. **Secrets** in `/etc/alpha-markets.env` on the VPS: `ODDS_API_KEY`, `FEC_API_KEY`,
   `PNL_PUSH_TOKEN`, `X_CONTEXT_TOKEN` (and anything else set on Render). Copy the values
   from the Render dashboard by hand; don't paste them into chat or commit them.
2. **`SITE_SECRET` = Render's value.** Render signs login cookies with it; with the same
   value here, existing sessions stay valid after DNS moves. If you leave it blank the
   VPS uses its own `.secret` and everyone has to log in again (accounts and passwords
   still work — they came over in `alpha.db`).
3. **`JOBS_ENABLED=true`** on the VPS, then `sudo systemctl restart alpha-markets` and check
   `journalctl -u alpha-markets` shows "started N background jobs". Render's jobs are
   already off, so they never run on both. The Odds API budget state
   (`feed_cache/odds_budget.json`) came over with the data, so the monthly guard carries on
   from Render's count.
4. **DNS**: A record `terminal.asharali.com` → `140.82.9.209`. Caddy already has the HTTPS
   block; watch `journalctl -u caddy -f` for `certificate obtained successfully`, then
   check `https://terminal.asharali.com/api/health` and log in. (Cloudflare: see HTTPS
   above.)
5. **Machine callers → new host**: the X-context routine's POST target becomes
   `https://terminal.asharali.com/api/research/x-context` and the Mac P&L push
   `https://terminal.asharali.com/api/pnl/push` (same bearer tokens as step 1). If they
   already use that hostname, the DNS change covers it — just confirm the next push lands
   (`journalctl -u alpha-markets`).
6. **Suspend Render last** — only after the VPS has served real traffic and run a job
   cycle cleanly. Suspend, don't delete: the Render disk is your fallback until you're sure.

Rollback after the swap (before suspending Render): point DNS back at Render, set Render's
`JOBS_ENABLED=true` again, and set the VPS back to `JOBS_ENABLED=false`.
