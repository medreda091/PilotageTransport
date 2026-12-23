# Modèle Power BI — PilotageTransport

Le modèle reprend exactement le modèle en étoile chargé par le pipeline
ETL : mêmes tables, mêmes définitions d'indicateurs que l'API REST et les
vues SQL. Aucun fichier PBIX n'est versionné dans ce dépôt : les requêtes
Power Query et les mesures DAX ci-dessous sont prêtes à importer dans
Power BI Desktop.

## Tables

| Table | Rôle | Grain |
|---|---|---|
| `fact_circulation` | Table de faits | Une circulation prévue |
| `dim_date` | Dimension calendrier | Un jour |
| `dim_line` | Dimension ligne | Une ligne du réseau |
| `dim_station` | Dimension gare (origine et destination) | Une gare |
| `dim_cause` | Dimension cause de retard | Une cause du référentiel |

## Relations

```text
dim_date[date_key]        1 ── *  fact_circulation[date_key]
dim_line[line_code]       1 ── *  fact_circulation[line_code]
dim_station[station_code] 1 ── *  fact_circulation[origin_code]       (active)
dim_station[station_code] 1 ── *  fact_circulation[destination_code]  (inactive,
                                  activée par USERELATIONSHIP si besoin)
dim_cause[cause_code]     1 ── *  fact_circulation[cause_code]
```

Toutes les relations sont en sens unique, de la dimension vers les faits.

## Colonnes utiles de la table de faits

- `delay_minutes` : retard à l'arrivée, vide si la circulation est supprimée.
- `cancelled` : 1 si supprimée, 0 sinon.
- `passengers` : voyageurs transportés, 0 si supprimée.
- `is_peak` : 1 en heure de pointe (7 h-9 h et 17 h-19 h au départ).

## Import

Deux chemins, mêmes tables et mêmes définitions :

- **Sans Docker (CSV)** : lancer le pipeline puis l'export
  (`python3 -m app.etl` puis `python3 -m app.export_csv`). Les cinq CSV
  arrivent dans `donnees/export/`, accompagnés de `manifeste.json`
  (volume et empreinte SHA-256 de chaque fichier, pour vérifier que
  l'import porte sur le bon export). Dans Power BI Desktop : Obtenir
  les données → Texte/CSV, charger les cinq fichiers. Les indicateurs
  `cancelled`, `is_peak` et `is_weekend` sont exportés en 0/1
  numériques, comme les attendent les mesures DAX ; le retard et la
  cause d'une circulation supprimée sont des cellules vides.
- **Avec la stack Docker (PostgreSQL)** : démarrer Docker Compose, puis
  Obtenir les données → PostgreSQL et charger les cinq tables. Les
  requêtes de `requetes_power_query.pq` couvrent les deux sources.

Ensuite, dans les deux cas :

1. Créer les relations ci-dessus, marquer `dim_date` comme table de dates.
2. Coller les mesures de `mesures_dax.dax` dans une table de mesures.
3. Visuels conseillés : cartes KPI (régularité 5 min, retard moyen,
   suppressions, voyageurs), courbe mensuelle de régularité, barres par
   ligne triées, barres des causes en minutes perdues, segments ligne /
   mois / pointe-creuse.
