#!/bin/sh
# Copies the Tiger Monitoring website's Apps Script link into deploy/.env (no typing needed),
# restarts the system and tests the link.   Run:  sudo sh deploy/set-website-link.sh
cd "$(dirname "$0")/.." || exit 1
URL=$(curl -fsSL https://raw.githubusercontent.com/atrdbms/amrabad-tigermonitoring/main/config.js \
  | grep -o 'https://script.google.com/macros/s/[A-Za-z0-9_-]*/exec' | head -1)
if [ -z "$URL" ]; then echo "Could not read the website link from GitHub. Check the internet connection."; exit 1; fi
sed -i -e '$a\' deploy/.env                      # make sure the file ends with a new line
sed -i '/^ATR_SHEET_SYNC_URL=/d' deploy/.env
echo "ATR_SHEET_SYNC_URL=$URL" >> deploy/.env
echo "Website link set."
grep -q '^ATR_SHEET_SYNC_KEY=.' deploy/.env || echo "WARNING: ATR_SHEET_SYNC_KEY is missing in deploy/.env"
echo "Updating and restarting (a few minutes)..."
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build || exit 1
sleep 8
docker compose -f deploy/docker-compose.yml exec -T app python -m app.cli sheet-sync-once
