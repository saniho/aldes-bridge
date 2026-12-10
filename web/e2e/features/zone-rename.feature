# language: fr
Fonctionnalité: Renommage des zones

  Contexte:
    Étant donné le mode du bridge est à proxy
    Et le bridge sert la WebUI construite
    Et les noms de zones sont réinitialisés
    Et le snapshot simule une zone climatisée

  Scénario: Renommer une zone depuis la vue d'ensemble
    Quand j'ouvre la page d'accueil
    Et je clique sur l'onglet « vue d'ensemble »
    Et je clique sur le crayon de la zone « Zone 1 »
    Et je tape « Salon » dans le nom de la zone
    Et je valide le nom de la zone
    Alors le texte « Salon » est affiché
    Et le nom de la zone « 0 » est « Salon » côté API

  Scénario: Renommer une zone depuis les infos aldes
    Quand j'ouvre la page d'accueil
    Et je clique sur l'onglet « infos aldes »
    Et je clique sur le crayon de la zone « Zone 1 »
    Et je tape « Chambre » dans le nom de la zone
    Et je clique sur la validation du nom
    Alors le texte « Chambre » est affiché
    Et le nom de la zone « 0 » est « Chambre » côté API

  Scénario: Annuler le renommage avec Échap
    Quand j'ouvre la page d'accueil
    Et je clique sur l'onglet « vue d'ensemble »
    Et je clique sur le crayon de la zone « Zone 1 »
    Et je tape « Temporaire » dans le nom de la zone
    Et je presse « Échap »
    Alors le texte « Temporaire » n'est pas affiché
    Et le texte « Zone 1 » est affiché
    Et le nom de la zone « 0 » est vide côté API
