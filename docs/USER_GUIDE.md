# User guide

## Roles
| Role | Can |
|---|---|
| **Data-entry operator** | Upload photos, enter metadata, draw crops, set body side. Cannot see GPS or download originals. |
| **Biologist / verifier** | Everything an operator can, plus first and second reviews, edit tiger profiles, add marks, see GPS, export. |
| **Administrator** | Everything, plus users, dispute resolution, merging profiles, archiving, audit log. |
| **Viewer** | Read-only: tigers, photos, history. No GPS, no originals. |

## 1. Upload (operator)
**Upload** → choose all photos from one camera card → fill in camera ID, grid, range, beat, location, GPS
and body side → **Upload**.
- The date and time come from the photo's EXIF when the camera wrote it; otherwise from the form.
- *Duplicate - not added*: that exact file is already in the system (same SHA-256). Nothing is created.
  This prevents one photo from producing two tiger IDs.
- *Almost identical to #N*: a re-saved or resized copy, or a burst frame. Check it before reviewing,
  and ask an admin to archive true copies.

## 2. Crop (operator or biologist)
**Crop** queue → drag a box over the flank with the clearest stripes, shoulder to hip → choose the side →
**Save crop and find matches**. The next photo opens automatically.
- Leave out the face, legs, grass and other animals where possible. Background inside the box can cause false matches.
- Left flank = the tiger's own left side faces the camera.
- The camera's date/time bar (hatched) is ignored automatically.

## 3. First review (biologist)
**Review** queue → open a photo. On the right are up to 5 **suggested** tigers, each with the reference
photo side by side and a count of matching stripe points:
- **strong** (≥ 40 points), **moderate** (≥ 18), **weak** (below). These are guides, not proof.
- **Show matching stripe points** draws lines between the points that matched. Check that they fall on
  the same stripes, not on grass or the data bar.
- *Similar photos still waiting for review*: unreviewed photos that look like the same animal. Review
  them together so one tiger does not get two IDs.

Then choose:
- **Confirmed match** → pick the tiger.
- **New tiger** → a new ID (e.g. `ATR-T-014`) is created as *provisional*. If the system has a strong
  suggestion, you must explain why it is a different animal.
- **Uncertain** → reason required. The photo stays available for later review.
- **Reject photo** → reason required (wrong species, too blurred, obstructed, no flank visible).

Rules enforced by the system: the side must be set; poor-quality photos need a written override; a photo
of a flank the tiger does not have yet (e.g. first right flank of a left-flank tiger) needs a reason and a second review.

## 4. Second review (a different biologist)
**2nd review** queue → check the photo and the first reviewer's decision → **I agree** or **I disagree**
(with your alternative and reason). You cannot second-review your own decision.
Agreement makes the identity final (a provisional new tiger becomes active). Disagreement sends the photo to **Disputes**.

## 5. Disputes (administrator)
Both opinions are shown. The administrator records the final decision with a reason. All three reviews stay on record.

## 6. Tiger profiles
**Tigers** → open a tiger: left and right flank galleries (the first verified photo of each side is the
reference; biologists can change it), detection history, range/beat history, injuries and marks,
and the verification history with officer names and dates.
- **Merge** (admin): when two profiles are one animal, e.g. its left and right flanks were registered
  separately and are later confirmed together (paired cameras). The old ID is kept as *merged* and never reused.

## 7. Corrections and deletions
Nothing is deleted. Metadata corrections need a reason and are logged with before/after values.
Admins can **archive** a photo or tiger with a reason, and restore it later.

## 8. Exports
Dashboard → **Download detections (CSV)** for capture-recapture analysis. GPS columns are included
only for roles allowed to see GPS. **GeoJSON (restricted)** opens in QGIS. Handle these files as confidential.
