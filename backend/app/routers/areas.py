"""Admin upload of forest boundary KML/KMZ files and Range/Beat/Compartment/Grid lookup."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .. import areas
from ..db import get_db
from ..models import User
from ..security import require
from .auth import _client_ip

router = APIRouter(prefix="/api/areas", tags=["areas"])
MAX_UPLOAD = 60 * 1024 * 1024


async def _read(file: UploadFile) -> dict:
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "File larger than 60 MB")
    try:
        return areas.read_kml(data, file.filename or "")
    except areas.KmlError as e:
        raise HTTPException(422, str(e)) from e


@router.get("")
def list_layers(_: User = Depends(require("upload")), db: Session = Depends(get_db)):
    return {"layers": areas.layers(db)}


@router.post("/preview")
async def preview(file: UploadFile = File(...), _: User = Depends(require("manage_areas"))):
    p = areas.preview(await _read(file))
    p["layer"] = file.filename or "boundaries"
    return p


@router.post("/import")
async def do_import(request: Request, file: UploadFile = File(...), layer: str = Form(""),
                    range_field: str = Form(""), beat_field: str = Form(""), compartment_field: str = Form(""), grid_field: str = Form(""),
                    user: User = Depends(require("manage_areas")), db: Session = Depends(get_db)):
    parsed = await _read(file)
    mapping = {"range_name": range_field or None, "beat": beat_field or None, "compartment": compartment_field or None,
               "grid_id": grid_field or None}
    try:
        r = areas.import_layer(db, user, parsed, mapping, layer or file.filename or "boundaries", _client_ip(request))
    except areas.KmlError as e:
        raise HTTPException(422, str(e)) from e
    db.commit()
    return r


class ArchiveIn(BaseModel):
    layer: str
    reason: str


@router.post("/archive")
def archive(body: ArchiveIn, request: Request, user: User = Depends(require("manage_areas")), db: Session = Depends(get_db)):
    if not body.reason.strip():
        raise HTTPException(422, "Give a reason")
    n = areas.archive_layer(db, user, body.layer, body.reason.strip(), _client_ip(request))
    db.commit()
    return {"archived": n}


@router.get("/lookup")
def lookup(lat: float, lon: float, _: User = Depends(require("upload")), db: Session = Depends(get_db)):
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(422, "GPS coordinates out of range")
    return areas.lookup(db, lat, lon)
