#!/usr/bin/env python3
"""Tests de coherence des profils YAML (cles dupliquees, listes d'entites)."""
import os
import sys

import pytest
import yaml

sys.path.insert(0, "/home/ubuntu/aldes-bridge")

from server.device_profile import PROFILES_DIR


class _DuplicateKeyError(Exception):
    pass


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader qui rejette les cles dupliquees dans un meme mapping."""


def _strict_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise _DuplicateKeyError(
                f"cle {key!r} dupliquee ligne {key_node.start_mark.line + 1}"
            )
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_StrictLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _strict_mapping
)


def _profile_files():
    if not os.path.isdir(PROFILES_DIR):
        pytest.skip("repertoire profiles absent")
    files = [
        os.path.join(PROFILES_DIR, f)
        for f in sorted(os.listdir(PROFILES_DIR))
        if f.endswith((".yaml", ".yml"))
    ]
    if not files:
        pytest.skip("aucun profil trouve")
    return files


@pytest.mark.parametrize("path", _profile_files(), ids=os.path.basename)
def test_profile_has_no_duplicate_keys(path):
    with open(path, "r", encoding="utf-8") as f:
        yaml.load(f, Loader=_StrictLoader)


def test_tone_aquaair_sensors_are_complete():
    path = os.path.join(PROFILES_DIR, "tone-aquaair.yaml")
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    keys = [s["key"] for s in data["ha_discovery"]["entities"]["sensors"]]
    assert keys == ["Text", "MT0", "UAM", "MfAc", "NED", "TBBa", "TBHa"]
