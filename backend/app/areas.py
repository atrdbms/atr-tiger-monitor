"""Forest boundaries (Range / Beat / Compartment / Grid) from KML or KMZ files, and point-in-polygon lookup.

A typical forest-department compartment layer (exported from a shapefile) has one polygon per
compartment, with attribute columns such as RANGE, BEAT and COMP_NEW. One import of that file is
enough: each polygon stores whichever of the three names the admin maps. Separate Range or Beat
layers can be imported too. For a photo with GPS, each name comes from the smallest boundary
polygon that contains the point and has that name.

A camera-trap grid layer (one polygon per grid cell with a Grid_ID column) works the same way:
photos with GPS get their Grid ID from it, and a blank Camera ID becomes the grid number plus a
letter, one letter per camera site in that grid (300A, 300B, 300C ...).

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
FIELDS = ("range_name", "beat", "compartment", "grid_id")
LABELS = {"range_name": "Range", "beat": "Beat", "compartment": "Compartment", "grid_id": "Grid ID"}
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
        "grid_id": pick([r"grid(_?(id|no|num|number|name))?", r"grid.*"]),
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
    if mapping["grid_id"]:
        # A grid map usually also carries range/beat columns; the compartment map is the better source
        # for those, so only the grid column is suggested (the admin can still pick the others).
        mapping.update(range_name=None, beat=None, compartment=None)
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
    if key and re.fullmatch(r"-?\d+\.0+", v):
        v = v.split(".")[0]  # numbers exported from a shapefile as 300.0
    return v[:120] or None


def import_layer(db: Session, user: User, parsed: dict, mapping: dict, layer: str, ip: str | None) -> dict:
    if not any(mapping.get(k) for k in FIELDS):
        raise KmlError("Choose at least one column for Range, Beat, Compartment or Grid ID")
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
               func.count(Area.compartment), func.count(Area.grid_id), func.max(Area.uploaded_at)
               ).where(Area.archived_at.is_(None)).group_by(Area.layer).order_by(Area.layer)
    return [{"layer": l, "polygons": n, "ranges": r, "beats": b, "compartments": c, "grids": g,
             "uploaded_at": at.isoformat() if at else None}
            for l, n, r, b, c, g, at in db.execute(q).all()]


# ---------------------------------------------------------------- lookup
_LOOKUP = "SELECT " + ",\n ".join(
    f"(SELECT {c} FROM areas WHERE archived_at IS NULL AND {c} IS NOT NULL AND ST_Covers(geom, p) ORDER BY area_m2 NULLS LAST LIMIT 1)"
    for c in FIELDS) + "\nFROM (SELECT {point} AS p) AS pt"
_POINT = "ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)"


def lookup(db: Session, lat: float, lon: float) -> dict:
    row = db.execute(text(_LOOKUP.format(point=_POINT)), {"lat": lat, "lon": lon}).one()
    out = dict(zip(FIELDS, row))
    out["camera_id"] = suggest_camera(db, out["grid_id"], lat, lon) if out["grid_id"] else None
    return out


# ---------------------------------------------------------------- camera IDs from the grid
def _letters(n: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA ..."""
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _letter_index(s: str) -> int:
    n = 0
    for ch in s:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def suggest_camera(db: Session, grid: str, lat: float, lon: float, exclude_id: int | None = None) -> str:
    """Camera ID for a photo at (lat, lon) in this grid: the camera whose first photo in the same grid lies
    at a latitude and longitude that both differ by at most settings.camera_site_deg (default 0.0200),
    otherwise the grid number with the next free letter. The first camera in a grid is A."""
    from .config import settings  # here so tests can change the setting

    # Each camera's place is the GPS point of its first photo, so a camera's area does not drift.
    rows = db.execute(text("""
        SELECT DISTINCT ON (camera_id) camera_id,
               GREATEST(abs(ST_Y(location::geometry) - :lat), abs(ST_X(location::geometry) - :lon)) AS d
        FROM images WHERE grid_id = :g AND upper(camera_id) LIKE upper(:g) || '%' AND id <> COALESCE(CAST(:x AS integer), 0)
          AND location IS NOT NULL
        ORDER BY camera_id, id
    """), {"g": grid, "lat": lat, "lon": lon, "x": exclude_id}).all()
    pat = re.compile(re.escape(grid) + r"([A-Z]+)", re.I)
    used = {}
    for cam, d in rows:
        m = pat.fullmatch(cam or "")
        if m:
            used[cam] = (d, m.group(1).upper())
    near = sorted((d, cam) for cam, (d, _) in used.items() if d is not None and d <= settings.camera_site_deg + 1e-9)
    if near:
        return near[0][1]
    nxt = max((_letter_index(l) for _, l in used.values()), default=-1) + 1
    return f"{grid}{_letters(nxt)}"


def fill_camera(db: Session, img: Image, typed: str | None) -> list[str]:
    """Blank Camera ID -> from grid + GPS. A bare letter typed (e.g. "B") -> grid + letter ("300B").
    Returns warnings."""
    typed = (typed or "").strip()
    if not img.grid_id:
        return []
    if typed and re.fullmatch(r"[A-Za-z]{1,2}", typed):
        img.camera_id = f"{img.grid_id}{typed.upper()}"
        return []
    if not typed:
        if img.location is None:
            return []
        db.flush()
        lat, lon = db.execute(text("SELECT ST_Y(location::geometry), ST_X(location::geometry) FROM images WHERE id = :id"),
                              {"id": img.id}).one()
        img.camera_id = suggest_camera(db, img.grid_id, lat, lon, exclude_id=img.id)
        return []
    m = re.fullmatch(r"(\d+)\s*[A-Za-z]{1,2}", typed)
    if m and img.grid_id.isdigit() and m.group(1).lstrip("0") != img.grid_id.lstrip("0"):
        return [f"Camera ID '{typed}' does not match grid {img.grid_id} where the GPS point lies"]
    return []


def apply_to_image(db: Session, img: Image, typed: dict | None = None) -> list[str]:
    """Fill Range/Beat/Compartment/Grid ID from boundaries for an image with GPS. Boundary names win over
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
    labels = LABELS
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
    sets = ",\n          ".join(f"{c} = COALESCE({sub(c)}, i.{c})" for c in FIELDS)
    res = db.execute(text(f"""
        UPDATE images i SET
          {sets},
          area_source = 'kml'
        WHERE i.location IS NOT NULL AND EXISTS (
          SELECT 1 FROM areas a WHERE a.archived_at IS NULL AND ST_Covers(a.geom, i.location::geometry))
    """))
    return res.rowcount or 0
