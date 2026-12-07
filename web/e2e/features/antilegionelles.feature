# language: fr
Fonctionnalité: Réglages anti-légionelles

  Scénario: Les réglages anti-légionelles sont visibles pour la PAC
    Étant donné le mode du bridge est à proxy
    Et le bridge sert la WebUI construite
    Quand j'ouvre la page d'accueil
    Et je clique sur l'onglet « infos aldes »
    Alors le texte « Anti-légionelles » est affiché
    Et le texte « Jour du traitement » est affiché

  Scénario: Les réglages anti-légionelles ne sont pas proposés pour la VMC
    Étant donné le mode du bridge est à proxy
    Et le bridge sert la WebUI construite
    Quand j'ouvre la page d'accueil
    Et je clique sur l'onglet « infos aldes »
    Et je change le profil pour « inspirair-home-s »
    Alors le texte « Anti-légionelles » n'est pas affiché
