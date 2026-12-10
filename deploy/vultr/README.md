# Vultr VPS deploy (Ubuntu 24.04, systemd + uvicorn + Caddy)

Layout on the box:

| Path | What |
|---|---|
| `/opt/alpha-markets` | git checkout (root-owned, read-only to the app) |
| `/opt/alpha-markets/venv` | Python 3.12 venv |
| `/var/lib/alpha-markets` | `DATA_DIR`: SQLite DB, feed cache, fitted model, `.secret` (owned by `alpha`, 750) |
| `/etc/alpha-markets.env` | config + secrets (root:root 600, read by systemd) |
| `alpha-markets.service` | uvicorn on `127.0.0.1:8000`, **1 worker** (SQLite + in-process jobs) |
| Caddy | `:80` → `127.0.0.1:8000`; HTTPS block for `terminal.asharali.com` commented out |

## First-time setup

The setup files must exist in the checkout you run them from. Until `deploy/vultr` is
merged to `main`, clone that branch (it has to be pushed first):

```bash
sudo git clone --branch deploy/vultr https://github.com/asharaali/alpha-markets-ai.git /opt/alpha-markets
sudo bash /opt/alpha-markets/deploy/vultr/setup.sh            # deploys the current branch
# or: sudo bash /opt/alpha-markets/deploy/vultr/setup.sh main
```

Then smoke-test: `curl http://<server-ip>/api/health`, and open `http://<server-ip>/demo`
(the demo needs no login).

### Create your login

Sign-up is closed (`ALLOW_SIGNUP=false`); accounts are made on the box. This runs with the
exact service environment, as the `alpha` user, and prompts for the password:

```bash
sudo systemd-run --pty --uid=alpha --gid=alpha \
  -p EnvironmentFile=/etc/alpha-markets.env -p WorkingDirectory=/opt/alpha-markets/backend \
  /opt/alpha-markets/venv/bin/python -m app.accounts create <username>
```

Don't log in for real over the bare-IP `:80` block — that's plain HTTP. Enable HTTPS first.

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

## Cutover from Render

1. **Stop Render's jobs first** so the two boxes never run them together: set
   `JOBS_ENABLED=false` on Render (it redeploys) and wait for it to come up.
2. Copy Render's disk (`/var/data`) here, e.g. from a Render shell make a consistent DB
   copy with `sqlite3 /var/data/alpha.db ".backup /var/data/alpha.backup.db"`, then pull a
   tarball of `/var/data` over Render SSH to this box.
3. On the VPS:
   ```bash
   sudo systemctl stop alpha-markets
   sudo tar xzf render-data.tgz -C /var/lib/alpha-markets
   # if you made alpha.backup.db: sudo mv /var/lib/alpha-markets/alpha.backup.db /var/lib/alpha-markets/alpha.db
   #   and delete any stale alpha.db-wal / alpha.db-shm next to it
   sudo chown -R alpha:alpha /var/lib/alpha-markets
   ```
4. In `/etc/alpha-markets.env`: set `JOBS_ENABLED=true`, add `ODDS_API_KEY` (and the other
   secrets). Copy Render's `SITE_SECRET` value if you want existing logins to stay valid.
   The Odds budget state file comes over with the data, so the monthly guard continues.
5. DNS: A record `terminal.asharali.com` → VPS IP. Uncomment the HTTPS block in
   `/etc/caddy/Caddyfile`, then `sudo systemctl reload caddy`.
6. `sudo systemctl restart alpha-markets`, check `journalctl -u alpha-markets` shows
   "started N background jobs", then suspend the Render service.
7. Point the Mac P&L push / X-context routine at the new URL.
