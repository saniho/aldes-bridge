#!/usr/bin/env python3
"""Tests de normalisation et de persistance des noms de zones (WebUI)."""
import json
import os
import sys
import tempfile

sys.path.insert(0, "/home/ubuntu/aldes-bridge")

from server.config import ConfigStore
from server.zone_names import MAX_NAME_LEN, normalize_zone_name, normalize_zone_names


def _temp_config():
    f = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
    path = f.name
    f.close()
    return path


# --- normalisation des noms ---

def test_normalize_zone_name_trims_and_collapses_spaces():
    assert normalize_zone_name("  Salon   du   haut ") == "Salon du haut"


def test_normalize_zone_name_empty_and_invalid():
    assert normalize_zone_name("") == ""
    assert normalize_zone_name("   ") == ""
    assert normalize_zone_name(None) == ""
    assert normalize_zone_name(42) == ""


def test_normalize_zone_name_truncates():
    name = "x" * (MAX_NAME_LEN + 20)
    assert normalize_zone_name(name) == "x" * MAX_NAME_LEN


def test_normalize_zone_names_filters_invalid_entries():
    data = {
        "0": " Salon ",
        "1": "",
        "2": None,
        "10": "Invalide",
        "abc": "Invalide",
        3: "Chambre",
    }
    assert normalize_zone_names(data) == {"0": "Salon", "3": "Chambre"}


def test_normalize_zone_names_not_a_dict():
    assert normalize_zone_names(None) == {}
    assert normalize_zone_names(["Salon"]) == {}
    assert normalize_zone_names("Salon") == {}


# --- persistance ConfigStore ---

def test_config_defaults_have_empty_zone_names():
    path = _temp_config()
    try:
        cfg = ConfigStore(path)
        assert cfg.get("zone_names") == {}
    finally:
        os.unlink(path)


def test_config_set_zone_name_add_replace_delete():
    path = _temp_config()
    try:
        cfg = ConfigStore(path)
        assert cfg.set_zone_name("0", " Salon ") == {"0": "Salon"}
        assert cfg.set_zone_name("1", "Chambre") == {"0": "Salon", "1": "Chambre"}
        assert cfg.set_zone_name("0", "Séjour") == {"0": "Séjour", "1": "Chambre"}
        assert cfg.set_zone_name("0", "") == {"1": "Chambre"}
        assert cfg.set_zone_name("1", "   ") == {}
    finally:
        os.unlink(path)


def test_config_zone_names_survive_reload():
    path = _temp_config()
    try:
        ConfigStore(path).set_zone_name("2", "Bureau")
        assert ConfigStore(path).get("zone_names") == {"2": "Bureau"}
    finally:
        os.unlink(path)


def test_config_set_zone_name_rejects_invalid_zone():
    path = _temp_config()
    try:
        cfg = ConfigStore(path)
        for zone in ("10", "-1", "abc", ""):
            try:
                cfg.set_zone_name(zone, "Salon")
                raise AssertionError("zone %r acceptee a tort" % zone)
            except ValueError:
                pass
    finally:
        os.unlink(path)


def test_config_load_ignores_invalid_zone_names():
    path = _temp_config()
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"zone_names": {"0": "Salon", "42": "X", "1": ""}}, f)
        assert ConfigStore(path).get("zone_names") == {"0": "Salon"}
    finally:
        os.unlink(path)
