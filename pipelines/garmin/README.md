# Archive Garmin

Archive personnelle complète des données Garmin de Hugo : extraction via l'API
personnelle officielle, export complet du compte, base SQLite dérivée,
réplication Google Drive (`Muse/Garmin`, compte dédié).

Intégrée au repo quantified-self le 31/12/2026 (modèle Spotify) : code dans
`pipelines/garmin/`, données personnelles gitignored dans
`data/garmin-archive/` (`data/`, `state/`, `bundles/` — les chemins
`data/...`, `state/...`, `bundles/...` ci-dessous sont relatifs à cette
racine données). Le miroir Drive `Muse/Garmin` garde l'ancien layout.
L'ancien dossier autonome est conservé en
`~/workspace/garmin-archive.retired-2026-12-31` (historique git de backup).

## Chaîne de traitement

1. **Client API** — `src/garmin_api.py` (copie du client du connecteur `custom.garmin` ;
   l'original reste dans `~/workspace/custom-connectors/custom.garmin/bin/`
   pour le runtime Muse, les deux sont identiques) : échange de la
   clé API personnelle (coffre sécurisé Muse, jamais dans le code) contre un
   JWT 24 h. Piège : `Accept: */*` obligatoire sur l'échange de jeton.
2. **Extraction historique** — `src/archive_garmin.py` : exhaustive, reprenable,
   un type de donnée à la fois, bruts immuables sous `data/raw/`.
3. **Passage quotidien (~7 h)** — `src/daily_garmin.py` : journées entièrement
   terminées seulement (Europe/Paris), bruts sous `data/raw/incremental/<date>/`,
   manquants des 7 derniers jours retentés, reconstruction SQLite, synchro Drive.
4. **Base SQLite** — `src/build_sqlite.py` : reconstruction complète depuis les
   bruts (dérivé pur, ~33 s, 84 Mo). FC/stress intraday et petits uniques
   ingérés depuis l'export complet du 17/12/2026 ; priorité export > API
   pour la FC intraday.
5. **Export complet** — `data/export/` : zip brut, manifeste SHA-256,
   rapport de cohérence, scripts d'analyse (scripts dans `src/export/`).
6. **Vérification hebdomadaire des corrections** (lundi ~7 h 30) —
   `src/check_activity_edits.py` : compare les activités des 28 dernières
   journées terminées entre l'API et le dernier état archivé
   (`lastUpdateDate`, nom, type, distance, durées, calories, FC, pas,
   vitesses). Hugo corrige parfois une marche sur tapis après coup : la
   version révisée est archivée sans écraser l'originale sous
   `data/raw/activities/revisions/<id>/<date>.json` (+ FIT révisé si
   différent), la base est reconstruite et la révision la plus récente
   fait foi dans la table `activities` (`revision_detected_at`,
   `last_update_date`). Nouvelles/disparues : signalées seulement.
   Rapport dans `state/activity-edits-report.json`, historique dans
   `state/activity-edits-history.jsonl`. Bilan court chaque semaine,
   même sans modification.
7. **Synchro Drive** — `src/sync_to_drive.py` : miroir exact fichier par
   fichier vers Drive `Muse/Garmin` (MD5, reprenable ; `--prune` met les
   éléments Drive sans équivalent local à la corbeille), **sauf `data/raw/`**
   qui part en lots mensuels `bundles/raw-AAAA-MM.tar.gz` depuis le
   19/12/2026 (décision de Hugo : limite du connecteur Drive en nombre de
   requêtes, ~2 700-5 400 fichiers/jour ; fichiers locaux inchangés).
   `src/bundle_garmin.py` affecte chaque brut au mois de son contenu
   (activité/journée/plage/révision), génère les lots déterministes et
   `bundles/MANIFESTE-MENSUEL.json` (SHA-256 par fichier interne et par
   lot, exhaustivité vérifiée) ; mois fermés immuables sauf révision les
   touchant (régénération signalée), mois en cours régénéré chaque jour.
   L'ancien dossier Drive `data/raw/` fichier-par-fichier est mis à la
   corbeille en une requête dès les lots vérifiés côté Drive. Envois
   quotidiens type : lot du mois, manifeste, base SQLite, état.

## Données

- 1 400 activités depuis le 28/08/2014, FIT originaux.
- Santé quotidienne : sommeil, pas, FC, stress, Body Battery, SpO2, poids,
  VO2max, âge fitness, hydratation. Aucune HRV (vide côté Garmin).
- FC intraday continue 26/08/2022 → présent (export), stress intraday
  26/08/2022 → 16/12/2026. Trou FC 2016 → 2022 définitif.
- Nutrition retirée le 16/12/2026 (jamais utilisée, endpoint API en échec).

## Dépendances

Bibliothèque standard uniquement (voir `requirements.txt`). `fitparse`
(dans un dossier temporaire) n'a servi qu'à l'exploration initiale ; le parseur FIT de
production est `src/export/analyse_fit.py`. `dynamic_credentials` est fourni par le
runtime Muse pour l'injection de la clé API.

## Structure

```
garmin-archive/
├── README.md
├── requirements.txt
├── src/
│   ├── garmin_api.py        # client API personnelle
│   ├── archive_garmin.py    # extraction historique
│   ├── daily_garmin.py      # passage quotidien
│   ├── check_activity_edits.py  # vérification hebdo des corrections
│   ├── build_sqlite.py      # reconstruction base
│   ├── bundle_garmin.py     # lots mensuels des bruts (Drive)
│   ├── sync_to_drive.py     # réplication Drive
│   └── export/              # analyse_fit, coherence, manifeste_rapport
├── data/
│   ├── raw/                 # bruts API immuables
│   ├── export/              # export complet brut + manifeste + rapport
│   └── processed/
│       └── garmin.sqlite    # dérivé régénérable
├── state/                   # daily-state.json, progress, failures, rapports
└── bundles/                 # raw-AAAA-MM.tar.gz + MANIFESTE-MENSUEL.json
```

## Diagnostics et bilans (21/12/2026)

Harvest/lots/SQLite/Drive inchangés. Chaque passage (quotidien et
lundi) écrit atomiquement `state/last-run.json` + `state/last-run.md`
(+ variantes `last-run-daily.*` / `last-run-monday.*`), ajoute une
ligne expurgée à `state/runs.jsonl` (borné à 500) et génère le bilan
templaté prêt à envoyer : `state/bilan-quotidien.md` /
`state/bilan-lundi.md` (le bilan du lundi part même sans modification).
Codes de sortie : 0 succès, 2 partiel/non vérifié, 1 échec, 3 verrou,
4 config, 5 schéma, 6 réseau, 7 rate-limit (arrêt dur, jamais de
retry-loop). En cas d'échec : lire `state/last-run.md`, lancer
`.venv/bin/python scripts/diagnose.py --json`, n'appliquer que les
correctifs sûrs (retry unique si idempotent, verrou prouvé périmé).
Ces sorties `state/` sont gitignorées et exclues du miroir Drive
(`EXCLUDE_FILES` dans `src/sync_to_drive.py`) ; le reste de `state/`
garde le miroir exact historique.
