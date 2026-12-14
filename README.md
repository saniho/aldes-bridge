# Aldes Bridge

![CI](https://github.com/saniho/aldes-bridge/actions/workflows/ci.yml/badge.svg)
![Coverage](docs/coverage.svg)

> ⚠️ **Avis de non-responsabilité** : ce projet est un projet **indépendant** et **sans aucun lien**
> avec Aldes. Il n'est ni approuvé, ni sponsorisé, ni affilié à Aldes ou à ses filiales.
> Il est fourni « en l'état » et **utilisé à vos propres risques** : aucun support, aucune garantie.
> L'usage de ce pont peut perturber le fonctionnement normal de votre équipement Aldes
> (et potentiellement le cloud Aldes) — assurez-vous de comprendre les risques avant de l'utiliser.

Pont MQTT over TLS pour intercepter, analyser **et commander** une box **Aldes Connect**
(qui remonte vers Azure IoT Hub), avec une Web UI React et **auto-discovery Home Assistant**.

Deux modes (bascule possible à chaud depuis la Web UI, appliquée à la prochaine connexion de la box) :

- **proxy** — transparent : le pont relaie réellement la box vers `aldesiotsuite.azure-devices.net`,
  tout en affichant/sniffant chaque trame, et permet d'injecter des commandes vers la box (QoS0).
- **bridge** — faux broker : la box se connecte au pont qui joue le rôle d'Azure ; messages observés,
  commandes injectées en QoS1 ; *aucune* communication avec le vrai cloud.

Un unique listener TLS sur le port 8883 sert les modes proxy/bridge ; le choix du mode est dans `AppState`

### Schéma — Principe du bridge et du proxy

```
┌──────────────┐            MQTT/TLS :8883            ┌────────────────────────────────┐
│   Box Aldes   │ <──────── CONNECT ─────────＋───────>> │         Machine (le pont)        │
│    T.One      │        (SNI/CN:            │            │                                │
└──────────────┘   aldesiotsuite.azure-...) │            │   listener TLS unique :8883    │
                                            │            │   (server/tls.py, ctx permissif)│
                                            │            └───────────────┬────────────────┘
                                            │                            │  dispatche selon
                                            │                            │  AppState.mode
                                            │                            │
                        ┌───────────────────┴────────────────────┐        │
                        ▼                                       ▼        │
          ┌──────────────────────────┐             ┌────────────────────────────┐
          │   MODE bridge            │             │   MODE proxy               │
          │   (faux broker)         │             │   (transparent / MITM)     │
          │   server/bridge.py       │             │   server/proxy.py           │
          │                          │             │                            │
          │   La box croit parler à  │             │   Le pont relaie réellement │
          │   Azure, mais rien ne    │             │   vers le vrai cloud :      │
          │   sort vers le cloud.    │             │                            │
          │   · télémetries captées  │             │   ┌────────────────────┐    │
          │     et ré-exposées (rejeu│             │   │  Azure IoT Hub     │    │
          │     API Aldes)           │             │   │ aldesiotsuite.     │    │
          │   · commandes injectées  │             │   │ azure-devices.net  │    │
          │     vers la box (QoS1)   │             │   └────────┬───────────┘    │
          └──────────────────────────┘             │    relais │ (QoS0 / snif)   │
                                                    └──────────┴─────────────────┘

   Boucle DNS (maskdns) : la box résout
   aldesiotsuite.azure-devices.net ─────► IP de la machine
   (sans elle, la box irait réellement sur Azure)

   Légende :
     ─────►  flux MQTT (télémetries boxward / commandes devicebound)
     ·····   chemin que prendraient les trames sans le maskdns (cloud réel)
   WebUI / API HTTP :8080 : /api/* + SSE + rejeu API Aldes (intégration HA saniho-ha)
```

> 📐 **Version Mermaid** (rendue nativement par GitHub) : [docs/flux-modes.md](docs/flux-modes.md) —
> les flux des modes (proxy, bridge) en diagrammes interactifs.

Les modes partagent le même listener TLS et la même WebUI ; seule la destination
**des trames** change (faux broker local vs relais vers Azure), d'où la bascule à chaud.

## Stack

- **Backend** : Python 3.11, FastAPI + uvicorn (API HTTP + SSE), aucune lib MQTT externe (codec maison dans `server/mqtt.py`).
- **Frontend** : React 18 + Vite + TypeScript (`web/`), construit puis servi statique par FastAPI.
- **Docker** : multi-stage (build node → runtime python), réseau host.

## Réseau (Home Assistant OS)

Le bridge peut tourner en tant qu'**add-on HAOS** avec `host_network: true` (réseau partagé avec l'hôte).
Dans cette configuration, la configuration réseau est entièrement gérée automatiquement.

### Topologie

```
                                    HAOS (192.168.1.167)
                                   ┌──────────────────────────────┐
                                   │                              │
Box Aldes (192.168.1.28)           │   iptables PREROUTING        │
  │                                │   8883 → 18883               │
  │ MQTT/TLS :8883                 │                              │
  ├───────────────────────────────>│   Bridge (listen :18883)     │
  │                                │     │                        │
  │                                │     ├─ mode bridge : MQTT OK │
  │                                │     └─ mode proxy  : MITM    │
  │                                │         └─> Azure IoT Hub    │
  │                                │           (DoH :443 → DNS)   │
  │                                │                              │
  │ WebUI                          │   FastAPI (:8080)            │
  └───────────────────────────────>│   + SPA React                │
                                   └──────────────────────────────┘
```

### Ports

| Port | Protocole | Description |
|------|-----------|-------------|
| 8883 | TCP (entry) | Port MQTT/TLS de la box Aldes (redirigé vers 18883) |
| 18883 | TCP (interne) | Port MQTT/TLS du bridge (listener TLS) |
| 8080 | TCP | WebUI + API HTTP (accessible depuis HA) |

### iptables (automatique)

Le script `run.sh` gère automatiquement les règles NAT :

- **PREROUTING** : redirige le trafic ENTRANT vers le port 8883 vers le port 18883
  - Si `box_ip` configuré : uniquement le trafic depuis la box
  - Sinon : tout le trafic vers 8883
- **OUTPUT** : supprimé (plus de règle OUTPUT pour éviter la boucle bridge→Azure)

> ⚠️ Les règles iptables sont nettoyées et recréées à chaque démarrage de l'add-on
> pour éviter l'accumulation de règles obsolètes.

### Résolution DNS (DoH)

En mode **proxy**, le bridge doit résoudre `aldesiotsuite.azure-devices.net` pour se
connecter au vrai cloud Azure. Le problème : **HAOS intercepte tout le trafic DNS (port 53)**
et le redirige vers son dnsmasq local, qui résout le nom vers l'IP du bridge (boucle).

La solution : **DNS over HTTPS (DoH)** via Cloudflare (`cloudflare-dns.com`), qui utilise le
port 443 (HTTPS) au lieu du port 53, contournant ainsi complètement l'interception DNS.

Priorité de résolution :
1. **DoH** (HTTPS :443) — contourne dnsmasq
2. **UDP direct** (1.1.1.1:53) — peut être intercepté
3. **System DNS** (dnsmasq local) — dernier recours

L'IP résolue est affichée dans le diagramme de la WebUI sous le nœud ☁️ Azure.

### Add-on HAOS

L'add-on est disponible dans le dépôt `aldes-haos-addons`.

**Configuration** (`config.yaml`) :

| Option | Défaut | Description |
|--------|--------|-------------|
| `mode` | `bridge` | Mode initial (proxy/bridge) |
| `mqtt_port` | `18883` | Port interne du listener MQTT/TLS |
| `box_ip` | (vide) | IP de la box Aldes (filtre les règles iptables) |
| `ha_zone_sensors` | `false` | Expose les températures de zones (MT0-MT9) en tant que sensors HA |

**Données persistantes** (`/config/aldes/`) :

| Fichier | Contenu |
|---------|---------|
| `config.json` | Paramètres (rétention historique, logs) |
| `telemetry.json` | Dernières télémetries captées |
| `history.db` | Historique SQLite |
| `profile.json` | Profil device sélectionné |
| `consigne.json` | Consignes thermostats |

**Déploiement** :

```bash
# Depuis le dépôt aldes-haos-addons
# Ajouter le dépôt dans HA → Settings → Add-ons → Store repos
# Ou cloner et copier dans /addon_configs/
```

Le Dockerfile effectue un build multi-stage :
1. Clone le repo `aldes-bridge` (branche `main`)
2. Build le frontend React
3. Installe les dépendances Python
4. Copie le code serveur + frontend construit

La variable `CACHEBUST` dans le Dockerfile force le rebuild du code source à chaque version.

## Structure

```
server/
  main.py        # point d'entrée CLI (python3 -m server.main)
  engine.py      # listener TLS unique + dispatch par AppState.mode
  appstate.py    # mode, connexion, historique de trames, snapshots SSE
  bridge.py      # faux broker + injection (QoS1)
  proxy.py       # MITM vers Azure réel + injection boxward (QoS0)
  tls.py         # certificats auto-signés per-connexion, ctx permissif
  mqtt.py        # codec MQTT 3.1.1 (CONNECT/PUBLISH/SUBSCRIBE/...)
  events.py      # EventBus ring + export SSE
  api.py         # FastAPI : /api/* + SPA fallback + /api/diagnostic
  device_profile.py  # chargeur de profils YAML (DeviceProfile, load_profile)
  aldes.py       # mapping telemetrie → indicateurs Aldes
profiles/        # profils device (YAML)
  tone-aquaair.yaml  # profil TONE AquaAIR (PAC air-air)
  inspirair-home-s.yaml  # profil InspirAIR Home S (VMC double flux)
web/             # frontend React/Vite
tests/           # tests pytest
Dockerfile
docker-compose.yml
```

## Diagnostic (check-up systeme)

Le panneau **Diagnostic** (menu 🩺 dans le hamburger) effectue un check-up complet du systeme :

| Check | Description |
|-------|-------------|
| DNS DoH (Cloudflare) | Resolution `aldesiotsuite.azure-devices.net` via HTTPS (contourne dnsmasq) |
| DNS systeme (dnsmasq) | Resolution locale — alerte si résolu vers le bridge (boucle) |
| IP Azure résolue | Dernière IP connue |
| TCP Azure | Connectivité vers `azure_ip:8883` |
| Listener MQTT | Port 18883 en écoute |
| iptables PREROUTING | Présence des règles REDIRECT 8883 |
| Box Aldes | État connexion MQTT de la box |
| Azure Cloud | État connexion cloud (mode proxy) |
| Mode actif | proxy ou bridge |
| Version | Backend + UI |

Les 3 indicateurs clés (Box Aldes, Azure Cloud, Mode) sont affichés en haut du panneau avec des pastilles verte/rouge.

**API** : `GET /api/diagnostic` retourne le résultat JSON de tous les checks.

## Santé (diagnostic compresseur)

Le panneau **Santé** (onglet 🩺 santé dans la barre principale) affiche l'état technique
de la PAC en temps réel, basé sur les clés santé de la télémétrie Aldes.

| Section | Champs | Description |
|---------|--------|-------------|
| État compresseur | MfAc, MfEc | Marche/arrêt compresseur, mode eau (arrêt/marche/boost) |
| Pressions circuit | PreH, dHi, dLo | Pression haute (bar), delta haut/bas |
| Environnement | Text, RVeI | Température extérieure (°C), vitesse ventilateur (tr/min) |
| Températures avancées | TAin, TAHU, TAHL, TEHG, TEHL, TEHU, TUeH, THGa | Air entrée, échangeur (bas/haut/gaz/liquide/haut), unité extérieure, gaine air |
| Alertes | HPC, Defr | Haute pression compresseur, état du dégivrage |

`Defr` est affiché comme un état de dégivrage : `Inactif`, `Actif` ou `Inconnu`. Une valeur active ne déclenche pas une alerte du dashboard.

Les valeurs sentinelles (≤ -40 °C) des capteurs non connectés sont automatiquement filtrées.

**API** : `GET /api/config` retourne `health` dans le snapshot avec les clés santé.

### Disponibilité dans Home Assistant

`aldes/state/available` reflète le **bridge**, pas la session de la box : il reste
`online` tant que le bridge et sa connexion au broker fonctionnent. Le LWT publie
`offline` si le bridge tombe. Une reconnexion de la PAC ne rend donc plus les
entités `unavailable`.

Le lien avec la box est exposé séparément par
`binary_sensor.aldes_box_connected` (`aldes/health/box_connected`) : il passe à
`off` après 3 minutes sans session box, et revient à `on` dès la reconnexion.
`aldes/health/status` passe `degraded` en même temps. Les logs du bridge
indiquent la cause de chaque fermeture de session.

## Températures de zones (sensors HA)

Lorsque l'option `ha_zone_sensors` est activée (via le panneau Configuration ou `config.yaml`),
le bridge expose les températures de chaque zone active (MT0-MT9) en tant que **sensors HA**
via MQTT auto-discovery.

| Sensor | Unité | Description |
|--------|-------|-------------|
| `sensor.aldes_t_one_zone_N_temperature` | °C | Température de la zone N |

Seules les zones actives (température ET consigne présentes dans la télémétrie) sont exposées.
Les zones avec `MT=0` et `UsC=0` sont automatiquement exclues pour éviter les entités fantômes.

Les sensors sont rattachés au device "Aldes Bridge" dans HA et mis à jour à chaque télémétrie.

## Anti-légionelles (HA et WebUI)

La valeur de télémétrie `AntiL` encode **l'état et le jour** du traitement :
`0` (ou vide) = protection inactive, `1..7` = protection active avec le
traitement programmé du lundi (`1`) au dimanche (`7`).

Une trame qui ne contient pas `AntiL` n'est pas interprétée comme une
désactivation : le bridge conserve le dernier état connu et ne publie rien. Les
trames courantes ne transportent que les champs modifiés, sans cette règle le
`switch` HA clignoterait à chaque message partiel.

| Entité / topic | Sens | Payload |
|---|---|---|
| `switch.pac_aldes_protection_anti_legionelles` | HA → bridge | `on` / `off` sur `aldes/set/antil` |
| `select.pac_aldes_jour_traitement_anti_legionelles` | HA → bridge | `Lundi`…`Dimanche` sur `aldes/set/antil_day` |
| `aldes/state/antil` | bridge → HA | `on` / `off` (dérivé) |
| `aldes/state/antil_day` | bridge → HA | jour courant (dérivé) |
| `aldes/state/sensor/AntiL` | bridge → HA | valeur brute `0..7` |

Les deux commandes sont envoyées à la box avec la méthode `antilegio` et une valeur
en chaîne (`"0"` ou `"1".."7"`). Un `OFF` mémorise le dernier jour actif ; le `ON`
suivant le restaure (lundi par défaut). Comme l'état et le jour sont la même donnée
côté box, **choisir un jour active la protection**. Le `binary_sensor` de lecture
existant est conservé et repointé sur `aldes/state/antil`.

La WebUI expose les mêmes réglages dans le panneau « infos aldes » : statut
actif/inactif, bouton d'activation et sélection du jour.

## Démarrage

### Docker (déploiement)

```bash
docker compose up -d --build
```

- MQTT/TLS : `0.0.0.0:8883` (la box s'y connecte)
- WebUI/API : `0.0.0.0:8080`

Variables d'environnement (`docker-compose.yml`) :

| Variable | Défaut | Description |
|---|---|---|
| `ALDES_MODE` | `bridge` | Mode initial (proxy/bridge) |
| `ALDES_HISTORY_DAYS` | `90` | Rétention SQLite (jours) |
| `ALDES_PROFILE` | `tone-aquaair` | Profil device à charger |

### Kubernetes / K3s

Le bridge et sa redirection DNS peuvent être déployés directement dans un
cluster Kubernetes, sans machine virtuelle dédiée. Voir le
[guide de déploiement Kubernetes](docs/kubernetes.md).

### Sans Docker (dev)

```bash
pip install -r requirements.txt
cd web && npm install && npm run build && cd ..
python3 -m server.main --web-dir ./web/dist
```

### Développement frontend (proxy vers l'API)

```bash
python3 -m server.main --web-port 8080 --mqtt-port 8883 &
cd web && npm run dev   # http://localhost:5173, /api proxy → 8080
```

## Installation complète sur une nouvelle machine (maskdns + Docker)

Cette rubrique détaille les étapes pour installer le pont de zéro sur une machine
(le « serveur ») qui remplacera le cloud Aldes pour la box dans le réseau local.
Elle suppose une machine Ubuntu/Debian sur un réseau avec une box internet type Freebox.

Le principe en deux temps :

1. **Le pont** : conteneur Docker qui écoute le MQTT/TLS (`:8883`) et sert la WebUI/API (`:8080`).
2. **Le maskdns** : dnsmasq local qui fait pointer `aldesiotsuite.azure-devices.net` vers la
   machine, pour que la box Aldes (qui résout ce nom à chaque connexion) atterrisse sur le pont
   et non sur le vrai cloud Azure.

> ⚠️ **Indispensable** : la box Aldes se connecte à l'heure actuelle réellement au cloud Azure.
> Tant que le maskdns n'est **pas** en place, la box continue de fonctionner normalement via le
> cloud ; dès qu'il est en place, elle passera par le pont. Les deux ne coexistent pas — le pont
> en mode `proxy` peut néanmoins relayer la box vers le vrai cloud (cf. « Modes » en tête de fichier).

### Étape 0 — Prérequis

```bash
sudo apt update && sudo apt install -y docker.io docker-compose-v2 dnsmasq dnsutils git
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"   # re-login pour que ça prenne effet
```

Adapter les adresses IP de la machine : remplacer chaque occurrence de `192.168.1.90` (et
éventuellement le `server=192.168.1.254`) par l'adresse de la nouvelle machine et de la box internet.

### Étape 1 — Récupérer le code

```bash
git clone https://github.com/saniho/aldes-bridge.git /opt/aldes-bridge
cd /opt/aldes-bridge
```

### Étape 2 — Configurer le maskdns (dnsmasq)

Le script `setup-dns.sh` installe et configure dnsmasq pour rediriger
`aldesiotsuite.azure-devices.net` vers la machine, puis relayer le reste du DNS vers la box internet :

```bash
sudo bash setup-dns.sh
```

Ce script :

- installe `dnsmasq` (si absent) ;
- écrit `/etc/dnsmasq.d/aldes.conf` : `address=/aldesiotsuite.azure-devices.net/<IP_machine>`
  + `server=<IP_box_internet>` (reste du DNS relayé) + `listen-address=<IP_machine>` ;
- désactive la config dnsmasq par défaut et (re)démarre le service ;
- vérifie avec `dig @127.0.0.1 aldesiotsuite.azure-devices.net +short` (doit renvoyer l'IP de la machine).

> ⚠️ **Configurer le DNS du réseau** : dnsmasq ne sert à rien si les machines du réseau
> ne passent pas par lui. Dans l'interface de la Freebox
> (`http://mafreebox.freebox.fr` → Mode avancé → Réseau local → DHCP), régler le **DNS 1**
> sur l'IP de la machine. La box Aldes (et toute autre machine du réseau) résoudra alors
> `aldesiotsuite.azure-devices.net` via le pont.

### Étape 3 — Lancer le conteneur

```bash
cd /opt/aldes-bridge
sudo docker compose up -d --build
```

Vérifier que le conteneur tourne :

```bash
sudo docker ps --filter name=aldes-bridge
```

- MQTT/TLS : `0.0.0.0:8883` (c'est ce que la box joint via le maskdns)
- WebUI/API : `http://<IP_machine>:8080`

### Étape 4 — Tester que tout est en place

```bash
# 1) DNS : la machine (via dnsmasq) doit renvoyer sa propre IP
dig @127.0.0.1 aldesiotsuite.azure-devices.net +short

# 2) Le pont répond
curl -s http://<IP_machine>:8080/api/config
#   -> {"mode":"proxy","connected":false, ...}

# 3) (optionnel) depuis la box réseau locale, idem : résolution + port 8080 joignable
```

Une fois la box reconnectée (elle se réabonne périodiquement à
`aldesiotsuite.azure-devices.net`), elle apparaît `connected: true` dans `/api/config`
et les trames MQTT s'affichent dans la WebUI (onglet « flux »).

> ⏳ **Patienter après (re)démarrage** : la box ne publie pas sa télémetrie dès sa
> connexion. Elle l'envoie **par rafales**, espacées de plusieurs minutes à quelques
> dizaines de minutes (d'abord les températures `MT*`/`UsC*`, puis les programmes).
> Au démarrage du pont ou du conteneur, il faut donc **attendre la première rafale**
> avant de voir des températures : `connected: true` ne signifie pas des données
> fraîches. L'onglet « températures » l'indique via le badge de fraîcheur
> (`à jour` / `sans données depuis X` / `figée depuis X`, basé sur `updatedAt`).

### Mise à jour

La mise à jour se fait via la **mise à jour de l'addon** dans Home Assistant.

```bash
# Alternative : rebuild Docker manuellement
cd /opt/aldes-bridge
git pull
sudo docker compose up -d --build
```

## API

| Méthode | Chemin | Description |
|---|---|---|
| GET | `/api/config` | mode actuel |
| GET | `/api/state` | config + derniers messages (snapshot) |
| GET | `/api/events` | flux SSE (snapshot initial puis messages/status temps réel) |
| POST | `/api/mode` | `{"mode":"proxy"\|"bridge"\|"listen"\|"raw"}` — effet à la prochaine connexion |
| POST | `/api/send` | `{"topic","payload","qos"}` — injecte une commande vers la box |
| POST | `/api/disconnect` | force la session (pour appliquer le mode tout de suite) |
| POST | `/api/clear` | vide l'historique affiché |
| GET | `/api/profiles` | liste des profils disponibles (id, name, type, file) |
| GET | `/api/profile` | profil actuellement chargé |
| PUT | `/api/profile` | `{"profile_id":"tone-aquaair"}` — change le profil à la volée |
| GET | `/api/settings` | paramètres (rétention historique, taille max logs) |
| PUT | `/api/settings` | `{"history_retention_days":30, "log_retention_max_bytes":...}` — met à jour |
| PUT | `/api/zones/{zone}/name` | `{"name":"Salon"}` — nom local de la zone (0..9, vide = « Zone N ») |
| GET | `/` | SPA (frontend construit) |

La WebUI a trois onglets : **📊 vue d'ensemble** (dashboard synthèse), **🌊 flux** (trames MQTT en temps réel / historique) et **🌡 températures**
(vue des produits Aldes : temp. principale, ECS, modes air/ECS, table des thermostats réel/consigne,
alimentée par `/aldesoc/v5/users/me/products`, refresh 5 s).

### Dashboard (vue d'ensemble)

Le panneau **Dashboard** affiche les informations essentielles de la PAC en un seul écran :

| Section | Contenu |
|---------|---------|
| Header | Nom + badge connexion (Connectée / Hors ligne) |
| Alertes | Bannière orange uniquement si haute pression compresseur (HPC) |
| État | Compresseur (marche/arrêt) — indicateur visuel non cliquable |
| Extérieur | Température + humidité extérieure (2 colonnes) |
| Zones | Grille 3 colonnes des zones climatisées + moyenne automatique |
| Eau chaude | Barre de progression NED (%) + modes ventilation/ECS |
| Consignes | Consignes en attente de confirmation (zone, valeur, statut) |
| Dernière MAJ | Horodatage de la dernière trame reçue |
| Système | Infos collapsibles : durée box/Azure, mode, version |

Données mises à jour via polling SSE existant. Mode sombre/clair supporté.

### Renommer une zone

Un crayon sur chaque zone active permet de la renommer directement dans la
WebUI : cartes « Zones climatisées » du dashboard et tableau « Thermostats » de
l'onglet « infos aldes ». Le nom est enregistré localement dans
`logs/config.json` (`zone_names`) ; il ne modifie ni la box, ni le cloud Aldes,
ni les topics MQTT, la discovery HA ou les entités existantes.

- 40 caractères maximum ; un nom vide rétablit le libellé « Zone N ».
- `Entrée` ou ✓ valide, `Échap` ou ✕ annule.
- Seules les zones actives (présentes dans la télémétrie) sont renommables.

### Rejeu de l'API Aldes (pour l'intégration Home Assistant « saniho-ha »)

Le pont réexpose les télémetries T.ONE captées sur le MQTT sous un format identique à
`aldesiotsuite-aldeswebapi.azurewebsites.net`, pour que `custom_components/aldes` puisse être
redirigé vers le pont (ex. `API_URL_BASE = "http://<pont>:8080"` dans `api.py` de l'intégration) :

| Méthode | Chemin | Description |
|---|---|---|
| POST | `/oauth2/token` | `grant_type=password` — tout identifiant/mot de passe non vide → `access_token` (Bearer) |
| GET | `/aldesoc/v5/users/me/products` | liste des produits déduits des télémetries captées |
| PATCH | `/aldesoc/v5/users/me/products/{modem}/updateThermostats` | consigne thermostat (journalisée, non renvoyée à la box) |
| POST | `/aldesoc/v5/users/me/products/{modem}/commands` | commande (journalisée, non renvoyée à la box) |

### Profils device

Le pont supporte plusieurs types d'appareils Aldes via un système de **profils YAML**.
Un profil décrit les modes, commandes et le mapping telemetrie d'un appareil spécifique.

**Profils disponibles** (dossier `profiles/`) :

| ID | Appareil | Type | Description |
|---|---|---|---|
| `tone-aquaair` | TONE AquaAIR | PAC air-air | Profil par défaut, 9 modes air, 3 modes eau, 8 commandes |
| `inspirair-home-s` | InspirAIR Home S | VMC double flux | 5 modes (select HA), capteurs ventilation + diagnostics bruts |

**API profils** :

| Méthode | Chemin | Description |
|---|---|---|
| GET | `/api/profiles` | liste des profils disponibles (id, name, type, file) |
| GET | `/api/profile` | profil actuellement chargé |
| PUT | `/api/profile` | `{"profile_id":"tone-aquaair"}` — change le profil à la volée |

**Sélecteur UI** : un dropdown « Appareil » dans l'en-tête permet de changer de profil
sans redémarrer le conteneur. Le profil sélectionné influence les modes affichés,
les commandes disponibles et les labels dans la WebUI.

**Format d'un profil YAML** (`profiles/mon-appareil.yaml`) :

```yaml
id: mon-appareil
name: "Mon Appareil"
description: "Description courte"
type: pac  # pac, vmc, etc.

products:
  REFERENCE_1:
    name: "Nom commercial"
    reference_fields: [NED, UDM]  # champs requis pour identifier ce produit
  REFERENCE_2:
    name: "Autre variante"
    reference_fields: []

telemetry:
  modemid: product.modem
  productid: product.serial_number
  dt: product.lastUpdatedDate
  zone_temp_prefix: MT
  zone_count: 10
  zone_setpoint_prefix: UsC
  # Plages de plausibilite : une trame aberrante est ignoree plutot que
  # publiee (0 reste valide : zone inactive / consigne eteinte).
  zone_temp_min: -30
  zone_temp_max: 60
  zone_zero_eps: 0.5
  zone_setpoint_max: 40
  air_mode_field: UAM
  water_mode_field: UDM
  hot_water_field: NED
  hot_water_min: 0
  hot_water_max: 100
  # Temperatures du ballon ECS : 0/negatif est une valeur sentinelle ignoree
  hot_water_temp_fields: [TBHa, TBBa]
  hot_water_temp_min: 1
  hot_water_temp_max: 95
  people_field: NpiH
  vac_start_field: Dvac
  vac_end_field: Fvac
  ballon_field: NED

air_modes:
  - index: 0
    code: A
    label: "Arrêt"
  # ... un mode par ligne

water_modes:
  - index: 0
    code: L
    label: "Eco"
  # ...

commands:
  - id: consigne
    label: "changeConsigneC<n> — consigne par zone"
    method: changeConsigneC0
    topic_pattern: "devices/{client_id}/messages/devicebound"
    params:
      - name: temp
        type: number
        min: 5
        max: 30
        step: 0.5
  # ...

ui:
  quick_modes:
    - field: air_modes
      label: "Mode air"
    - field: water_modes
      label: "Mode ECS"
  show_thermostats: true
  show_vacations: true
  show_people: true
  show_hot_water: true

history_labels:
  air_mode:
    keys: ["UAM"]
    patterns: ["^UAM$"]
  # ...
```

**Créer un nouvel appareil** : ajoutez un fichier YAML dans `profiles/`, redémarrez le
conteneur (ou utilisez `PUT /api/profile`), et sélectionnez-le dans le dropdown UI.

Mapping télémetrie → product (voir `server/aldes.py`) :

- `modemid` → `modem`, `productid` → `serial_number`
- `MT0..MT9` → `indicator.thermostats[].CurrentTemperature`, `UsC0..UsC9` → `TemperatureSet`
- `UAM` (0-8) → `current_air_mode` (`"A".."I"`, cf. enum TOneMode de l'app), `UDM` (0-2) → `current_water_mode` (`"L"/"M"/"N"`)
- `NED` → `qte_eau_chaude` (%), `NpiH` → `settings.people` (index de `HomeComposition`, l'intégration affiche `people + 2`)
- `dt` → `lastUpdatedDate`, `Dvac`/`Fvac` (epoch, 0 = off) → `date_debut_vac`/`date_fin_vac`.
  La box envoie ces valeurs comme l'heure de **son** cadran (Europe/Paris par défaut) :
  elles sont réinterprétées dans ce fuseau puis exposées en UTC (`lastUpdatedAt` correct).
  Fuseau configurable via `ALDES_BOX_TZ` (ex. `Europe/Paris`).
- `updatedAt` → horodatage **serveur** de la dernière mise à jour de la télémetrie
  (affiché « mise à jour » dans l'onglet températures, distinct du `dt` fourni par la box).
  C'est lui qui pilote le badge de fraîcheur de l'UI : `à jour` (< 15 min),
  `sans données depuis X` (15–45 min), `figée depuis X` (> 45 min) — rappel : après un
  démarrage, la première télémetrie peut mettre plusieurs minutes à arriver.
- Les dernières télémetries captées sont persistées dans `logs/telemetry.json`
  (volume monté) : les températures restent disponibles entre deux flux et après
  redémarrage du conteneur, jusqu'à l'arrivée d'un nouveau flux.
- `reference` dérivé : `TONE_AQUA_AIR` si la box a de l'ECS (`NED`/`UDM`), sinon `TONE_AIR`

Les écritures (`updateThermostats`, `commands`) sont acceptées et journalisées dans le bus
d'événements (`ALDES_WRITE`) mais pas encore renvoyées à la box.

**Format de commande réel confirmé** (observé sur le cloud Aldes en mode proxy, et rejoué
avec succès — `UsC0`/`Cre<n>` bougent bien dans les télémetries) : pour changer la consigne
d'une zone, la box attend un JSON-RPC sur `devices/<id>/messages/devicebound` avec la méthode
`changeConsigneC<n>` (n = index de zone, 0..9) et la température en **chaîne** dans `params` :

```json
{"id":1,"jsonrpc":"2.0","method":"changeConsigneC0","params":["25"]}
```

Ce format est disponible dans la WebUI : « Commande à la box → Fonction → changeConsigneC<n> »,
et en preset « Change consigne C0 » dans « Envoyer une commande MQTT ».

## Paramètres CLI (`python3 -m server.main --help`)

- `--mode proxy|bridge|listen|raw` (défaut `bridge`, ou env `ALDES_MODE`) — mode initial, changeable depuis la WebUI
- `--mode-file logs/mode.json` — persistance du mode : un changement fait via la WebUI est
  rejoué au redémarrage du conteneur (le fichier persistant prime sur `--mode`/`ALDES_MODE`)
- `--profile <id>` (ou env `ALDES_PROFILE`) — profil device à charger (défaut : premier profil trouvé)
- `--profile-file logs/profile.json` — persistance du profil sélectionné (prime sur `--profile`)
- `--config-file logs/config.json` — persistance des paramètres (rétention, logs)
- `--zones-file logs/zones.json` — persistance des zones actives (nettoyage auto-discovery au redemarrage)
- `--bind 0.0.0.0`, `--mqtt-port 8883`, `--web-port 8080`
- `--real-host aldesiotsuite.azure-devices.net`, `--real-port 8883`
- `--web-dir <dist>` (frontend construit)
- `--history-size 200`

## Tests

Suite pytest couvrant le moteur, le rejeu de l'API Aldes, le bus d'événements et la
persistance du mode — voir [docs/tests.md](docs/tests.md).

```bash
python3 -m pytest                 # toute la suite
python3 -m pytest --cov=server    # avec couverture
```

Le badge de couverture est mis à jour automatiquement par le CI à chaque push sur `main`.

### Tests E2E (Playwright)

Scénarios Gherkin dans `web/e2e/features/`, steps TypeScript dans `web/e2e/steps/`.

```bash
cd web && npm run build && npx playwright test
```

## Licence

Ce projet est distribué sous la licence **MIT** — voir [LICENSE](LICENSE).

## Notes / historique

- Les prototypes legacy (`dump_mqtt.py`, `mqtt_proxy.py`, `monitor_proxy.py`) ont été retirés — remplacés
  par les modules `server/*`.
- `setup-dns.sh` configure le maskdns dnsmasq (voir « Installation complète sur une nouvelle machine »).
- La box doit pointer vers cette machine (rediriger `aldesiotsuite.azure-devices.net:8883` vers le pont,
  dans le DNS ou le NAT) pour se connecter au pont — soit réellement au cloud.
- En mode **bridge**, la box ne parle plus au cloud Azure (le pont joue le rôle d'Azure) ;
  en mode **proxy**, elle y reste réellement connectée. Dans les deux cas, les __commandes__
  vers la box passent par `devices/<boxid>/messages/devicebound`.
- **v0.8.0** : auto-discovery MQTT Home Assistant (climate, sensors, ECS, vacances),
  toggle dry-run depuis l'UI, consignes envoyées directement à la box.

## Contributions

Merci à **[Jv1i3nn](https://github.com/Jv1i3nn)** pour ses contributions au projet :

- **PR #1** — Déploiement Kubernetes (guide K3s)
- **PR #2** — Correction des profils AIR et tests E2E
- **PR #3** — Correction du port MQTT dans le diagnostic
- **PR #4** — Expiration des sessions MQTT silencieuses (keepalive)
