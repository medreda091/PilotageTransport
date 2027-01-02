# PilotageTransport

Plateforme de pilotage de la régularité d'un réseau de transport, pensée
comme un datalab métier : ingestion des circulations, contrôles qualité,
modèle en étoile, indicateurs de régularité, tableau de bord, API REST et
volet Power BI, avec les mêmes définitions partout.

![Aperçu des indicateurs](apercu/apercu-kpi.png)

## Pourquoi ce projet

Un exploitant de transport ne manque pas de données, il manque de réponses
rapides : quelle ligne décroche, depuis quand, à cause de quoi, combien de
voyageurs sont touchés, et est-ce que ça empire en heure de pointe ?
PilotageTransport répond à ces questions de bout en bout, de la donnée
brute d'exploitation jusqu'à l'indicateur présenté en comité.

Le réseau « Horizon » est fictif : 6 lignes, 14 gares, six mois de
circulations simulées (janvier à juin 2026) avec une graine fixe. Aucune
donnée réelle d'exploitant n'est utilisée.

## Ce que contient la V1

- **Générateur de données déterministe** (`app/generator.py`) : 26 474
  circulations brutes avec horaires prévus et réels, retards et causes,
  suppressions, fréquentation, heures de pointe — et quelques défauts
  volontaires (doublons, cause hors référentiel, retards aberrants) pour
  exercer le contrôle qualité.
- **Pipeline ETL** (`app/etl.py`) : extraction, nettoyage, rapport de
  rejets motivé, chargement dans un modèle en étoile (faits circulations,
  dimensions date, ligne, gare, cause). SQLite pour la démonstration
  locale, même modèle chargé dans PostgreSQL dans la stack Docker.
- **Indicateurs métier** (`app/kpi.py`) : régularité à 5 et 15 minutes,
  part à l'heure, retard moyen, médian et p95, taux de suppression,
  fréquentation, détail par ligne, par mois, par semaine et par cause,
  pointe contre creuse, classement des gares de destination par retard
  moyen.
- **Tableau de bord web** (`app/dashboard.py`) : page HTML autonome,
  graphiques SVG dessinés côté Python, aucune dépendance JavaScript.
  Servie par l'application, elle se **filtre par ligne et par mois**
  (`/?ligne=L4&mois=5`) : les cartes, les causes et les gares portent
  sur le périmètre choisi, la comparaison par ligne et l'évolution
  mensuelle gardent l'ensemble pour situer le périmètre (choix en
  rouge), avec une lecture chiffrée de l'écart au réseau entier.
  Elle contient aussi la **carte schématique du réseau** coloriée par
  état des lignes sur le mois filtré, la **courbe hebdomadaire** de
  régularité avec le tableau des huit dernières semaines et la
  **matrice des prévisions de retard** par ligne et par tranche
  horaire. Aperçu versionné dans `apercu/`.
- **API REST** (`app/api.py`, bibliothèque standard) : `/health`, `/kpi`,
  `/kpi/lignes`, `/kpi/mois`, `/kpi/semaines`, `/kpi/causes`,
  `/kpi/gares`, `/kpi/previsions` — tous
  filtrables par
  `?ligne=L4&mois=5` (valeur inconnue : 400 motivé) —,
  `/circulations?ligne=L4&retard_min=15&page=2&par_page=50`
  (paginé, avec total et pages ; `limite` reste un alias de
  `par_page`), le rapport
  hebdomadaire en Markdown sur `/rapport/hebdomadaire?semaine=2026-S26`,
  le flux simulé sur
  `/flux`, `/flux/evenements`, `/flux/alertes`, `/flux/incidents` et
  `/flux/carte`, la carte du réseau en SVG sur `/carte.svg`, et le
  tableau de bord sur `/`.
- **Durcissement de l'API** (`app/api.py`) : `/circulations` est paginé
  (`page`, `par_page` jusqu'à 200, total et nombre de pages dans la
  réponse, ordre stable départagé par l'identifiant pour que les pages
  ne se recouvrent jamais) ; les réponses GET réussies portent un ETag
  fort et `Cache-Control: public, max-age=60` (`If-None-Match` renvoie
  304 sans corps), et le serveur les garde 60 secondes en mémoire
  (`X-Cache: MISS` puis `HIT`), invalidées dès que le fichier de base
  change. `/health` et les erreurs ne sont jamais mis en cache. Un
  paramètre inconnu ou hors bornes renvoie un 400 motivé, une méthode
  autre que GET un 405. Exemple : les circulations de la Ligne des
  Cimes à 15 minutes et plus tiennent en 771 lignes, soit 16 pages de
  50, là où le semestre entier en compte 26 440 (529 pages).
- **Flux temps réel simulé** (`app/realtime.py`) : une journée de
  circulations rejouée minute par minute dans l'ordre chronologique
  (arrivée réelle pour une circulation assurée, départ prévu pour une
  suppression annoncée), ingérée événement par événement dans un état
  courant. À l'heure simulée choisie : régularité depuis le début du
  service, suppressions, arrivées très en retard, détail par ligne et
  derniers événements reçus — mêmes définitions que les KPI de
  l'historique. En ligne de commande ou via
  `/flux?jour=2026-06-17&heure=18:30`.
- **Alertes de régularité** (`app/alerts.py`) : chaque heure pleine, la
  régularité à 5 minutes des trois dernières heures est évaluée pour le
  réseau et pour chaque ligne — vigilance sous 60 %, critique sous
  50 %, avec un échantillon minimal pour ne pas alerter sur du bruit.
  Une alerte n'est émise qu'au franchissement ou à l'escalade, jamais
  répétée tant que la situation dure ; elle se résout quand la fenêtre
  repasse au-dessus de 60 %. En ligne de commande ou via
  `/flux/alertes?jour=2026-06-17&heure=18:30`.
- **Journal des incidents** (`app/incidents.py`) : les événements
  dégradés du flux (suppressions et arrivées à 15 minutes et plus)
  d'une même ligne, séparés de 60 minutes au plus, sont regroupés en
  un incident — identifiant déterministe, début et fin, gravité
  (mineure, modérée, majeure), cause dominante en minutes perdues,
  circulations et voyageurs touchés, statut en cours ou clos à
  l'heure simulée. En ligne de commande ou via
  `/flux/incidents?jour=2026-06-17&heure=18:30`.
- **Carte du réseau** (`app/network_map.py`) : plan schématique des
  6 lignes et 14 gares (correspondances en anneau double), chaque ligne
  coloriée selon sa régularité à 5 minutes avec les seuils des alertes
  — fluide à 60 % et plus, vigilance entre 50 et 60 %, critique sous
  50 %, gris « sans données » sans circulation assurée. Même carte
  pour le semestre ou le mois filtré dans le tableau de bord et pour
  l'état du flux à l'heure simulée (`/carte.svg?jour=2026-06-17&heure=18:30`,
  état détaillé sur `/flux/carte`), aperçu versionné dans
  `apercu/carte-reseau.svg`.
- **Classement des gares** (`app/stations.py`) : les gares de
  destination classées par retard moyen décroissant, sur le périmètre
  filtré par ligne et par mois — médian, p95, régularité, arrivées à
  15 minutes et plus (nombre et part du périmètre), suppressions et
  écart au retard moyen du périmètre. Seuls les terminus sont classés :
  les faits portent l'origine et la destination de chaque circulation,
  les gares intermédiaires n'ont pas d'heure d'arrivée dans les
  données. Dans le tableau de bord (graphique et tableau), sur
  `/kpi/gares`, en ligne de commande et en vue PostgreSQL
  (`vue_retard_gares_destination`), mêmes définitions partout.
- **Comparaison semaine à semaine** (`app/weekly.py`) : les 27 semaines
  ISO du semestre (25 complètes) avec les mêmes indicateurs et leurs
  variations contre la semaine précédente — régularité en points,
  retard moyen, suppressions, voyageurs —, tendance (amélioration à
  partir de +1 point, dégradation à partir de -1 point) et synthèse
  (dernière semaine complète, meilleure et pire semaines, plus forte
  baisse). Les semaines partielles des bords du semestre sont signalées
  et exclues des variations. Dans le tableau de bord (courbe et huit
  dernières semaines), sur `/kpi/semaines`, en ligne de commande et en
  vue PostgreSQL (`vue_comparaison_hebdomadaire`), mêmes définitions
  partout.
- **Prévisions de retard** (`app/forecast.py`) : retard moyen prévu
  par ligne et par tranche horaire (début de service, pointes du
  matin et du soir, journée, soirée) sur les sept jours suivant les
  données, en trois composantes lisibles — niveau récent de la ligne
  en moyenne mobile sur 28 jours, indice de tranche horaire sur
  12 semaines, indice du jour de semaine atténué de moitié. Validées
  en rétro-test sur les 14 derniers jours contre la moyenne
  d'historique, avec fourchette indicative par ligne. Dans le tableau
  de bord (matrice ligne × tranche), sur `/kpi/previsions`, en ligne
  de commande et en vue PostgreSQL (`vue_previsions_retard`), mêmes
  définitions partout. Les suppressions ne sont pas prévues.
- **Rapport hebdomadaire** (`app/weekly_report.py`) : le rapport de
  comité de la semaine en Markdown, prêt à partager — synthèse
  chiffrée, indicateurs du réseau contre la semaine précédente,
  détail par ligne aux seuils des alertes (critique sous 50 % de
  régularité, vigilance sous 60 %), causes, gares de destination,
  pointe contre creuse et points de vigilance déduits des chiffres.
  Par défaut la dernière semaine complète, sinon `--semaine 2026-S14` ;
  les semaines partielles sont signalées et sans variation. Pour la
  dernière semaine complète, les prévisions des sept jours suivant
  les données ferment le rapport. En ligne de commande, sur
  `/rapport/hebdomadaire` et versionné dans `rapports/`, mêmes
  définitions partout.
- **Chargement PostgreSQL** (`app/postgres_loader.py`) : quand
  `DATABASE_URL` est définie, dimensions et faits sont recopiés dans
  PostgreSQL (schéma et vues de `sql/`), de façon idempotente et
  transactionnelle, avec contrôle des volumes chargés.
- **Export CSV** (`app/export_csv.py`) : les cinq tables du modèle en
  étoile écrites en CSV dans `donnees/export/`, avec un manifeste JSON
  (volumes et empreintes SHA-256). Import Power BI possible sans Docker
  ni PostgreSQL ; export déterministe, refusé si une clé étrangère est
  orpheline.
- **Volet Power BI** (`powerbi/`) : modèle en étoile documenté, 20 mesures
  DAX, requêtes Power Query d'import sur le PostgreSQL de la stack ou
  sur les CSV exportés. Prêt à importer dans Power BI Desktop ; aucun
  PBIX n'est versionné.
- **Docker et CI** : Dockerfile, Docker Compose avec PostgreSQL et
  healthchecks, GitHub Actions qui lance les tests, régénère le tableau de
  bord et démarre réellement la stack pour vérifier `/health`, `/kpi` et
  le nombre de faits chargés dans PostgreSQL.
- **148 tests automatisés** (unittest, bibliothèque standard) sur la
  génération, l'ETL, les KPI et leurs filtres, l'API, le tableau de
  bord, le chargement PostgreSQL, l'export CSV, le flux simulé, les
  alertes, le journal des incidents, la carte du réseau, le classement
  des gares, la comparaison semaine à semaine, les prévisions de
  retard, le rapport hebdomadaire, la pagination et le cache de
  l'API.

## Indicateurs de la démonstration

Sur les 26 440 circulations chargées (34 rejets qualité motivés) :
régularité à 5 minutes de **68,6 %**, 89,6 % à 15 minutes, 45,1 % à
l'heure, retard moyen de 5,9 minutes (médiane 2, p95 25), 2,03 % de
suppressions et 7 186 795 voyageurs transportés.

**Le point de vigilance du semestre** : la Ligne des Cimes décroche au
printemps. Sa régularité à 5 minutes passe de 65,6 % (janvier-mars) à
46,8 % (avril-juin) et son taux de suppression grimpe de 2,1 % à 5,8 %.
La cause dominante du réseau est « Travaux et limitation
d'infrastructure » avec 22,0 % des minutes perdues. En heure de pointe,
la régularité du réseau tombe à 63,3 %, contre 70,2 % en heure creuse.
Le filtre du tableau de bord le montre en un coup d'œil : sur la seule
Ligne des Cimes en mai 2026 (602 circulations), la régularité à
5 minutes tombe à 48,0 %, soit 20,6 points sous le réseau entier.
Le flux simulé montre une journée côté régulation : le 17 juin 2026,
la journée la plus dégradée du semestre, à 18 h 30 le réseau est à
46,2 % de régularité sur 111 événements reçus (5 suppressions,
25 arrivées à 15 minutes et plus), et la Ligne des Cimes à 28,6 %.
Les alertes racontent la même journée côté régulation : le réseau
passe en critique dès 9 h (35,0 % sur 6 h-9 h), escalade à nouveau à
13 h après un retour en vigilance, et à 18 h 30 quatre alertes sont
encore actives (réseau et Ligne des Cimes en vigilance, Lignes de
l'Est et du Nord en critique) sur 14 déclenchements depuis le début
du service. Le journal des incidents de cette même journée à 18 h 30
compte 21 incidents (3 encore en cours), 30 circulations touchées et
8 082 voyageurs touchés ; le plus gros épisode est celui de la Ligne
de l'Ouest le matin (08 h 50-10 h 54, 4 circulations, retard maximal
de 103 minutes), et l'incident encore ouvert en fin de pointe est
celui de la Ligne de l'Ouest à 17 h 46 (deux suppressions, cause
« Incident externe sur les voies »). Sur la carte du réseau à la même
heure, aucune ligne n'est fluide : Lignes de l'Est, des Cimes et de
l'Ouest en critique, les trois autres en vigilance ; sur le semestre
entier, seule la Ligne des Cimes est en vigilance (56,3 %). Le
classement des gares de destination confirme le diagnostic : Cimes
Hautes arrive loin devant avec 11,7 minutes de retard moyen
(+5,8 minutes contre le réseau, p95 à 54 minutes, 28,7 % des arrivées
à 15 minutes et plus du semestre pour 13,5 % des circulations), quand
les cinq autres terminus restent entre 4,7 et 5,5 minutes ; en mai
2026, Cimes Hautes monte à 16,1 minutes de retard moyen. La lecture
hebdomadaire date le décrochage à la semaine près : la Ligne des Cimes
chute de 14,1 points en semaine 14 (30 mars au 5 avril, régularité à
49,6 %, retard moyen de 15,9 minutes) puis de 8,2 points en semaine 15
(41,4 %), là où la moyenne mensuelle dilue le début des travaux ; sa
pire semaine complète est la dernière, S26 à 41,3 %. Côté réseau, la
meilleure semaine complète est S03 (72,4 %), la pire S19 (62,2 %, plus
forte baisse du semestre à -7,0 points), et la dernière semaine
complète S26 est stable à 64,5 % (-0,1 point). Les prévisions pour la
semaine du 1er au 7 juillet 2026 prolongent ce diagnostic : la cellule
la plus à risque est la Ligne des Cimes en pointe du matin, à
21,3 minutes de retard moyen prévu (fourchette indicative
19,2-23,5 minutes, niveau récent 18,0 minutes), quand aucune autre
ligne ne dépasse 8,7 minutes quelle que soit la tranche. En
rétro-test sur les 14 derniers jours du semestre, la méthode se trompe
de 1,49 minute en moyenne par cellule ligne × tranche, contre
2,07 minutes pour la moyenne d'historique (28,1 % de mieux) : le
niveau récent capte le décrochage là où la moyenne de semestre le
dilue. Le rapport hebdomadaire de la dernière semaine complète
(`rapports/rapport-hebdomadaire-2026-S26.md`) tient ce diagnostic en
une page : réseau stable à 64,5 % mais suppressions en hausse
(2,64 %, +0,78 point), Ligne des Cimes seule en critique à 41,3 %
(retard moyen 19,2 minutes, suppressions 8,70 %), travaux en cause
dominante avec 29,5 % des minutes perdues de la semaine, et les
prévisions de la semaine suivante en conclusion.

## Lancement rapide

Sans rien installer d'autre que Python 3.12 :

```bash
python3 -m app.main
# tableau de bord et API sur http://127.0.0.1:8000
# filtré par ligne et par mois : http://127.0.0.1:8000/?ligne=L4&mois=5
```

Avec Docker Compose (application + PostgreSQL chargé automatiquement,
prêt pour l'import Power BI sur le port 5432) :

```bash
docker compose up --build
```

Pipeline et tableau de bord seuls :

```bash
python3 -m app.etl        # génération + chargement + rapport qualité
python3 -m app.realtime --jour 2026-06-17 --heure 18:30  # état du réseau simulé
python3 -m app.realtime --jour 2026-06-17 --rejouer      # la journée heure par heure
python3 -m app.alerts --jour 2026-06-17 --heure 18:30    # alertes de régularité actives
python3 -m app.incidents --jour 2026-06-17 --heure 18:30 # journal des incidents
python3 -m app.network_map --jour 2026-06-17 --heure 18:30 # carte SVG du réseau
python3 -m app.stations --mois 5          # classement des gares par retard moyen
python3 -m app.weekly --ligne L4          # comparaison semaine à semaine
python3 -m app.forecast                   # prévisions de retard par ligne et tranche
python3 -m app.weekly_report              # rapport hebdomadaire Markdown (dernière semaine complète)
python3 -m app.weekly_report --semaine 2026-S14 --afficher  # une semaine précise, à l'écran
python3 -m app.export_csv # exporte le modèle en étoile en CSV (Power BI)
python3 -m app.dashboard  # régénère apercu/tableau-de-bord.html et le PNG
python3 -m unittest discover -s tests -v
```

## Architecture

```text
app/generator.py   circulations brutes simulées (graine fixe)
app/etl.py         nettoyage, contrôles qualité, modèle en étoile
app/postgres_loader.py  chargement du modèle en étoile dans PostgreSQL
app/export_csv.py  export CSV du modèle en étoile pour Power BI
app/kpi.py         définitions et calcul des indicateurs
app/realtime.py    flux temps réel simulé, rejeu minute par minute
app/alerts.py      alertes de seuil sur la régularité horaire
app/incidents.py   journal des incidents, épisodes dégradés par ligne
app/network_map.py carte schématique du réseau, état des lignes
app/stations.py    classement des gares de destination par retard moyen
app/weekly.py      comparaison semaine à semaine, variations et synthèse
app/forecast.py    prévisions de retard par ligne et tranche horaire
app/weekly_report.py  rapport hebdomadaire automatique en Markdown
app/dashboard.py   tableau de bord HTML/SVG et aperçu PNG
app/api.py         API REST (bibliothèque standard)
app/main.py        pipeline puis service, point d'entrée Docker
sql/               schéma PostgreSQL et vues analytiques
powerbi/           modèle en étoile, mesures DAX, Power Query
rapports/          rapport hebdomadaire versionné (dernière semaine complète)
tests/             148 tests unittest
```

## Feuille de route

Le projet avance par commits quotidiens, une brique à la fois :

- **Semaine 1** : ~~chargement des faits dans PostgreSQL depuis le
  pipeline~~ (fait le 22/12 : chargement idempotent vérifié par la CI),
  ~~export CSV du modèle en étoile pour Power BI~~ (fait le 23/12 :
  cinq CSV + manifeste, volumes réconciliés avec les KPI), ~~filtres du
  tableau de bord par ligne et par mois~~ (fait le 24/12 : périmètre
  ligne/mois dans le tableau de bord et l'API, lecture de l'écart au
  réseau, 47 tests).
- **Semaine 2** : ~~ingestion d'un flux temps réel simulé~~ (fait le
  25/12 : rejeu minute par minute d'une journée, état du réseau à
  l'heure simulée dans l'API et en ligne de commande, 60 tests),
  ~~alertes de seuil sur la régularité horaire~~ (fait le 26/12 :
  fenêtre glissante de trois heures évaluée chaque heure, vigilance
  sous 60 % et critique sous 50 % par réseau et par ligne, émission au
  franchissement ou à l'escalade seulement, 70 tests), ~~journal des
  incidents~~ (fait le 27/12 : épisodes dégradés par ligne regroupés à
  60 minutes d'écart, gravité, cause dominante, statut en cours ou
  clos, 79 tests).
- **Semaine 3** : ~~carte du réseau en SVG avec état des lignes~~
  (fait le 28/12 : plan schématique 6 lignes / 14 gares colorié aux
  seuils des alertes, dans le tableau de bord et sur `/carte.svg` à
  l'heure simulée, 93 tests), ~~classement des gares par retard
  moyen~~ (fait le 29/12 : six gares de destination classées par
  retard moyen, écart au périmètre, part des arrivées à 15 minutes et
  plus, dans le tableau de bord, l'API, la CLI et une vue PostgreSQL,
  103 tests), ~~comparaison semaine à semaine~~ (fait le 30/12 :
  27 semaines ISO dont 25 complètes, variations et tendance de semaine
  complète à semaine complète, chute de la Ligne des Cimes datée en
  S14, dans le tableau de bord, l'API, la CLI et une vue PostgreSQL,
  114 tests).
- **Semaine 4** : ~~prévisions simples de retard par ligne et par
  tranche horaire (moyennes mobiles et saisonnalité)~~ (fait le 31/12 :
  niveau récent 28 jours × indice de tranche × indice du jour atténué,
  rétro-test à 1,49 minute d'erreur moyenne contre 2,07 pour la
  moyenne d'historique, dans le tableau de bord, l'API, la CLI et une
  vue PostgreSQL, 125 tests), ~~rapport hebdomadaire automatique en
  Markdown~~ (fait le 01/01 : synthèse, indicateurs contre la semaine
  précédente, lignes aux seuils des alertes, causes, gares, points de
  vigilance et prévisions en conclusion pour la dernière semaine
  complète, en CLI, sur `/rapport/hebdomadaire` et versionné dans
  `rapports/`, 136 tests), ~~durcissement de l'API (pagination,
  cache)~~ (fait le 02/01 : `/circulations` paginé avec total et
  ordre stable, ETag et cache mémoire de 60 secondes invalidé dès
  que la base change, paramètres inconnus et hors bornes en 400
  motivé, méthodes autres que GET en 405, 148 tests).

Feuille de route des quatre semaines terminée le 02/01/2027.

## Limites honnêtes

- Données entièrement simulées : les ordres de grandeur sont réalistes,
  ce ne sont pas les chiffres d'un exploitant réel.
- La démonstration locale charge SQLite ; PostgreSQL n'est chargé que
  dans la stack Docker Compose (ou en définissant `DATABASE_URL`), et
  l'API lit toujours SQLite : les deux bases portent le même modèle,
  pas encore une source unique.
- Aucun PBIX versionné : le volet Power BI est livré en modèle, mesures
  DAX et requêtes Power Query prêts à importer.
- L'aperçu PNG est dessiné par le code (Pillow si disponible) ; le
  tableau de bord HTML reste la référence visuelle.
- Les prévisions portent sur un retard moyen de cellule ligne ×
  tranche, pas sur une circulation précise ; la fourchette affichée
  est l'erreur moyenne du rétro-test par ligne, pas un intervalle de
  confiance, et les suppressions ne sont pas prévues.
