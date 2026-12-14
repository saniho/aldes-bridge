"""Chargeur de profils device Aldes.

Un profil decrit un appareil Aldes (PAC, VMC, etc.) : mapping telemetrie,
modes, commandes, labels historique, et configuration UI.

Les profils sont des fichiers YAML dans le dossier profiles/.
"""
import logging
import math
import os
import re

import yaml

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROFILES_DIR = os.path.join(APP_ROOT, "profiles")

_log = logging.getLogger("aldes-profile")


class DeviceProfile:
    """Profil d'un appareil Aldes, charge depuis un fichier YAML."""

    def __init__(self, data, path=None):
        self._data = data
        self.path = path
        self.id = data.get("id", "unknown")
        self.name = data.get("name", self.id)
        self.description = data.get("description", "")
        self.type = data.get("type", "unknown")

    @property
    def products(self):
        return self._data.get("products", {})

    @property
    def telemetry(self):
        return self._data.get("telemetry", {})

    @property
    def air_modes(self):
        return self._data.get("air_modes", [])

    @property
    def air_modes_clim(self):
        return self._data.get("air_modes_clim", [])

    @property
    def air_modes_heat(self):
        return self._data.get("air_modes_heat", [])

    @property
    def water_modes(self):
        return self._data.get("water_modes", [])

    @property
    def commands(self):
        return self._data.get("commands", [])

    @property
    def history_labels(self):
        return self._data.get("history_labels", {})

    @property
    def ui(self):
        return self._data.get("ui", {})

    @property
    def health(self):
        """Configuration de l'onglet sante (cartes) : {"cards": [...]}."""
        return self._data.get("health") or {}

    @property
    def health_keys(self):
        """Cles de telemetrie de sante a extraire, ou None si non declarees."""
        return self._data.get("health_keys")

    @property
    def ha_discovery(self):
        return self._data.get("ha_discovery", {})

    def get_air_mode_label(self, code):
        for m in self.air_modes_clim + self.air_modes_heat + self.air_modes:
            if m.get("code") == code:
                return m.get("label", code)
        return code

    def get_water_mode_label(self, code):
        for m in self.water_modes:
            if m.get("code") == code:
                return m.get("label", code)
        return code

    def get_air_mode_by_index(self, index):
        for m in self.air_modes_clim + self.air_modes_heat + self.air_modes:
            if m.get("index") == index:
                return m.get("code")
        return None

    def get_water_mode_by_index(self, index):
        for m in self.water_modes:
            if m.get("index") == index:
                return m.get("code")
        return None

    def get_quick_modes(self):
        result = []
        for qm in self.ui.get("quick_modes", []):
            field = qm.get("field", "")
            label = qm.get("label", "")
            if field == "air_modes_clim":
                modes = self.air_modes_clim
            elif field == "air_modes_heat":
                modes = self.air_modes_heat
            elif field == "air_modes":
                modes = self.air_modes
            elif field == "water_modes":
                modes = self.water_modes
            else:
                modes = []
            result.append({"label": label, "modes": modes})
        return result

    def resolve_reference(self, telemetry):
        for ref, cfg in self.products.items():
            required_fields = cfg.get("reference_fields", [])
            if required_fields and all(k in telemetry for k in required_fields):
                return ref
        refs = list(self.products.keys())
        return refs[-1] if refs else "UNKNOWN"

    def get_product_name(self, reference):
        cfg = self.products.get(reference, {})
        return cfg.get("name", reference)

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "type": self.type,
            "air_modes": self.air_modes,
            "air_modes_clim": self.air_modes_clim,
            "air_modes_heat": self.air_modes_heat,
            "water_modes": self.water_modes,
            "commands": self.commands,
            "ui": self.ui,
            "health": self.health,
            "ha_discovery": self.ha_discovery,
        }


# Famille et libelle de repli pour les cles d'historique non documentees.
FALLBACK_HISTORY_FAMILY = "Divers / non documenté"
FALLBACK_HISTORY_LABEL = "Non documenté"
# Famille utilisee quand le libelle provient des capteurs du profil.
SENSOR_HISTORY_FAMILY = "Capteurs"


def history_key_meta(profile, key):
    """(famille, libelle) d'une cle d'historique d'apres le profil.

    Resolution : correspondance exacte, puis motifs regex du profil, puis
    nom du capteur declare dans ha_discovery, sinon repli "Non documente".
    """
    if profile is None:
        return FALLBACK_HISTORY_FAMILY, FALLBACK_HISTORY_LABEL
    labels = profile.history_labels or {}
    families = labels.get("families") or []
    for fam in families:
        name = fam.get("name") or FALLBACK_HISTORY_FAMILY
        for item in fam.get("keys") or []:
            if item.get("key") == key:
                return name, item.get("label") or FALLBACK_HISTORY_LABEL
    for fam in families:
        name = fam.get("name") or FALLBACK_HISTORY_FAMILY
        label = _expand_history_patterns(fam, key)
        if label is not None:
            return name, label
    sensor = _history_sensor_name(profile, key)
    if sensor:
        return SENSOR_HISTORY_FAMILY, sensor
    return FALLBACK_HISTORY_FAMILY, FALLBACK_HISTORY_LABEL


def _expand_history_patterns(fam, key):
    """Libelle du premier motif regex du profil qui accepte `key`, ou None.

    `{0}` designe le 1er groupe de capture, `{1}` le 2e (comme en JS).
    """
    for pat in fam.get("patterns") or []:
        pattern = pat.get("re")
        if not pattern:
            continue
        try:
            m = re.search(pattern, key)
        except re.error:
            continue
        if not m:
            continue
        label = pat.get("label") or key
        for i, group in enumerate(m.groups()):
            label = label.replace("{%d}" % i, group)
        return label
    return None


def _history_sensor_name(profile, key):
    """Nom affiche du capteur `key` declare par le profil, ou None.

    Un nom identique a la cle (champs bruts en diagnostic) n'est pas un
    libelle : la cle tombe alors sur le repli "Non documente".
    """
    sensors = ((profile.ha_discovery or {}).get("entities") or {}).get("sensors") or []
    for sensor in sensors:
        if sensor.get("key") == key:
            name = sensor.get("name")
            return name if name and name != key else None
    return None


def history_family_order(profile):
    """Ordre d'affichage des familles d'historique declare par le profil."""
    if profile is None:
        return []
    labels = profile.history_labels or {}
    return [f.get("name") for f in (labels.get("families") or []) if f.get("name")]


def telemetry_field(profile, name, default=None):
    """Nom de champ telemetrie declare dans le profil, ou valeur par defaut.

    profile peut etre None (aucun profil charge) : le defaut est alors
    renvoye, ce qui preserve le comportement des installations existantes.
    """
    if profile is None:
        return default
    return profile.telemetry.get(name) or default


def telemetry_key_for(profile, destination, default=None):
    """Cle telemetrie qui alimente une destination du profil (ex: product.modem).

    Certaines entrees du bloc telemetry sont ecrites a l'envers (cle = champ,
    valeur = destination) : on retrouve donc le champ par sa destination.
    """
    if profile is None:
        return default
    for key, value in profile.telemetry.items():
        if value == destination:
            return key
    return default


# Plages de plausibilite par defaut des zones. Une trame de telemetrie
# aberrante (valeurs decodees de travers) ne doit pas creer de zone fantome
# dans Home Assistant : une temperature hors plage ou quasi nulle est ignoree.
DEFAULT_ZONE_TEMP_MIN = -30.0
DEFAULT_ZONE_TEMP_MAX = 60.0
DEFAULT_ZONE_ZERO_EPS = 0.5
DEFAULT_ZONE_SETPOINT_MAX = 40.0


def _zone_float_field(profile, name, default):
    """Valeur numerique d'un champ du bloc telemetry, ou defaut."""
    value = telemetry_field(profile, name, default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _zone_value(value):
    """Valeur numerique, ou None si absente / non convertible."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def zone_temp_range(profile=None):
    """(min, max) plausibles d'une temperature de zone, declares par le profil."""
    return (
        _zone_float_field(profile, "zone_temp_min", DEFAULT_ZONE_TEMP_MIN),
        _zone_float_field(profile, "zone_temp_max", DEFAULT_ZONE_TEMP_MAX),
    )


def zone_zero_eps(profile=None):
    """Seuil sous lequel une valeur de zone est consideree nulle."""
    return _zone_float_field(profile, "zone_zero_eps", DEFAULT_ZONE_ZERO_EPS)


def zone_temp_in_range(value, profile=None):
    """Temperature de zone dans la plage du profil (0 reste une valeur valide)."""
    val = _zone_value(value)
    if val is None:
        return False
    lo, hi = zone_temp_range(profile)
    return lo <= val <= hi


def zone_setpoint_in_range(value, profile=None):
    """Consigne de zone dans [0, plafond] du profil (0 = zone eteinte)."""
    val = _zone_value(value)
    if val is None:
        return False
    return 0.0 <= val <= _zone_float_field(
        profile, "zone_setpoint_max", DEFAULT_ZONE_SETPOINT_MAX)


def plausible_zone_temp(value, profile=None):
    """Temperature de zone exploitable : non nulle et dans la plage du profil."""
    val = _zone_value(value)
    if val is None:
        return False
    return zone_temp_in_range(val, profile) and abs(val) > zone_zero_eps(profile)


def plausible_zone_setpoint(value, profile=None):
    """Consigne de zone exploitable : positive et sous le plafond du profil."""
    val = _zone_value(value)
    if val is None:
        return False
    return zone_zero_eps(profile) < val <= _zone_float_field(
        profile, "zone_setpoint_max", DEFAULT_ZONE_SETPOINT_MAX)


def zone_active(mt_value, setpoint_value, profile=None):
    """Une zone est active si sa consigne est plausible, ou si sa temperature
    mesuree est plausible et positive.

    Une temperature negative sans consigne (MT=-15,36 / UsC=0 sur une trame
    aberrante) ne suffit pas : une zone reellement froide a une consigne.
    """
    if plausible_zone_setpoint(setpoint_value, profile):
        return True
    temp = _zone_value(mt_value)
    return temp is not None and plausible_zone_temp(temp, profile) and temp > 0


def zone_state(mt_value, setpoint_value, profile=None):
    """Etat filtre d'une zone : (temperature, consigne, active).

    Une valeur hors plage devient None ; 0 reste valide (zone inactive,
    consigne eteinte) et ne doit pas etre confondu avec une trame aberrante.
    """
    temp = _zone_value(mt_value)
    if temp is not None and not zone_temp_in_range(temp, profile):
        temp = None
    setpoint = _zone_value(setpoint_value)
    if setpoint is not None and not zone_setpoint_in_range(setpoint, profile):
        setpoint = None
    return temp, setpoint, zone_active(temp, setpoint, profile)


# Plage de plausibilite du niveau ECS (%). Une trame aberrante peut envoyer
# une valeur decodee de travers (ex. NED=1600) : elle est ignoree. Ce controle
# ne s'applique qu'aux profils PAC (type: pac), seuls a exposer NED.
DEFAULT_HOT_WATER_MIN = 0.0
DEFAULT_HOT_WATER_MAX = 100.0


def hot_water_range(profile=None):
    """(min, max) plausibles du niveau ECS, declares par le profil PAC."""
    return (
        _zone_float_field(profile, "hot_water_min", DEFAULT_HOT_WATER_MIN),
        _zone_float_field(profile, "hot_water_max", DEFAULT_HOT_WATER_MAX),
    )


def plausible_hot_water(value, profile=None):
    """Niveau ECS exploitable : dans la plage du profil (0..100 % par defaut)."""
    val = _zone_value(value)
    if val is None:
        return False
    lo, hi = hot_water_range(profile)
    return lo <= val <= hi


# Plage de plausibilite des temperatures du ballon ECS (°C). La box envoie
# ponctuellement 0 (valeur sentinelle / decodage partiel, issue #87) alors que
# le ballon est a 45-60 °C : 0 et les valeurs negatives sont ignorees. Ce
# controle ne s'applique qu'aux profils PAC, seuls a exposer TBHa/TBBa.
DEFAULT_HOT_WATER_TEMP_MIN = 1.0
DEFAULT_HOT_WATER_TEMP_MAX = 95.0
DEFAULT_HOT_WATER_TEMP_FIELDS = ("TBHa", "TBBa")


def hot_water_temp_fields(profile=None):
    """Champs de temperature du ballon ECS declares par le profil PAC."""
    fields = telemetry_field(
        profile, "hot_water_temp_fields", list(DEFAULT_HOT_WATER_TEMP_FIELDS))
    if isinstance(fields, str):
        return [fields]
    try:
        return [str(field) for field in fields if field]
    except TypeError:
        return list(DEFAULT_HOT_WATER_TEMP_FIELDS)


def hot_water_temp_range(profile=None):
    """(min, max) plausibles d'une temperature de ballon ECS, selon le profil."""
    return (
        _zone_float_field(profile, "hot_water_temp_min", DEFAULT_HOT_WATER_TEMP_MIN),
        _zone_float_field(profile, "hot_water_temp_max", DEFAULT_HOT_WATER_TEMP_MAX),
    )


def plausible_hot_water_temp(value, profile=None):
    """Temperature de ballon ECS exploitable : dans la plage du profil (1..95 °C)."""
    val = _zone_value(value)
    if val is None:
        return False
    lo, hi = hot_water_temp_range(profile)
    return lo <= val <= hi


# Plage de plausibilite d'un compteur d'energie mensuel Co* (kWh). Une trame
# decodee de travers peut envoyer une valeur sentinelle (2^22, 0xFA000000...)
# qu'il ne faut jamais capitaliser dans l'offset persistant (issue #95).
DEFAULT_ENERGY_SLOT_MAX_KWH = 5000.0
ENERGY_COUNTER_PREFIXES = ("CoE", "CoC", "CoH")
ENERGY_SLOTS_PER_FAMILY = 12


def energy_slot_max(profile=None):
    """Plafond plausible d'un compteur mensuel Co* (kWh), declare par le profil."""
    return _zone_float_field(profile, "energy_slot_max_kwh", DEFAULT_ENERGY_SLOT_MAX_KWH)


def plausible_energy_slot(value, profile=None):
    """Compteur mensuel Co* exploitable : fini et dans [0, plafond] kWh."""
    val = _zone_value(value)
    if val is None or not math.isfinite(val):
        return False
    return 0.0 <= val <= energy_slot_max(profile)


def sanitize_telemetry(data, profile=None):
    """Retire d'une trame les champs aberrants que le profil permet de borner.

    Le niveau ECS (NED) et les temperatures du ballon (TBHa/TBBa) ne sont
    controles que pour les profils PAC. Les zones sont filtrees des qu'un
    profil est fourni : une temperature ou une consigne hors plage est retiree
    de la trame, donc la derniere valeur valide est conservee par l'appelant.
    0 reste valide (zone inactive / consigne eteinte) et ne doit pas etre
    confondu avec une trame aberrante.

    Les compteurs mensuels Co* sont bornes en kWh : un slot hors plage est
    retire de la trame, donc la famille entiere est ignoree par la publication
    energie (les 12 slots sont requis). Une trame corrompue ne peut ainsi plus
    alimenter l'offset persistant (issue #95).
    """
    if not isinstance(data, dict) or profile is None:
        return data

    sanitized = data
    if getattr(profile, "type", None) == "pac":
        field = telemetry_field(profile, "hot_water_field", "NED")
        if field in sanitized and not plausible_hot_water(sanitized[field], profile):
            sanitized = dict(sanitized)
            value = sanitized.pop(field)
            _log.debug("telemetrie: %s=%r hors plage, valeur ignoree", field, value)
        for field in hot_water_temp_fields(profile):
            if field in sanitized and not plausible_hot_water_temp(sanitized[field], profile):
                if sanitized is data:
                    sanitized = dict(data)
                value = sanitized.pop(field)
                _log.debug("telemetrie: %s=%r hors plage, valeur ignoree", field, value)

    temp_prefix = telemetry_field(profile, "zone_temp_prefix", "MT")
    setpoint_prefix = telemetry_field(profile, "zone_setpoint_prefix", "UsC")
    zone_count = int(telemetry_field(profile, "zone_count", 10))
    for i in range(zone_count):
        for key, in_range in (
            (f"{temp_prefix}{i}", zone_temp_in_range),
            (f"{setpoint_prefix}{i}", zone_setpoint_in_range),
        ):
            if key in sanitized and not in_range(sanitized[key], profile):
                if sanitized is data:
                    sanitized = dict(data)
                value = sanitized.pop(key)
                _log.debug("telemetrie: %s=%r hors plage, valeur ignoree", key, value)

    for prefix in ENERGY_COUNTER_PREFIXES:
        for i in range(1, ENERGY_SLOTS_PER_FAMILY + 1):
            key = f"{prefix}{i}"
            if key in sanitized and not plausible_energy_slot(sanitized[key], profile):
                if sanitized is data:
                    sanitized = dict(data)
                value = sanitized.pop(key)
                _log.debug("telemetrie: %s=%r hors plage, valeur ignoree", key, value)
    return sanitized


# Codes de mode par defaut (circuits d'une PAC Aldes), utilises quand le
# profil ne declare aucun mode.
DEFAULT_AIR_MODE_CODES = ["A", "B", "C", "D", "E", "F", "G", "H", "I"]
DEFAULT_WATER_MODE_CODES = ["L", "M", "N"]


def _declared_codes(profile, fields):
    """Codes declares par le profil pour les champs de modes donnes."""
    if profile is None:
        return set()
    codes = set()
    for field in fields:
        for mode in getattr(profile, field, None) or []:
            code = mode.get("code")
            if code:
                codes.add(code)
    return codes


def air_mode_code(raw, profile=None):
    """Code air (A-I pour une PAC, V-Z pour une VMC) depuis la valeur brute.

    Un index numerique est resolu dans les modes du profil : quand le profil
    en declare, il fait foi (aucun repli sur les circuits A-I). Sans
    declaration, on retombe sur A-I. Une valeur deja textuelle n'est acceptee
    que si le profil la declare : une donnee corrompue ne devient jamais un
    code plausible.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    declared = _declared_codes(profile, ("air_modes_clim", "air_modes_heat", "air_modes"))
    try:
        index = int(float(text))
    except (TypeError, ValueError):
        known = declared or set(DEFAULT_AIR_MODE_CODES)
        code = text.upper()
        return code if code in known else None
    if declared:
        return profile.get_air_mode_by_index(index)
    if 0 <= index < len(DEFAULT_AIR_MODE_CODES):
        return DEFAULT_AIR_MODE_CODES[index]
    return None


def water_mode_code(raw, profile=None):
    """Code eau chaude (L/M/N) depuis la valeur brute, cf. air_mode_code."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    declared = _declared_codes(profile, ("water_modes",))
    try:
        index = int(float(text))
    except (TypeError, ValueError):
        known = declared or set(DEFAULT_WATER_MODE_CODES)
        code = text.upper()
        return code if code in known else None
    if declared:
        return profile.get_water_mode_by_index(index)
    if 0 <= index < len(DEFAULT_WATER_MODE_CODES):
        return DEFAULT_WATER_MODE_CODES[index]
    return None


DEFAULT_PROFILE_ID = "tone-aquaair"


def load_profile(profile_id=None, profiles_dir=None):
    """Charge un profil par son ID. Si profile_id est None, charge le premier profil disponible."""
    d = profiles_dir or PROFILES_DIR
    if profile_id is None:
        return _load_profile(DEFAULT_PROFILE_ID, d) or _load_profile(None, d)
    return _load_profile(profile_id, d)


def _load_profile(profile_id, d):
    if not os.path.isdir(d):
        return None
    for fname in sorted(os.listdir(d)):
        if not fname.endswith((".yaml", ".yml")):
            continue
        path = os.path.join(d, fname)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        pid = data.get("id", "")
        if profile_id is None or pid == profile_id:
            return DeviceProfile(data, path=path)
    return None


def list_profiles(profiles_dir=None):
    """Liste tous les profils disponibles (id, name, type)."""
    d = profiles_dir or PROFILES_DIR
    result = []
    if not os.path.isdir(d):
        return result
    for fname in sorted(os.listdir(d)):
        if not fname.endswith((".yaml", ".yml")):
            continue
        path = os.path.join(d, fname)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        result.append({
            "id": data.get("id", ""),
            "name": data.get("name", ""),
            "type": data.get("type", ""),
            "file": fname,
        })
    return result
