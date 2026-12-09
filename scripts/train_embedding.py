"""Fine-tune a tiger re-identification embedding on ATR's own verified photos (PyTorch, triplet loss).

This is the step that turns the prototype into an ATR-specific model. It needs a decent
amount of verified data: as a rough guide, at least ~30-50 individuals with 4+ verified
photos of the same flank each, including night/IR frames. Left and right flanks are
trained as separate classes (they are different patterns).

Steps
  1. Export verified crops (from the server's data directory):
       cd backend && python ../scripts/train_embedding.py export --out /data/atr_train
  2. Train (GPU strongly recommended; CPU works for small tests):
       python ../scripts/train_embedding.py train --data /data/atr_train --out atr_reid.pt \\
           --arch resnet50 --pretrained --epochs 40
     Hold out a whole survey session for testing: --holdout-session "Phase IV 2026"
  3. Point the server at it and re-process the gallery:
       ATR_MATCHER=sift+embedding ATR_EMBEDDING_MODEL=file:/path/atr_reid.pt
  4. Re-run scripts/evaluate.py on the held-out session and compare with the SIFT baseline.
     Only switch the model on if it is better on day AND night/IR photos.

--pretrained downloads ImageNet weights through timm (internet needed once). Without it,
the network starts from random weights and needs much more data.
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def export(out: Path):
    from sqlalchemy import select

    from app.config import settings
    from app.db import SessionLocal
    from app.models import Image, ImageStatus

    db = SessionLocal()
    out.mkdir(parents=True, exist_ok=True)
    meta = []
    q = select(Image).where(Image.status.in_([ImageStatus.confirmed, ImageStatus.new_tiger]), Image.archived_at.is_(None))
    for i in db.execute(q).scalars():
        src = settings.work_dir / str(i.id) / "crop.jpg"
        if not src.exists():
            continue
        cls = f"{i.tiger.code}_{i.viewpoint.value}"
        d = out / cls
        d.mkdir(exist_ok=True)
        shutil.copy(src, d / f"{i.id}.jpg")
        meta.append({"image_id": i.id, "class": cls, "night_ir": i.is_night_ir, "session": i.session_label})
    (out / "meta.json").write_text(json.dumps(meta, indent=1))
    print(f"Exported {len(meta)} crops in {len({m['class'] for m in meta})} classes to {out}")


def train(a):
    import cv2
    import numpy as np
    import timm
    import torch
    import torch.nn.functional as F

    data = Path(a.data)
    meta = json.loads((data / "meta.json").read_text())
    by_cls = defaultdict(list)
    test = []
    for m in meta:
        p = data / m["class"] / f"{m['image_id']}.jpg"
        (test if a.holdout_session and m["session"] == a.holdout_session else by_cls[m["class"]]).append(p)
    classes = [c for c, v in by_cls.items() if len(v) >= 2]
    if len(classes) < 4:
        sys.exit("Need at least 4 classes (tiger+side) with 2 or more photos each.")
    print(f"Training on {sum(len(by_cls[c]) for c in classes)} photos of {len(classes)} tiger-sides; {len(test)} held out")
    size = a.size
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = timm.create_model(a.arch, pretrained=a.pretrained, num_classes=0).to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=a.lr, weight_decay=1e-4)

    def load(p, aug):
        g = cv2.cvtColor(cv2.imread(str(p)), cv2.COLOR_BGR2GRAY)
        g = cv2.createCLAHE(2.0, (8, 8)).apply(g)
        if aug:
            h, w = g.shape
            s = random.uniform(0.85, 1.0)
            ch, cw = int(h * s), int(w * s)
            y, x = random.randint(0, h - ch), random.randint(0, w - cw)
            g = g[y:y + ch, x:x + cw]
            g = np.clip(g.astype(np.float32) * random.uniform(0.7, 1.3) + random.uniform(-25, 25), 0, 255).astype(np.uint8)
            if random.random() < 0.3:
                g = cv2.GaussianBlur(g, (5, 5), 0)
            # never flip horizontally: a mirrored left flank is not the right flank
        g = cv2.resize(g, (size, size), interpolation=cv2.INTER_AREA)
        x = np.repeat(g[None], 3, 0).astype(np.float32) / 255.0
        return torch.from_numpy((x - 0.5) / 0.5)

    for ep in range(a.epochs):
        model.train()
        losses = []
        for _ in range(max(1, len(classes) // a.p)):
            cs = random.sample(classes, min(a.p, len(classes)))
            xs, ys = [], []
            for ci, c in enumerate(cs):
                for p in random.choices(by_cls[c], k=a.k):
                    xs.append(load(p, True))
                    ys.append(ci)
            x = torch.stack(xs).to(dev)
            y = torch.tensor(ys, device=dev)
            e = F.normalize(model(x), dim=1)
            d = torch.cdist(e, e)
            same = y[:, None] == y[None]
            hardest_pos = (d * same).max(1).values
            hardest_neg = (d + 1e3 * same).min(1).values
            loss = F.relu(hardest_pos - hardest_neg + a.margin).mean()  # batch-hard triplet loss
            opt.zero_grad()
            loss.backward()
            opt.step()
            losses.append(loss.item())
        print(f"epoch {ep + 1}/{a.epochs} loss {np.mean(losses):.4f}")
    torch.save({"arch": a.arch, "state_dict": model.cpu().state_dict(), "input_size": size, "classes": classes}, a.out)
    print(f"Saved {a.out}. Next: evaluate on held-out photos before using it (see docstring).")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--out", required=True)
    t = sub.add_parser("train")
    t.add_argument("--data", required=True)
    t.add_argument("--out", default="atr_reid.pt")
    t.add_argument("--arch", default="resnet50")
    t.add_argument("--pretrained", action="store_true")
    t.add_argument("--epochs", type=int, default=40)
    t.add_argument("--size", type=int, default=224)
    t.add_argument("--p", type=int, default=8, help="classes per batch")
    t.add_argument("--k", type=int, default=4, help="photos per class per batch")
    t.add_argument("--lr", type=float, default=3e-4)
    t.add_argument("--margin", type=float, default=0.3)
    t.add_argument("--holdout-session")
    a = ap.parse_args()
    export(Path(a.out)) if a.cmd == "export" else train(a)
