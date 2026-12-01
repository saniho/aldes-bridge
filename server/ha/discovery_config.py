"""Construction des configs HA auto-discovery pour une PAC Aldes."""
import json
import logging

from ..device_profile import air_mode_code, telemetry_field, zone_state
from ..utils import safe_float
from .mode_mappings import (
    ALDES_TO_HA_PRESET, ALDES_WATER_TO_HA,
    profile_mode_labels,
)

_log = logging.getLogger("aldes-ha-discovery")

_COOLING_CODES = frozenset({"F", "G", "H", "I"})
_HEATING_CODES = frozenset({"B", "C", "D", "E"})

# AntiL encode l'etat et le jour dans une seule valeur : 0 = inactif,
# 1..7 = actif du lundi au dimanche.
ANTIL_DAYS = ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche")


def _air_mode_code(data, profile=None):
    raw = data.get(telemetry_field(profile, "air_mode_field", "UAM"), "") if data else ""
    return air_mode_code(raw, profile) or ""


def _filter_air_programs(clim_labels, heat_labels, air_code):
    """Retourne les presets air selon la famille active (issue #67).

    clim (F-I) → uniquement les presets clim, heat (B-E) → uniquement les
    presets chauffage, off (A) ou inconnu → union des deux (permet de
    choisir une famille depuis HA).
    """
    if air_code in _COOLING_CODES:
        selected = clim_labels
    elif air_code in _HEATING_CODES:
        selected = heat_labels
    else:
        selected = clim_labels + heat_labels
    return list(dict.fromkeys(selected))


def _get_min_max(data, profile=None):
    if data is None:
        return 5, 30
    is_cooling = _air_mode_code(data, profile) in _COOLING_CODES
    if is_cooling:
        mi = safe_float(data.get("FMiST"))
        ma = safe_float(data.get("FMaST"))
    else:
        mi = safe_float(data.get("CMiST"))
        ma = safe_float(data.get("CMaST"))
    if mi is None:
        mi = min(
            safe_float(data.get("CMiST")) or 5,
            safe_float(data.get("FMiST")) or 5,
        )
    if ma is None:
        ma = max(
            safe_float(data.get("CMaST")) or 30,
            safe_float(data.get("FMaST")) or 30,
        )
    return int(mi), int(ma)


def detect_active_zones(data, profile=None):
    """Zones actives d'une trame, filtrees par plausibilite.

    Une zone est active si sa consigne est plausible, ou sa temperature
    mesuree plausible et positive (regle partagee avec l'API via zone_state).
    Les valeurs hors plage (trame decodee de travers) ou quasi nulles sont
    ignorees : sans ce filtre, une trame aberrante creait des entites climate
    fantomes dans Home Assistant (issue #82).
    """
    if data is None:
        return []
    temp_prefix = telemetry_field(profile, "zone_temp_prefix", "MT")
    setpoint_prefix = telemetry_field(profile, "zone_setpoint_prefix", "UsC")
    zone_count = int(telemetry_field(profile, "zone_count", 10))
    zones = []
    for i in range(zone_count):
        _, _, active = zone_state(data.get(f"{temp_prefix}{i}"),
                                  data.get(f"{setpoint_prefix}{i}"), profile)
        if active:
            zones.append(i)
    return zones


def build_vmc_discovery_config(device_id, profile, prefix="aldes"):
    """Configs HA d'une VMC : sensors du profil + select du mode."""
    discovery_prefix = "homeassistant"
    device = {
        "identifiers": [f"aldes_{device_id}"],
        "name": f"Aldes {profile.name}",
        "manufacturer": "Aldes",
        "model": profile.name,
    }
    availability = {
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs = [(f"{discovery_prefix}/select/aldes_vmc_mode/config", json.dumps({
        "name": "Mode",
        "unique_id": f"aldes_{device_id}_vmc_mode",
        "state_topic": f"{prefix}/state/vmc_mode",
        "command_topic": f"{prefix}/set/vmc_mode",
        "options": [m["label"] for m in profile.air_modes],
        "device": device,
        "icon": "mdi:hvac",
        **availability,
    }, ensure_ascii=False))]
    for sensor in (profile.ha_discovery.get("entities", {}) or {}).get("sensors", []) or []:
        key = sensor["key"]
        config = {
            "name": sensor["name"],
            "unique_id": f"aldes_{device_id}_{key}",
            "state_topic": f"{prefix}/state/sensor/{key}",
            "device": device,
            **availability,
        }
        # Les diagnostics sont des champs modem bruts (ids, versions, dates) : pas des mesures.
        if sensor.get("entity_category") != "diagnostic":
            config["state_class"] = "measurement"
        for src, dst in (
            ("unit", "unit_of_measurement"),
            ("device_class", "device_class"),
            ("icon", "icon"),
            ("entity_category", "entity_category"),
            ("value_template", "value_template"),
        ):
            if sensor.get(src):
                config[dst] = sensor[src]
        configs.append((f"{discovery_prefix}/sensor/aldes_{key}/config", json.dumps(config, ensure_ascii=False)))
    return configs


def build_discovery_config(device_id, profile, prefix="aldes", data=None,
                           previous_active_zones=None, zone_sensors=False):
    if profile is not None and profile.type == "vmc":
        return build_vmc_discovery_config(device_id, profile, prefix)
    configs = []
    discovery_prefix = "homeassistant"

    device_info = {
        "identifiers": [f"aldes_{device_id}"],
        "name": "Aldes T.ONE",
        "manufacturer": "Aldes",
        "model": profile.name if profile else "T.ONE AquaAIR",
    }

    min_temp, max_temp = _get_min_max(data, profile)

    active_zones = detect_active_zones(data, profile)
    # Plancher a 10 : les zones de la T.ONE au-dela de zone_count doivent
    # rester purgees si le profil en reduit le nombre.
    zone_count = max(int(telemetry_field(profile, "zone_count", 10)), 10)
    air_programs_clim = profile_mode_labels(profile, "air_modes_clim", ALDES_TO_HA_PRESET)
    air_programs_heat = profile_mode_labels(profile, "air_modes_heat", ALDES_TO_HA_PRESET)
    air_programs = _filter_air_programs(air_programs_clim, air_programs_heat, _air_mode_code(data, profile))
    water_programs = profile_mode_labels(profile, "water_modes", ALDES_WATER_TO_HA)

    ha_entities = (profile.ha_discovery.get("entities", {}) if profile else {}) or {}
    climate_entities = ha_entities.get("climate", []) or []
    temp_step = climate_entities[0].get("temp_step", 1) if climate_entities else 1

    if previous_active_zones is not None:
        for zi in range(zone_count):
            if zi not in active_zones:
                configs.append((f"{discovery_prefix}/climate/aldes_zone{zi}/config", ""))

    for zone_idx in active_zones:
        zone_label = f"Zone {zone_idx + 1}"

        climate_config = {
            "name": zone_label,
            "unique_id": f"aldes_{device_id}_climate_zone{zone_idx}",
            "device": device_info,
            "modes": ["off", "heat", "cool"],
            "mode_state_topic": f"{prefix}/state/mode",
            "mode_command_topic": f"{prefix}/set/mode",
            "temperature_state_topic": f"{prefix}/state/zone{zone_idx}/consigne",
            "temperature_command_topic": f"{prefix}/set/zone{zone_idx}/consigne",
            "current_temperature_topic": f"{prefix}/state/zone{zone_idx}/temperature",
            "temp_unit": "C",
            "min_temp": min_temp,
            "max_temp": max_temp,
            "temp_step": temp_step,
            "precision": 0.1,
            "preset_modes": air_programs,
            "preset_mode_state_topic": f"{prefix}/state/preset",
            "preset_mode_command_topic": f"{prefix}/set/preset",
            "availability_topic": f"{prefix}/state/available",
            "payload_available": "online",
            "payload_not_available": "offline",
            "icon": "mdi:heat-pump",
        }
        configs.append((
            f"{discovery_prefix}/climate/aldes_zone{zone_idx}/config",
            json.dumps(climate_config, ensure_ascii=False),
        ))

    if not active_zones:
        climate_config = {
            "name": "PAC Aldes",
            "unique_id": f"aldes_{device_id}_climate",
            "device": device_info,
            "modes": ["off", "heat", "cool"],
            "mode_state_topic": f"{prefix}/state/mode",
            "mode_command_topic": f"{prefix}/set/mode",
            "temperature_state_topic": f"{prefix}/state/consigne",
            "temperature_command_topic": f"{prefix}/set/consigne",
            "current_temperature_topic": f"{prefix}/state/temperature",
            "temp_unit": "C",
            "min_temp": min_temp,
            "max_temp": max_temp,
            "temp_step": temp_step,
            "precision": 0.1,
            "preset_modes": air_programs,
            "preset_mode_state_topic": f"{prefix}/state/preset",
            "preset_mode_command_topic": f"{prefix}/set/preset",
            "availability_topic": f"{prefix}/state/available",
            "payload_available": "online",
            "payload_not_available": "offline",
            "icon": "mdi:heat-pump",
        }
        configs.append((f"{discovery_prefix}/climate/aldes/config", json.dumps(climate_config, ensure_ascii=False)))

    outdoor_config = {
        "name": "PAC Aldes Extérieur",
        "unique_id": f"aldes_{device_id}_outdoor_temp",
        "state_topic": f"{prefix}/state/sensor/Text",
        "unit_of_measurement": "°C",
        "device_class": "temperature",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "icon": "mdi:thermometer",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/sensor/outdoor_temp/config", json.dumps(outdoor_config, ensure_ascii=False)))

    indoor_config = {
        "name": "PAC Aldes Intérieur",
        "unique_id": f"aldes_{device_id}_indoor_temp",
        "state_topic": f"{prefix}/state/sensor/MT0",
        "unit_of_measurement": "°C",
        "device_class": "temperature",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "icon": "mdi:thermometer",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/sensor/indoor_temp/config", json.dumps(indoor_config, ensure_ascii=False)))

    mode_config = {
        "name": "PAC Aldes Mode Air",
        "unique_id": f"aldes_{device_id}_air_mode",
        "state_topic": f"{prefix}/state/sensor/UAM",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "icon": "mdi:fog",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/sensor/air_mode/config", json.dumps(mode_config, ensure_ascii=False)))

    compressor_config = {
        "name": "PAC Aldes Compresseur",
        "unique_id": f"aldes_{device_id}_compressor",
        "state_topic": f"{prefix}/state/sensor/MfAc",
        "payload_on": "1",
        "payload_off": "0",
        "device_class": "running",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "icon": "mdi:cog",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/binary_sensor/compressor/config", json.dumps(compressor_config, ensure_ascii=False)))

    antil_config = {
        "name": "Protection anti-légionelles",
        "unique_id": f"aldes_{device_id}_antil",
        "state_topic": f"{prefix}/state/antil",
        "payload_on": "on",
        "payload_off": "off",
        "device_class": "running",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "icon": "mdi:shield-check",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/binary_sensor/antil/config", json.dumps(antil_config, ensure_ascii=False)))

    antil_enable_config = {
        "name": "PAC Aldes Protection anti-légionelles",
        "unique_id": f"aldes_{device_id}_antil_enable",
        "state_topic": f"{prefix}/state/antil",
        "command_topic": f"{prefix}/set/antil",
        "payload_on": "on",
        "payload_off": "off",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "icon": "mdi:shield-check",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/switch/antil/config", json.dumps(antil_enable_config, ensure_ascii=False)))

    antil_day_config = {
        "name": "PAC Aldes Jour traitement anti-légionelles",
        "unique_id": f"aldes_{device_id}_antil_day",
        "state_topic": f"{prefix}/state/antil_day",
        "command_topic": f"{prefix}/set/antil_day",
        "options": list(ANTIL_DAYS),
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "icon": "mdi:calendar-week",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/select/antil_day/config", json.dumps(antil_day_config, ensure_ascii=False)))

    water_heater_config = {
        "name": "Ballon ECS",
        "unique_id": f"aldes_{device_id}_water_heater",
        "device": device_info,
        "operation_list": water_programs,
        "operation_mode_state_topic": f"{prefix}/state/ecs",
        "operation_mode_command_topic": f"{prefix}/set/ecs",
        "current_temperature_topic": f"{prefix}/state/sensor/TBBa",
        "current_temperature_unit": "°C",
        "device_class": "water_heater",
        "icon": "mdi:water-boiler",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/water_heater/aldes_ballon/config", json.dumps(water_heater_config, ensure_ascii=False)))

    dhw_level_config = {
        "name": "Niveau ECS",
        "unique_id": f"aldes_{device_id}_dhw_level",
        "state_topic": f"{prefix}/state/sensor/NED",
        "unit_of_measurement": "%",
        "icon": "mdi:water-percent",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/sensor/dhw_level/config", json.dumps(dhw_level_config, ensure_ascii=False)))

    dhw_temp_bottom_config = {
        "name": "Ballon ECS Bas",
        "unique_id": f"aldes_{device_id}_dhw_temp_bottom",
        "state_topic": f"{prefix}/state/sensor/TBBa",
        "unit_of_measurement": "°C",
        "device_class": "temperature",
        "icon": "mdi:thermometer",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/sensor/dhw_temp_bottom/config", json.dumps(dhw_temp_bottom_config, ensure_ascii=False)))

    dhw_temp_top_config = {
        "name": "Ballon ECS Haut",
        "unique_id": f"aldes_{device_id}_dhw_temp_top",
        "state_topic": f"{prefix}/state/sensor/TBHa",
        "unit_of_measurement": "°C",
        "device_class": "temperature",
        "icon": "mdi:thermometer",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/sensor/dhw_temp_top/config", json.dumps(dhw_temp_top_config, ensure_ascii=False)))

    vacation_start_config = {
        "name": "PAC Aldes Vacances Début",
        "unique_id": f"aldes_{device_id}_vacation_start",
        "state_topic": f"{prefix}/state/vacation_start",
        "command_topic": f"{prefix}/set/vacation_start",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "icon": "mdi:calendar-start",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/date/vacation_start/config", json.dumps(vacation_start_config, ensure_ascii=False)))

    vacation_end_config = {
        "name": "PAC Aldes Vacances Fin",
        "unique_id": f"aldes_{device_id}_vacation_end",
        "state_topic": f"{prefix}/state/vacation_end",
        "command_topic": f"{prefix}/set/vacation_end",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "icon": "mdi:calendar-end",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/date/vacation_end/config", json.dumps(vacation_end_config, ensure_ascii=False)))

    vacation_enable_config = {
        "name": "PAC Aldes Vacances",
        "unique_id": f"aldes_{device_id}_vacation_enable",
        "state_topic": f"{prefix}/state/vacation_enable",
        "command_topic": f"{prefix}/set/vacation_enable",
        "payload_on": "on",
        "payload_off": "off",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "icon": "mdi:beach",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/switch/vacation_enable/config", json.dumps(vacation_enable_config, ensure_ascii=False)))

    people_config = {
        "name": "Nombre de personnes",
        "unique_id": f"aldes_{device_id}_people",
        "state_topic": f"{prefix}/state/people",
        "command_topic": f"{prefix}/set/people",
        "min": 2,
        "max": 6,
        "step": 1,
        "mode": "slider",
        "device": {"identifiers": [f"aldes_{device_id}"]},
        "icon": "mdi:account-group",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/number/aldes_people/config", json.dumps(people_config, ensure_ascii=False)))

    bridge_status_config = {
        "name": "Aldes Bridge Status",
        "unique_id": f"aldes_{device_id}_bridge_status",
        "state_topic": f"{prefix}/health/status",
        "payload_on": "degraded",
        "payload_off": "ok",
        "device_class": "problem",
        "device": device_info,
        "icon": "mdi:heart-pulse",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/binary_sensor/bridge_status/config", json.dumps(bridge_status_config, ensure_ascii=False)))

    bridge_uptime_config = {
        "name": "Aldes Bridge Uptime",
        "unique_id": f"aldes_{device_id}_bridge_uptime",
        "state_topic": f"{prefix}/health/uptime",
        "unit_of_measurement": "s",
        "device_class": "duration",
        "device": device_info,
        "icon": "mdi:timer-outline",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/sensor/bridge_uptime/config", json.dumps(bridge_uptime_config, ensure_ascii=False)))

    mqtt_connected_config = {
        "name": "Aldes MQTT Connected",
        "unique_id": f"aldes_{device_id}_mqtt_connected",
        "state_topic": f"{prefix}/health/mqtt_connected",
        "payload_on": "true",
        "payload_off": "false",
        "device_class": "connectivity",
        "device": device_info,
        "icon": "mdi:lan-connect",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/binary_sensor/mqtt_connected/config", json.dumps(mqtt_connected_config, ensure_ascii=False)))

    box_connected_config = {
        "name": "Aldes Box Connected",
        "unique_id": f"aldes_{device_id}_box_connected",
        "state_topic": f"{prefix}/health/box_connected",
        "payload_on": "true",
        "payload_off": "false",
        "device_class": "connectivity",
        "device": device_info,
        "icon": "mdi:router-wireless",
        "availability_topic": f"{prefix}/state/available",
        "payload_available": "online",
        "payload_not_available": "offline",
    }
    configs.append((f"{discovery_prefix}/binary_sensor/box_connected/config", json.dumps(box_connected_config, ensure_ascii=False)))

    ventilation_sensors = [
        ("fan_rpm", "RVeI", "Ventilateur Aldes", "mdi:fan", "rpm"),
        ("airflow_nominal", "Dno", "Debit nominal Aldes", "mdi:air-filter", "m\u00b3/h"),
        ("airflow_max", "Dma", "Debit max Aldes", "mdi:air-filter", "m\u00b3/h"),
        ("airflow_medium", "Dint", "Debit intermediaire Aldes", "mdi:air-filter", "m\u00b3/h"),
        ("airflow_night", "DLN", "Debit nuit Aldes", "mdi:air-filter", "m\u00b3/h"),
        ("airflow_full", "DPLe", "Debit plein Aldes", "mdi:air-filter", "m\u00b3/h"),
        ("airflow_max_co2", "DmCO", "Debit max CO2 Aldes", "mdi:air-filter", "m\u00b3/h"),
    ]
    for suffix, aldes_key, name, icon, unit in ventilation_sensors:
        vent_config = {
            "name": name,
            "unique_id": f"aldes_{device_id}_{suffix}",
            "state_topic": f"{prefix}/state/sensor/{aldes_key}",
            "unit_of_measurement": unit,
            "device": {"identifiers": [f"aldes_{device_id}"]},
            "icon": icon,
            "availability_topic": f"{prefix}/state/available",
            "payload_available": "online",
            "payload_not_available": "offline",
        }
        configs.append((f"{discovery_prefix}/sensor/{suffix}/config", json.dumps(vent_config, ensure_ascii=False)))

    energy_sensors = [
        ("energy_ecs", "Consommation ECS", "mdi:water-boiler", "energy_ecs"),
        ("energy_heating_c", "Consommation Climatisation", "mdi:snowflake", "energy_heating_c"),
        ("energy_heating_h", "Consommation Chauffage H", "mdi:fire", "energy_heating_h"),
    ]
    for suffix, name, icon, topic_key in energy_sensors:
        energy_config = {
            "name": name,
            "unique_id": f"aldes_{device_id}_{suffix}",
            "state_topic": f"{prefix}/state/energy/{topic_key}",
            "unit_of_measurement": "kWh",
            "device_class": "energy",
            "state_class": "total_increasing",
            "device": {"identifiers": [f"aldes_{device_id}"]},
            "icon": icon,
            "availability_topic": f"{prefix}/state/available",
            "payload_available": "online",
            "payload_not_available": "offline",
        }
        configs.append((f"{discovery_prefix}/sensor/{suffix}/config", json.dumps(energy_config, ensure_ascii=False)))

    if zone_sensors:
        for zone_idx in active_zones:
            zone_temp_config = {
                "name": f"Zone {zone_idx + 1} Température",
                "unique_id": f"aldes_{device_id}_zone{zone_idx}_temp_sensor",
                "state_topic": f"{prefix}/state/zone{zone_idx}/temperature",
                "unit_of_measurement": "°C",
                "device_class": "temperature",
                "device": device_info,
                "icon": "mdi:thermometer",
                "availability_topic": f"{prefix}/state/available",
                "payload_available": "online",
                "payload_not_available": "offline",
            }
            configs.append((
                f"{discovery_prefix}/sensor/zone{zone_idx}_temp/config",
                json.dumps(zone_temp_config, ensure_ascii=False),
            ))

        for zi in range(zone_count):
            if zi not in active_zones:
                configs.append((
                    f"{discovery_prefix}/sensor/zone{zi}_temp/config", "",
                ))

    return configs
