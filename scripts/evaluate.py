"""Measure how well the matcher ranks the right tiger, using photos biologists have verified.

For every verified photo, the photo is matched against all OTHER verified photos (it never
sees itself) and we record where its true tiger appears in the suggestion list.
Photos whose tiger has no other photo of that side test the "new individual" case: the
right outcome there is that no suggestion reaches the 'moderate' band.

Results are broken down by day vs night/IR, quality grade and body side, as the ATR
specification requires. Run it on photos that were NOT used to train any model.

  cd backend && python ../scripts/evaluate.py [--csv results.csv] [--session "Phase IV 2026"]
"""
from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from sqlalchemy import select  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import Image, ImageStatus  # noqa: E402
from app.pipeline.runner import find_candidates  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv")
    ap.add_argument("--session", help="only photos from this survey session (e.g. a held-out season)")
    a = ap.parse_args()
    db = SessionLocal()
    q = select(Image).where(Image.status.in_([ImageStatus.confirmed, ImageStatus.new_tiger]), Image.archived_at.is_(None))
    if a.session:
        q = q.where(Image.session_label == a.session)
    imgs = list(db.execute(q).scalars())
    side_count = defaultdict(int)
    for i in imgs:
        side_count[(i.tiger_id, i.viewpoint)] += 1
    rows = []
    for i in imgs:
        cands = [c for c in find_candidates(db, i, top=10) if not c.get("pending_peer")]
        known = side_count[(i.tiger_id, i.viewpoint)] > 1
        rank = next((c["rank"] for c in cands if c["tiger_id"] == i.tiger_id), None)
        top = cands[0] if cands else None
        rows.append({
            "image_id": i.id, "tiger": i.tiger.code, "side": i.viewpoint.value,
            "light": "night_ir" if i.is_night_ir else "day", "quality": i.quality_grade or "?",
            "case": "known" if known else "new_individual", "true_rank": rank,
            "top_tiger": top["tiger_code"] if top else None, "top_inliers": top["inliers"] if top else 0,
            "top_band": top["band"] if top else None,
        })
    db.close()

    def summarise(label, sub):
        known = [r for r in sub if r["case"] == "known"]
        new = [r for r in sub if r["case"] == "new_individual"]
        t1 = sum(1 for r in known if r["true_rank"] == 1)
        t5 = sum(1 for r in known if r["true_rank"] and r["true_rank"] <= 5)
        # a known tiger counted as found only if its band is at least moderate
        fn = sum(1 for r in known if r["true_rank"] == 1 and r["top_band"] == "weak")
        new_ok = sum(1 for r in new if r["top_band"] in (None, "weak"))
        print(f"{label:<28} known={len(known):>4}  top-1={pct(t1, len(known)):>6}  top-5={pct(t5, len(known)):>6}  "
              f"right-but-weak={fn:>3}   new={len(new):>4}  correctly-no-strong-match={pct(new_ok, len(new)):>6}")

    print(f"Matcher: {settings.matcher}. Strong >= {settings.strong_inliers}, moderate >= {settings.moderate_inliers} inliers.\n")
    summarise("ALL", rows)
    for key in ("light", "quality", "side"):
        for v in sorted({r[key] for r in rows}):
            summarise(f"{key}={v}", [r for r in rows if r[key] == v])
    wrong = [r for r in rows if r["case"] == "known" and r["true_rank"] != 1 and r["top_band"] in ("strong", "moderate")]
    if wrong:
        print("\nConfident but WRONG top suggestions (inspect these first):")
        for r in wrong[:30]:
            print(f"  photo #{r['image_id']} is {r['tiger']} but top was {r['top_tiger']} ({r['top_inliers']} pts, {r['top_band']})")
    if a.csv:
        with open(a.csv, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["image_id"])
            w.writeheader()
            w.writerows(rows)
        print(f"\nPer-photo results written to {a.csv}")


def pct(a, b):
    return f"{100 * a / b:.0f}%" if b else "—"


if __name__ == "__main__":
    main()
