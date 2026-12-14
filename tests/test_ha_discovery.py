"""Tests du module Home Assistant MQTT Auto-Discovery."""
import json
import logging
import socket
import struct
import threading
import time

import pytest

from server.appstate import AppState
from server.events import EventBus
from server.device_profile import load_profile
from server.ha.client import HADiscoveryClient
from server.ha.broker_detection import detect_mqtt_broker
from server.ha.mode_mappings import (
    ALDES_TO_HA_MODE,
    HA_MODE_TO_ALDES,
    ALDES_TO_HA_PRESET,
    HA_PRESET_TO_ALDES,
    ALDES_WATER_TO_HA,
    HA_WATER_TO_ALDES,
)
from server.ha.discovery_config import build_discovery_config as _build_discovery_config
from server.ha.discovery_config import _get_min_max, _air_mode_code


# --- Tests des mappings ---

def test_aldes_to_ha_mode_mapping():
    assert ALDES_TO_HA_MODE["A"] == "off"
    assert ALDES_TO_HA_MODE["B"] == "heat"
    assert ALDES_TO_HA_MODE["C"] == "heat"
    assert ALDES_TO_HA_MODE["D"] == "heat"
    assert ALDES_TO_HA_MODE["I"] == "cool"
    assert ALDES_TO_HA_MODE["H"] == "cool"


def test_ha_to_aldes_mode_mapping():
    assert HA_MODE_TO_ALDES["off"] == "A"
    assert HA_MODE_TO_ALDES["heat"] == "B"
    assert HA_MODE_TO_ALDES["cool"] == "F"


def test_aldes_to_ha_preset_mapping():
    assert ALDES_TO_HA_PRESET["A"] == "Off"
    assert ALDES_TO_HA_PRESET["C"] == "Éco"
    assert ALDES_TO_HA_PRESET["D"] == "Programme A"
    assert ALDES_TO_HA_PRESET["F"] == "Confort"


def test_ha_to_aldes_preset_mapping():
    from server.ha import mode_mappings
    from server.device_profile import load_profile
    profile = load_profile("tone-aquaair")
    mode_mappings.rebuild_from_profile(profile)
    assert mode_mappings.HA_PRESET_TO_ALDES["Éco"] == "C"
    assert mode_mappings.HA_PRESET_TO_ALDES["Confort"] == "B"
    assert mode_mappings.HA_PRESET_TO_ALDES["Programme A"] == "D"
    assert mode_mappings.HA_PRESET_TO_ALDES["Programme C"] == "H"


# --- Tests de la config discovery ---

def test_build_discovery_config_returns_list():
    configs = _build_discovery_config("test_device", None)
    assert isinstance(configs, list)
    assert len(configs) > 0


def test_build_discovery_config_topics():
    configs = _build_discovery_config("test_device", None)
    topics = [t for t, _ in configs]
    assert topics[0].startswith("homeassistant/")  # prefix HA par défaut
    assert any("climate" in t for t, _ in configs)
    assert any("sensor" in t for t, _ in configs)
    assert any("binary_sensor" in t for t, _ in configs)


def test_build_discovery_config_climate_valid():
    profile = load_profile("tone-aquaair")
    configs = _build_discovery_config("dev123", profile)
    climate_topic = None
    climate_payload = None
    for topic, payload in configs:
        if "climate" in topic and payload:
            climate_topic = topic
            climate_payload = json.loads(payload)
            break

    assert climate_topic is not None
    assert climate_payload["name"] == "PAC Aldes"
    assert climate_payload["unique_id"] == "aldes_dev123_climate"
    assert "off" in climate_payload["modes"]
    assert "heat" in climate_payload["modes"]
    assert climate_payload["modes"] == ["off", "heat", "cool"]
    assert "mode_state_topic" in climate_payload
    assert "mode_command_topic" in climate_payload
    assert "temperature_state_topic" in climate_payload
    assert "temperature_command_topic" in climate_payload
    assert "current_temperature_topic" in climate_payload
    assert "preset_modes" in climate_payload
    assert climate_payload["preset_modes"] == [
        "Off", "Confort", "Boost", "Programme C", "Programme D",
        "Éco", "Programme A", "Programme B",
    ]
    assert climate_payload["precision"] == 0.1
    assert climate_payload["temp_step"] == 1
    assert "availability_topic" in climate_payload


# --- Tests filtrage presets par famille (issue #67) ---

def test_build_discovery_presets_filtered_cooling():
    profile = load_profile("tone-aquaair")
    configs = _build_discovery_config("dev123", profile, data={"UAM": 5})
    for topic, payload_str in configs:
        if "climate" in topic and payload_str:
            payload = json.loads(payload_str)
            assert payload["preset_modes"] == [
                "Off", "Confort", "Boost", "Programme C", "Programme D",
            ]
            return
    pytest.fail("climate config non trouvée")


def test_build_discovery_presets_filtered_heating():
    profile = load_profile("tone-aquaair")
    configs = _build_discovery_config("dev123", profile, data={"UAM": 1})
    for topic, payload_str in configs:
        if "climate" in topic and payload_str:
            payload = json.loads(payload_str)
            assert payload["preset_modes"] == [
                "Off", "Confort", "Éco", "Programme A", "Programme B",
            ]
            return
    pytest.fail("climate config non trouvée")


def test_build_discovery_presets_union_when_off():
    profile = load_profile("tone-aquaair")
    configs = _build_discovery_config("dev123", profile, data={"UAM": 0})
    for topic, payload_str in configs:
        if "climate" in topic and payload_str:
            payload = json.loads(payload_str)
            assert payload["preset_modes"] == [
                "Off", "Confort", "Boost", "Programme C", "Programme D",
                "Éco", "Programme A", "Programme B",
            ]
            return
    pytest.fail("climate config non trouvée")


def test_preset_confort_resolves_by_current_family():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state.profile = load_profile("tone-aquaair")
    injected = []
    state._ha_inject_hook = lambda topic, payload, qos: injected.append(json.loads(payload))
    client = HADiscoveryClient(state, dry_run=False)

    client._last_mode = "heat"
    client._handle_preset_command("Confort")
    client._last_mode = "cool"
    client._handle_preset_command("Confort")

    assert injected == [
        {"id": 1, "jsonrpc": "2.0", "method": "changeMode", "params": ["B"]},
        {"id": 1, "jsonrpc": "2.0", "method": "changeMode", "params": ["F"]},
    ]


# --- Tests bornes min/max selon le mode (issue #64) ---

def test_air_mode_code_numeric_to_letter():
    assert _air_mode_code({"UAM": 0}) == "A"
    assert _air_mode_code({"UAM": 1}) == "B"
    assert _air_mode_code({"UAM": 5}) == "F"
    assert _air_mode_code({"UAM": 8}) == "I"
    assert _air_mode_code({"UAM": "5"}) == "F"
    assert _air_mode_code({"UAM": 9}) == ""
    assert _air_mode_code({"UAM": -1}) == ""
    assert _air_mode_code({}) == ""
    assert _air_mode_code(None) == ""
    assert _air_mode_code({"UAM": "F"}) == "F"


def test_get_min_max_heating_uses_cm_bounds():
    data = {"UAM": 1, "CMiST": 10, "CMaST": 28, "FMiST": 22, "FMaST": 31}
    assert _get_min_max(data) == (10, 28)


def test_get_min_max_cooling_uses_fm_bounds():
    data = {"UAM": 5, "CMiST": 10, "CMaST": 28, "FMiST": 22, "FMaST": 31}
    assert _get_min_max(data) == (22, 31)


def test_get_min_max_cooling_boost_uses_fm_bounds():
    data = {"UAM": 6, "CMiST": 10, "CMaST": 28, "FMiST": 22, "FMaST": 31}
    assert _get_min_max(data) == (22, 31)


def test_get_min_max_off_defaults_to_heating():
    data = {"UAM": 0, "CMiST": 10, "CMaST": 28, "FMiST": 22, "FMaST": 31}
    assert _get_min_max(data) == (10, 28)


def test_get_min_max_none_fallback():
    assert _get_min_max(None) == (5, 30)


def test_get_min_max_missing_bounds_fallback():
    data = {"UAM": 1}
    assert _get_min_max(data) == (5, 30)


def test_get_min_max_partial_missing_fallback():
    data = {"UAM": 1, "CMiST": 10}
    mi, ma = _get_min_max(data)
    assert mi == 10
    assert ma == 30


def test_build_discovery_climate_min_max_heat():
    data = {"UAM": 1, "CMiST": 10, "CMaST": 28, "FMiST": 22, "FMaST": 31}
    configs = _build_discovery_config("dev1", None, data=data)
    for topic, payload in configs:
        if "climate" in topic and payload:
            cfg = json.loads(payload)
            assert cfg["min_temp"] == 10
            assert cfg["max_temp"] == 28
            break
    else:
        raise AssertionError("config climate non trouvee")


def test_build_discovery_climate_min_max_cool():
    data = {"UAM": 5, "CMiST": 10, "CMaST": 28, "FMiST": 22, "FMaST": 31}
    configs = _build_discovery_config("dev1", None, data=data)
    for topic, payload in configs:
        if "climate" in topic and payload:
            cfg = json.loads(payload)
            assert cfg["min_temp"] == 22
            assert cfg["max_temp"] == 31
            break
    else:
        raise AssertionError("config climate non trouvee")


def test_build_discovery_config_device_info():
    configs = _build_discovery_config("dev123", None)
    for _, payload_str in configs:
        if not payload_str:
            continue
        payload = json.loads(payload_str)
        if "device" in payload:
            device = payload["device"]
            assert "aldes_dev123" in device["identifiers"]
            assert device["manufacturer"] == "Aldes"
            break


# --- Tests du client HA discovery (sans broker reel) ---

def test_ha_client_init():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state, host="127.0.0.1", port=19999)
    assert client.host == "127.0.0.1"
    assert client.port == 19999
    assert client.prefix == "aldes"
    assert not client.is_alive()


def test_ha_client_stop():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state, host="127.0.0.1", port=19999)
    client.stop()
    # Pas d'erreur si stoppe sans etre demarre


def test_ha_client_connection_refused():
    """Le client doit gerer proprement un broker indisponible."""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state, host="127.0.0.1", port=19999)
    client.start()
    time.sleep(0.5)  # laisse le temps de tenter la connexion
    assert not client._sock  # pas connecte
    client.stop()


# --- Tests des helpers de parsing ---

def test_get_air_mode_code_valid():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state)
    assert client._get_air_mode_code({"UAM": "3"}) == "D"
    assert client._get_air_mode_code({"UAM": "0"}) == "A"
    assert client._get_air_mode_code({"UAM": "8"}) == "I"


def test_get_air_mode_code_invalid():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state)
    assert client._get_air_mode_code({}) is None
    assert client._get_air_mode_code({"UAM": "99"}) is None
    assert client._get_air_mode_code({"UAM": "abc"}) is None


def test_get_float():
    from server.utils import safe_float
    assert safe_float({"MT0": "21.5"}.get("MT0")) == 21.5
    assert safe_float({"MT0": 22.0}.get("MT0")) == 22.0
    assert safe_float({}.get("MT0")) is None
    assert safe_float({"MT0": "abc"}.get("MT0")) is None


# --- Tests des mappings ECS (eau chaude sanitaire) ---

def test_aldes_water_to_ha_mapping():
    assert ALDES_WATER_TO_HA["L"] == "Arrêt"
    assert ALDES_WATER_TO_HA["M"] == "Marche"
    assert ALDES_WATER_TO_HA["N"] == "Boost"


def test_ha_water_to_aldes_mapping():
    assert HA_WATER_TO_ALDES["Arrêt"] == "L"
    assert HA_WATER_TO_ALDES["Marche"] == "M"
    assert HA_WATER_TO_ALDES["Boost"] == "N"


def test_get_water_mode_code_valid():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state)
    assert client._get_water_mode_code({"UDM": "0"}) == "L"
    assert client._get_water_mode_code({"UDM": "1"}) == "M"
    assert client._get_water_mode_code({"UDM": "2"}) == "N"


def test_get_water_mode_code_invalid():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state)
    assert client._get_water_mode_code({}) is None
    assert client._get_water_mode_code({"UDM": "99"}) is None
    assert client._get_water_mode_code({"UDM": "abc"}) is None


# --- Tests des configs ECS et vacances ---

def test_build_discovery_config_has_water_heater():
    configs = _build_discovery_config("dev123", load_profile("tone-aquaair"))
    wh_topic = None
    for topic, payload_str in configs:
        if "water_heater" in topic:
            wh_topic = topic
            payload = json.loads(payload_str)
            assert payload["name"] == "Ballon ECS"
            assert payload["operation_list"] == ["Off", "On", "Boost"]
            assert "operation_mode_command_topic" in payload
            assert "operation_mode_state_topic" in payload
            assert "current_temperature_topic" in payload
            break
    assert wh_topic is not None


def test_build_discovery_config_has_dhw_sensors():
    configs = _build_discovery_config("dev123", load_profile("tone-aquaair"))
    topics = {topic for topic, _ in configs}
    assert any("dhw_level" in t for t in topics), "dhw_level sensor manquant"
    assert any("dhw_temp_bottom" in t for t in topics), "dhw_temp_bottom sensor manquant"
    assert any("dhw_temp_top" in t for t in topics), "dhw_temp_top sensor manquant"


def test_water_heater_config_fields():
    configs = _build_discovery_config("dev123", load_profile("tone-aquaair"))
    for topic, payload_str in configs:
        if "water_heater" in topic:
            payload = json.loads(payload_str)
            assert payload["current_temperature_topic"] == "aldes/state/sensor/TBBa"
            assert payload["current_temperature_unit"] == "°C"
            assert payload["device_class"] == "water_heater"
            assert payload["icon"] == "mdi:water-boiler"
            assert payload["availability_topic"] == "aldes/state/available"
            assert payload["payload_available"] == "online"
            assert payload["payload_not_available"] == "offline"
            device = payload["device"]
            assert "aldes_dev123" in device["identifiers"]
            assert device["manufacturer"] == "Aldes"
            return
    pytest.fail("water_heater config non trouvée")


def test_no_select_ecs_in_discovery():
    configs = _build_discovery_config("dev123", load_profile("tone-aquaair"))
    for topic, _ in configs:
        assert "select" not in topic or "ecs" not in topic, \
            f"L'ancien select ecs ne devrait plus exister: {topic}"


def test_dhw_level_sensor_config():
    configs = _build_discovery_config("dev123", load_profile("tone-aquaair"))
    for topic, payload_str in configs:
        if "dhw_level" in topic:
            payload = json.loads(payload_str)
            assert payload["name"] == "Niveau ECS"
            assert payload["unit_of_measurement"] == "%"
            assert "device_class" not in payload
            assert payload["icon"] == "mdi:water-percent"
            assert payload["state_topic"] == "aldes/state/sensor/NED"
            assert payload["availability_topic"] == "aldes/state/available"
            assert "aldes_dev123" in payload["device"]["identifiers"]
            return
    pytest.fail("dhw_level sensor config non trouvée")


def test_dhw_temp_bottom_sensor_config():
    configs = _build_discovery_config("dev123", load_profile("tone-aquaair"))
    for topic, payload_str in configs:
        if "dhw_temp_bottom" in topic:
            payload = json.loads(payload_str)
            assert payload["name"] == "Ballon ECS Bas"
            assert payload["unit_of_measurement"] == "°C"
            assert payload["device_class"] == "temperature"
            assert payload["icon"] == "mdi:thermometer"
            assert payload["state_topic"] == "aldes/state/sensor/TBBa"
            return
    pytest.fail("dhw_temp_bottom sensor config non trouvée")


def test_dhw_temp_top_sensor_config():
    configs = _build_discovery_config("dev123", load_profile("tone-aquaair"))
    for topic, payload_str in configs:
        if "dhw_temp_top" in topic:
            payload = json.loads(payload_str)
            assert payload["name"] == "Ballon ECS Haut"
            assert payload["unit_of_measurement"] == "°C"
            assert payload["device_class"] == "temperature"
            assert payload["state_topic"] == "aldes/state/sensor/TBHa"
            return
    pytest.fail("dhw_temp_top sensor config non trouvée")


def test_water_heater_uses_profile_labels():
    configs = _build_discovery_config("dev123", load_profile("tone-aquaair"))
    for topic, payload_str in configs:
        if "water_heater" in topic:
            payload = json.loads(payload_str)
            assert payload["operation_list"] == ["Off", "On", "Boost"]
            return
    pytest.fail("water_heater config non trouvée")


def test_ecs_command_all_modes():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state.profile = load_profile("tone-aquaair")
    injected = []
    state._ha_inject_hook = lambda topic, payload, qos: injected.append(json.loads(payload))
    client = HADiscoveryClient(state, dry_run=False)

    client._handle_ecs_command("Off")
    client._handle_ecs_command("On")
    client._handle_ecs_command("Boost")

    assert injected == [
        {"id": 1, "jsonrpc": "2.0", "method": "changeMode", "params": ["L"]},
        {"id": 1, "jsonrpc": "2.0", "method": "changeMode", "params": ["M"]},
        {"id": 1, "jsonrpc": "2.0", "method": "changeMode", "params": ["N"]},
    ]


def test_publish_telemetry_ecs_values():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state._connected = True
    published = []

    class FakeSock:
        def sendall(self, data):
            published.append(data)
            return True

    client = HADiscoveryClient(state)
    client._sock = FakeSock()
    client._send_lock = __import__("threading").Lock()

    data = {
        "UDM": "2",
        "NED": "75",
        "TBBa": "52.3",
        "TBHa": "55.1",
        "UAM": "1",
        "UsC0": "21.0",
    }
    client._publish_telemetry_data(data)

    payloads = b"".join(published).decode("utf-8", errors="replace")
    assert "aldes/state/ecs" in payloads
    assert "aldes/state/sensor/NED" in payloads
    assert "aldes/state/sensor/TBBa" in payloads
    assert "aldes/state/sensor/TBHa" in payloads


def test_publish_telemetry_ignores_aberrant_ned_for_pac():
    state = AppState("127.0.0.1", 8883, EventBus())
    state.profile = load_profile("tone-aquaair")
    state._connected = True
    published = []

    class FakeSock:
        def sendall(self, data):
            published.append(data)
            return True

    client = HADiscoveryClient(state)
    client._sock = FakeSock()
    client._send_lock = threading.Lock()

    client.publish_telemetry({"NED": 1600, "UDM": 1})
    payloads = b"".join(published).decode("utf-8", errors="replace")
    assert "aldes/state/sensor/NED" not in payloads

    published.clear()
    client.publish_telemetry({"NED": 80})
    payloads = b"".join(published).decode("utf-8", errors="replace")
    assert "aldes/state/sensor/NED" in payloads


def test_publish_telemetry_ignores_aberrant_zone_values():
    """Une valeur de zone aberrante n'est pas publiee, la zone reste visible."""
    state = AppState("127.0.0.1", 8883, EventBus())
    state.profile = load_profile("tone-aquaair")
    state._connected = True
    published = []

    class FakeSock:
        def sendall(self, data):
            published.append(data)
            return True

    client = HADiscoveryClient(state)
    client._sock = FakeSock()
    client._send_lock = threading.Lock()

    client.publish_telemetry({"MT5": 107.49, "UsC5": 20.0,
                              "MT0": 21.0, "UsC0": 107.0})
    payloads = b"".join(published).decode("utf-8", errors="replace")
    assert "aldes/state/zone5/temperature" not in payloads
    assert "aldes/state/zone5/consigne" in payloads
    assert "aldes/state/zone0/temperature" in payloads
    assert "aldes/state/zone0/consigne" not in payloads


def test_profile_program_commands_are_converted_to_aldes_codes():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state.profile = load_profile("tone-aquaair")
    injected = []
    state._ha_inject_hook = lambda topic, payload, qos: injected.append(json.loads(payload))
    client = HADiscoveryClient(state, dry_run=False)

    client._handle_preset_command("Boost")
    client._handle_ecs_command("Boost")

    assert injected == [
        {"id": 1, "jsonrpc": "2.0", "method": "changeMode", "params": ["G"]},
        {"id": 1, "jsonrpc": "2.0", "method": "changeMode", "params": ["N"]},
    ]


def test_build_discovery_config_has_vacation_entities():
    configs = _build_discovery_config("dev123", None)
    topics = [t for t, _ in configs]
    assert any("vacation_start" in t and "date" in t for t in topics)
    assert any("vacation_end" in t and "date" in t for t in topics)
    assert any("vacation_enable" in t and "switch" in t for t in topics)


def test_build_discovery_config_vacation_dates():
    configs = _build_discovery_config("dev123", None)
    for topic, payload_str in configs:
        if "vacation_start" in topic and "date" in topic:
            payload = json.loads(payload_str)
            assert "command_topic" in payload
            assert "state_topic" in payload
            assert "Vacances Début" in payload["name"]
            break


def test_build_discovery_config_vacation_switch():
    configs = _build_discovery_config("dev123", None)
    for topic, payload_str in configs:
        if "vacation_enable" in topic and "switch" in topic:
            payload = json.loads(payload_str)
            assert payload["payload_on"] == "on"
            assert payload["payload_off"] == "off"
            assert "command_topic" in payload
            break


# --- Tests des helpers vacances ---

def test_epoch_to_date_str():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state)
    # 2024-07-15 00:00:00 UTC
    assert client._epoch_to_date_str(1721001600) == "2024-07-15"
    assert client._epoch_to_date_str(0) is None
    assert client._epoch_to_date_str(None) is None
    assert client._epoch_to_date_str("abc") is None
    assert client._epoch_to_date_str(-1) is None


def test_store_vacation_date():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state)
    client._vacation_dates = {}

    # Stocke la date de debut
    client._store_vacation_date("start", "2024-07-15")
    assert client._vacation_dates == {"start": "2024-07-15"}

    # Stocke la date de fin -> la commande devrait etre envoyee
    # (mais pas de hook d'injection, donc on teste juste le stockage)
    client._store_vacation_date("end", "2024-07-25")
    # Apres les deux dates, le dict est vide (reset)
    assert client._vacation_dates == {} or client._vacation_dates.get("start") is None


# --- Tests du mode dry-run ---

def test_ha_client_dry_run_default():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state)
    assert client.dry_run is True


def test_ha_client_dry_run_enabled():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state, dry_run=True)
    assert client.dry_run is True


def test_ha_client_dry_run_disabled():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state, dry_run=False)
    assert client.dry_run is False


def test_dry_run_inject_does_not_call_hook():
    """En dry-run, _inject_aldes_command ne doit pas appeler le hook."""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    hook_called = []

    def fake_hook(topic, payload, qos):
        hook_called.append((topic, payload, qos))

    state._ha_inject_hook = fake_hook

    client = HADiscoveryClient(state, dry_run=True)
    client._inject_aldes_command("changeMode", {"code": "D"})

    # Le hook ne doit pas etre appele
    assert hook_called == []


def test_dry_run_inject_logs(caplog):
    """En dry-run, _inject_aldes_command doit logger la commande simulee."""
    import logging
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)

    client = HADiscoveryClient(state, dry_run=True)
    with caplog.at_level(logging.INFO, logger="aldes-ha-discovery"):
        client._inject_aldes_command("changeMode", {"code": "D"})

    assert "DRY-RUN" in caplog.text
    assert "changeMode" in caplog.text


def test_non_dry_run_inject_calls_hook():
    """Sans dry-run, _inject_aldes_command doit appeler le hook."""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    hook_called = []

    def fake_hook(topic, payload, qos):
        hook_called.append((topic, payload, qos))

    state._ha_inject_hook = fake_hook

    client = HADiscoveryClient(state, dry_run=False)
    client._inject_aldes_command("changeMode", {"code": "D"})

    assert len(hook_called) == 1
    assert hook_called[0][0] == "devices/aldes_bridge/messages/devicebound"


# ============================================================
# Tests detect_mqtt_broker
# ============================================================

def test_detect_mqtt_broker_no_token(monkeypatch):
    """Sans SUPERVISOR_TOKEN, retourne None."""
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    from server.ha.broker_detection import detect_mqtt_broker
    assert detect_mqtt_broker() is None


def test_detect_mqtt_broker_success(monkeypatch):
    """Avec SUPERVISOR_TOKEN valide, retourne host/port."""
    monkeypatch.setenv("SUPERVISOR_TOKEN", "test-token")

    fake_response = json.dumps({
        "data": {"host": "core-mosquitto", "port": 1883, "username": "addons", "password": "pw"}
    }).encode()

    class FakeResp:
        def read(self):
            return fake_response
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass

    def fake_urlopen(req, timeout=None):
        assert "Bearer test-token" in req.get_header("Authorization")
        return FakeResp()

    import server.ha.broker_detection
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    result = detect_mqtt_broker()
    assert result == {"host": "core-mosquitto", "port": 1883, "username": "addons", "password": "pw"}


def test_detect_mqtt_broker_http_error(monkeypatch):
    """Erreur HTTP → retourne None."""
    monkeypatch.setenv("SUPERVISOR_TOKEN", "test-token")

    def fake_urlopen(req, timeout=None):
        raise ConnectionError("refused")

    import server.ha.broker_detection
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    result = detect_mqtt_broker()
    assert result is None


def test_detect_mqtt_broker_missing_fields(monkeypatch):
    """Réponse Supervisor sans host/port → retourne None."""
    monkeypatch.setenv("SUPERVISOR_TOKEN", "test-token")

    fake_response = json.dumps({"data": {}}).encode()

    class FakeResp:
        def read(self):
            return fake_response
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass

    def fake_urlopen(req, timeout=None):
        return FakeResp()

    import server.ha.broker_detection
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    result = detect_mqtt_broker()
    assert result is None


# --- Tests anti-flicker (zones inactives) ---

def test_build_discovery_no_blanket_cleanup():
    """Pas de nettoyage aveugle au premier appel."""
    data = {"UsC0": 1, "UsC1": 1, "MT0": 21.0, "MT1": 22.0}
    configs = _build_discovery_config("dev1", None, data=data)
    empty = [t for t, p in configs if not p]
    assert empty == [], f"Premiere publication ne devrait pas nettoyer: {empty}"


def test_build_discovery_cleans_deactivated_zone():
    """Payload vide envoye uniquement pour les zones devenues inactives."""
    data_one_less = {"UsC0": 1, "UsC1": 0, "MT0": 21.0}
    configs = _build_discovery_config(
        "dev1", None, data=data_one_less,
        previous_active_zones=[0, 1],
    )
    empty_topics = [t for t, p in configs if not p]
    assert any("aldes_zone1/config" in t for t in empty_topics), \
        f"Zone 1 devrait etre nettoyee: {empty_topics}"
    assert not any("aldes_zone0/config" in t for t in empty_topics), \
        f"Zone 0 ne devrait PAS etre nettoyee: {empty_topics}"


def test_build_discovery_no_cleanup_for_new_zones():
    """Pas de payload vide pour des zones jamais actives."""
    data = {"UsC0": 1, "UsC1": 1, "UsC2": 1, "MT0": 21.0, "MT1": 22.0, "MT2": 23.0}
    configs = _build_discovery_config(
        "dev1", None, data=data,
        previous_active_zones=[0, 1],
    )
    empty_topics = [t for t, p in configs if not p]
    assert not any("aldes_zone2/config" in t for t in empty_topics), \
        f"Zone 2 (nouvelle) ne devrait pas etre nettoyee: {empty_topics}"


# --- Tests persistance des zones ---

def test_ha_client_zones_file_persist(tmp_path):
    """Zones sauvegardees et relues via le fichier JSON."""
    zones_file = str(tmp_path / "zones.json")
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)

    client = HADiscoveryClient(state, host="127.0.0.1", port=19999, zones_file=zones_file)
    assert client._last_active_zones == []

    client._save_zones([0, 1, 2])
    client2 = HADiscoveryClient(state, host="127.0.0.1", port=19999, zones_file=zones_file)
    assert client2._last_active_zones == [0, 1, 2]


def test_ha_client_zones_file_missing(tmp_path):
    """Fichier inexistant → zones vides."""
    zones_file = str(tmp_path / "nonexistent.json")
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state, host="127.0.0.1", port=19999, zones_file=zones_file)
    assert client._last_active_zones == []


def test_ha_client_no_zones_file():
    """Sans zones_file → pas de persistance."""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state, host="127.0.0.1", port=19999)
    assert client._last_active_zones == []
    client._save_zones([0, 1])
    assert client._last_active_zones == []


def test_ha_client_zones_file_corrupt(tmp_path):
    """Fichier JSON corrompu → fallback zones vides."""
    zones_file = str(tmp_path / "zones.json")
    zones_file_path = tmp_path / "zones.json"
    zones_file_path.write_text("{invalid json!!!")
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state, host="127.0.0.1", port=19999, zones_file=zones_file)
    assert client._last_active_zones == []


def test_ha_client_zones_file_not_a_list(tmp_path):
    """Fichier JSON avec un dict au lieu d'une liste → fallback zones vides."""
    zones_file = str(tmp_path / "zones.json")
    zones_file_path = tmp_path / "zones.json"
    zones_file_path.write_text('{"key": "value"}')
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state, host="127.0.0.1", port=19999, zones_file=zones_file)
    assert client._last_active_zones == []


def test_build_discovery_backward_compat_none():
    """previous_active_zones=None fonctionne (pas de nettoyage)."""
    data = {"UsC0": 1, "MT0": 21.0}
    configs = _build_discovery_config("dev1", None, data=data, previous_active_zones=None)
    empty = [t for t, p in configs if not p]
    assert empty == []


def test_build_discovery_config_has_antil_binary_sensor():
    configs = _build_discovery_config("dev123", load_profile("tone-aquaair"))
    for topic, payload_str in configs:
        if "antil" in topic and "binary_sensor" in topic:
            payload = json.loads(payload_str)
            assert payload["name"] == "Protection anti-légionelles"
            assert payload["unique_id"] == "aldes_dev123_antil"
            assert payload["state_topic"] == "aldes/state/antil"
            assert payload["payload_on"] == "on"
            assert payload["payload_off"] == "off"
            assert payload["device_class"] == "running"
            assert payload["icon"] == "mdi:shield-check"
            assert "aldes_dev123" in payload["device"]["identifiers"]
            return
    pytest.fail("antil binary_sensor config non trouvée")


def test_build_discovery_config_has_antil_switch():
    configs = _build_discovery_config("dev123", load_profile("tone-aquaair"))
    for topic, payload_str in configs:
        if topic == "homeassistant/switch/antil/config":
            payload = json.loads(payload_str)
            assert payload["unique_id"] == "aldes_dev123_antil_enable"
            assert payload["state_topic"] == "aldes/state/antil"
            assert payload["command_topic"] == "aldes/set/antil"
            assert payload["payload_on"] == "on"
            assert payload["payload_off"] == "off"
            assert payload["icon"] == "mdi:shield-check"
            return
    pytest.fail("antil switch config non trouvée")


def test_build_discovery_config_has_antil_day_select():
    configs = _build_discovery_config("dev123", load_profile("tone-aquaair"))
    for topic, payload_str in configs:
        if topic == "homeassistant/select/antil_day/config":
            payload = json.loads(payload_str)
            assert payload["unique_id"] == "aldes_dev123_antil_day"
            assert payload["state_topic"] == "aldes/state/antil_day"
            assert payload["command_topic"] == "aldes/set/antil_day"
            assert payload["options"] == [
                "Lundi", "Mardi", "Mercredi", "Jeudi",
                "Vendredi", "Samedi", "Dimanche",
            ]
            assert payload["icon"] == "mdi:calendar-week"
            return
    pytest.fail("antil select config non trouvée")


def test_build_discovery_vmc_has_no_antil_entities():
    configs = _build_discovery_config("dev123", load_profile("inspirair-home-s"))
    topics = [t for t, _ in configs]
    assert not any("antil" in t for t in topics)


def _antil_client(monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state.profile = load_profile("tone-aquaair")
    injected = []
    state._ha_inject_hook = lambda topic, payload, qos: injected.append(json.loads(payload))
    client = HADiscoveryClient(state, dry_run=False)
    return client, injected, _spy_build_publish(monkeypatch)


def test_publish_telemetry_antil_value():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state._connected = True
    published = []

    class FakeSock:
        def sendall(self, data):
            published.append(data)
            return True

    client = HADiscoveryClient(state)
    client._sock = FakeSock()
    client._send_lock = __import__("threading").Lock()

    data = {
        "UAM": "1",
        "UsC0": "21.0",
        "AntiL": "5",
    }
    client._publish_telemetry_data(data)

    payloads = b"".join(published).decode("utf-8", errors="replace")
    assert "aldes/state/sensor/AntiL" in payloads
    assert "aldes/state/antil" in payloads
    assert "aldes/state/antil_day" in payloads
    assert "Vendredi" in payloads
    assert client._last_antil_day == 5


def test_publish_telemetry_antil_derives_day(monkeypatch):
    client, _, published = _antil_client(monkeypatch)

    client._publish_telemetry_data({"AntiL": "5"})
    assert ("aldes/state/sensor/AntiL", "5") in published
    assert ("aldes/state/antil", "on") in published
    assert ("aldes/state/antil_day", "Vendredi") in published

    published.clear()
    client._publish_telemetry_data({"AntiL": "0"})
    assert ("aldes/state/sensor/AntiL", "0") in published
    assert ("aldes/state/antil", "off") in published
    assert ("aldes/state/antil_day", "Vendredi") in published


@pytest.mark.parametrize("raw", ["", "null", "9", "abc"])
def test_publish_telemetry_antil_inactive_values(monkeypatch, raw):
    client, _, published = _antil_client(monkeypatch)
    client._last_antil_day = 3

    client._publish_telemetry_data({"AntiL": raw})

    assert ("aldes/state/antil", "off") in published
    assert ("aldes/state/antil_day", "Mercredi") in published
    assert client._last_antil_day == 3


def test_publish_telemetry_antil_absent(monkeypatch):
    client, _, published = _antil_client(monkeypatch)

    client._publish_telemetry_data({})

    assert not any(topic.startswith("aldes/state/antil") for topic, _ in published)
    assert not any(topic == "aldes/state/sensor/AntiL" for topic, _ in published)


def test_publish_telemetry_antil_absent_keeps_last_state(monkeypatch):
    client, _, published = _antil_client(monkeypatch)

    client._publish_telemetry_data({"AntiL": "5"})
    published.clear()

    client._publish_telemetry_data({"UAM": "1", "UsC0": "21.0"})
    client._publish_telemetry_data({})

    assert not any(topic.startswith("aldes/state/antil") for topic, _ in published)
    assert client._last_antil_day == 5


def test_publish_antil_state_none_is_noop(monkeypatch):
    client, _, published = _antil_client(monkeypatch)

    client._publish_antil_state(None)

    assert published == []
    assert client._last_antil_day == 1


def test_antil_switch_off_then_on_restores_last_day(monkeypatch):
    client, injected, published = _antil_client(monkeypatch)
    client._last_antil_day = 5

    client._handle_antil_command("OFF")
    assert injected[-1] == {"id": 1, "jsonrpc": "2.0", "method": "antilegio", "params": ["0"]}
    assert ("aldes/state/antil", "off") in published

    published.clear()
    client._handle_antil_command("ON")
    assert injected[-1] == {"id": 1, "jsonrpc": "2.0", "method": "antilegio", "params": ["5"]}
    assert ("aldes/state/antil", "on") in published
    assert ("aldes/state/antil_day", "Vendredi") in published


def test_antil_switch_on_defaults_to_monday(monkeypatch):
    client, injected, published = _antil_client(monkeypatch)

    client._handle_antil_command("ON")

    assert injected == [
        {"id": 1, "jsonrpc": "2.0", "method": "antilegio", "params": ["1"]}
    ]
    assert ("aldes/state/antil", "on") in published
    assert ("aldes/state/antil_day", "Lundi") in published


def test_antil_day_command_accepts_label_and_number(monkeypatch):
    client, injected, published = _antil_client(monkeypatch)

    client._handle_antil_day_command("Vendredi")
    assert injected[-1]["params"] == ["5"]
    assert ("aldes/state/antil", "on") in published
    assert ("aldes/state/antil_day", "Vendredi") in published

    client._handle_antil_day_command("3")
    assert injected[-1]["params"] == ["3"]
    assert ("aldes/state/antil_day", "Mercredi") in published


@pytest.mark.parametrize("payload", ["Funday", "0", "8", ""])
def test_antil_day_command_invalid_payload(monkeypatch, payload):
    client, injected, published = _antil_client(monkeypatch)

    client._handle_antil_day_command(payload)

    assert injected == []
    assert published == []


# --- Tests des health sensors ---

def test_build_discovery_config_has_health_entities():
    configs = _build_discovery_config("dev123", None)
    topics = [t for t, _ in configs]
    assert any("bridge_status" in t and "binary_sensor" in t for t in topics)
    assert any("bridge_uptime" in t and "sensor" in t for t in topics)
    assert any("mqtt_connected" in t and "binary_sensor" in t for t in topics)
    assert any("box_connected" in t and "binary_sensor" in t for t in topics)


def test_bridge_status_config():
    configs = _build_discovery_config("dev123", None)
    for topic, payload_str in configs:
        if "bridge_status" in topic and "binary_sensor" in topic:
            payload = json.loads(payload_str)
            assert payload["name"] == "Aldes Bridge Status"
            assert payload["unique_id"] == "aldes_dev123_bridge_status"
            assert payload["state_topic"] == "aldes/health/status"
            assert payload["payload_on"] == "degraded"
            assert payload["payload_off"] == "ok"
            assert payload["device_class"] == "problem"
            assert payload["icon"] == "mdi:heart-pulse"
            assert payload["availability_topic"] == "aldes/state/available"
            assert "aldes_dev123" in payload["device"]["identifiers"]
            return
    pytest.fail("bridge_status config non trouvée")


def test_bridge_uptime_config():
    configs = _build_discovery_config("dev123", None)
    for topic, payload_str in configs:
        if "bridge_uptime" in topic and "sensor" in topic:
            payload = json.loads(payload_str)
            assert payload["name"] == "Aldes Bridge Uptime"
            assert payload["unique_id"] == "aldes_dev123_bridge_uptime"
            assert payload["state_topic"] == "aldes/health/uptime"
            assert payload["unit_of_measurement"] == "s"
            assert payload["device_class"] == "duration"
            assert payload["icon"] == "mdi:timer-outline"
            assert payload["availability_topic"] == "aldes/state/available"
            return
    pytest.fail("bridge_uptime config non trouvée")


def test_mqtt_connected_config():
    configs = _build_discovery_config("dev123", None)
    for topic, payload_str in configs:
        if "mqtt_connected" in topic and "binary_sensor" in topic:
            payload = json.loads(payload_str)
            assert payload["name"] == "Aldes MQTT Connected"
            assert payload["unique_id"] == "aldes_dev123_mqtt_connected"
            assert payload["state_topic"] == "aldes/health/mqtt_connected"
            assert payload["payload_on"] == "true"
            assert payload["payload_off"] == "false"
            assert payload["device_class"] == "connectivity"
            assert payload["icon"] == "mdi:lan-connect"
            assert payload["availability_topic"] == "aldes/state/available"
            return
    pytest.fail("mqtt_connected config non trouvée")


def test_box_connected_config():
    configs = _build_discovery_config("dev123", None)
    for topic, payload_str in configs:
        if "box_connected" in topic and "binary_sensor" in topic:
            payload = json.loads(payload_str)
            assert payload["name"] == "Aldes Box Connected"
            assert payload["unique_id"] == "aldes_dev123_box_connected"
            assert payload["state_topic"] == "aldes/health/box_connected"
            assert payload["payload_on"] == "true"
            assert payload["payload_off"] == "false"
            assert payload["device_class"] == "connectivity"
            assert payload["icon"] == "mdi:router-wireless"
            assert payload["availability_topic"] == "aldes/state/available"
            return
    pytest.fail("box_connected config non trouvée")


def test_publish_health_status_ok():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state._connected = True
    published = []

    class FakeSock:
        def sendall(self, data):
            published.append(data)
            return True

    client = HADiscoveryClient(state)
    client._sock = FakeSock()
    client._send_lock = __import__("threading").Lock()

    client._publish_health()

    payloads = b"".join(published).decode("utf-8", errors="replace")
    assert "aldes/health/status" in payloads
    assert "aldes/health/uptime" in payloads
    assert "aldes/health/mqtt_connected" in payloads
    assert "aldes/health/box_connected" in payloads
    assert "ok" in payloads
    assert "true" in payloads


def test_publish_health_status_degraded():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state._connected = False
    published = []

    class FakeSock:
        def sendall(self, data):
            published.append(data)
            return True

    client = HADiscoveryClient(state)
    client._sock = FakeSock()
    client._send_lock = __import__("threading").Lock()

    client._publish_health()

    payloads = b"".join(published).decode("utf-8", errors="replace")
    assert "degraded" in payloads
    assert "false" in payloads


def test_publish_health_no_socket():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state._connected = True

    client = HADiscoveryClient(state)
    client._sock = None

    # Ne doit pas lever d'erreur
    client._publish_health()


def _health_client(monkeypatch):
    state = AppState("127.0.0.1", 8883, EventBus())
    client = HADiscoveryClient(state)
    return client, _spy_build_publish(monkeypatch)


def test_availability_stays_online_when_box_session_ends(monkeypatch):
    client, published = _health_client(monkeypatch)
    client.state._connected = False

    client._publish_state()

    assert ("aldes/state/available", "online") in published
    assert ("aldes/health/box_connected", "false") in published


def test_box_connected_debounced_on_disconnect(monkeypatch):
    client, published = _health_client(monkeypatch)
    client.state._connected = True

    client._publish_health()
    assert ("aldes/health/box_connected", "true") in published
    assert ("aldes/health/status", "ok") in published

    published.clear()
    client.state._connected = False
    client._publish_health()
    assert ("aldes/health/box_connected", "true") in published
    assert ("aldes/health/status", "ok") in published

    client._box_offline_since = time.time() - client.BOX_OFFLINE_DEBOUNCE - 1
    published.clear()
    client._publish_health()
    assert ("aldes/health/box_connected", "false") in published
    assert ("aldes/health/status", "degraded") in published


def test_box_connected_reconnects_immediately(monkeypatch):
    client, published = _health_client(monkeypatch)
    client.state._connected = True
    client._publish_health()
    client.state._connected = False
    client._box_offline_since = time.time() - client.BOX_OFFLINE_DEBOUNCE - 1
    client._publish_health()

    published.clear()
    client.state._connected = True
    client._publish_health()
    assert ("aldes/health/box_connected", "true") in published
    assert client._box_offline_since is None


def test_box_connected_stays_false_if_never_seen(monkeypatch):
    client, published = _health_client(monkeypatch)
    client._box_offline_since = time.time() - client.BOX_OFFLINE_DEBOUNCE - 1

    client._publish_health()

    assert ("aldes/health/box_connected", "false") in published


def test_health_status_logic_box_connected():
    """Box connecte -> status = ok"""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state._connected = True
    published = []

    class FakeSock:
        def sendall(self, data):
            published.append(data)
            return True

    client = HADiscoveryClient(state)
    client._sock = FakeSock()
    client._send_lock = __import__("threading").Lock()

    client._publish_health()

    payloads = b"".join(published).decode("utf-8", errors="replace")
    assert "aldes/health/status" in payloads
    assert "ok" in payloads


def test_health_status_logic_mqtt_disconnected():
    """Box deconnecte + MQTT deconnecte -> status = degraded"""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state._connected = False
    published = []

    class FakeSock:
        def sendall(self, data):
            published.append(data)
            return True

    client = HADiscoveryClient(state)
    client._sock = FakeSock()
    client._send_lock = __import__("threading").Lock()

    client._publish_health()

    payloads = b"".join(published).decode("utf-8", errors="replace")
    assert "degraded" in payloads


def test_health_uptime_value():
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state._connected = True
    state._start_time = time.time() - 100  # simule 100s d'uptime
    published = []

    class FakeSock:
        def sendall(self, data):
            published.append(data)
            return True

    client = HADiscoveryClient(state)
    client._sock = FakeSock()
    client._send_lock = __import__("threading").Lock()

    client._publish_health()

    payloads = b"".join(published).decode("utf-8", errors="replace")
    assert "aldes/health/uptime" in payloads
    assert "100" in payloads


# --- Tests entité "Nombre de personnes" (issue #66) ---

def _spy_build_publish(monkeypatch):
    from server import mqtt
    published = []
    real_build_publish = mqtt.build_publish

    def spy(topic, payload, **kwargs):
        published.append((topic, str(payload)))
        return real_build_publish(topic, payload, **kwargs)

    monkeypatch.setattr(mqtt, "build_publish", spy)
    return published


def _people_client(monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    state.profile = load_profile("tone-aquaair")
    injected = []
    state._ha_inject_hook = lambda topic, payload, qos: injected.append(json.loads(payload))
    client = HADiscoveryClient(state, dry_run=False)
    return client, injected, _spy_build_publish(monkeypatch)


def test_build_discovery_config_people_min_max():
    configs = _build_discovery_config("dev123", None)
    for topic, payload_str in configs:
        if "number/aldes_people" in topic:
            payload = json.loads(payload_str)
            assert payload["name"] == "Nombre de personnes"
            assert payload["unique_id"] == "aldes_dev123_people"
            assert payload["state_topic"] == "aldes/state/people"
            assert payload["command_topic"] == "aldes/set/people"
            assert payload["min"] == 2
            assert payload["max"] == 6
            assert payload["step"] == 1
            return
    pytest.fail("people number config non trouvée")


def test_people_command_converts_count_to_index(monkeypatch):
    client, injected, published = _people_client(monkeypatch)

    client._handle_people_command("2")
    assert injected == [
        {"id": 1, "jsonrpc": "2.0", "method": "changePeople", "params": ["0"]}
    ]
    assert ("aldes/state/people", "2") in published

    client._handle_people_command("6")
    assert injected[-1]["params"] == ["4"]
    assert ("aldes/state/people", "6") in published


def test_people_command_clamps_out_of_range(monkeypatch):
    client, injected, published = _people_client(monkeypatch)

    client._handle_people_command("9")
    assert injected[-1]["params"] == ["4"]
    assert ("aldes/state/people", "6") in published

    client._handle_people_command("-1")
    assert injected[-1]["params"] == ["0"]
    assert ("aldes/state/people", "2") in published


def test_people_command_invalid_payload(monkeypatch):
    client, injected, published = _people_client(monkeypatch)

    client._handle_people_command("abc")

    assert injected == []
    assert published == []


def test_publish_telemetry_people_count(monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data({"NpiH": "0"})
    assert ("aldes/state/people", "2") in published

    published.clear()
    client._publish_telemetry_data({"NpiH": "4"})
    assert ("aldes/state/people", "6") in published

    published.clear()
    client._publish_telemetry_data({"NpiH": "9"})
    assert ("aldes/state/people", "6") in published

    published.clear()
    client._publish_telemetry_data({"NpiH": "abc"})
    assert ("aldes/state/people", "2") in published


# --- Tests des capteurs énergie (issue #62) ---

def test_build_discovery_config_has_energy_sensors():
    configs = _build_discovery_config("dev123", None)
    topics = [t for t, _ in configs]
    assert any("sensor/energy_ecs" in t for t in topics)
    assert any("sensor/energy_heating_c" in t for t in topics)
    assert any("sensor/energy_heating_h" in t for t in topics)


def test_build_discovery_config_energy_sensor_details():
    configs = _build_discovery_config("dev123", None)
    for topic, payload_str in configs:
        if "sensor/energy_ecs" in topic:
            payload = json.loads(payload_str)
            assert payload["unit_of_measurement"] == "kWh"
            assert payload["device_class"] == "energy"
            assert payload["state_class"] == "total_increasing"
            assert payload["state_topic"] == "aldes/state/energy/energy_ecs"
            assert payload["unique_id"] == "aldes_dev123_energy_ecs"
            assert payload["availability_topic"] == "aldes/state/available"
            break


def test_build_discovery_config_energy_sensor_names():
    configs = _build_discovery_config("dev123", None)
    names = {}
    for topic, payload_str in configs:
        if "sensor/energy_" in topic:
            payload = json.loads(payload_str)
            names[topic] = payload["name"]
    assert len(names) == 3
    assert any(n == "Consommation Chauffage H" for n in names.values())
    assert any(n == "Consommation ECS" for n in names.values())
    assert any(n == "Consommation Climatisation" for n in names.values())
    assert not any("Chauffage C" in n for n in names.values())


def test_publish_telemetry_energy_sums(monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    data = {}
    for i in range(1, 13):
        data[f"CoE{i}"] = "10"
        data[f"CoC{i}"] = "20"
        data[f"CoH{i}"] = "30"
    client._publish_telemetry_data(data)

    assert ("aldes/state/energy/energy_ecs", "120") in published
    assert ("aldes/state/energy/energy_heating_c", "240") in published
    assert ("aldes/state/energy/energy_heating_h", "360") in published


def _energy_published(published, topic_key):
    return [v for t, v in published if t == f"aldes/state/energy/{topic_key}"]


def _energy_client(state):
    """Client simulant un reseed termine (messages retenus du broker recus).

    En production `_energy_seeded` passe a True des que les 3 retenus sont
    lus ; les tests n'ouvrent pas de session MQTT, on simule cet etat.
    """
    client = HADiscoveryClient(state)
    client._energy_seeded = True
    return client


def _full_counters(ecs, heating_c, heating_h):
    data = {}
    for i in range(1, 13):
        data[f"CoE{i}"] = str(ecs / 12)
        data[f"CoC{i}"] = str(heating_c / 12)
        data[f"CoH{i}"] = str(heating_h / 12)
    return data


def test_publish_telemetry_energy_partial_zones(monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    data = {"CoE8": "340", "CoC8": "378", "CoH8": "799"}
    client._publish_telemetry_data(data)

    assert _energy_published(published, "energy_ecs") == []
    assert _energy_published(published, "energy_heating_c") == []
    assert _energy_published(published, "energy_heating_h") == []


def test_publish_telemetry_energy_partial_after_complete(monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_full_counters(120, 240, 360))
    assert _energy_published(published, "energy_ecs") == ["120"]

    client._publish_telemetry_data({"CoE8": "340", "CoC8": "378", "CoH8": "799"})

    assert _energy_published(published, "energy_ecs") == ["120"]
    assert _energy_published(published, "energy_heating_c") == ["240"]
    assert _energy_published(published, "energy_heating_h") == ["360"]


def test_publish_telemetry_energy_never_decreases(tmp_path, monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events,
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_full_counters(120, 240, 360))
    client._publish_telemetry_data(_slots_payload(
        ecs=[10] * 11 + [0], cooling=[20] * 11 + [0], heating=[30] * 11 + [0]))
    client._publish_telemetry_data(_slots_payload(
        ecs=[10] * 11 + [1], cooling=[20] * 11 + [2], heating=[30] * 11 + [3]))

    for key in ("energy_ecs", "energy_heating_c", "energy_heating_h"):
        values = [int(v) for v in _energy_published(published, key)]
        assert values, key
        assert values == sorted(values), f"{key}: {values} n'est pas monotone"


def test_publish_telemetry_energy_absent_keys(monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data({"NED": "75"})

    energy_published = [t for t, _ in published if "energy" in t]
    assert energy_published == []


# --- Tests fenetre glissante 12 mois des compteurs Co* (issue #78) ---

def _slots_payload(ecs=None, cooling=None, heating=None):
    """Payload complet (12 compteurs par famille) construit a partir de slots."""
    data = {}
    for prefix, slots in (("CoE", ecs), ("CoC", cooling), ("CoH", heating)):
        for i, v in enumerate(slots if slots is not None else [0] * 12, start=1):
            data[f"{prefix}{i}"] = str(v)
    return data


def test_energy_rollover_capitalizes_departing_month(tmp_path, monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events,
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [102, 0]))
    assert _energy_published(published, "energy_heating_h") == ["102"]

    # Une baisse est suspecte : elle doit etre confirmee par la trame suivante
    # avant d'etre capitalisee (issue #95).
    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [1, 0]))
    assert _energy_published(published, "energy_heating_h") == ["102"]

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [1, 0]))
    assert _energy_published(published, "energy_heating_h") == ["102", "103"]


def test_energy_rollover_survives_restart(tmp_path, monkeypatch):
    energy_file = str(tmp_path / "energy_totals.json")
    published = _spy_build_publish(monkeypatch)

    state = AppState("127.0.0.1", 8883, EventBus(), energy_file=energy_file)
    _energy_client(state)._publish_telemetry_data(
        _slots_payload(heating=[0] * 10 + [102, 0]))
    assert _energy_published(published, "energy_heating_h") == ["102"]

    # La confirmation en attente n'est pas persistee : elle est redemandee
    # apres le redemarrage, puis capitalisee.
    state2 = AppState("127.0.0.1", 8883, EventBus(), energy_file=energy_file)
    client2 = _energy_client(state2)
    client2._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [1, 0]))
    assert _energy_published(published, "energy_heating_h") == ["102"]
    client2._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [1, 0]))

    assert _energy_published(published, "energy_heating_h") == ["102", "103"]


def test_energy_first_run_without_file_uses_raw_sum(tmp_path, monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events,
                     energy_file=str(tmp_path / "missing.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[10] * 12))

    assert _energy_published(published, "energy_heating_h") == ["120"]


def test_energy_incomplete_payload_keeps_previous_state(tmp_path, monkeypatch):
    events = EventBus()
    energy_file = str(tmp_path / "energy_totals.json")
    state = AppState("127.0.0.1", 8883, events, energy_file=energy_file)
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[10] * 12))
    assert _energy_published(published, "energy_heating_h") == ["120"]

    partial = _slots_payload(heating=[10] * 12)
    del partial["CoH12"]
    client._publish_telemetry_data(partial)

    assert _energy_published(published, "energy_heating_h") == ["120"]
    with open(energy_file, encoding="utf-8") as f:
        assert json.load(f)["energy_heating_h"]["total"] == 120


def test_energy_simultaneous_rollover_multiple_families(tmp_path, monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events,
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(
        _slots_payload(ecs=[0] * 9 + [18, 0, 5], heating=[0] * 10 + [102, 0]))
    assert _energy_published(published, "energy_ecs") == ["23"]
    assert _energy_published(published, "energy_heating_h") == ["102"]

    rollover = _slots_payload(
        ecs=[0] * 9 + [0, 0, 5], heating=[0] * 10 + [1, 0])
    client._publish_telemetry_data(rollover)
    # Baisses simultanees : les deux familles attendent leur confirmation.
    assert _energy_published(published, "energy_ecs") == ["23"]
    assert _energy_published(published, "energy_heating_h") == ["102"]

    client._publish_telemetry_data(rollover)
    # Le mois sortant est capitalise dans les deux familles : le total reste
    # stable (23 = 18 + 5, 103 = 102 + 1).
    assert _energy_published(published, "energy_ecs") == ["23", "23"]
    assert _energy_published(published, "energy_heating_h") == ["102", "103"]


# --- Reseed depuis les messages retenus du broker + soupape reset device ---

def test_energy_floor_recovers_after_file_loss(tmp_path, monkeypatch):
    """Perte du fichier de persistance : le plancher issu du broker recompte."""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events,
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [102, 0]))
    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [1, 0]))
    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [1, 0]))
    assert _energy_published(published, "energy_heating_h") == ["102", "103"]

    # Reinstallation : fichier perdu, offset remis a zero.
    state2 = AppState("127.0.0.1", 8883, EventBus(),
                      energy_file=str(tmp_path / "lost.json"))
    state2.seed_energy_floor("energy_heating_h", "103")
    client2 = _energy_client(state2)
    client2._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [1, 0]))

    assert _energy_published(published, "energy_heating_h") == ["102", "103", "103"]


def test_energy_floor_allows_growth_after_recovery(tmp_path, monkeypatch):
    """Apres un reseed, les valeurs suivantes continuent de monter."""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events,
                     energy_file=str(tmp_path / "lost.json"))
    state.seed_energy_floor("energy_heating_h", "716")
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[10] * 12))
    assert _energy_published(published, "energy_heating_h") == ["716"]

    # Le mois suivant, la somme brute monte : le plancher ne bloque pas.
    client._publish_telemetry_data(_slots_payload(heating=[11] * 12))
    # 132 (somme brute) + offset 596 pose au reseed = 728.
    assert _energy_published(published, "energy_heating_h") == ["716", "728"]


def test_energy_device_reset_clears_offset(tmp_path, monkeypatch):
    """Reset usine Aldes : 12 compteurs a zero sur 3 payloads -> replantif."""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events,
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [102, 0]))
    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [1, 0]))
    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [1, 0]))
    assert _energy_published(published, "energy_heating_h") == ["102", "103"]

    zero = _slots_payload(heating=[0] * 12)
    client._publish_telemetry_data(zero)
    client._publish_telemetry_data(zero)
    client._publish_telemetry_data(zero)

    # Les deux premiers zero ne sont pas capitalises et restent bloques par la
    # garde-monotone (streak < 3). Au 3e, l'offset est purge : on repart de 0.
    assert _energy_published(published, "energy_heating_h") == \
        ["102", "103", "0"]


def test_energy_reset_logged_once_per_zero_episode(tmp_path, monkeypatch, caplog):
    """Une consommation saisonniere a zero ne reloggue pas le reset a chaque payload."""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events,
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [102, 0]))
    zero = _slots_payload(heating=[0] * 12)
    with caplog.at_level(logging.WARNING, logger="aldes-appstate"):
        for _ in range(10):
            client._publish_telemetry_data(zero)

    warnings = [r for r in caplog.records if "reset usine" in r.getMessage()]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    assert _energy_published(published, "energy_heating_h")[-1] == "0"


def test_energy_steady_zero_does_not_warn(tmp_path, monkeypatch, caplog):
    """12 compteurs a zero sans offset a abandonner : aucun reset logue."""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events,
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    zero = _slots_payload(heating=[0] * 12)
    with caplog.at_level(logging.WARNING, logger="aldes-appstate"):
        for _ in range(5):
            client._publish_telemetry_data(zero)

    assert not [r for r in caplog.records if "reset usine" in r.getMessage()]
    assert _energy_published(published, "energy_heating_h") == ["0"] * 5


def test_energy_single_zero_slot_is_rollover_not_reset(tmp_path, monkeypatch):
    """Un seul slot a zero = changement de mois, pas un reset usine."""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events,
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [102, 50]))
    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [0, 50]))
    # Baisse confirmee par la trame suivante.
    assert _energy_published(published, "energy_heating_h") == ["152"]
    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [0, 50]))

    # Le slot de 102 est capitalise, pas purge.
    assert _energy_published(published, "energy_heating_h") == ["152", "152"]


def test_energy_publication_blocked_until_reseed(monkeypatch):
    """Sans reseed, aucun publish energie — sinon on publierait une somme basse."""
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_full_counters(120, 240, 360))
    assert _energy_published(published, "energy_ecs") == []
    assert _energy_published(published, "energy_heating_h") == []

    client._energy_seeded = True
    client._publish_telemetry_data(_full_counters(120, 240, 360))
    assert _energy_published(published, "energy_ecs") == ["120"]


def test_handle_energy_retained_sets_floor_and_seed(monkeypatch):
    events = EventBus()
    state = AppState("127.0.0.1", 8883, events)
    client = HADiscoveryClient(state)
    _spy_build_publish(monkeypatch)

    for key, val in (("energy_ecs", "396"), ("energy_heating_c", "428"),
                     ("energy_heating_h", "716")):
        client._handle_energy_retained(f"aldes/state/energy/{key}", val)

    assert client._energy_seeded is True
    assert state._energy_floors["energy_heating_h"] == 716.0

    # Un topic inconnu ou une valeur non numerique est ignore sans effet.
    client._handle_energy_retained("aldes/state/energy/other", "12")
    client._handle_energy_retained("aldes/state/energy/energy_ecs", "not-a-number")
    assert "other" not in state._energy_floors


# --- Issue #95 : valeurs aberrantes et corrections des totaux d'energie ---

def test_energy_aberrant_slot_does_not_inflate_offset(tmp_path, monkeypatch):
    """Une sentinelle CoH ne doit jamais atteindre l'offset persistant."""
    state = AppState("127.0.0.1", 8883, EventBus(),
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [225, 0]))
    assert _energy_published(published, "energy_heating_h") == ["225"]

    # Trame decodee de travers : 4 194 304 000 kWh dans un slot.
    client._publish_telemetry_data(
        _slots_payload(heating=[0] * 10 + [4_194_304_000, 0]))
    assert _energy_published(published, "energy_heating_h") == ["225"]

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [232, 0]))
    assert _energy_published(published, "energy_heating_h") == ["225", "232"]
    assert state._energy["energy_heating_h"]["offset"] == 0


def test_energy_transient_dip_does_not_jump(tmp_path, monkeypatch):
    """Une baisse isolee suivie d'un retour ne capitalise pas le mois."""
    state = AppState("127.0.0.1", 8883, EventBus(),
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [102, 0]))
    assert _energy_published(published, "energy_heating_h") == ["102"]

    # Baisse transitoire : elle attend une confirmation qui n'arrive pas.
    client._publish_telemetry_data(_slots_payload(heating=[0] * 12))
    assert _energy_published(published, "energy_heating_h") == ["102"]

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [102, 0]))
    assert _energy_published(published, "energy_heating_h") == ["102", "102"]
    assert state._energy["energy_heating_h"]["offset"] == 0


def test_energy_spike_confirmed_by_second_frame(tmp_path, monkeypatch):
    """Une hausse persistante est acceptee apres confirmation."""
    state = AppState("127.0.0.1", 8883, EventBus(),
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[0] * 12))
    assert _energy_published(published, "energy_heating_h") == ["0"]

    client._publish_telemetry_data(_slots_payload(heating=[2000] + [0] * 11))
    assert _energy_published(published, "energy_heating_h") == ["0"]

    client._publish_telemetry_data(_slots_payload(heating=[2005] + [0] * 11))
    assert _energy_published(published, "energy_heating_h") == ["0", "2005"]


def test_energy_aberrant_retained_floor_is_ignored(tmp_path, caplog):
    """Une retenue broker aberrante ne doit pas reconstruire un offset fou."""
    state = AppState("127.0.0.1", 8883, EventBus(),
                     energy_file=str(tmp_path / "energy_totals.json"))
    with caplog.at_level(logging.WARNING, logger="aldes-appstate"):
        state.seed_energy_floor("energy_heating_h", "4194304000")

    assert "energy_heating_h" not in state._energy_floors
    assert [r for r in caplog.records if "plancher" in r.getMessage()]


def test_energy_floor_ignored_when_local_state_exists(tmp_path, monkeypatch):
    """Le plancher broker ne doit pas ecraser un etat local deja present."""
    state = AppState("127.0.0.1", 8883, EventBus(),
                     energy_file=str(tmp_path / "energy_totals.json"))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [102, 0]))
    state.seed_energy_floor("energy_heating_h", "5000")

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [103, 0]))
    assert _energy_published(published, "energy_heating_h") == ["102", "103"]


def test_energy_reset_total_clears_aberrant_offset(tmp_path, monkeypatch):
    """La correction manuelle repart de la somme des slots et publie ensuite."""
    energy_file = tmp_path / "energy_totals.json"
    energy_file.write_text(json.dumps({
        "energy_heating_h": {
            "slots": [0.0] * 10 + [225.0, 0.0],
            "offset": 4_194_304_000.0,
            "total": 4_194_304_225.0,
            "zero_streak": 0,
            "reset_done": False,
        }
    }), encoding="utf-8")
    state = AppState("127.0.0.1", 8883, EventBus(), energy_file=str(energy_file))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    assert state.reset_energy_total("energy_heating_h") == 225
    assert state._energy["energy_heating_h"]["offset"] == 0

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [232, 0]))
    assert _energy_published(published, "energy_heating_h") == ["232"]


def test_energy_reset_total_accepts_explicit_total(tmp_path):
    state = AppState("127.0.0.1", 8883, EventBus(),
                     energy_file=str(tmp_path / "energy_totals.json"))
    state.update_energy_total("energy_heating_h", [0] * 10 + [225, 0])

    assert state.reset_energy_total("energy_heating_h", 300) == 300
    assert state._energy["energy_heating_h"]["offset"] == 75


def test_energy_reset_total_without_telemetry_raises(tmp_path):
    state = AppState("127.0.0.1", 8883, EventBus(),
                     energy_file=str(tmp_path / "energy_totals.json"))
    try:
        state.reset_energy_total("energy_heating_h")
    except ValueError as exc:
        assert "telemetrie" in str(exc)
    else:
        raise AssertionError("ValueError attendue")


def test_energy_corrupt_offset_repaired_at_startup(tmp_path, monkeypatch):
    """Un offset deja grave par l'ancienne version est purge au demarrage."""
    energy_file = tmp_path / "energy_totals.json"
    energy_file.write_text(json.dumps({
        "energy_heating_h": {
            "slots": [0.0] * 10 + [225.0, 0.0],
            "offset": 4_194_304_000.0,
            "total": 4_194_304_225.0,
            "zero_streak": 0,
            "reset_done": False,
        }
    }), encoding="utf-8")
    state = AppState("127.0.0.1", 8883, EventBus(), energy_file=str(energy_file))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    assert state._energy["energy_heating_h"]["offset"] == 0
    assert state._energy["energy_heating_h"]["total"] == 225

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [232, 0]))
    assert _energy_published(published, "energy_heating_h") == ["232"]
    assert state._energy["energy_heating_h"]["offset"] == 0


def test_energy_corrupt_slot_repaired_at_startup(tmp_path, monkeypatch):
    """Une sentinelle encore stockee dans slots ne doit pas etre capitalisee."""
    energy_file = tmp_path / "energy_totals.json"
    energy_file.write_text(json.dumps({
        "energy_heating_h": {
            "slots": [0.0] * 10 + [4_194_304_000.0, 0.0],
            "offset": 0.0,
            "total": 4_194_304_000.0,
            "zero_streak": 0,
            "reset_done": False,
        }
    }), encoding="utf-8")
    state = AppState("127.0.0.1", 8883, EventBus(), energy_file=str(energy_file))
    client = _energy_client(state)
    published = _spy_build_publish(monkeypatch)

    assert state._energy["energy_heating_h"]["slots"][10] == 0

    client._publish_telemetry_data(_slots_payload(heating=[0] * 10 + [232, 0]))
    assert _energy_published(published, "energy_heating_h") == ["232"]
    assert state._energy["energy_heating_h"]["offset"] == 0
    assert state._energy["energy_heating_h"]["total"] == 232


def test_energy_repair_keeps_plausible_state(tmp_path):
    """La reparation ne touche pas un etat sain."""
    energy_file = tmp_path / "energy_totals.json"
    energy_file.write_text(json.dumps({
        "energy_ecs": {
            "slots": [0.0] * 10 + [18.0, 0.0],
            "offset": 9150.0,
            "total": 9168.0,
            "zero_streak": 0,
            "reset_done": False,
        }
    }), encoding="utf-8")
    state = AppState("127.0.0.1", 8883, EventBus(), energy_file=str(energy_file))
    assert state._energy["energy_ecs"]["offset"] == 9150
    assert state._energy["energy_ecs"]["total"] == 9168
    assert state._energy["energy_ecs"]["slots"][10] == 18

