# ATR Tiger Identification & Monitoring System (prototype)

A web system for identifying individual tigers in camera-trap photographs and keeping
verified tiger profiles. It follows the workflow in the ATR specification:

1. **Upload**: the original photo plus camera ID, grid ID, date/time, range, beat, location,
   GPS (restricted) and body side. Every original is stored unchanged with a **SHA-256 checksum**.
   Exact copies are refused automatically, and near-identical copies (re-saved, resized, burst frames) are flagged.
2. **Image processing** on a *copy*: tiger crop (drawn by staff, or by an optional detector),
   camera data-strip masking, day/night-IR detection, and quality checks (blur, darkness, contrast, resolution).
3. **Identity matching**: stripe-pattern features are compared with verified photos of the
   **same body side** only. The **top 5 suggested matches** are shown side by side with a score
   and a picture of the matching stripe points.
4. **Human verification**: a biologist chooses *Confirmed match*, *New tiger*, *Uncertain* or *Rejected*.
   **By default the software never assigns an identity by itself.** New tigers, and by default every match, need a
   **second check by an administrator**. Disagreements are recorded and resolved by an administrator. An administrator can
   switch on an optional *auto-accept* for very strong matches to already-verified tigers (off by default,
   always spot-checked by a biologist; see [docs/USER_GUIDE.md](docs/USER_GUIDE.md)). Keep it off until
   the matcher has been validated on ATR's own photos.
5. **Tiger profiles** (`ATR-T-001`, …): name/local code, sex, age class, first and latest detection,
   left and right flank reference photos, detection history, range/beat history, injuries and marks,
   and the full verification and approval history.

Safeguards: four roles (administrator, data-entry operator, biologist/verifier, viewer), GPS hidden
from operators and viewers, a hash-chained **append-only audit log** (the database refuses edits and deletes),
**soft delete only**, read-only original files, checksum re-verification, and encrypted backups.

![Review screen](docs/img/review.png)

## What is and is not done

| Part | State |
|---|---|
| Upload, checksums, duplicate blocking, metadata, restricted GPS | Working, tested |
| Crop tool, info-strip masking, IR detection, quality checks | Working, tested |
| Stripe matcher (RootSIFT + geometric verification), top-5, side-by-side | Working; tested on **synthetic** striped images only |
| Two-person verification, disputes, profiles, merge, marks, audit log, roles | Working, tested |
| CSV / GeoJSON export, evaluation report (day vs IR, quality, side) | Working |
| Deep re-ID embedding (PyTorch) and training script | Plumbing tested; **needs ATR's labelled photos** to be useful |
| Automatic tiger detector (MegaDetector plugin) | Code included, **not tested** (weights could not be downloaded in the build environment) |
| Docker deployment with HTTPS, encrypted backup and restore | Tested end to end |
| Range / Beat / Compartment from KML/KMZ boundary maps (PostGIS point-in-polygon) | Working, tested (incl. ATR compartment layer, 638 shapes) |
| Optional auto-accept of very strong matches + spot-check/undo | Working, tested; **OFF by default**, keep off until validated on ATR photos |

**Important:** a first test on 58 real ATR photos (docs/MATCHING_AND_VALIDATION.md) found the built-in matcher
little better than chance, so its scores are not yet reliable. Before relying on it,
load a set of already-identified ATR photos, verify them in the system, and run `scripts/evaluate.py`
(see [docs/MATCHING_AND_VALIDATION.md](docs/MATCHING_AND_VALIDATION.md)). The system is a decision aid.
It must never be the only evidence for enforcement or legal action.

## Installing on a server
**Start here:** [docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md) is a plain-language, step-by-step guide for the IT team
(Ubuntu + Docker, about one hour).

> **GitHub Pages cannot run this system.** It only serves static pages; the system needs a server with a
> database. Turn Pages off under Settings → Pages (see the setup guide).

## Quick start (development, Ubuntu 24.04)

```bash
sudo apt install postgresql-16 postgresql-16-postgis-3 python3-venv
sudo -u postgres psql -c "CREATE USER atr WITH PASSWORD 'atrdev';" -c "CREATE DATABASE atr OWNER atr;"
sudo -u postgres psql -d atr -c "CREATE EXTENSION postgis;"

python3 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements-dev.txt
cd backend
export ATR_DATABASE_URL=postgresql+psycopg://atr:atrdev@localhost:5432/atr
export ATR_DATA_DIR=$HOME/atr-data ATR_SECRET_KEY=$(python3 -c "import secrets;print(secrets.token_urlsafe(48))")
python -m app.cli init-db
python -m app.cli create-user admin admin "Your Name"        # asks for a password
uvicorn app.main:app --reload
```
Open http://localhost:8000, sign in, and create the other users under **Users**.

To try it without real photos: `python ../scripts/synthetic_tigers.py /tmp/syn` makes synthetic striped
"tigers" (day and IR) you can upload. The bounding boxes are in `/tmp/syn/manifest.json`.

Tests (need a throw-away PostGIS database named `atr_test`):
```bash
sudo -u postgres psql -c "CREATE DATABASE atr_test OWNER atr;" && sudo -u postgres psql -d atr_test -c "CREATE EXTENSION postgis;"
cd backend && python -m pytest -q
```

## Documentation
- [docs/SETUP_GUIDE.md](docs/SETUP_GUIDE.md): plain-language server setup for the IT team
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md): technical details for installing on a department server, HTTPS, encryption, backups
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md): day-to-day workflow for each role
- [docs/MATCHING_AND_VALIDATION.md](docs/MATCHING_AND_VALIDATION.md): how matching works, its limits, how to test it, and how to train an ATR model
- [docs/DATA_PROTECTION.md](docs/DATA_PROTECTION.md): how each precaution in the specification is implemented
- [docs/WEBSITE_LINK.md](docs/WEBSITE_LINK.md): photos uploaded on the Tiger Monitoring website are fetched, identified and the result written back

## Layout
```
backend/app/            FastAPI server
  models.py             database schema (PostgreSQL + PostGIS)
  services.py           verification rules (two-person review, disputes, merges)
  pipeline/             image processing: preprocess, quality, detect, features (SIFT), embedding (PyTorch), runner
  routers/              REST API
backend/tests/          end-to-end tests
frontend/               browser interface (plain HTML/JS, no build step, works offline)
scripts/                synthetic test data, evaluation, model training
deploy/                 Docker Compose, nginx, systemd, encrypted backup script
```

Architecture follows the same overall pattern as Wildbook (browser UI, PostgreSQL, separate
image-analysis component), scaled down for one reserve's server.
