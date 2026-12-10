# Matching: how it works, its limits, and how to validate and improve it

## The baseline matcher (works without training)
1. The crop is converted to grayscale and contrast-normalised (CLAHE), so **day colour and night
   infrared photos are compared on the same terms** (stripes are dark in both).
2. The camera's data strip is masked, and only the **ellipse inside the crop box** is used, so trees
   and grass at a camera station do not create matches between different tigers. (In tests, this one
   step cut the best false match between different synthetic tigers at the same station from 98 to 8 points.)
3. Up to 1,500 RootSIFT keypoints describe stripe edges, forks, breaks and spots.
4. Keypoints are matched both ways (mutual nearest neighbours with a ratio test), then checked for a
   consistent geometric transform (MAGSAC homography with a tolerance for body curvature).
5. The score is the number of consistent points ("inliers"). For each tiger, the best of up to 12 verified
   photos of the same side is used, and the top 5 tigers are listed.

It is the same family of methods as ExtractCompare and HotSpotter that have long been used for striped
and spotted animals. Its strengths: no training data needed, and its evidence is visible to the reviewer.

## First test on real ATR photos (10 December 2026)
Test set: 4 folders (ATR-001 to ATR-004), 69 WhatsApp-forwarded photos. Tigers were boxed automatically
with MegaDetector v5a and body sides were set by eye. 58 photos with a clear side were used.

| Matcher | Right tiger ranked first | Chance level | Same-vs-different separation (AUC) |
| --- | --- | --- | --- |
| Built-in RootSIFT + homography | 23 of 57 (40%) | 27% | 0.54 |
| SuperPoint + LightGlue (pretrained deep matcher) | 24 of 57 (42%) | 27% | 0.54 |
| DISK + LightGlue (pretrained deep matcher) | 26 of 57 (46%) | 27% | 0.54 |

AUC 0.5 means no better than a coin toss, so **none of these matchers reliably tells the tigers apart on these photos**.
Top-5 is not meaningful with only 4 tigers. Two causes are mixed together:
- Point matchers struggle with real poses: partial bodies at the frame edge, walking vs drinking vs lying,
  different scales, and WhatsApp compression. Several high scores were false matches (shoulder points matched to the head).
- The folder labels need checking: two folders contained leopards, group and cub photos, close-up portraits
  that are not camera-trap frames, and the same frame filed under two different tigers. The system flagged
  5 exact duplicate files and that cross-folder near-duplicate correctly.

Until a method passes this test on a checked set, the match scores must be treated as unreliable.
Next steps: re-run on a biologist-checked set of original camera files with more individuals, and test a
re-ID model trained for tigers (pretrained MegaDescriptor, then fine-tuning on ATR data).

## Known limits
- Results so far come from **synthetic** stripe images, where same-animal pairs scored 90–200+ points
  and different animals ≤ 8. **Real photos will be harder**: motion blur, IR glare, partial bodies,
  extreme angles, wet fur, grass across the flank. Expect overlap between "same" and "different" scores
  and set the bands from your own data.
- Pose changes beyond ~30–40° from side-on reduce matching points strongly.
- Left vs right flank are different patterns: a left flank can never match a right flank. Linking the two
  sides of one tiger needs evidence such as paired cameras photographing both sides at the same moment.
- The score is not a probability and never proof.
- Search time grows with the gallery (roughly 15–30 ms per photo pair on one CPU core). With
  ~100 tigers × 2 sides × 12 references it takes 10–40 s per new photo, which runs in the background.
  The embedding (below) can be used as a fast pre-filter if this grows.

## Validate on ATR photos before relying on it
1. Load past survey photos whose identities are already settled (e.g. from the previous cycle's
   ExtractCompare/NTCA results), crop and verify them in the system. Use `--session` labels per survey.
2. Run:
   ```bash
   cd backend && python ../scripts/evaluate.py --csv eval.csv
   python ../scripts/evaluate.py --session "Phase IV 2025-26"     # a held-out season
   ```
   Each verified photo is matched against all the others. The report gives top-1 and top-5 rates and the
   "new individual" case, **separately for day, night/IR, quality grade and body side**, and lists confident
   wrong suggestions to inspect.
3. Set `ATR_STRONG_INLIERS` / `ATR_MODERATE_INLIERS` so that "strong" almost never occurs between different tigers.
4. Repeat each season, and after any change of model or settings.
5. The dashboard also shows how often reviewers picked the first suggestion. That is a monitoring signal,
   not an accuracy measure, because reviewers see the suggestions.

## Auto-accept only after validation
The optional auto-accept rule (Settings, admin only, **off by default**) confirms very strong matches to
already-verified tigers without a person, then lists them for a biologist to spot-check. It is only safe
if strong scores between *different* tigers never happen on ATR's photos. Before switching it on:
1. Run `scripts/evaluate.py` on at least a few hundred original (not WhatsApp-compressed) photos of
   tigers whose identities are settled, covering day and night/IR, and several camera stations.
2. Look at the highest matching-point score between two **different** tigers in the report. Set the
   auto-accept threshold well above it (it cannot be set below 60; the default is 100).
3. Check that a useful share of same-tiger pairs still score above the threshold; otherwise auto-accept
   would rarely fire and is not worth the risk.
4. Write which evaluation you used in the reason box when switching it on. Repeat the evaluation each
   season and after any change of camera model or matcher settings.

On the first real test (10 December 2026, WhatsApp copies, 4 folders) the matcher was barely better than
chance, so auto-accept should stay off for now.

## Improving with a trained model (needs ATR's labelled data)
A trained re-identification network can cope better with pose and blur, but only once it has learned
from enough verified ATR photos. `scripts/train_embedding.py` fine-tunes a PyTorch backbone with
batch-hard triplet loss on verified crops (left and right flanks as separate classes, no horizontal flips,
brightness/blur augmentation for IR):

```bash
pip install -r backend/requirements-ml.txt
cd backend
python ../scripts/train_embedding.py export --out /data/atr_train
python ../scripts/train_embedding.py train --data /data/atr_train --out /srv/atr/models/atr_reid.pt \
    --arch resnet50 --pretrained --epochs 40 --holdout-session "Phase IV 2025-26"
```
Rough guide: at least 30–50 individuals with 4+ verified photos of a flank each, including night frames.
Then set `ATR_MATCHER=sift+embedding` and `ATR_EMBEDDING_MODEL=file:/srv/atr/models/atr_reid.pt`, re-process,
and compare `evaluate.py` against the SIFT-only baseline on the held-out season. Keep it only if it is better
on **both** day and IR photos.

A general pretrained wildlife re-ID model (MegaDescriptor, `ATR_EMBEDDING_MODEL=hf-hub:BVRA/MegaDescriptor-L-384`)
can also be tried without training. It was trained on public datasets including tigers, but it has not
been tested on ATR camera-trap photos.

## Detection
By default a person draws the crop, which takes a few seconds per photo and avoids background errors.
The optional MegaDetector plugin proposes "animal" boxes automatically; the species is still confirmed
by the reviewer. A tiger-specific detector or flank-side classifier can be added in `pipeline/detect.py`
once trained on approved ATR data.
