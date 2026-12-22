// Requêtes Power Query d'exemple — PilotageTransport
// Source : PostgreSQL de la stack Docker Compose (localhost:5432,
// base pilotage_transport). Adapter le serveur selon l'environnement.
// Une requête par table du modèle en étoile, types forcés à l'import.

let
    Source = PostgreSQL.Database("localhost:5432", "pilotage_transport"),
    Faits = Source{[Schema = "public", Item = "fact_circulation"]}[Data],
    Types = Table.TransformColumnTypes(
        Faits,
        {
            {"circulation_id", type text},
            {"date_key", type date},
            {"line_code", type text},
            {"origin_code", type text},
            {"destination_code", type text},
            {"cause_code", type text},
            {"planned_departure", type datetime},
            {"planned_arrival", type datetime},
            {"actual_arrival", type datetime},
            {"delay_minutes", Int64.Type},
            {"cancelled", type logical},
            {"passengers", Int64.Type},
            {"is_peak", type logical}
        }
    ),
    // Colonne d'analyse : tranche de retard lisible pour les visuels.
    Tranche = Table.AddColumn(
        Types,
        "tranche_retard",
        each
            if [cancelled] then "Supprimée"
            else if [delay_minutes] <= 1 then "À l'heure"
            else if [delay_minutes] < 5 then "2 à 4 min"
            else if [delay_minutes] < 15 then "5 à 14 min"
            else "15 min et plus",
        type text
    )
in
    Tranche

// Requête dim_date (à créer séparément, puis marquer comme table de dates) :
// let
//     Source = PostgreSQL.Database("localhost:5432", "pilotage_transport"),
//     Dates = Source{[Schema = "public", Item = "dim_date"]}[Data]
// in
//     Table.TransformColumnTypes(
//         Dates,
//         {{"date_key", type date}, {"year", Int64.Type},
//          {"month", Int64.Type}, {"month_label", type text},
//          {"is_weekend", type logical}}
//     )
//
// Même principe pour dim_line, dim_station et dim_cause : import direct,
// aucun nettoyage nécessaire, le contrôle qualité est fait par le pipeline
// ETL en amont (rapport de rejets motivé).
