# How the specification's precautions are implemented

## Data precautions
| Requirement | Implementation |
|---|---|
| Keep the original photograph unchanged | Saved byte-for-byte under `originals/`, file mode read-only, path and checksum immutable in the database (trigger). All processing uses decoded copies in `work/`. |
| SHA-256 for every original | Computed on upload, unique index (exact duplicates refused), re-verifiable per photo or for all photos (`verify-originals`). |
| Do not expose exact coordinates | GPS stored as PostGIS points; only administrators and biologists receive them from the API. Operators and viewers get photos re-encoded without EXIF, so GPS in camera EXIF does not leak. Original downloads are restricted and logged. GeoJSON export is restricted and logged. |
| Role-based access | Administrator, data-entry operator, biologist/verifier, viewer (`security.py` PERMISSIONS table). |
| Encrypt storage and backups | LUKS volume for database and photos (docs/DEPLOYMENT.md); GPG-encrypted backups with an offline private key (`deploy/backup.sh`); HTTPS only. |
| Audit log of uploads, changes and approvals | `audit_log` table, hash-chained (tampering detectable), and the database refuses UPDATE/DELETE on it. Logs sign-ins, failed sign-ins, uploads, blocked duplicates, crops, edits (before/after), reviews, merges, archives, exports and original downloads. |
| No permanent deletion | No delete endpoints; database triggers refuse DELETE on photos and tigers; archive/restore with reason. Tiger IDs are never reused. |
| Regular backups | Nightly encrypted backup script with retention and quarterly restore test. |
| Keep left and right flank collections separate unless confirmed | Matching only compares compatible sides. Linking a new flank to a tiger needs a written reason and a second reviewer; separate profiles are joined only by an admin merge with a reason. |

## Identification precautions
| Requirement | Implementation |
|---|---|
| No identification from very blurred or obstructed photos | Quality grade (sharpness, brightness, contrast, resolution). "Poor" blocks identification unless a written override is given; obstruction is judged by the reviewer, who can reject. |
| Compare compatible viewpoints | Side recorded at upload/crop; must be set before a decision; gallery filtered by side. |
| AI score is not proof; label AI results as suggestions | Every screen says "suggested match"; scores shown as matching-point counts with weak/moderate/strong bands. |
| Two-person verification | New tigers always; matches by default (`ATR_SECOND_REVIEW_FOR_MATCHES`). The second check is done by an admin, who must be a different person from the first reviewer. |
| Unknown/new individual option | "New tiger" and "Uncertain" decisions. |
| Record disagreements | Second-review disagreements are stored with reasons; disputes resolved by an administrator; all reviews are append-only. |
| Test on photos not used for training | `scripts/evaluate.py --session <held-out season>`; `train_embedding.py --holdout-session`. |
| Check day, night, IR, partial-body and low-quality performance separately | Evaluation report breaks results down by light (day / night-IR), quality grade and side. |
| Never the only evidence for enforcement | Stated in the interface and documentation; exports carry checksums so any photo can be traced to the original. |
| Only tigers | Reviewer must confirm the animal is a tiger before identifying; other species are rejected. |
