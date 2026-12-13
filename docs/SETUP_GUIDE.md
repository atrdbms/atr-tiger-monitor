# ATR Tiger ID: server setup guide (plain language)

For the ATR IT team. Tested end to end on 9 December 2026 (Ubuntu + Docker, sign-in, photo upload,
duplicate blocking, encrypted backup and restore).

## Before you start
The tiger ID system must run on a server that the department controls. Your IT team can install it in
about one hour by following the steps below.

**GitHub Pages is not the system.** The address https://atrdbms.github.io/atr-tiger-monitor/ can only show
static web pages. It cannot run the database, store photos or check passwords, so the system cannot work
there. It also makes the project page public. Please turn it off:

1. Open https://github.com/atrdbms/atr-tiger-monitor/settings/pages
2. If an **Unpublish site** button is shown near the top, click it. Otherwise, under
   **Build and deployment → Branch**, choose **None**.
3. Save. The github.io address stops working after a few minutes.

The code stays on GitHub. The server downloads it from there.

## What you need
| Item | Minimum | Notes |
| --- | --- | --- |
| Server or private cloud VM | 4 CPU cores, 16 GB RAM | Inside the department network or a secure government cloud |
| Operating system | Ubuntu Server 24.04 LTS | Other Linux works, but these steps use Ubuntu |
| Disk for photos | 500 GB to start | Camera-trap photos are 2–6 MB each. Plan for twice your photo volume. |
| Second disk or location for backups | Same size as the photo disk | An external drive or another office server |
| Network | Office LAN or VPN | Internet only for installing and updating |
| Security certificate (optional) | From the department or NIC | Without one, browsers show a warning that staff can accept once |
| People | One IT person with admin (sudo) rights | About 1 hour for the first install |

A graphics card (GPU) is not needed to run the system. It is only useful later, if you train an ATR-specific model.

## Install, step by step
Type each command into the server's terminal exactly as shown. Parts in angle brackets like `<this>` are things you replace.

**Step 1. Update the server and install Docker** (about 5 minutes)
```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y docker.io docker-compose-v2 git openssl
sudo systemctl enable --now docker
```
Check it worked: `sudo docker compose version` prints a version number.

**Step 2. Prepare the storage folders**

All photos and the database live under `/srv/atr`. Ideally `/srv/atr` is an **encrypted disk** (set up LUKS
encryption when the disk is added, or use an encrypted cloud disk). Then:
```bash
sudo mkdir -p /srv/atr/data /srv/atr/pgdata /srv/atr/tls
sudo chown -R 1000:1000 /srv/atr/data
```
The second line matters: without it the system cannot save photos.

**Step 3. Download the system**
```bash
sudo git clone https://github.com/atrdbms/atr-tiger-monitor /opt/atr-tiger-monitor
cd /opt/atr-tiger-monitor
```

**Step 4. Create the settings file with secret passwords**

This copies the example settings and fills in two random secrets automatically:
```bash
sudo cp deploy/.env.example deploy/.env
PW=$(openssl rand -hex 16)
SK=$(openssl rand -base64 48 | tr -d '\n/+=')
sudo sed -i "s/change-this-long-random-password/$PW/g; s/replace-with-a-long-random-string/$SK/" deploy/.env
sudo chmod 600 deploy/.env
```
Never upload `deploy/.env` anywhere. It holds the database password.

**Step 5. Add a security certificate (HTTPS)**

If the department or NIC gave you a certificate, copy the two files to `/srv/atr/tls/server.crt` and
`/srv/atr/tls/server.key`. If not, make a self-signed one valid for about 2 years:
```bash
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
  -keyout /srv/atr/tls/server.key -out /srv/atr/tls/server.crt -subj "/CN=atr-tiger-id"
```
With a self-signed certificate, browsers show a warning the first time. Staff click **Advanced → Proceed**.

**Step 6. Start the system** (5–10 minutes the first time)
```bash
sudo docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```
Check it is running:
```bash
sudo docker compose -f deploy/docker-compose.yml ps
```
You should see three lines, `app`, `db` and `web`, all **running** (db also says **healthy**).
The system restarts by itself after a power cut or reboot.

## First sign-in and staff accounts
**Step 7. Create the first administrator account**
```bash
sudo docker compose -f deploy/docker-compose.yml exec app python -m app.cli create-user <username> admin "<Full Name>"
```
It asks for a password twice (at least 10 characters; nothing shows on screen while typing).

**Step 8. Open the system in a browser**

On any office computer, open `https://<server address>` (for example `https://10.1.2.30`). Find the server
address with `hostname -I` on the server. Sign in with the account from step 7.

**Step 9. Add staff**

In the system, open **Users** and add each person with the right role:

| Role | Give it to | Can see GPS |
| --- | --- | --- |
| admin | 1–2 senior officers | Yes |
| biologist | Trained staff who verify tiger identities (at least 2 people, because every new tiger needs two verifiers) | Yes |
| operator | Data-entry staff who upload and crop photos | No |
| viewer | Anyone who only needs to look | No |

Disable accounts of people who leave (untick **Active**). Accounts are never deleted, so the history stays complete.

### Admin lost their phone (2-step sign-in)

If no other admin can press **Reset** on the Users page, run this on the server (change `admin` to the username):

```
cd /opt/atr-tiger-monitor
sudo docker compose -f deploy/docker-compose.yml --env-file deploy/.env exec app python -m app.cli reset-2fa admin
```

That person then signs in with their password and sets up 2-step sign-in again.
Note: if `ATR_SECRET_KEY` in `deploy/.env` is ever changed, everyone's 2-step sign-in stops working and must be reset this way.

## Backups
The backup script saves the database and all original photos every night, **locked with an encryption key**,
so a lost backup drive does not expose tiger locations.

**Step 10. Make the backup key (once, on a separate computer)**

On a computer that is not the server (it can be offline), the backup officer runs:
```bash
gpg --quick-gen-key "ATR Backup <backup@atr>" default default never
gpg --export --armor backup@atr > atr-backup-public.asc
```
Keep that computer (or an exported copy of its private key) in a safe place. **Without it, backups cannot
be opened.** Copy only `atr-backup-public.asc` to the server.

**Step 11. Switch on nightly backups**
```bash
sudo gpg --import atr-backup-public.asc
sudo mkdir -p /srv/atr-backups
(sudo crontab -l 2>/dev/null; echo '30 1 * * * ATR_BACKUP_GPG_RECIPIENT=backup@atr ATR_BACKUP_DIR=/srv/atr-backups /opt/atr-tiger-monitor/deploy/backup.sh >> /var/log/atr-backup.log 2>&1') | sudo crontab -
```
This runs at 1:30 every night. Put `/srv/atr-backups` on a **different disk** from `/srv/atr`, and copy it
to a second location (another office, or an encrypted external drive) every week.

**Step 12. Test a restore every 3 months**

On the backup officer's computer (or a spare server), check that the newest backup opens:
```bash
gpg -d atr-db-<date>.dump.gpg > test.dump    # asks for the key's passphrase
```
If it finishes without an error and `test.dump` is not empty, the backup is readable. For a full rehearsal,
load it into a spare copy of the system (`pg_restore`, see docs/DEPLOYMENT.md).

## Looking after it
**Monthly**
- Install Ubuntu security updates: `sudo apt update && sudo apt upgrade -y`, then restart the server.
- In the system, open **Audit log** and click **Re-check all original files**. Both lines should say
  everything is intact. If either reports a problem, tell the administrator straight away.
- Check that new files appear in `/srv/atr-backups` and that `/var/log/atr-backup.log` shows no errors.

**Installing a new version of the system**
```bash
cd /opt/atr-tiger-monitor
sudo git pull
sudo docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```
Photos, users and history are kept.

**If something goes wrong**

| What you see | What to do |
| --- | --- |
| Browser cannot reach the site | Run the `ps` command from step 6. If a line is not running, run the step 6 start command again. |
| Photos show "Photo file missing" | See the section of that name below. |
| Uploads fail with an error | Check step 2's second line was run, and that the disk is not full (`df -h /srv/atr`). |
| Something else | Collect the log with `sudo docker compose -f deploy/docker-compose.yml logs app --tail 200` and send it to whoever supports the system. |
| System gets slow after running a long time | Check memory with `free -h` and `sudo docker stats --no-stream`. The app keeps at most about 250 MB of photo data per worker (setting `ATR_FEATURE_CACHE_MB` in `deploy/.env`); give the VM at least 4 GB RAM. Regular restarts should not be needed. |
| Disk filling up | Add disk space to `/srv/atr`. Never delete files inside `/srv/atr/data`: they are the evidence originals. |

**Starting again from empty (test installs only)**

This deletes every photo, tiger and user. Never do it on the real system.
```bash
cd /opt/atr-tiger-monitor
sudo docker compose -f deploy/docker-compose.yml down
sudo rm -rf /srv/atr/pgdata /srv/atr/data
sudo mkdir -p /srv/atr/pgdata /srv/atr/data
sudo chown -R 1000:1000 /srv/atr/data
sudo docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```
Then repeat step 7 to create the administrator again. Delete the folders themselves as shown:
`sudo rm -rf /srv/atr/pgdata/*` does **not** work, because your own shell cannot look inside that folder,
so the database is silently left behind while the photos are deleted.

**Photos show "Photo file missing"**

The database still lists photos whose files are gone (for example after the photo folder was deleted).
Check with `sudo docker compose -f deploy/docker-compose.yml exec app python -m app.cli verify-originals`.
Restore the files from backup, then run `... exec app python -m app.cli rebuild-work-files`.
On a test install, use "Starting again from empty" instead.

The system is a prototype. Its tiger matching has not yet been tested on real ATR photos, and its
suggestions must always be checked by trained biologists. Detailed technical notes are in this `docs` folder.
