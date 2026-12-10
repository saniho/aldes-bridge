"""Routes settings (parametres persistants)."""
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..utils import iso
from ..zone_names import ZONE_KEYS
from . import get_state
from .schemas import SettingsBody, ZoneNameBody

_log = logging.getLogger("aldes-api")

router = APIRouter(prefix="/api", tags=["settings"])


@router.get("/settings")
def api_settings_get(request: Request):
    cfg = get_state(request).config.get() if get_state(request).config else {}
    return {"settings": cfg}


@router.put("/settings")
def api_settings_set(request: Request, body: SettingsBody):
    st = get_state(request)
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        return JSONResponse(status_code=400, content={"error": "aucun parametre fourni"})
    if st.config is None:
        return JSONResponse(status_code=500, content={"error": "config non initialisee"})
    st.config.set(updates)
    st._purge_now()
    if "ha_mqtt_dry_run" in updates:
        ha_client = getattr(st, "_ha_client", None)
        if ha_client is not None:
            ha_client.dry_run = updates["ha_mqtt_dry_run"]
            _log.info("ha-discovery: dry_run=%s (toggle UI)", updates["ha_mqtt_dry_run"])
    st.events.publish({
        "kind": "status", "ts": iso(),
        "note": f"settings mis a jour : {list(updates.keys())}",
    })
    if "ha_zone_sensors" in updates:
        ha_client = getattr(st, "_ha_client", None)
        if ha_client is not None:
            _log.info("ha-discovery: ha_zone_sensors=%s (toggle UI)", updates["ha_zone_sensors"])
    return {"settings": st.config.get()}


@router.put("/zones/{zone}/name")
def api_zone_name(request: Request, zone: str, body: ZoneNameBody):
    """Renomme une zone cote WebUI uniquement (aucun effet box/HA/MQTT)."""
    st = get_state(request)
    if zone not in ZONE_KEYS:
        return JSONResponse(status_code=400, content={"error": "zone invalide"})
    if st.config is None:
        return JSONResponse(status_code=500, content={"error": "config non initialisee"})
    names = st.config.set_zone_name(zone, body.name)
    st.events.publish({
        "kind": "status", "ts": iso(),
        "note": f"zone {zone} renommee" if names.get(zone) else f"nom de zone {zone} reinitialise",
    })
    return {"zone_names": names}
