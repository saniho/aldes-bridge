"""Etat applicatif partage entre le moteur MQTT (threads) et l'API web (asyncio)."""
import json
import logging
import threading
import time

from .device_profile import sanitize_telemetry, telemetry_field
from .events import EventBus
from .mqtt import build_publish, parse_connect
from .utils import atomic_write_json, iso, read_json

_log = logging.getLogger("aldes-appstate")

from .version import SERVER_VERSION

# Detection d'un reset usine Aldes : les 12 compteurs Co* sous ce seuil sont
# consideres nuls. Un rollover de mois ne vide qu'un seul slot, jamais les 12.
ENERGY_ZERO_EPS = 0.5
# Nombre de payloads consecutifs a zero requis avant de conclure a un reset.
ENERGY_RESET_STREAK = 3

# Contexte de connexion : taggé par le thread qui gère une session box.
_CONN_CTX = threading.local()

# Cles de sante a extraire et persister separement dans telemetry.json.
_HEALTH_KEYS = {"PreH", "dHi", "dLo", "HPC", "MfAc", "MfEc", "Defr", "UAM", "Text", "RVeI", "TAin", "TAHU", "TAHL", "TEHG", "TEHL", "TEHU", "TUeH", "THGa"}


def set_conn_ctx(session=None, host=None):
    """Enregistre la session courante (thread du handler) pour tagger les events."""
    _CONN_CTX.session = session
    _CONN_CTX.host = host


def read_persisted_mode(path):
    """Lit le mode persiste (JSON {"mode": ...}), None si absent/invalide."""
    data = read_json(path)
    mode = data.get("mode") if isinstance(data, dict) else None
    return mode if mode in AppState.MODES else None


def read_persisted_profile(path):
    """Lit le profil persiste (JSON {"profile_id": ...}), None si absent/invalide."""
    data = read_json(path)
    profile_id = data.get("profile_id") if isinstance(data, dict) else None
    return profile_id if isinstance(profile_id, str) and profile_id else None


def clear_conn_ctx():
    _CONN_CTX.session = None
    _CONN_CTX.host = None


def decode_payload(payload):
    """Decode un payload PUBLISH : bytes -> str, JSON joliment formate si possible."""
    if payload is None:
        return ""
    if isinstance(payload, dict):
        import json
        return json.dumps(payload, indent=2, ensure_ascii=False)
    if isinstance(payload, (list, tuple)):
        import json
        return json.dumps(payload, indent=2, ensure_ascii=False)
    if isinstance(payload, bytes):
        try:
            payload = payload.decode("utf-8", errors="replace")
        except Exception:
            payload = payload.hex()
    payload = payload.strip()
    if not payload.startswith(("{", "[")):
        # La box prefixe ses telemetries d'un en-tete binaire : on ne garde
        # que le JSON qui suit, sinon l'affichage montre le bruit brut.
        for marker in ("{", "["):
            pos = payload.find(marker)
            if pos > 0:
                payload = payload[pos:]
                break
    if payload.startswith(("{", "[")):
        try:
            import json
            return json.dumps(json.loads(payload), indent=2, ensure_ascii=False)
        except Exception:
            pass
    return payload


def emit_message(state, direction, mtype, topic=None, payload=None, qos=None, **extra):
    # Capte les telemetries T.ONE publiees par la box (direction "in") pour
    # les re-exposer via l'API Aldes : hook branche par main.py (decouplage
    # appstate/infrastructure <-> aldes/metier, plus d'import par trame).
    if direction == "in" and mtype == "PUBLISH":
        hook = getattr(state, "on_publish_in", None)
        if hook is not None:
            hook(state, payload)
    ev = {
        "kind": "message",
        "ts": iso(),
        "direction": direction,
        "type": mtype,
        "mode": state.mode,
    }
    if topic is not None:
        ev["topic"] = topic
    if payload is not None:
        ev["payload"] = decode_payload(payload)
    if qos is not None:
        ev["qos"] = qos
    session = getattr(_CONN_CTX, "session", None)
    host = getattr(_CONN_CTX, "host", None)
    if session is not None:
        ev["session"] = session
    if host is not None:
        ev["host"] = host
    ev.update(extra)
    state.events.publish(ev)

    # Enregistrer les messages PUBLISH dans raw_messages pour recherche
    if mtype == "PUBLISH" and payload is not None and state.history is not None:
        src, dst = _resolve_source_dest(state, direction, extra)
        state.history.record_raw(payload, src, dst)


def _resolve_source_dest(state, direction, extra):
    """Détermine source et destination à partir du mode et de la direction."""
    injected = extra.get("injected", False)
    mode = state.mode
    if injected:
        return "webui", "box"
    if direction == "in":
        if mode == "raw":
            return "broker", "bridge"
        if mode == "bridge":
            return "box", "bridge"
        return "azure", "box"
    else:
        if mode == "raw":
            return "bridge", "broker"
        if mode == "bridge":
            return "bridge", "box"
        return "box", "azure"


def emit_connect(state, body):
    """Journalise un CONNECT entrant (sans le mot de passe) et leve la session.

    Partagé par bridge.py et proxy.py, qui traitaient jusque-là le même packet
    (parse_connect + scrubbing password + emit_message + session_up) en double.
    """
    info = parse_connect(body)
    clean = {k: v for k, v in info.items() if k not in ("password",)}
    emit_message(state, "in", "CONNECT", payload=json.dumps(clean, ensure_ascii=False))
    state.session_up(info.get("client_id"))
    return info


class MQTTEndpoint:
    """Base commune aux handlers bridge/proxy : injection d'un PUBLISH boxward.

    Les sous-classes implementent `send_publish(data)` (envoi cadence par leur
    propre verrou) ; `_inject_raw(topic, payload, qos)` construit, envoie,
    journalise l'evenement (marque `injected`) et renvoie le resultat.
    """

    def _inject_raw(self, topic, payload, qos):
        _log.info("_inject_raw: topic=%s payload=%s qos=%d", topic, payload[:200] if isinstance(payload, str) else payload, qos)
        self._pkt_id = getattr(self, "_pkt_id", 0) + 1
        pkt = build_publish(topic, payload, qos=qos, pkt_id=self._pkt_id)
        self.send_publish(pkt)
        _log.info("_inject_raw: PUBLISH envoye (%d octets)", len(pkt))
        emit_message(
            self.state, "out", "PUBLISH",
            topic=topic, payload=payload, qos=qos,
            injected=True,
            session=getattr(self, "session", None),
            host=(self.addr[0] if getattr(self, "addr", None) else None),
        )
        return {"ok": True, "bytes": len(pkt)}

    def send_publish(self, data):
        raise NotImplementedError


class AppState:
    MODES = ("proxy", "bridge", "listen", "raw")

    # telemetry.json n'est qu'un cache de survie au redemarrage : inutile de le
    # reecrire a chaque trame (2-3/min), au plus toutes les TELEMETRY_SAVE_INTERVAL s.
    TELEMETRY_SAVE_INTERVAL = 30.0

    DEFAULT_RAW = {
        "enabled": False,
        "host": "127.0.0.1",
        "port": 1883,
        "tls": True,
        "client_id": "aldes-bridge",
        "cmd_topic": "aldes/vmc/cmd/devices/MAC_AIR/messages/devicebound",
        "evt_topic": "devices_MAC_AIR/messages/events",
    }

    def __init__(self, real_host, real_port, events, mode_file=None, telemetry_file=None, consigne_file=None, history=None, profile_file=None, config=None, energy_file=None):
        self.events = events if events is not None else EventBus()
        self._lock = threading.Lock()
        self.real_host = real_host
        self.real_port = real_port
        self._mode = "proxy"
        self._connected = False
        self._client_id = None
        self._topics = set()
        self._last_error = None
        self._raw = dict(AppState.DEFAULT_RAW)
        self.telemetry = {}
        # Donnees health persistees (PreH, Text, RVeI...) separees des trames
        # temperature pour garantir la disponibilite au redemarrage.
        self._health = {}
        # Consignes thermostats demandees (en attente de confirmation box).
        # zone (str "0".."9") -> {"requested": float, "confirmed": bool,
        #   "ts": iso, "attempts": int}
        self._consignes = {}
        # Horodatages de connexion (epoch secondes) pour afficher les durees en haut.
        self._box_since = None
        self._cloud_since = None
        self._azure_ip = None
        # Fichier de persistance du mode (survite au redemarrage du conteneur).
        self._mode_file = mode_file
        # Persistance des telemetries captees : les dernieres valeurs restent
        # disponibles entre deux flux (et meme apres un redemarrage).
        self._telemetry_file = telemetry_file
        # Persistance des consignes demandees (survit au redemarrage du conteneur).
        self._consigne_file = consigne_file
        # Persistance des totaux d'energie (offset + slots des compteurs Co*).
        self._energy_file = energy_file
        self._energy = {}
        # Planchers energetiques issus des messages MQTT retenus du broker.
        # Non persistes : relus du broker a chaque demarrage, ce qui permet de
        # reconstruire l'offset apres la perte du fichier de persistance.
        self._energy_floors = {}
        # Persistance du profil device (survit au redemarrage du conteneur).
        self._profile_file = profile_file
        # Configuration persistante (logs/config.json).
        self.config = config
        # Timer de purge automatique.
        self._purge_timer = None
        # Base d'historisation des valeurs (HistoryDB ou None). Remplie par
        # main.py ; branchee ici pour capter telemetries + connexions.
        self.history = history
        # Version de l'UI servie (mise a jour par create_app depuis web_dir).
        self.ui_version = "dev"
        self.server_version = SERVER_VERSION
        # Hook appele sur chaque PUBLISH entrant (capture telemetrie). Branche par
        # main.py sur server/aldes.py::capture_telemetry pour decoupler les modules.
        self.on_publish_in = None
        # Profil device charge depuis les fichiers YAML (DeviceProfile ou None).
        self.profile = None
        # Derniere persistance telemetrie (epoch) — throttle d'ecriture.
        self._last_telemetry_save = 0.0
        self._start_time = time.time()
        self._load_telemetry()
        self._load_consignes()
        self._load_energy()

    @property
    def mode(self):
        with self._lock:
            return self._mode

    @property
    def connected(self):
        with self._lock:
            return self._connected

    def set_mode(self, mode):
        if mode not in self.MODES:
            raise ValueError("mode inconnu: %r (attendu: %s)" % (mode, "/".join(self.MODES)))
        with self._lock:
            prev, self._mode = self._mode, mode
        self._persist_mode()
        self.events.publish({
            "kind": "status", "mode": mode, "prev_mode": prev, "ts": iso(),
        })
        return mode

    def set_profile(self, profile):
        """Change le profil device et persiste le choix."""
        self.profile = profile
        allowed = self._health_keys()
        with self._lock:
            self._health = {
                k: v for k, v in self._health.items() if k.lower() in allowed
            }
        self._persist_profile()

    def _health_keys(self):
        """Cles de telemetrie de sante autorisees pour le profil actif.

        Un profil peut declarer health_keys (liste vide comprise pour un
        appareil sans donnees de sante PAC) ; sans declaration, le jeu
        legacy s'applique, ce qui preserve les installations existantes.
        """
        declared = None
        profile = getattr(self, "profile", None)
        if profile is not None:
            declared = getattr(profile, "health_keys", None)
        if declared is None:
            return {k.lower() for k in _HEALTH_KEYS}
        return {str(k).lower() for k in declared}

    def _persist_profile(self):
        """Ecrit le profil courant dans profile_file (atomique, ne casse jamais le runtime)."""
        if self.profile is None:
            atomic_write_json(self._profile_file, {"profile_id": None})
        else:
            atomic_write_json(self._profile_file, {"profile_id": self.profile.id})

    def start_purge_timer(self):
        """Demarre le timer de purge automatique (toutes les heures)."""
        self._purge_now()
        self._purge_timer = threading.Timer(3600.0, self._purge_loop)
        self._purge_timer.daemon = True
        self._purge_timer.start()

    def _purge_loop(self):
        self._purge_now()
        self._purge_timer = threading.Timer(3600.0, self._purge_loop)
        self._purge_timer.daemon = True
        self._purge_timer.start()

    def _purge_now(self):
        """Execute la purge de l'historique selon la config courante."""
        if self.history is None or self.config is None:
            return
        days = self.config.history_retention()
        self.history._days = days
        try:
            n = self.history.purge(days)
            if n > 0:
                _log.info("purge history: %d echantillons supprimes (retention %d jours)", n, days)
        except Exception as exc:
            _log.warning("purge history echouee: %s", exc)
        # Purge des messages bruts avec retention separee
        raw_days = self.config.raw_retention()
        self.history._raw_days = raw_days
        try:
            n = self.history.purge_raw(raw_days)
            if n > 0:
                _log.info("purge raw_messages: %d messages supprimes (retention %d jours)", n, raw_days)
        except Exception as exc:
            _log.warning("purge raw_messages echouee: %s", exc)

    def _persist_mode(self):
        """Ecrit le mode courant dans mode_file (atomique, ne casse jamais le runtime)."""
        atomic_write_json(self._mode_file, {"mode": self._mode})

    def _load_telemetry(self):
        """Recharge les dernieres telemetries capturees depuis telemetry_file."""
        data = read_json(self._telemetry_file)
        if isinstance(data, dict):
            # Extraire la section health AVANT le filtre pour eviter qu'elle
            # ne pollue self.telemetry (le filtre isinstance(v, dict) la laisserait passer).
            self._health = {k: v for k, v in (data.pop("health", {}) or {}).items() if not isinstance(v, (int, float)) or v > -40}
            self.telemetry = {k: v for k, v in data.items() if isinstance(v, dict)}

    def _save_telemetry(self):
        """Persiste les telemetries (a appeler sous self._lock)."""
        payload = dict(self.telemetry)
        if self._health:
            payload["health"] = self._health
        atomic_write_json(self._telemetry_file, payload)

    def store_telemetry(self, pid, data):
        """Mes des champs d'une telemetrie T.ONE dans state.telemetry[pid].

        Memorisera la derniere valeur connue (survit au prochain flux et au
        redemarrage) et horodate la mise a jour cote serveur (_upd_at, epoch UTC).
        """
        data = sanitize_telemetry(data, self.profile)
        with self._lock:
            current = dict(self.telemetry.get(pid, {}))
            # Log les changements de temperature/consigne
            temp_prefix = telemetry_field(self.profile, "zone_temp_prefix", "MT")
            setpoint_prefix = telemetry_field(self.profile, "zone_setpoint_prefix", "UsC")
            temp_keys = [k for k in data if k.startswith(temp_prefix) or k.startswith(setpoint_prefix)]
            if temp_keys:
                changes = {k: data[k] for k in temp_keys if str(data.get(k)) != str(current.get(k))}
                if changes:
                    _log.info("store_telemetry: pid=%s changements: %s", pid, changes)
            current.update(data)
            current["_pid"] = pid
            current["_upd_at"] = time.time()
            self.telemetry[pid] = current
            # Extraire les cles sante pour persistance separee
            for key in _HEALTH_KEYS:
                if key in data:
                    try:
                        f = float(data[key])
                        if key == "PreH":
                            f = f / 100.0
                        if f <= -40:
                            continue
                        self._health[key.lower()] = int(f) if f == int(f) else f
                    except (TypeError, ValueError):
                        pass
            self._maybe_save_telemetry()
            self._confirm_consignes_from(data)
        if self.history is not None:
            self.history.record_telemetry(data)

    def _maybe_save_telemetry(self):
        """Persiste telemetry.json au plus toutes les TELEMETRY_SAVE_INTERVAL s.

        A appeler sous self._lock. Le fichier ne sert que de cache pour survivre
        a un redemarrage ; la box renvoie ses valeurs en continu, perdre les
        dernieres secondes est sans consequence. persist_telemetry() force l'ecriture.
        """
        now = time.time()
        if now - self._last_telemetry_save >= self.TELEMETRY_SAVE_INTERVAL:
            self._save_telemetry()
            self._last_telemetry_save = now

    def persist_telemetry(self):
        """Ecrit telemetry.json immediatement (flush, ex. a l'arret du processus)."""
        with self._lock:
            self._save_telemetry()
            self._last_telemetry_save = time.time()

    def _load_consignes(self):
        """Recharge les consignes demandees depuis consigne_file."""
        data = read_json(self._consigne_file)
        if isinstance(data, dict):
            self._consignes = {k: v for k, v in data.items()
                               if isinstance(v, dict) and "requested" in v}

    def _save_consignes(self):
        """Persiste les consignes demandees (a appeler sous self._lock)."""
        atomic_write_json(self._consigne_file, self._consignes)

    def _load_energy(self):
        """Recharge les totaux d'energie depuis energy_file."""
        data = read_json(self._energy_file)
        if isinstance(data, dict):
            self._energy = {k: v for k, v in data.items() if isinstance(v, dict)}

    def _save_energy(self):
        """Persiste les totaux d'energie (a appeler sous self._lock)."""
        atomic_write_json(self._energy_file, self._energy)

    def seed_energy_floor(self, topic_key, value):
        """Memorise le plancher energetique issu d'un message MQTT retenu.

        Le broker conserve la derniere valeur publiee, c'est-à-dire exactement
        ce que HA a vu. Le plancher n'est pas persiste : il est relu du broker
        a chaque demarrage, ce qui reconstruit l'offset meme apres une
        reinstallation de l'add-on ou la perte du fichier de persistance.
        """
        try:
            value = float(value)
        except (TypeError, ValueError):
            return
        with self._lock:
            self._energy_floors[topic_key] = value

    def update_energy_total(self, topic_key, slots):
        """Total a vie d'une famille de compteurs Co* (fenetre glissante 12 mois).

        Les compteurs Co* forment une fenetre glissante : au changement de mois,
        le slot du mois entrant remplace celui sortant et la somme brute baisse.
        La valeur du mois sortant est capitalisee dans un offset persistant pour
        que le total reste monotone (state_class total_increasing) et survive aux
        redemarrages du conteneur.

        Un plancher issu des messages retenus du broker (seed_energy_floor) est
        applique en dernier recours pour compenser la perte de l'offset.

        Retourne le total a publier, ou None si une garde-monotone bloque.
        """
        with self._lock:
            entry = self._energy.get(topic_key)
            entry = entry if isinstance(entry, dict) else {}
            prev_slots = entry.get("slots")
            zero_streak = int(entry.get("zero_streak") or 0)
            reset_done = bool(entry.get("reset_done"))

            all_zero = all(abs(float(v)) < ENERGY_ZERO_EPS for v in slots)
            if all_zero:
                zero_streak = min(zero_streak + 1, ENERGY_RESET_STREAK)
            else:
                zero_streak = 0
                reset_done = False

            offset = float(entry.get("offset") or 0.0)
            last_total = entry.get("total")

            # Soupape de reset usine Aldes : les 12 compteurs a zero sur
            # plusieurs payloads consecutifs. Un rollover de mois ne vide qu'un
            # seul slot, donc ce signal est discriminant. Un episode de zeros
            # n'est traite qu'une fois : sinon une consommation saisonniere a
            # zero (climatisation en hiver) reloggait le reset a chaque payload.
            if all_zero and zero_streak >= ENERGY_RESET_STREAK and not reset_done:
                reset_done = True
                if offset > 0 or (last_total is not None and float(last_total) > 0):
                    _log.warning(
                        "energie: reset usine detecte sur %s (%d payloads a zero) "
                        "— offset et total reinitialises", topic_key, zero_streak)
                    offset = 0.0
                    last_total = None
            elif isinstance(prev_slots, list) and len(prev_slots) == len(slots):
                for prev, cur in zip(prev_slots, slots):
                    if cur < prev:
                        offset += prev

            total = offset + sum(slots)

            floor = self._energy_floors.get(topic_key)
            if floor is not None and total < floor:
                _log.info(
                    "energie: plancher broker %.0f applique sur %s (%.0f -> %.0f) "
                    "— offset reconstruit apres perte locale",
                    floor, topic_key, total, floor)
                offset += floor - total
                total = floor

            if last_total is not None and total < float(last_total):
                return None
            self._energy[topic_key] = {
                "slots": [float(v) for v in slots],
                "offset": offset,
                "total": total,
                "zero_streak": zero_streak,
                "reset_done": reset_done,
            }
            self._save_energy()
            return total

    def request_consigne(self, zone, value):
        """Enregistre une consigne demandee pour une zone (en attente box)."""
        with self._lock:
            prev = self._consignes.get(zone)
            entry = {"requested": float(value), "confirmed": False, "ts": iso(),
                     "attempts": 0}
            self._consignes[zone] = entry
            self._save_consignes()
        if prev is None or prev.get("requested") != entry["requested"]:
            self.events.publish({
                "kind": "consigne", "zone": zone,
                "requested": entry["requested"], "confirmed": False, "ts": entry["ts"],
            })

    def _confirm_consignes_from(self, data):
        """Confirme ou rejette les consignes en attente.

        A appeler sous self._lock : pour chaque zone dont une setpoint<n> est
        presente dans la trame, si elle correspond a une consigne demandee, on
        la marque confirmee (la box a bien applique la valeur) et on persiste.
        Si la valeur ne correspond pas, on incremente le compteur d'apres 2
        tentatives sans concordance, la consigne est supprimee (rejetee).
        """
        setpoint_prefix = telemetry_field(self.profile, "zone_setpoint_prefix", "UsC")
        confirmed = []
        rejected = []
        for zone, entry in list(self._consignes.items()):
            if entry.get("confirmed"):
                continue
            try:
                got = float(data.get("%s%s" % (setpoint_prefix, zone)))
            except (TypeError, ValueError):
                continue
            _log.debug("confirm_consigne: zone %s requested=%.1f got=%.1f (diff=%.2f) attempts=%d",
                       zone, entry["requested"], got, abs(got - entry["requested"]),
                       entry.get("attempts", 0))
            if abs(got - entry["requested"]) < 0.01:
                entry["confirmed"] = True
                entry["ts"] = iso()
                confirmed.append(zone)
                _log.info("confirm_consigne: zone %s CONFIRMEE -> %.1f", zone, got)
            else:
                attempts = entry.get("attempts", 0)
                if attempts >= 1:
                    _log.warning(
                        "reject_consigne: zone %s demandee=%.1f got=%.1f -> %d/%d tentatives, "
                        "suppression de la consigne en attente",
                        zone, entry["requested"], got, attempts + 1, 2,
                    )
                    del self._consignes[zone]
                    rejected.append({"zone": zone, "requested": entry["requested"], "ts": iso()})
                else:
                    entry["attempts"] = attempts + 1
                    entry["ts"] = iso()
                    _log.info(
                        "confirm_consigne: zone %s demandee=%.1f got=%.1f -> "
                        "tentative %d/2, en attente",
                        zone, entry["requested"], got, entry["attempts"],
                    )
        if not confirmed and not rejected:
            return
        self._save_consignes()
        for zone in confirmed:
            entry = self._consignes[zone]
            self.events.publish({
                "kind": "consigne", "zone": zone,
                "requested": entry["requested"], "confirmed": True,
                "attempts": entry.get("attempts", 0), "ts": entry["ts"],
            })
        for rej in rejected:
            self.events.publish({
                "kind": "consigne", "zone": rej["zone"],
                "requested": rej["requested"], "confirmed": False,
                "attempts": 2, "status": "rejected", "ts": rej["ts"],
            })

    def consignes_state(self):
        with self._lock:
            return {k: dict(v) for k, v in self._consignes.items()}

    def session_up(self, client_id):
        with self._lock:
            self._connected = True
            self._client_id = client_id
            self._topics = set()
            self._last_error = None
            self._box_since = time.time()
        _log.info("session box ouverte: %s", client_id)
        self.events.publish({
            "kind": "status", "connected": True, "client_id": client_id, "ts": iso(),
        })
        if self.history is not None:
            self.history.record_status("box", True)

    def session_down(self, reason=None):
        with self._lock:
            client_id = self._client_id
            self._connected = False
            self._client_id = None
            self._topics = set()
            self._box_since = None
        _log.info("session box fermee: %s (client_id=%s)", reason or "cause inconnue", client_id)
        self.events.publish({
            "kind": "status", "connected": False, "client_id": None,
            "reason": reason, "ts": iso(),
        })
        if self.history is not None:
            self.history.record_status("box", False)

    def cloud_up(self, azure_ip=None):
        """Connexion du leg bridge -> Azure IoT Hub etablie (mode proxy)."""
        with self._lock:
            self._cloud_since = time.time()
            if azure_ip:
                self._azure_ip = azure_ip
        self.events.publish({
            "kind": "status", "cloud_connected": True, "ts": iso(),
        })
        if self.history is not None:
            self.history.record_status("cloud", True)

    def cloud_down(self):
        with self._lock:
            self._cloud_since = None

    def set_azure_ip(self, ip):
        """Stocke l'IP Azure resolue (meme si la connexion echoue)."""
        with self._lock:
            self._azure_ip = ip
        self.events.publish({
            "kind": "status", "cloud_connected": False, "ts": iso(),
        })
        if self.history is not None:
            self.history.record_status("cloud", False)

    def set_error(self, message):
        with self._lock:
            self._last_error = message
        self.events.publish({
            "kind": "status", "last_error": message, "ts": iso(),
        })

    def add_topic(self, topic):
        with self._lock:
            self._topics.add(topic)
            topics = sorted(self._topics)
        self.events.publish({"kind": "status", "subscribed_topics": topics})

    # --- Configuration du mode "raw" (client MQTT natif vers un broker) ---
    def raw_config(self, fields=None):
        with self._lock:
            if fields is None:
                return dict(self._raw)
            update = {k: v for k, v in fields.items() if k in self._raw}
            self._raw.update(update)
            return dict(self._raw)

    def _extract_health(self):
        """Extrait les cles de sante depuis la telemetrie courante.

        Appeler sous self._lock. Renvoie un dict avec les valeurs ou None.
        Priorise self._health (persistance) puis fallback sur telemetry live.
        Seules les cles autorisees par le profil actif sont exposees : des
        valeurs PAC persistees ne doivent pas survivre a un changement de
        profil vers un appareil sans donnees de sante.
        Les valeurs sentinelles (<= -40) sont filtrees.
        """
        allowed = self._health_keys()
        # Priorite 1 : donnees persistees (disponibles au demarrage)
        if self._health:
            return {
                k: v
                for k, v in self._health.items()
                if k.lower() in allowed
                and (not isinstance(v, (int, float)) or v > -40)
            }
        # Priorite 2 : donnees live depuis la telemetrie (fallback)
        for data in self.telemetry.values():
            if not isinstance(data, dict):
                continue
            health = {}
            for key, dst in (
                ("PreH", "preh"),
                ("dHi", "dhi"),
                ("dLo", "dlo"),
                ("HPC", "hpc"),
                ("MfAc", "mfac"),
                ("MfEc", "mfec"),
                ("Defr", "defr"),
                ("UAM", "uam"),
                ("Text", "text_ext"),
                ("RVeI", "rvei"),
                ("TAin", "tain"),
                ("TAHU", "tahu"),
                ("TAHL", "tahl"),
                ("TEHG", "tehg"),
                ("TEHL", "tehl"),
                ("TEHU", "tehu"),
                ("TUeH", "tueh"),
                ("THGa", "thga"),
            ):
                if key.lower() not in allowed:
                    continue
                val = data.get(key)
                if val is not None:
                    try:
                        f = float(val)
                        if key == "PreH":
                            f = f / 100.0
                        if key == "RVeI":
                            f = f / 10.0
                        if f <= -40:
                            continue
                        health[dst] = int(f) if f == int(f) else f
                    except (TypeError, ValueError):
                        pass
            if health:
                return health
        return None

    def snapshot(self):
        with self._lock:
            snap = {
                "mode": self._mode,
                "connected": self._connected,
                "client_id": self._client_id,
                "topics": sorted(self._topics),
                "last_error": self._last_error,
                "raw": dict(self._raw),
                "mode_file": self._mode_file,
                "box_since": self._box_since,
                "cloud_since": self._cloud_since,
                "azure_ip": self._azure_ip,
                "consignes": {k: dict(v) for k, v in self._consignes.items()},
                "server_version": self.server_version,
                "ui_version": self.ui_version,
                "history_days": self.history.retention_days if self.history is not None else None,
                "health": self._extract_health(),
                "zone_names": {},
            }
            if self.config is not None:
                snap["zone_names"] = dict(self.config.get("zone_names") or {})
            if self.profile is not None:
                snap["profile"] = self.profile.to_dict()
            return snap
