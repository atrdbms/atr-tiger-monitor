# User guide

## 0. Signing in with 2-step sign-in (all users)

2-step sign-in means you need your password **and** a 6-digit code from a free app on your phone.
Someone who steals or guesses your password still cannot get in.

Set it up once (about 2 minutes):

1. On your phone, install **Google Authenticator** or **Microsoft Authenticator** (free, Play Store / App Store).
2. Sign in to the ATR system and open **My account** (top menu). Press **Start setup**.
3. In the authenticator app press **+**, then:
   - on a computer: choose "Scan a QR code" and point the phone at the picture;
   - on the same phone: press **Open authenticator app**;
   - or choose "Enter a setup key" and type the key shown.
4. Type the 6-digit code from the app and press **Switch on**.
5. **Save the 10 backup codes** (write them on paper, or download the file and keep it safe, not on the same phone).
   Each backup code works once, if your phone is lost.

Every sign-in after that: username, password, then the newest 6-digit code from the app. The code changes every 30 seconds.

Problems:
- "Wrong code": make sure the phone's date and time are set to **automatic**, and type the newest code.
- Lost or new phone: use a backup code, or ask an admin to press **Reset** in the 2-step column on the **Users** page. Then set it up again.
- After 8 wrong passwords or codes the account waits 15 minutes. An admin can unlock it at once by resetting the password.

Admins: **Settings > 2-step sign-in** can make it compulsory for admins only, for all staff except viewers, or for everyone. Switch it on for your own account first.
People without it are then sent to **My account** to set it up, and can do nothing else until they have.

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
- **Whole folders**: press **Choose a folder** (or drag folders onto the box). Sub-folders are included and
  non-photo files are skipped. If the card is sorted into one folder per camera, tick **Use each photo's
  folder name as its Camera ID**. Photos are sent 10 at a time with a progress bar; **Stop after this batch**
  pauses it, and choosing the same folder again continues (already uploaded photos show as duplicates).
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

## 4. Admin check (second person)
The second check is done by an **administrator**. **Admin check** queue → check the photo and the biologist's decision →
**I agree** or **I disagree** (with your alternative and reason). You cannot check your own decision.
Agreement makes the identity final (a provisional new tiger becomes active). Disagreement sends the photo to **Disputes**.

## 5. Disputes (administrator)
Both opinions are shown. The administrator records the final decision with a reason. All three reviews stay on record.

## 1a. Range, Beat and Compartment from boundary maps (admin, once)
**Settings → Forest boundaries** → choose the boundary map (.kml or .kmz, as exported from QGIS or
Google Earth, in latitude/longitude) → **Check file**. The system shows which column holds the Range,
Beat and Compartment names (for the ATR compartment layer: `RANGE`, `BEAT`, `COMP_NEW`); correct
them if needed and press **Import**. One compartment map with Range and Beat columns is enough;
separate Range or Beat maps can be added too (the smallest shape containing the point wins).

After that, every photo with GPS (typed on the upload form or in the photo's EXIF) gets its Range,
Beat and Compartment filled in automatically, including photos already in the system. If the typed
names differ from the map, the map is used and the upload result shows a warning. Points outside all
shapes keep what was typed. Importing a map with the same name again replaces it; removed maps are
kept on record. Compartment appears in photo details, the Photos filter, tiger profiles and exports.

## 1b. Grid ID and Camera ID from the grid map (admin, once)
Import the camera-trap grid map (e.g. `Grids.kml`) the same way. The system suggests only the
`Grid_ID` column for it (Range and Beat keep coming from the compartment map); press **Import**.

Then, for every photo with GPS inside a grid:
- **Grid ID** is filled in from the map (a typed Grid ID that differs is replaced, with a warning).
- **Camera ID left blank** becomes the grid number plus a letter. The first camera site in grid 300
  is **300A**. Photos whose latitude and longitude are both within ±0.0100 of the first photo of a camera in
  the same grid get that camera's letter. Only a photo further away than ±0.0100 (an extra camera
  place) gets the next letter, **300B**, then **300C**. Change the limit with `ATR_CAMERA_SITE_DEG` in `.env`.
- Type **just a letter** (e.g. `B`) to choose the letter yourself, for example for the second camera
  of a paired station at the same GPS point. It becomes 300B.
- A full Camera ID typed by hand is kept; if its number is a different grid the upload shows a warning.

A photo with a blank Camera ID and no GPS inside the grid map is refused with a message, so type the
Camera ID for those. Typing latitude and longitude on the upload form shows the grid and the Camera
ID that will be used before you upload.

## 5a. Auto-accept and spot-check (optional, OFF by default)
An administrator can switch on **Settings → Auto-accept very strong matches**. Leave it off until the
matcher has been tested on ATR's own verified camera-trap photos (see
[MATCHING_AND_VALIDATION.md](MATCHING_AND_VALIDATION.md#auto-accept-only-after-validation)).

When it is on, a newly processed photo is confirmed without a person **only** if:
- the suggested tiger is already verified (active, not provisional);
- the photo's body side is left or right and matches a person-verified photo of that tiger on the same side;
- the stripe match has at least the set number of matching points (default 100, never below 60) and is
  at least the set number of times (default 3, never below 2) ahead of every other tiger;
- quality is good (fair only if allowed), it is not a near-duplicate, and nobody has reviewed it yet.

It never creates a tiger, never links a new body side, and never decides "uncertain" or "rejected".
Switching it on needs a written reason, and every change of the setting is in the audit log.

Each automatic match is recorded as a first review by **Auto-accept (system)** (an account nobody can
sign in with), marked **auto-accepted** on the photo, in the audit log and in the CSV export
(`verified_by` column), and listed under **Spot-check**. A biologist opens each one and presses:
- **Looks right**: recorded as an agreeing second review;
- **Wrong - undo**: needs a reason; the photo loses its identity and returns to the normal review queue.

Automatic decisions are left out of the dashboard figure "how often reviewers picked the first suggestion".
Settings → Auto-accept also shows how many automatic matches were undone; if any are, switch it off and raise the threshold.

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
