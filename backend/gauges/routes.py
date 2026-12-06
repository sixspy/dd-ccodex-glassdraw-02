from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from backend.gauges import service as gauge_svc
from backend.identity.routes import _require_session

router = APIRouter(prefix="/gauges", tags=["gauges"])


class GaugeBody(BaseModel):
    sample_tube_no: str
    kiln_slot_code: str
    measured_mm: float | None = None
    gauge_reading_ok: bool = True


class SampleReturnBody(BaseModel):
    # 回样必须带上实测壁厚；无读数不得把样标回（空读禁用估算顶替）。
    measured_mm: float | None = Field(default=None, ge=0.1, le=5.0)


@router.get("/wall")
def wall_gauges(kiln_slot: str | None = None, authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return {"items": gauge_svc.gauge_table_enriched() if not kiln_slot else gauge_svc.list_gauges(kiln_slot)}


@router.post("/wall")
def post_gauge(body: GaugeBody, authorization: str | None = Header(default=None)) -> dict:
    session = _require_session(authorization)
    result = gauge_svc.record_gauge_reading(
        body.sample_tube_no,
        body.kiln_slot_code,
        body.measured_mm,
        body.gauge_reading_ok,
        session["user_id"],
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("reason") or result.get("cuts"))
    return result


@router.post("/wall/{gauge_id}/return")
def sample_return(
    gauge_id: int,
    body: SampleReturnBody | None = None,
    authorization: str | None = Header(default=None),
) -> dict:
    _require_session(authorization)
    result = gauge_svc.mark_sample_returned(gauge_id, body.measured_mm if body else None)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("reason"))
    return result


@router.get("/summary")
def summary(authorization: str | None = Header(default=None)) -> dict:
    _require_session(authorization)
    return gauge_svc.joint_inspection_summary()