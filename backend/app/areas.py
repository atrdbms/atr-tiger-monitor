"""Forest boundaries (Range / Beat / Compartment) from KML or KMZ files, and point-in-polygon lookup.

A typical forest-department compartment layer (exported from a shapefile) has one polygon per
compartment, with attribute columns such as RANGE, BEAT and COMP_NEW. One import of that file is
enough: each polygon stores whichever of the three names the admin maps. Separate Range or Beat
layers can be imported too. For a photo with GPS, each name comes from the smallest boundary
polygon that contains the point and has that name.

Boundaries are never deleted: re-importing a layer archives the previous version.
"""
from __future__ import annotations

import io
import re
import zipfile

from defusedxml import ElementTree as ET
from geoalchemy2.elements import WKTElement
from shapely.geometry import MultiPolygon, Polygon
from shapely.validation import make_valid
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from . import audit
from .models import Area, Image, User

MAX_KML_BYTES = 200 * 1024 * 1024  # after unzipping a KMZ
FIELDS = ("range_name", "beat", "compartment")
NAME_KEY = "(placemark name)"


class KmlError(ValueError):
    pass


# ---------------------------------------------------------------- reading KML / KMZ
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(el, name):
    return [c for c in el if _local(c.tag) == name]


def _find_all(el, name):
    return [c for c in el.iter() if _local(c.tag) == name]


def _ring(el) -> list[tuple[float, float]]:
    coords = _find_all(el, "coordinates")
    if not coords or not coords[0].text:
        return []
    pts = []
    for tok in coords[0].text.split():
        parts = tok.split(",")
        if len(parts) >= 2:
            pts.append((float(parts[0]), float(parts[1])))
    return pts


def _polygon(el) -> Polygon | None:
    outer = [r for b in _children(el, "outerBoundaryIs") for r in _find_all(b, "LinearRing")]
    if not outer:
        return None
    shell = _ring(outer[0])
    holes = [_ring(r) for b in _children(el, "innerBoundaryIs") for r in _find_all(b, "LinearRing")]
    holes = [h for h in holes if len(h) >= 4]
    if len(shell) < 4:
        return None
    return Polygon(shell, holes)


def _to_multi(polys: list[Polygon]) -> MultiPolygon | None:
    parts: list[Polygon] = []
    for p in polys:
        if not p.is_valid:
            p = make_valid(p)
        if isinstance(p, Polygon):
            parts.append(p)
        elif hasattr(p, "geoms"):
            parts.extend(g for g in p.geoms if isinstance(g, Polygon))
    parts = [p for p in parts if not p.is_empty and p.area > 0]
    return MultiPolygon(parts) if parts else None


def read_kml(data: bytes, filename: str = "") -> dict:
    """Return {"features": [{"name", "fields", "geom"}], "skipped": n}."""
    if data[:2] == b"PK" or filename.lower().endswith(".kmz"):
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as e:
            raise KmlError("The KMZ file is damaged") from e
        kmls = [i for i in z.infolist() if i.filename.lower().endswith(".kml")]
        if not kmls:
            raise KmlError("No .kml file found inside the KMZ")
        info = sorted(kmls, key=lambda i: (i.filename.lower() != "doc.kml", -i.file_size))[0]
        if info.file_size > MAX_KML_BYTES:
            raise KmlError("The KML inside the KMZ is too large")
        with z.open(info) as f:
            data = f.read(MAX_KML_BYTES + 1)
        if len(data) > MAX_KML_BYTES:
            raise KmlError("The KML inside the KMZ is too large")
    try:
        root = ET.fromstring(data)
    except Exception as e:  # defusedxml also refuses entity tricks
        raise KmlError(f"This is not a readable KML file ({type(e).__name__})") from e
    if _local(root.tag).lower() != "kml":
        raise KmlError("This is not a KML file")
    feats, skipped = [], 0
    for pm in _find_all(root, "Placemark"):
        name_el = _children(pm, "name")
        name = (name_el[0].text or "").strip() if name_el else ""
        fields: dict[str, str] = {}
        for sd in _find_all(pm, "SimpleData"):
            k = sd.get("name")
            if k:
                fields[k] = (sd.text or "").strip()
        for d in _find_all(pm, "Data"):
            k = d.get("name")
            v = _children(d, "value")
            if k and k not in fields:
                fields[k] = ((v[0].text if v else "") or "").strip()
        geom = _to_multi([p for p in (_polygon(e) for e in _find_all(pm, "Polygon")) if p is not None])
        if geom is None:
            skipped += 1  # points, lines or empty placemarks
            continue
        b = geom.bounds
        if not (-180 <= b[0] <= 180 and -180 <= b[2] <= 180 and -90 <= b[1] <= 90 and -90 <= b[3] <= 90):
            raise KmlError("Coordinates are not longitude/latitude (WGS84). Export the KML in EPSG:4326.")
        feats.append({"name": name, "fields": fields, "geom": geom})
    if not feats:
        raise KmlError("No boundary polygons found in this file")
    return {"features": feats, "skipped": skipped}


def guess_mapping(field_names: list[str]) -> dict[str, str | None]:
    def pick(patterns):
        for pat in patterns:
            for f in field_names:
                if re.fullmatch(pat, f, re.I):
                    return f
        return None

    return {
        "range_name": pick([r"range(_?name)?", r"rng(_?name)?", r"range.*"]),
        "beat": pick([r"beat(_?name)?", r"beat.*"]),
        "compartment": pick([r"comp(artment)?(_?(no|num|number|name|new|id))?", r"compt?(_?(no|num|new))?", r"comp.*"]),
    }


def preview(parsed: dict) -> dict:
    feats = parsed["features"]
    names = sorted({k for f in feats for k in f["fields"]})
    cols = {}
    for k in [NAME_KEY] + names:
        vals = [f["name"] if k == NAME_KEY else f["fields"].get(k, "") for f in feats]
        nonempty = [v for v in vals if v]
        cols[k] = {"distinct": len(set(nonempty)), "filled": len(nonempty), "examples": sorted(set(nonempty))[:6]}
    mapping = guess_mapping(names)
    if not mapping["compartment"] and cols[NAME_KEY]["filled"]:
        mapping["compartment"] = None  # the admin can pick the placemark name explicitly
    minx = min(f["geom"].bounds[0] for f in feats)
    miny = min(f["geom"].bounds[1] for f in feats)
    maxx = max(f["geom"].bounds[2] for f in feats)
    maxy = max(f["geom"].bounds[3] for f in feats)
    return {"polygons": len(feats), "skipped": parsed["skipped"], "fields": cols, "suggested": mapping,
            "bounds": [round(minx, 5), round(miny, 5), round(maxx, 5), round(maxy, 5)]}


# ---------------------------------------------------------------- storing
def _value(f: dict, key: str | None) -> str | None:
    if not key:
        return None
    v = f["name"] if key == NAME_KEY else f["fields"].get(key)
    v = (v or "").strip()
    return v[:120] or None


def import_layer(db: Session, user: User, parsed: dict, mapping: dict, layer: str, ip: str | None) -> dict:
    if not any(mapping.get(k) for k in FIELDS):
        raise KmlError("Choose at least one column for Range, Beat or Compartment")
    layer = layer.strip()[:200] or "boundaries"
    old = list(db.execute(select(Area).where(Area.layer == layer, Area.archived_at.is_(None))).scalars())
    for a in old:
        a.archived_at, a.archived_by_id, a.archive_reason = func.now(), user.id, "Replaced by a new import of this layer"
    n = 0
    for f in parsed["features"]:
        vals = {k: _value(f, mapping.get(k)) for k in FIELDS}
        if not any(vals.values()):
            continue
        db.add(Area(layer=layer, geom=WKTElement(f["geom"].wkt, srid=4326), attributes=f["fields"] or None,
                    uploaded_by_id=user.id, **vals))
        n += 1
    db.flush()
    db.execute(text("UPDATE areas SET area_m2 = ST_Area(geom::geography) WHERE area_m2 IS NULL AND archived_at IS NULL"))
    updated = reassign_all(db)
    audit.log(db, user, "areas.import", "areas", layer,
              {"polygons": n, "replaced": len(old), "mapping": mapping, "photos_updated": updated}, ip)
    return {"layer": layer, "polygons": n, "replaced": len(old), "photos_updated": updated}


def archive_layer(db: Session, user: User, layer: str, reason: str, ip: str | None) -> int:
    rows = list(db.execute(select(Area).where(Area.layer == layer, Area.archived_at.is_(None))).scalars())
    for a in rows:
        a.archived_at, a.archived_by_id, a.archive_reason = func.now(), user.id, reason
    audit.log(db, user, "areas.archive", "areas", layer, {"polygons": len(rows), "reason": reason}, ip)
    return len(rows)


def layers(db: Session) -> list[dict]:
    q = select(Area.layer, func.count(), func.count(func.distinct(Area.range_name)), func.count(func.distinct(Area.beat)),
               func.count(Area.compartment), func.max(Area.uploaded_at)
               ).where(Area.archived_at.is_(None)).group_by(Area.layer).order_by(Area.layer)
    return [{"layer": l, "polygons": n, "ranges": r, "beats": b, "compartments": c, "uploaded_at": at.isoformat() if at else None}
            for l, n, r, b, c, at in db.execute(q).all()]


# ---------------------------------------------------------------- lookup
_LOOKUP = """
SELECT
 (SELECT range_name FROM areas WHERE archived_at IS NULL AND range_name IS NOT NULL AND ST_Covers(geom, p) ORDER BY area_m2 NULLS LAST LIMIT 1),
 (SELECT beat FROM areas WHERE archived_at IS NULL AND beat IS NOT NULL AND ST_Covers(geom, p) ORDER BY area_m2 NULLS LAST LIMIT 1),
 (SELECT compartment FROM areas WHERE archived_at IS NULL AND compartment IS NOT NULL AND ST_Covers(geom, p) ORDER BY area_m2 NULLS LAST LIMIT 1)
FROM (SELECT {point} AS p) AS pt
"""


def lookup(db: Session, lat: float, lon: float) -> dict:
    row = db.execute(text(_LOOKUP.format(point="ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)")), {"lat": lat, "lon": lon}).one()
    return dict(zip(FIELDS, row))


def apply_to_image(db: Session, img: Image, typed: dict | None = None) -> list[str]:
    """Fill Range/Beat/Compartment from boundaries for an image with GPS. Boundary names win over
    typed ones; returns warnings where they differ."""
    if img.location is None:
        return []
    db.flush()
    row = db.execute(text(_LOOKUP.format(point="(SELECT location::geometry FROM images WHERE id = :id)")), {"id": img.id}).one()
    found = dict(zip(FIELDS, row))
    if not any(found.values()):
        return ["GPS point is outside all loaded boundaries"] if db.execute(
            select(func.count()).select_from(Area).where(Area.archived_at.is_(None))).scalar() else []
    warnings = []
    labels = {"range_name": "Range", "beat": "Beat", "compartment": "Compartment"}
    for k, v in found.items():
        if not v:
            continue
        before = (typed or {}).get(k) or getattr(img, k)
        if before and before.strip().lower() != v.lower():
            warnings.append(f"{labels[k]} typed as '{before}' but the GPS point lies in '{v}'; using '{v}'")
        setattr(img, k, v)
    img.area_source = "kml"
    return warnings


def reassign_all(db: Session) -> int:
    """Re-run the lookup for every photo with GPS (after boundaries change)."""
    sub = lambda col: (f"(SELECT a.{col} FROM areas a WHERE a.archived_at IS NULL AND a.{col} IS NOT NULL "
                       f"AND ST_Covers(a.geom, i.location::geometry) ORDER BY a.area_m2 NULLS LAST LIMIT 1)")
    res = db.execute(text(f"""
        UPDATE images i SET
          range_name = COALESCE({sub('range_name')}, i.range_name),
          beat = COALESCE({sub('beat')}, i.beat),
          compartment = COALESCE({sub('compartment')}, i.compartment),
          area_source = 'kml'
        WHERE i.location IS NOT NULL AND EXISTS (
          SELECT 1 FROM areas a WHERE a.archived_at IS NULL AND ST_Covers(a.geom, i.location::geometry))
    """))
    return res.rowcount or 0
