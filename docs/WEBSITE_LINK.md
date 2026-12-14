# Link with the Tiger Monitoring website

Forest staff upload camera-trap photos on the Tiger Monitoring website
(atrdbms.github.io/amrabad-tigermonitoring → **Upload Photos**, box *"Also send these photos for tiger identification"*).
The photo goes to the Google Drive folder **Tiger_photos** and is listed in the sheet tab **ID_Queue**.

This server is reachable only over Tailscale, so the website cannot send photos to it. Instead this server
**fetches** them every few minutes from the website's Apps Script, and **writes each result back**:

| Status on the website | Meaning |
|---|---|
| Waiting to send | Not fetched yet |
| Received | Fetched, being processed |
| Waiting for biologist | No sure match (or the tiger box must be drawn). A biologist decides here, in the review queue |
| Waiting for second biologist | First biologist decided; second check pending |
| Auto-identified | Very strong match with a verified tiger, accepted by the auto-accept rule; a biologist spot-checks it |
| Confirmed by biologist / New tiger | Final. The tiger's name/local code (or ATR-T-nnn) is written to the record's Tiger_ID if that was empty |
| Uncertain / Rejected / Error | See the Details column |

Photos from the website appear here with camera ID `TMS-website`, uploaded by the reserved account
`sheet-sync`, and with the sheet record number (Sl_No) in their notes. Exact copies of photos already
here are not added again; the existing photo's result is sent back.

## Photos uploaded directly here
Photos uploaded on this site (not from the website) are added to the Tiger Monitoring sheet as a new record once they are
final: confirmed or new tiger by biologists (an auto-accepted match only after its spot-check). The record gets the date,
Tiger_ID (tiger name/local code, else ATR-T-nnn), range, beat, compartment, GPS and the photo (saved in the Drive folder
Tiger_photos). Only photos decided after the link was first switched on are added, so older ones are not duplicated.
Each photo is added once; later changes (e.g. a correction) are reported like website photos.

## About "90 % match"
The matcher does not give a percentage: its score is the number of matching stripe points. "Automatic
identification" here means the **auto-accept rule** (Settings, admin only, off by default): at least N
points with a verified tiger, on the same body side, and far ahead of every other tiger. Turn it on only
after the evaluation in [MATCHING_AND_VALIDATION.md](MATCHING_AND_VALIDATION.md) shows no wrong matches
at that threshold on ATR's own photos. Until then every photo goes to a biologist, with the top-5 suggestions.

Auto-accept needs the body side (left/right). Staff can set it in the **Side** column on the upload page;
otherwise a biologist sets it here.

## Setup (once)
1. On the website side, follow README → *Automatic tiger identification* (run `setupIdentification` in the
   Apps Script; it prints the **sync key**).
2. On this server, add to `deploy/.env`:
   ```
   ATR_SHEET_SYNC_URL=https://script.google.com/macros/s/…/exec     # the website's config.js → apiUrl
   ATR_SHEET_SYNC_KEY=<the sync key>
   ```
3. Update and restart: `git pull && docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build`
4. Check: `docker compose -f deploy/docker-compose.yml exec app python -m app.cli sheet-sync-once`
   prints `{'fetched': …, 'updates_sent': …}`. `/api/health` shows `website_sync.last_run` and `last_error`.

The server needs outgoing internet access to `script.google.com` (it does not need any incoming access).
