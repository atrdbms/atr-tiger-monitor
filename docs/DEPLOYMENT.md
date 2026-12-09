# Deploying on a department server

For a plain-language version of these steps, see [SETUP_GUIDE.md](SETUP_GUIDE.md).

Target: one Linux server (Ubuntu 24.04 LTS recommended) inside the department network or a
secure private cloud. 4+ CPU cores, 16 GB RAM, and disk for photos (camera-trap originals are
2–6 MB each; plan for 2× the photo volume plus backups). A GPU is only needed to train a model.

## 1. Prepare encrypted storage
Keep the database and image repository on an encrypted volume (LUKS), so a stolen disk or
server does not expose tiger locations:

```bash
sudo cryptsetup luksFormat /dev/sdX          # choose a strong passphrase, store it in the office safe
sudo cryptsetup open /dev/sdX atrdata
sudo mkfs.ext4 /dev/mapper/atrdata
sudo mkdir -p /srv/atr && sudo mount /dev/mapper/atrdata /srv/atr
sudo mkdir -p /srv/atr/{data,pgdata,tls}
```
(If the server is a cloud VM, use the provider's encrypted disks with a department-held key instead.)

## 2a. Install without Docker (tested path)
```bash
sudo apt install postgresql-16 postgresql-16-postgis-3 python3-venv nginx git
sudo useradd --system --home /opt/atr-tiger-monitor atr
sudo git clone https://github.com/atrdbms/atr-tiger-monitor /opt/atr-tiger-monitor
cd /opt/atr-tiger-monitor && sudo python3 -m venv .venv && sudo .venv/bin/pip install -r backend/requirements.txt

# database (move PostgreSQL's data directory onto /srv/atr if it is not already on an encrypted disk)
sudo -u postgres psql -c "CREATE USER atr WITH PASSWORD '<long random password>';" -c "CREATE DATABASE atr OWNER atr;"
sudo -u postgres psql -d atr -c "CREATE EXTENSION postgis;"

# settings
sudo mkdir -p /etc/atr && sudo cp deploy/.env.example /etc/atr/atr.env && sudo chmod 600 /etc/atr/atr.env
sudo nano /etc/atr/atr.env     # set ATR_DATABASE_URL (host localhost), ATR_SECRET_KEY, ATR_DATA_DIR=/srv/atr/data
sudo chown -R atr:atr /srv/atr/data

# create tables and first admin
cd backend && sudo -u atr bash -c 'set -a; . /etc/atr/atr.env; ../.venv/bin/python -m app.cli init-db'
sudo -u atr bash -c 'set -a; . /etc/atr/atr.env; ../.venv/bin/python -m app.cli create-user admin admin "Full Name"'

# service
sudo cp ../deploy/atr.service /etc/systemd/system/ && sudo systemctl enable --now atr
```
Then configure nginx with `deploy/nginx.conf` (change `proxy_pass` to `http://127.0.0.1:8000`).

## 2b. Install with Docker Compose
```bash
cp deploy/.env.example deploy/.env && nano deploy/.env       # passwords, secret key; host 'db' in ATR_DATABASE_URL
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
docker compose -f deploy/docker-compose.yml exec app python -m app.cli create-user admin admin "Full Name"
```
Before the first start: `sudo chown -R 1000:1000 /srv/atr/data` (the app runs as user 1000). This path was tested end to end, including HTTPS and an encrypted backup and restore. A step-by-step version is in docs/SETUP_GUIDE.md.

## 3. HTTPS
Put the certificate from your department or NIC certificate authority in `/srv/atr/tls/server.crt`
and `server.key`. Set `ATR_COOKIE_SECURE=true`. If the server is only reachable inside the office
network or VPN, also enable the `allow/deny` lines in `nginx.conf`.

## 4. Backups
`deploy/backup.sh` writes **GPG-encrypted** database dumps and incremental archives of the
original photos, plus SHA-256 sums of the backup files.

1. The backup officer creates a GPG key pair on a separate, offline machine and gives the server only the
   **public** key: `gpg --import atr-backup-public.asc`.
2. Set `ATR_BACKUP_GPG_RECIPIENT` (and optionally `ATR_BACKUP_DIR`) for root, and add a cron entry:
   `30 1 * * * ATR_BACKUP_GPG_RECIPIENT=backup@atr /opt/atr-tiger-monitor/deploy/backup.sh`
3. Copy the backup folder to a second location (another office, an encrypted external drive) every week.
4. **Test a restore every quarter** on a spare machine:
   `gpg -d atr-db-XXXX.dump.gpg | pg_restore -d atr_restore` and unpack the originals tars in order,
   then run `python -m app.cli verify-originals`.

## 5. Routine checks
- `python -m app.cli verify-audit`: the audit hash chain is intact.
- `python -m app.cli verify-originals`: every original still matches its checksum.
  (Both are also buttons on the **Audit log** page.)
- Apply Ubuntu security updates monthly; review the user list each survey season and disable leavers.

## 6. Updating
```bash
cd /opt/atr-tiger-monitor && sudo git pull && sudo .venv/bin/pip install -r backend/requirements.txt
sudo -u atr bash -c 'set -a; . /etc/atr/atr.env; cd backend; ../.venv/bin/python -m app.cli init-db'   # adds new tables, safe to re-run
sudo systemctl restart atr
```
`init-db` only creates missing tables. If a future version changes existing columns, it will ship a migration note.

## Optional components
- **Deep re-ID embedding**: `pip install -r backend/requirements-ml.txt`, then `ATR_MATCHER=sift+embedding`.
  See docs/MATCHING_AND_VALIDATION.md before switching it on.
- **Automatic detector**: `pip install PytorchWildlife`, `ATR_DETECTOR=megadetector`. It needs internet
  once to fetch weights. Its boxes still go to a person to check.
