"""Routes energie : lecture et correction des totaux a vie Co* (issue #95)."""
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import get_state

router = APIRouter(prefix="/api/energy", tags=["energy"])

ENERGY_KEYS = ("energy_ecs", "energy_heating_c", "energy_heating_h")


class EnergyResetBody(BaseModel):
    key: str
    total: Optional[float] = None


@router.get("")
def api_energy(request: Request):
    return get_state(request).energy_state()


@router.post("/reset")
def api_energy_reset(request: Request, body: EnergyResetBody):
    if body.key not in ENERGY_KEYS:
        return JSONResponse(
            status_code=400, content={"error": f"cle inconnue: {body.key}"})
    try:
        total = get_state(request).reset_energy_total(body.key, body.total)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    return {"ok": True, "key": body.key, "total": total}
