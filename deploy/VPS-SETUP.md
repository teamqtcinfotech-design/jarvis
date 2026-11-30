# JARVIS on the VPS — one-time setup

Everything here is **new and separate**: folder `/srv/jarvis`, database `jarvis`, PM2 processes
`jarvis-api` + `jarvis-worker`, nginx site `jarvis`, Linux user `jarvis`.
**Nothing of the existing project is changed.** Never run `pm2 delete all`, `pm2 kill`, `pm2 restart all`.

Run everything as `root` on the VPS (`ssh root@201.18.193.128`).

> **Paste one command at a time when a block contains `sudo`.** Ubuntu's `sudo` swallows the lines
> pasted after it, so they silently never run (this is how `CREATE DATABASE` got skipped on the first install).

---

## 0. Look first (read-only, changes nothing)
```bash
pm2 list                                   # note the existing apps — we will not touch them
ss -ltnp | grep -E ':8010 |:5432 |:80 |:443 ' || true   # is port 8010 free? is postgres/nginx running?
systemctl is-active nginx postgresql || true
python3 --version; psql --version 2>/dev/null || echo "no postgres client"
```
- If **8010 is used**, pick another free port (e.g. 8020) and use it in steps 6 and 8.
- If nginx is **not** active (another web server is used), stop and tell the JARVIS developer.

## 1. System packages (adds only; existing services keep running)
```bash
apt-get update
apt-get install -y python3-venv python3-dev libpq-dev git
# Only if step 0 showed NO postgresql:
apt-get install -y postgresql postgresql-contrib
```

## 2. New database and DB user (only for JARVIS)
```bash
DBPASS="$(openssl rand -base64 30 | tr -dc 'A-Za-z0-9' | head -c 32)"; echo "DB password: $DBPASS"   # save it
sudo -u postgres psql -c "CREATE ROLE jarvis LOGIN PASSWORD '$DBPASS';"
sudo -u postgres psql -c "CREATE DATABASE jarvis OWNER jarvis;"
sudo -u postgres psql -tAc "SELECT datname FROM pg_database WHERE datname='jarvis'"   # must print: jarvis
```

## 3. Linux user that runs JARVIS (no login, no root rights)
```bash
id jarvis >/dev/null 2>&1 || useradd --system --home /srv/jarvis --shell /usr/sbin/nologin jarvis
```

## 4. Read-only GitHub deploy key (so the VPS can pull the code)
```bash
ssh-keygen -t ed25519 -f /root/.ssh/jarvis_github -N "" -C "jarvis-vps-pull"
cat >> /root/.ssh/config <<'EOF'

Host github-jarvis
    HostName github.com
    User git
    IdentityFile /root/.ssh/jarvis_github
    IdentitiesOnly yes
EOF
cat /root/.ssh/jarvis_github.pub
```
GitHub → repo **jarvis** → Settings → **Deploy keys** → Add key → paste it → **leave "Allow write access" OFF**.

## 5. Get the code
```bash
git clone git@github-jarvis:teamqtcinfotech-design/jarvis.git /srv/jarvis
```

## 6. Production settings (`.env`) — secrets are generated here, on the server
```bash
cd /srv/jarvis/backend
python3 -m venv .venv && .venv/bin/pip install --quiet -r requirements.txt
cp ../deploy/env.production.example .env
echo "DJANGO_SECRET_KEY=$(python3 -c 'import secrets;print(secrets.token_urlsafe(50))')"
echo "FIELD_ENCRYPTION_KEY=$(.venv/bin/python -c 'from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())')"
nano .env
```
Fill in: `DJANGO_SECRET_KEY`, `FIELD_ENCRYPTION_KEY` (from the two lines printed above), `DB_PASSWORD` (step 2),
`ANTHROPIC_API_KEY` (create a new key `jarvis-prod` in the Friday workspace), your domain in
`DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS`, and `JARVIS_PORT` if you changed it.
**Back up `FIELD_ENCRYPTION_KEY`** somewhere safe — without it MD's private tasks cannot be read.
```bash
chown root:jarvis .env && chmod 640 .env
```

## 7. First deploy + accounts
```bash
bash /srv/jarvis/deploy/deploy.sh
cd /srv/jarvis/backend
.venv/bin/python manage.py seed_demo --accounts-only      # prints the md / pa passwords once — save them
.venv/bin/python manage.py set_name pa Mansi      # her first name exactly as JARVIS should say it
pm2 list                                                  # jarvis-api + jarvis-worker online; existing apps unchanged
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8010/api/v1/health/   # expect 401 (= running, login required)
```

## 8. Web address with HTTPS (new nginx site only)
Create a DNS **A record** `jarvis.<your-domain>` → `201.18.193.128` first.
```bash
cp /srv/jarvis/deploy/nginx-jarvis.conf /etc/nginx/sites-available/jarvis
sed -i 's/jarvis.example.com/jarvis.YOUR-DOMAIN.com/' /etc/nginx/sites-available/jarvis   # and the port if changed
ln -s /etc/nginx/sites-available/jarvis /etc/nginx/sites-enabled/jarvis
nginx -t && systemctl reload nginx           # reload only if the test says OK
apt-get install -y certbot python3-certbot-nginx   # skip if certbot already exists
certbot --nginx -d jarvis.YOUR-DOMAIN.com
curl -s -o /dev/null -w "%{http_code}\n" https://jarvis.YOUR-DOMAIN.com/api/v1/health/   # expect 401
```
On the phone, log in with server **`https://jarvis.YOUR-DOMAIN.com`**.

### 8b. No domain yet: IP + port 8088 (what the first install uses)
Plain HTTP — fine for a demo with test tasks, **not** for real MD data (switch to 8 with HTTPS before that).
In `.env`:
```
DJANGO_ALLOWED_HOSTS=201.18.193.128,127.0.0.1,localhost
DJANGO_CSRF_TRUSTED_ORIGINS=http://201.18.193.128:8088
DJANGO_BEHIND_HTTPS_PROXY=false
```
Then (a separate port, so the existing project's nginx sites on 80/443 are never affected):
```bash
sed -e 's/listen 80;/listen 8088;/' -e 's/server_name jarvis.example.com;/server_name _;/' /srv/jarvis/deploy/nginx-jarvis.conf > /etc/nginx/sites-available/jarvis
ln -s /etc/nginx/sites-available/jarvis /etc/nginx/sites-enabled/jarvis
nginx -t && systemctl reload nginx
ufw allow 8088/tcp
```
Phone server address: **`201.18.193.128:8088`**.

## 9. Automatic deploy on every push to `main` (CI/CD)
A separate key that can **only** run the JARVIS deploy script:
```bash
ssh-keygen -t ed25519 -f /root/.ssh/jarvis_ci -N "" -C "jarvis-github-actions"
PM2_DIR="$(dirname "$(command -v pm2)")"   # pm2 may live under nvm, which non-interactive SSH does not load
echo "command=\"PATH=$PM2_DIR:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin bash /srv/jarvis/deploy/deploy.sh\",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty $(cat /root/.ssh/jarvis_ci.pub)" >> /root/.ssh/authorized_keys
ssh -i /root/.ssh/jarvis_ci -o StrictHostKeyChecking=accept-new root@127.0.0.1   # test: runs the deploy, then closes
cat /root/.ssh/jarvis_ci          # private key → GitHub secret (next step), then: shred -u /root/.ssh/jarvis_ci
```
GitHub → repo **jarvis** → Settings → Secrets and variables → **Actions** → New repository secret:

| Name | Value |
|---|---|
| `VPS_HOST` | `201.18.193.128` |
| `VPS_USER` | `root` |
| `VPS_SSH_KEY` | the whole private key printed above (from `-----BEGIN` to `-----END ... KEY-----`) |
| `VPS_PORT` | `22` (only if SSH uses another port) |

From now on: **push to `main` → GitHub runs the tests → if green, deploys JARVIS**. Watch it under the repo's **Actions** tab.

## 10. App updates over the air (once)
After the push that brings this feature, **as root**, one line at a time:
```bash
cd /srv/jarvis/backend && .venv/bin/python manage.py app_update keygen --group jarvis
grep -q '^JARVIS_PUBLIC_URL=' .env || echo 'JARVIS_PUBLIC_URL=http://201.18.193.128:8088' >> .env
pm2 reload /srv/jarvis/deploy/ecosystem.config.js --update-env
cd /srv/jarvis/backend && .venv/bin/python manage.py app_update status
```
- `keygen` makes the **signing key** (`/srv/jarvis/keys/updates-private.pem`, root + group jarvis only). It never
  leaves the server. It prints a **fingerprint**: send that line to the JARVIS developer, who builds it into the app.
  **Never run keygen again** (or with `--force`): a new key makes every installed app refuse updates until a new APK.
- The **certificate** (public) is at `http://201.18.193.128:8088/api/v1/updates/certificate.pem`.
- No new GitHub secret and no SSH change: GitHub's key still runs only `deploy.sh`, which accepts
  `app-update publish|status|promote|rollback`.

Every push that changes the app now goes, signed, to the **test phones** only. Then:
```bash
cd /srv/jarvis/backend && .venv/bin/python manage.py app_update status     # what everyone / test phones get
cd /srv/jarvis/backend && .venv/bin/python manage.py app_update promote    # test version -> everyone
cd /srv/jarvis/backend && .venv/bin/python manage.py app_update rollback   # take the newest version back
cd /srv/jarvis/backend && .venv/bin/python manage.py app_update devices    # phones, whose they are, what they run
cd /srv/jarvis/backend && .venv/bin/python manage.py app_update tester 1a2b3c4d   # make a phone a test phone
```
The same three (status / promote / rollback) are buttons on GitHub: **Actions → App update → Run workflow**.
The phone id is in the app: **Settings → bottom card → "Phone ID"**.

## 11. The GPT-Live voice line (30 Nov 2026)
The phone talks and listens at once through JARVIS's own relay (`core/live11.py`): PM2 runs it as **jarvis-live11**
on 8012 (the deploy starts it from `ecosystem.config.js`), nginx passes `/live` to it, and the phones open
`ws://<host>:8088/live` with their own sign-in token. Without the three lines below the phones keep the earlier
realtime line, so nothing changes until you choose to. **As root, one line at a time:**
```bash
cd /srv/jarvis/backend && grep -q '^JARVIS_LIVE_LINE=' .env || printf 'JARVIS_LIVE_LINE=live11\nJARVIS_LIVE11_URL=ws://201.18.193.128:8088/live\nOPENAI_LIVE11_VOICE=cedar\n' >> .env
pm2 reload /srv/jarvis/deploy/ecosystem.config.js --update-env
pm2 logs jarvis-live11 --lines 20
```
Then add the `/live` block from `deploy/nginx-jarvis.conf` to the LIVE site file (`/etc/nginx/sites-enabled/jarvis`,
next to the `/ws/` block; never copy the whole repo file over it), `nginx -t`, `systemctl reload nginx`. The relay
log shows `GPT-Live relay on port 8012` and then `opening for <user>` whenever a phone's line opens.

## Everyday commands (JARVIS only)
```bash
pm2 logs jarvis-api --lines 50       # server log
pm2 logs jarvis-worker --lines 50    # TaskPanel worker log
pm2 restart jarvis-api jarvis-worker # restart only JARVIS
bash /srv/jarvis/deploy/deploy.sh    # manual deploy of the latest main
```

## If something fails
- **`password authentication failed for user "jarvis"`** — `.env` and the database disagree. Reset both in ONE line:
  `cd /srv/jarvis/backend && P="$(openssl rand -hex 16)" && sed -i "s|^DB_PASSWORD=.*|DB_PASSWORD=$P|" .env && sudo -u postgres psql -c "ALTER ROLE jarvis PASSWORD '$P';" && chown root:jarvis .env && chmod 640 .env; unset P`
- **`database "jarvis" does not exist`** — `sudo -u postgres psql -c "CREATE DATABASE jarvis OWNER jarvis;"`
- **`pm2 list` as root shows only JARVIS** — normal: each Linux user has its own PM2. The existing project runs
  under another user's PM2 (`ps -eo user,cmd | grep "God Daemon"` shows which).
- **Phone says "Cannot reach the JARVIS server"** — sign out, clear the server box, type `201.18.193.128:8088`;
  test the same address in the phone's Chrome; if Chrome can't open it either, try mobile data.

## Backup of the JARVIS database (recommended daily cron)
```bash
mkdir -p /srv/jarvis-backups && chmod 700 /srv/jarvis-backups
sudo -u postgres pg_dump -Fc jarvis > /srv/jarvis-backups/jarvis-$(date +%F).dump
```
