"""Noms de zones personnalises (local a la WebUI du bridge).

Les noms sont stockes dans logs/config.json sous la cle ``zone_names``
(``{"0": "Salon", ...}``). Ils ne touchent ni la box, ni le cloud Aldes, ni
MQTT, ni la discovery Home Assistant : seul l'affichage de la WebUI change.
"""

import re

MAX_NAME_LEN = 40
ZONE_KEYS = frozenset(str(i) for i in range(10))

_WHITESPACE = re.compile(r"\s+")


def normalize_zone_name(name):
    """Nettoie un nom de zone : espaces compresses, longueur bornee.

    Retourne une chaine vide pour tout nom vide ou non textuel, ce qui
    signifie « revenir au libelle par defaut Zone N ».
    """
    if not isinstance(name, str):
        return ""
    cleaned = _WHITESPACE.sub(" ", name).strip()
    return cleaned[:MAX_NAME_LEN].strip()


def normalize_zone_names(data):
    """Normalise un mapping zone -> nom.

    Les cles hors ``0..9`` et les valeurs vides sont ignorees ; les donnees
    invalides (non dictionnaire) donnent un mapping vide.
    """
    if not isinstance(data, dict):
        return {}
    names = {}
    for key, value in data.items():
        zone = str(key).strip()
        if zone not in ZONE_KEYS:
            continue
        name = normalize_zone_name(value)
        if name:
            names[zone] = name
    return names
