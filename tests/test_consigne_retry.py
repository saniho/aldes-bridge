#!/usr/bin/env python3
"""Renvoi automatique d'une consigne non appliquee par la PAC (issue #104).

Un ecart entre la consigne demandee et la valeur UsC relevee dans la
telemetrie declenche le renvoi de la commande memorisee : au plus tot 60 s
apres le dernier envoi, au plus 2 renvois (3 envois au total), puis rejet
definitif. Le renvoi n'a lieu que si la session box est active et que le mode
n'a pas change depuis l'envoi initial.

Si la valeur relevee est une valeur inconnue de l'episode (ni la baseline
conue avant l'envoi, ni une valeur deja demandee), il s'agit d'une
modification externe (panneau mural) : la consigne est annulee sans renvoi
(status=superseded).
"""
import json
import time

from server.appstate import (
    AppState,
    CONSIGNE_MAX_RESENDS,
    CONSIGNE_RESEND_MIN_INTERVAL,
)
from server.events import EventBus
from server.ha.client import HADiscoveryClient

SEND = {
    "topic": "devices/ABC/messages/devicebound",
    "payload": json.dumps({"id": 1, "jsonrpc": "2.0", "method": "changeConsigneC0",
                           "params": ["17"]}),
    "qos": 1,
}


def _state(consigne_file=None):
    state = AppState("127.0.0.1", 8883, EventBus(), consigne_file=consigne_file)
    # Session box active par defaut : les scenarios de renvoi partent d'une
    # installation en fonctionnement (la fermeture est testee explicitement).
    state._connected = True
    return state


def _hook(state):
    """Branche un hook d'injection factice et renvoie la liste des envois."""
    calls = []
    state._ha_inject_hook = lambda topic, payload, qos: calls.append((topic, payload, qos))
    return calls


def _confirm(state, got):
    """Simule une trame telemetrie : ecoarts puis renvois hors verrou."""
    with state._lock:
        actions = state._confirm_consignes_from({"UsC0": got})
    state._resend_consignes(actions)
    return actions


def _age_last_send(state, zone, seconds):
    with state._lock:
        state._consignes[zone]["last_send"] = time.time() - seconds


def _events(state, status):
    return [e for e in state.events.snapshot()
            if e.get("kind") == "consigne" and e.get("status") == status]


# --- Declencheur : l'ecart est le seul moteur du renvoi ---


def test_ecart_immediat_ne_declenche_rien():
    state = _state()
    calls = _hook(state)
    state.request_consigne("0", 17.0, send=SEND)

    _confirm(state, 19.0)

    # Releve trop tot apres l'envoi : ni renvoi, ni tentative consommee.
    assert calls == []
    assert state._consignes["0"]["attempts"] == 0
    assert state._consignes["0"]["resends"] == 0


def test_ecart_eligible_renvoie_la_commande_a_l_identique():
    state = _state()
    calls = _hook(state)
    state.request_consigne("0", 17.0, send=SEND)
    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)

    _confirm(state, 19.0)

    # Rejeu strict des parametres memorises (topic, payload, qos).
    assert calls == [(SEND["topic"], SEND["payload"], SEND["qos"])]
    entry = state._consignes["0"]
    assert entry["resends"] == 1
    assert entry["attempts"] == 1
    assert entry["confirmed"] is False
    assert _events(state, "retry")[0]["resends"] == 1


def test_confirmation_normale_sans_renvoi():
    state = _state()
    calls = _hook(state)
    state.request_consigne("0", 17.0, send=SEND)

    _confirm(state, 17.0)

    assert calls == []
    assert state._consignes["0"]["confirmed"] is True


# --- Bornes : 2 renvois maximum, puis rejet definitif ---


def test_deux_renvois_puis_rejet_definitif():
    state = _state()
    calls = _hook(state)
    state.request_consigne("0", 17.0, send=SEND)

    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)
    _confirm(state, 19.0)
    # Ecart observe pendant la fenetre de garde apres le renvoi : sans effet.
    _confirm(state, 19.0)
    assert len(calls) == 1
    assert state._consignes["0"]["resends"] == 1
    assert state._consignes["0"]["attempts"] == 1

    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)
    _confirm(state, 19.0)
    assert len(calls) == 2
    assert state._consignes["0"]["resends"] == CONSIGNE_MAX_RESENDS

    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)
    _confirm(state, 19.0)

    # 3 envois ecoules sans application : rejet, aucun quatrieme envoi.
    assert "0" not in state._consignes
    assert len(calls) == 2
    rejected = _events(state, "rejected")
    assert rejected and rejected[-1]["zone"] == "0"
    assert rejected[-1]["resends"] == CONSIGNE_MAX_RESENDS
    assert len(_events(state, "retry")) == 2


# --- Conditions : session active et mode inchange ---


def test_renvoi_bloque_si_mode_change():
    state = _state()
    calls = _hook(state)
    state.request_consigne("0", 17.0, send=SEND)
    with state._lock:
        state._mode = "bridge"
    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)

    _confirm(state, 19.0)
    assert calls == []
    assert state._consignes["0"]["attempts"] == 1

    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)
    _confirm(state, 19.0)
    # Deux ecoarts sans renvoi possible : rejet comme par le passe.
    assert "0" not in state._consignes
    assert calls == []


def test_renvoi_bloque_si_session_box_fermee():
    state = _state()
    calls = _hook(state)
    state.request_consigne("0", 17.0, send=SEND)
    state._connected = False
    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)

    _confirm(state, 19.0)
    assert calls == []
    assert state._consignes["0"]["attempts"] == 1

    _confirm(state, 19.0)
    assert "0" not in state._consignes
    assert calls == []


def test_consigne_sans_envoi_memoise_rejette_apres_deux_ecarts():
    # Enregistrement seul (API /api/consigne sans parametres d'envoi) :
    # aucun renvoi possible, deux ecoarts rejettent comme avant (issue #104).
    state = _state()
    calls = _hook(state)
    state.request_consigne("0", 17.0)
    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)

    _confirm(state, 19.0)
    assert calls == []
    assert state._consignes["0"]["attempts"] == 1

    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)
    _confirm(state, 19.0)
    assert "0" not in state._consignes
    assert calls == []


# --- Persistance ---


def test_consigne_memoisee_survit_au_redemarrage(tmp_path):
    path = str(tmp_path / "consigne.json")
    state = _state(consigne_file=path)
    state.request_consigne("0", 17.0, send=SEND)

    reloaded = _state(consigne_file=path)
    entry = reloaded._consignes["0"]
    assert entry["requested"] == 17.0
    assert entry["send"] == SEND
    assert entry["resends"] == 0
    assert entry["last_send"] > 0


# --- Modification externe : annulation sans renvoi (issue #104) ---


def _seed_setpoint(state, zone, value):
    """Simule une telemetrie connue pour la zone (baseline)."""
    with state._lock:
        state.telemetry["pid-test"] = {
            "UsC%s" % zone: value, "_upd_at": time.time(),
        }


def test_baseline_lue_dans_la_telemetrie():
    state = _state()
    _seed_setpoint(state, "0", 20.0)

    state.request_consigne("0", 17.0, send=SEND)

    entry = state._consignes["0"]
    assert entry["baseline"] == 20.0
    assert entry["prev"] == []


def test_modification_externe_annule_sans_renvoi():
    # Panneau mural mis a 25 C alors que 17 C est en attente : la valeur
    # relevee est inconnue de l'episode, la consigne est annulee.
    state = _state()
    calls = _hook(state)
    _seed_setpoint(state, "0", 20.0)
    state.request_consigne("0", 17.0, send=SEND)
    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)

    _confirm(state, 25.0)

    # Ni renvoi, ni tentative consommee : la decision revient au panneau.
    assert calls == []
    assert "0" not in state._consignes
    sup = _events(state, "superseded")
    assert sup and sup[-1]["zone"] == "0"
    assert sup[-1]["requested"] == 17.0
    assert _events(state, "retry") == []
    assert _events(state, "rejected") == []


def test_modification_externe_annule_immediatement():
    # L'annulation n'est pas soumise a la garde de 60 s : elle ne coute rien.
    state = _state()
    calls = _hook(state)
    _seed_setpoint(state, "0", 20.0)
    state.request_consigne("0", 17.0, send=SEND)

    _confirm(state, 25.0)

    assert calls == []
    assert "0" not in state._consignes
    assert _events(state, "superseded")


def test_ecart_sur_baseline_renvoie_la_commande():
    # La PAC reste a sa valeur d'avant l'envoi : echec d'application classique.
    state = _state()
    calls = _hook(state)
    _seed_setpoint(state, "0", 20.0)
    state.request_consigne("0", 17.0, send=SEND)
    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)

    _confirm(state, 20.0)

    assert calls == [(SEND["topic"], SEND["payload"], SEND["qos"])]
    assert state._consignes["0"]["resends"] == 1
    assert _events(state, "superseded") == []


def test_double_pressage_renvoie_pour_valeur_demandee_precedente():
    # 19 -> 18 -> 17 depuis le panneau, la PAC reste a 18 : la valeur 18 a
    # deja ete demandee dans l'episode, ce n'est pas un changement externe.
    state = _state()
    calls = _hook(state)
    _seed_setpoint(state, "0", 19.0)
    state.request_consigne("0", 18.0, send=SEND)
    state.request_consigne("0", 17.0, send=SEND)
    entry = state._consignes["0"]
    assert entry["baseline"] == 19.0
    assert entry["prev"] == [18.0]
    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)

    _confirm(state, 18.0)

    assert calls == [(SEND["topic"], SEND["payload"], SEND["qos"])]
    assert state._consignes["0"]["resends"] == 1
    assert _events(state, "superseded") == []


def test_modification_externe_annule_une_consigne_sans_envoi():
    # Enregistrement seul (API sans envoi memorise) : la valeur externe
    # annule la consigne au lieu de la rejeter apres deux ecoarts.
    state = _state()
    calls = _hook(state)
    _seed_setpoint(state, "0", 20.0)
    state.request_consigne("0", 17.0)

    _confirm(state, 25.0)

    assert calls == []
    assert "0" not in state._consignes
    assert _events(state, "superseded")
    assert _events(state, "rejected") == []


def test_sans_baseline_ecart_comportement_hist():
    # Jamais de telemetrie connue : aucun verdict externe possible, la
    # logique historique (tentatives puis rejet) s'applique.
    state = _state()
    calls = _hook(state)
    state.request_consigne("0", 17.0, send=SEND)
    _age_last_send(state, "0", CONSIGNE_RESEND_MIN_INTERVAL + 1)

    _confirm(state, 25.0)

    assert calls == [(SEND["topic"], SEND["payload"], SEND["qos"])]
    assert _events(state, "superseded") == []


def test_episode_reapres_confirmation_reinitialise_la_baseline():
    # Apres confirmation, une nouvelle demande repart d'une baseline fraiche.
    state = _state()
    _seed_setpoint(state, "0", 20.0)
    state.request_consigne("0", 17.0, send=SEND)
    _confirm(state, 17.0)
    assert state._consignes["0"]["confirmed"] is True

    _seed_setpoint(state, "0", 17.0)
    state.request_consigne("0", 22.0, send=SEND)
    entry = state._consignes["0"]
    assert entry["baseline"] == 17.0
    assert entry["prev"] == []


# --- Cote HA : memorisation de l'envoi reel ---


def test_handle_consigne_command_memorise_l_envoi():
    state = _state()
    calls = _hook(state)
    client = HADiscoveryClient(state, dry_run=False)

    client._handle_consigne_command("17", zone=0)

    assert calls and calls[0][0] == "devices/aldes_bridge/messages/devicebound"
    entry = state._consignes["0"]
    assert entry["requested"] == 17.0
    assert entry["send"] == {"topic": calls[0][0], "payload": calls[0][1], "qos": 1}
    assert json.loads(entry["send"]["payload"])["method"] == "changeConsigneC0"


def test_handle_consigne_command_dry_run_sans_envoi_memoise():
    state = _state()
    calls = _hook(state)
    client = HADiscoveryClient(state, dry_run=True)

    client._handle_consigne_command("17", zone=0)

    # Dry-run : rien n'est transmis, donc rien a renvoyer.
    assert calls == []
    assert "send" not in state._consignes["0"]
