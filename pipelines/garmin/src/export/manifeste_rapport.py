#!/usr/bin/env python3
"""Manifeste SHA-256 de l'export + rapport de cohérence + résumé JSON."""
import zipfile, io, json, hashlib, collections, re
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parents[4] / 'data' / 'garmin-archive' / 'data/export'
ZIP = BASE / 'garmin-export-2026-12-17.zip'
coh = json.load(open(BASE / 'coherence.json'))
fit = json.load(open(BASE / 'fit-classification.json'))

def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()

raw = ZIP.read_bytes()
z = zipfile.ZipFile(io.BytesIO(raw))
entries = []
by_folder = collections.defaultdict(lambda: {'files': 0, 'bytes': 0})
by_pattern = collections.defaultdict(lambda: {'files': 0, 'bytes': 0})
nested = {}
for info in z.infolist():
    data = z.read(info.filename) if not info.is_dir() else b''
    entries.append({'name': info.filename, 'size': info.file_size,
                    'compressed': info.compress_size,
                    'sha256': sha256_bytes(data) if not info.is_dir() else None})
    parts = info.filename.split('/')
    folder = '/'.join(parts[:2]) if len(parts) > 2 else parts[0]
    if not info.is_dir():
        by_folder[folder]['files'] += 1
        by_folder[folder]['bytes'] += info.file_size
        pat = re.sub(r'\d+', 'N', info.filename)
        pat = re.sub(r'[\w.+-]+@[\w-]+\.[A-Za-z]{2,}', 'EMAIL', pat)
        by_pattern[pat]['files'] += 1
        by_pattern[pat]['bytes'] += info.file_size
    if info.filename.endswith('.zip'):
        zz = zipfile.ZipFile(io.BytesIO(data))
        ext = collections.Counter()
        ext_bytes = collections.Counter()
        for i in zz.infolist():
            e = i.filename.rsplit('.', 1)[-1].lower() if '.' in i.filename else ''
            ext[e] += 1
            ext_bytes[e] += i.file_size
        nested[info.filename] = {
            'files': len(zz.infolist()),
            'bytes': sum(i.file_size for i in zz.infolist()),
            'by_extension': {e: {'files': ext[e], 'bytes': ext_bytes[e]} for e in ext},
        }

manifest = {
    'generated': datetime.now(timezone.utc).isoformat(),
    'export_zip': {'name': ZIP.name, 'size': len(raw),
                   'sha256': sha256_bytes(raw),
                   'md5': hashlib.md5(raw).hexdigest()},
    'entries_total': len(entries),
    'files_total': sum(1 for e in entries if e['sha256']),
    'empty_dirs': sum(1 for e in entries if not e['sha256']),
    'uncompressed_bytes': sum(e['size'] for e in entries),
    'by_folder': dict(sorted(by_folder.items())),
    'by_pattern': dict(sorted(by_pattern.items())),
    'nested_zips': nested,
    'fit_classification': {k: {'count': v['count'], 'bytes': v['bytes'],
                               'time_created_range': [v['tc_min_iso'], v['tc_max_iso']],
                               'data_range': [v['ts_min_iso'], v['ts_max_iso']]}
                           for k, v in fit['by_type'].items()},
    'entries': entries,
}
json.dump(manifest, open(BASE / 'MANIFESTE.json', 'w'), indent=1)

# ---------- Résumé JSON ----------
hr = fit['hr_monitoring']
resume = {
    'export': {'zip_bytes': len(raw), 'sha256': manifest['export_zip']['sha256'],
               'entries': len(entries), 'uncompressed_bytes': manifest['uncompressed_bytes'],
               'data_cutoff': '2026-12-16 ~07:20 Europe/Paris (dernier monitoring_b)'},
    'fit_by_type': {k: v['count'] for k, v in fit['by_type'].items()},
    'hr_intraday_export': {
        'continuous_from': '2022-08-26', 'continuous_to': '2026-12-16 (partiel)',
        'days': hr['days_with_hr'], 'points_unique_ts': hr['total_points_unique_ts'],
        'points_per_day_median': hr['points_per_day']['median'],
        'sporadic_2016_days': hr['by_year']['2016']['days'],
        'sporadic_2016_points': hr['by_year']['2016']['points'],
        'gap': '2016-06-20 → 2022-08-25 sans FC monitoring'},
    'coherence': {k: coh[k] for k in coh if k not in ('new_vs_api',)},
    'new_vs_api': coh['new_vs_api'],
}
json.dump(resume, open(BASE / 'resume.json', 'w'), indent=1, default=str)

# ---------- Rapport ----------
def n(x):
    return f'{x:,}'.replace(',', ' ') if isinstance(x, (int, float)) else str(x)

c = coh
lines = []
A = lines.append
A('# Export complet Garmin — rapport de cohérence vs archive API')
A('')
A(f"Export du 17/12/2026 : {n(len(raw))} octets, SHA-256 `{manifest['export_zip']['sha256']}`, "
  f"{len(entries)} entrées ({manifest['files_total']} fichiers, {manifest['empty_dirs']} dossiers vides), "
  f"{n(manifest['uncompressed_bytes'])} octets décompressés. "
  "Données arrêtées au **16/12/2026 vers 07 h 20** (dernier fichier monitoring) : "
  "la journée du 16/12 est partielle dans l'export (502 pas contre 9 351 dans l'archive).")
A('')
A('## Réponse clé : FC intraday ancienne')
A('')
A(f"- **Oui, la série est là, en continu du 26/08/2022 au 16/12/2026** (partiel) : "
  f"{n(hr['days_with_hr'])} journées avec FC, {n(hr['total_points_unique_ts'])} points à timestamp unique, "
  f"médiane **{n(int(hr['points_per_day']['median']))} points/jour** (1 point/minute environ, "
  f"max {n(hr['points_per_day']['max'])}). Aucun jour manquant entre le 26/08/2022 et le 15/12/2026 "
  "(128 j en 2022 à partir du 26/08, 365/366/365 j en 2023-2025, 349 j pleins en 2026).")
A(f"- Avant : seulement {hr['by_year']['2016']['days']} journées sporadiques en 2016 "
  f"({hr['by_year']['2016']['points']} points, 19/02→19/06/2016), puis **rien du 20/06/2016 au 25/08/2022**. "
  "Les fichiers monitoring_b remontent au 31/10/2015 mais sans champ heart_rate avant 2016, "
  "et la FC continue démarre avec la montre actuelle le 26/08/2022 (même date que Body Battery/stress/SpO2 API).")
A("- Comparaison aux jours réhydratés/API : export 1 195 points le 17/12/2025 contre 712 côté API "
  "(échantillonnage 2 min) ; sur les 599 timestamps communs, 25 % de valeurs identiques, "
  "75 % à ±2 bpm, écart max 16 bpm : la série API est lissée/rééchantillonnée, "
  "l'export donne la valeur minute brute. Même constat le 18/12/2025 et le 15/12/2026.")
A(f"- Stress intraday (messages stress_level des monitoring_b) : {n(fit['stress_monitoring']['total_points'])} points, "
  f"{n(fit['stress_monitoring']['days'])} journées, 26/08/2022→16/12/2026.")
A('')
A('## Classification des FIT (19 383 fichiers, parseur binaire dédié, 0 erreur)')
A('')
A('| Type file_id | Fichiers | Taille | Plage time_created | Contenu notable |')
A('|---|---:|---:|---|---|')
notes = {
    'monitoring_b': 'monitoring + heart_rate + stress_level + messages propriétaires 233/297',
    'type_44': 'petits fichiers ~240 o, messages propriétaires 241/284/330/384 (depuis 26/08/2022)',
    'type_49': 'messages propriétaires 275/273/346/382 (depuis 26/08/2022)',
    'activity': 'record 2,17 M, gps_metadata, messages propriétaires 233',
    'type_41': 'très petits fichiers ~210 o, message propriétaire 217, sans time_created',
    'type_72': 'LhaBackup (sauvegarde métriques), 1 fichier',
}
for k, v in fit['by_type'].items():
    rng = f"{(v['tc_min_iso'] or '—')[:10]} → {(v['tc_max_iso'] or '—')[:10]}"
    if k == 'activity':
        rng = '2014→2026 (2 time_created aberrants 1991/2125)'
    A(f"| {k} | {n(v['count'])} | {v['bytes']/1e6:.1f} Mo | {rng} | {notes.get(k,'')} |")
A('')
A('Plus 21 fichiers .gpx et 1 .txt dans les archives UploadedFiles.')
A('')
A('## Cohérence par série (export vs archive API)')
A('')
A('| Série | Export | Archive API | Communs | Écarts |')
A('|---|---:|---:|---:|---|')
act = c['activities']
A(f"| Activités (résumés) | {n(act['export_summarized'])} | {n(act['archive'])} | 1 400 IDs identiques | "
  "distance (cm→m) et durée (ms→s) exactes sur les 1 400 |")
af = c['activity_fit']
A(f"| FIT d'activités | {n(af['export_activity_fit'])} | {n(af['archive_fit'])} | "
  f"{n(af['matched_by_session_start'])} appariés par heure de début | "
  f"**0 hash identique**, taille médiane ×{af['size_ratio_median']:.2f} "
  f"({af['export_bytes']/1e6:.0f} Mo vs {af['archive_bytes']/1e6:.0f} Mo) : FIT ré-encodés/enrichis par Garmin ; "
  "21 activités sans FIT dans l'export (les .gpx), l'archive API a un FIT pour les 1 400 |")
s = c['steps']
A(f"| Pas quotidiens (UDS vs daily) | {n(s['export_days'])} j | {n(s['archive_days'])} j | {n(s['common'])} | "
  f"{n(s['equal'])} identiques, 1 écart = 16/12 partiel ; **100 j absents de l'export : 20/02→30/05/2026** |")
A(f"| FC repos | {n(c['hr_resting_currentday']['export_days'])} j | {n(c['hr_resting_currentday']['archive_days'])} j | "
  f"{n(c['hr_resting_currentday']['common'])} | identique via `currentDayRestingHeartRate` "
  f"(le champ `restingHeartRate` UDS diffère de 1 bpm en médiane) ; archive seule : 148 j avant 26/08/2022 |")
A(f"| FC min/max jour | {n(c['hr_min']['export_days'])} j | {n(c['hr_min']['archive_days'])} j | {n(c['hr_min']['common'])} | "
  "écarts fréquents mais faibles (médiane 1-2 bpm, max 10/19) : définitions d'agrégation différentes |")
A(f"| Distance/calories jour | {n(c['distance_m']['export_days'])} j | {n(c['distance_m']['archive_days'])} j | "
  f"{n(c['distance_m']['common'])} | identiques hors 16/12 partiel ; export seul : 130 j dès 24/02/2014 "
  "(avant la première activité archivée) |")
sl = c['sleep']
A(f"| Sommeil | {n(sl['entries'])} entrées dès 31/10/2015, {n(sl['with_stages'])} avec stades | "
  f"{n(c['sleep_seconds']['archive_days'])} nuits dès 12/11/2015 | {n(c['sleep_seconds']['common'])} | "
  "durée totale identique à 60 s près sauf 1 nuit (12/01/2024, 2 h d'écart) ; profond/REM identiques ; "
  "archive seule : 264 nuits, surtout 2015-2016 sans stades dans l'export ; "
  f"scores {n(sl['with_scores'])} nuits, résumé SpO2 sommeil {n(sl['with_spo2_summary'])}, siestes {sl['with_naps']} |")
A(f"| Stress / Body Battery / respiration (jours) | {n(c['stress_days']['export'])} | {n(c['stress_days']['archive'])} | "
  f"{n(c['stress_days']['common'])} | archive seule : les mêmes 100 j 20/02→30/05/2026 absents de l'UDS ; "
  "Body Battery charged identique hors 16/12 partiel |")
A(f"| SpO2 jour | {n(c['uds_spo2']['days'])} j | {n(c['uds_spo2']['archive_days_with_measure'])} j | "
  f"{n(c['uds_spo2']['common'])} | ensembles identiques, 26/08/2022→11/05/2023 |")
h = c['hydration_ml']
A(f"| Hydratation | {n(c['hydration']['logs'])} logs, {n(h['export_days'])} j | {n(h['archive_days'])} j | {n(h['common'])} | "
  f"{n(h['equal'])} j identiques, 6 j exactement au double dans l'export (logs dupliqués : "
  f"{n(c['hydration']['logs'])} logs pour {n(c['hydration']['unique_uuids'])} uuid uniques) ; "
  "plage identique 26/08/2022→15/12/2026, donc l'archive API couvre bien au-delà du 01/06/2024 "
  "des saisies manuelles (logs d'activité inclus) |")
w = c['weight_g_vs_raw']
A(f"| Poids | {n(c['weight']['weight_entries'])} pesées, {n(w['export_days'])} j dès 10/08/2012 | "
  f"{n(c['weight_archive_raw']['unique_entries'])} pesées uniques, {n(w['archive_days'])} j dès 12/08/2014 | "
  f"{n(w['common'])} | valeurs identiques ; export seul : 4 j 2012-2014. "
  "**Bug archive : `daily.weight_g` est vide partout** (latestWeight est un dict dans build_sqlite.py), "
  "les bruts API sont corrects |")
A(f"| VO2max (MetricsMaxMetData) | {n(c['maxmet']['entries'])} entrées, {n(c['vo2max']['export_days'])} j dès 26/08/2022 | "
  f"{n(c['vo2max']['archive_days'])} j dès 14/11/2015 | {n(c['vo2max']['common'])} | "
  "écart médian 0,2, max 0,6 (export arrondi, archive précise) ; archive seule : 38 j avant 2022, "
  f"plus ActivityVo2Max export {c['activity_vo2max']['entries']} entrées 2015→2022 |")
fa = c['fitness_age_value']
A(f"| Âge fitness | {n(fa['export_days'])} entrées | {n(fa['archive_days'])} j | {n(fa['common'])} | "
  "valeurs identiques ; l'export n'a qu'environ 1 entrée sur 2 jours, l'archive API est quotidienne |")
A(f"| Nutrition | {n(c['nutrition']['entries'])} entrées 16/12/2025→16/12/2026 | API en échec (500) | — | "
  "**que l'objectif calorique MyFitnessPal, aucune calorie consommée** : rien à récupérer |")
A(f"| Tension artérielle | {c['blood_pressure']['entries']} mesures "
  f"{c['blood_pressure']['range'][0]}→{c['blood_pressure']['range'][1]} | absente de l'API | — | nouveau |")
A('')
A('## Ce que l\'export apporte et que l\'API n\'exposait pas')
A('')
nv = c['new_vs_api']
A(f"- **FC intraday minute 26/08/2022→16/12/2026** (1,83 M points) et stress intraday (1,66 M points) : "
  "le trou principal de l'archive API (série seulement depuis 01/08/2026 + 2 j réhydratés).")
A(f"- Records personnels : {nv['personal_records']['count']} ({nv['personal_records']['current']} actuels).")
A(f"- Équipement : {nv['gear']['count']} équipements (tous retirés), {nv['gear']['activity_links']} liens activité-équipement.")
A(f"- Tension artérielle : {c['blood_pressure']['entries']} mesures 2025-2026.")
A(f"- Entraînements sauvegardés : {nv['workouts_saved']} ; parcours : {nv['courses']} ; "
  f"objectifs utilisateur : {nv['user_goals']} ; instantanés santé : {nv['wellness_activities_health_snapshot']} ; "
  f"zones FC : {nv['heart_rate_zones_profiles']} profils, zones de puissance : {nv['power_zones_profiles']} ; "
  f"seuil lactique FC {nv['lactate_threshold'][0]['lactateThresholdHeartRate']} bpm ; "
  f"clubs de golf : {nv['golf_clubs']} (référentiel).")
A("- Historique biométrique : VO2max course dans userBioMetrics (497 entrées), taille (10), "
  "seuil lactique (7), classe d'activité (15) ; 4 pesées 2012-2014 antérieures à l'archive.")
A("- 130 journées UDS dès le 24/02/2014 (distance/calories) avant la première activité archivée (28/08/2014).")
A("- Fichiers propriétaires type_44 (4 611), type_49 (1 637), type_41 (582) depuis 2022 : "
  "contenu non documenté (messages 241/275/217…), probablement métriques montre (HRV/SpO2/respiration) "
  "sous forme brute ; non décodés ici.")
A("- Données de compte : profil, appareils, consentements, événements (6 819), images de profil — "
  "sans valeur d'archive santé, sensibles, à ne pas diffuser.")
A('')
A('## Limites et trous de l\'export')
A('')
A('- **100 journées UDS absentes : 20/02/2026 → 30/05/2026** (pas, stress, Body Battery, respiration, FC repos) '
  "alors que l'archive API les a et que les monitoring_b couvrent la période : trou côté agrégateur Garmin, "
  "pas côté montre.")
A('- Journée du 16/12/2026 partielle (arrêt ~07 h 20).')
A('- Sommeil sans stades avant le 01/05/2018 dans l\'export ; l\'archive API a 264 nuits de plus (2015-2016 surtout).')
A('- FIT d\'activités ré-encodés (×2,5 en taille, 0 identique) : ne pas remplacer les FIT originaux de l\'archive.')
A('- 6 journées d\'hydratation doublées ; nutrition vide de contenu ; âge fitness non quotidien.')
A('- FC monitoring absente avant 2016 et entre mi-2016 et août 2022 : aucune source ne la donnera, '
  'la montre de l\'époque ne l\'enregistrait pas en continu.')
A('')
A('## Recommandation d\'ingestion (à décider)')
A('')
A("1. Ingérer la FC intraday + stress intraday des monitoring_b 2022→2026 dans une table dédiée "
  "(1,83 M + 1,66 M points, ~1/min) : c'est le seul gros apport, il comble le trou pré-août 2026 "
  "sans réhydratation manuelle. Le passage quotidien API continue ensuite (série 2 min lissée) ; "
  "à terme, envisager de récupérer les monitoring_b récents autrement si la granularité minute compte.")
A("2. Ingérer les petits apports uniques : tension artérielle, records personnels, équipement + liens, "
  "4 pesées anciennes, 130 j UDS 2014, biométrie (VO2max course historique).")
A("3. Ne pas ingérer : UDS/sommeil/poids/VO2max/âge fitness (archive API égale ou supérieure, "
  "export troué de 100 j), FIT d'activités export (ré-encodés), nutrition (vide).")
A("4. Corriger au passage le bug `daily.weight_g` vide dans build_sqlite.py (bruts corrects).")
A('')
A('Fichiers : `MANIFESTE.json` (SHA-256 par entrée + inventaire), `resume.json` (chiffres clés), '
  '`coherence.json` et `fit-classification.json` (détail), scripts `analyse_fit.py`, `coherence.py`, '
  '`manifeste_rapport.py`. Aucune ingestion dans garmin.sqlite, passage quotidien inchangé.')
(BASE / 'RAPPORT-COHERENCE.md').write_text('\n'.join(lines) + '\n')
print('manifeste + rapport + resume écrits')
print(f"entrées {len(entries)}, dossiers vides {manifest['empty_dirs']}")
