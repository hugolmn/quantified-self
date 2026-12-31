#!/usr/bin/env python3
"""Cohérence export Garmin vs archive API (garmin.sqlite + raw/). Sortie JSON agrégée."""
import zipfile, io, json, sqlite3, hashlib, collections, statistics, os, glob
from datetime import datetime, timezone
from analyse_fit import parse_fit, local_date

from pathlib import Path
BASE = str(Path(__file__).resolve().parents[4] / 'data' / 'garmin-archive')
EXPORT = f'{BASE}/data/export/garmin-export-2026-12-17.zip'
z = zipfile.ZipFile(EXPORT)

def load(pat):
    out = []
    for n in sorted(z.namelist()):
        if pat in n and n.endswith('.json'):
            d = json.loads(z.read(n))
            out += d if isinstance(d, list) else [d]
    return out

def load_inner(pat, key):
    out = []
    for n in sorted(z.namelist()):
        if pat in n and n.endswith('.json'):
            for item in json.loads(z.read(n)):
                out += item.get(key) or []
    return out

db = sqlite3.connect(f'file:{BASE}/data/processed/garmin.sqlite?mode=ro', uri=True)
db.row_factory = sqlite3.Row
daily = {r['date']: dict(r) for r in db.execute('select * from daily')}
R = {}

def cmp_series(name, exp, arc, tol=0):
    """exp/arc: dict date->valeur (non None)."""
    common = sorted(set(exp) & set(arc))
    diffs = [abs(exp[d] - arc[d]) for d in common]
    eq = sum(1 for x in diffs if x <= tol)
    R[name] = {
        'export_days': len(exp), 'archive_days': len(arc), 'common': len(common),
        'export_only': len(set(exp) - set(arc)), 'archive_only': len(set(arc) - set(exp)),
        'export_range': [min(exp), max(exp)] if exp else None,
        'archive_range': [min(arc), max(arc)] if arc else None,
        'equal': eq, 'diff': len(common) - eq,
        'max_abs_diff': max(diffs) if diffs else None,
        'median_abs_diff': statistics.median(diffs) if diffs else None,
        'export_only_sample': sorted(set(exp) - set(arc))[:5],
        'archive_only_sample': sorted(set(arc) - set(exp))[:5],
        'diff_sample': [(d, exp[d], arc[d]) for d in common if abs(exp[d]-arc[d]) > tol][:5],
    }
    return R[name]

# ---------- Activités ----------
summ = load_inner('summarizedActivities', 'summarizedActivitiesExport')
exp_ids = [a['activityId'] for a in summ]
arc_ids = [r[0] for r in db.execute('select activity_id from activities')]
R['activities'] = {
    'export_summarized': len(summ), 'export_unique_ids': len(set(exp_ids)),
    'archive': len(arc_ids),
    'export_only_ids': sorted(set(exp_ids) - set(arc_ids)),
    'archive_only_ids': sorted(set(arc_ids) - set(exp_ids)),
    'export_range': [datetime.fromtimestamp(min(a['startTimeLocal'] for a in summ)/1000,
                                            tz=timezone.utc).date().isoformat(),
                     datetime.fromtimestamp(max(a['startTimeLocal'] for a in summ)/1000,
                                            tz=timezone.utc).date().isoformat()],
    'types': dict(collections.Counter(a.get('activityType') for a in summ).most_common()),
}
# champs comparés sur IDs communs
arc_act = {r['activity_id']: dict(r) for r in db.execute(
    'select activity_id,start_local,distance_m,duration_s from activities')}
dist_diff = dur_diff = 0; dist_max = 0
for a in summ:
    b = arc_act.get(a['activityId'])
    if not b:
        continue
    if a.get('distance') is not None and b['distance_m'] is not None:
        if abs(a['distance']/100 - b['distance_m']) > 1:
            dist_diff += 1; dist_max = max(dist_max, abs(a['distance']/100-b['distance_m']))
    if a.get('duration') is not None and b['duration_s'] is not None:
        if abs(a['duration']/1000 - b['duration_s']) > 1:
            dur_diff += 1
R['activities'].update({'distance_diff_gt1m': dist_diff, 'distance_max_diff_m': dist_max,
                        'duration_diff_gt1s': dur_diff})

# FIT d'activités: hash export vs archive
fit_cls = json.load(open(f'{BASE}/data/export/fit-classification.json'))
exp_fit_hashes = collections.Counter(f['sha256'] for f in fit_cls['activity_fits'])
arc_fit = {}
for aid, sha, size in db.execute('select activity_id,fit_sha256,fit_size from activities'):
    arc_fit[sha] = aid
common_hash = set(exp_fit_hashes) & set(arc_fit)
R['activity_fit'] = {
    'export_activity_fit': len(fit_cls['activity_fits']),
    'archive_fit': len(arc_fit),
    'identical_hash': len(common_hash),
    'export_only_hash': len(set(exp_fit_hashes) - set(arc_fit)),
    'archive_only_hash': len(set(arc_fit) - set(exp_fit_hashes)),
    'archive_only_activity_ids_sample': sorted(arc_fit[h] for h in set(arc_fit)-set(exp_fit_hashes))[:25],
}
# GPX dans l'export
gpx = []
for part in sorted(n for n in z.namelist() if n.endswith('.zip')):
    zz = zipfile.ZipFile(io.BytesIO(z.read(part)))
    gpx += [i.filename for i in zz.infolist() if i.filename.lower().endswith(('.gpx', '.txt'))]
R['activity_fit']['gpx_txt_in_export'] = len(gpx)

# ---------- UDS vs daily ----------
uds_list = load('UDSFile')
uds = {}
for u in uds_list:
    uds[u['calendarDate']] = u  # doublons éventuels: dernier gagne
R['uds'] = {'entries': len(uds_list), 'unique_days': len(uds),
            'range': [min(uds), max(uds)]}
def arc_col(col):
    return {d: r[col] for d, r in daily.items() if r[col] is not None}
cmp_series('steps', {d: u['totalSteps'] for d, u in uds.items() if u.get('totalSteps') is not None},
           arc_col('steps'))
cmp_series('hr_resting', {d: u['restingHeartRate'] for d, u in uds.items()
                          if u.get('restingHeartRate') is not None}, arc_col('hr_resting'))
cmp_series('hr_min', {d: u['minHeartRate'] for d, u in uds.items()
                      if u.get('minHeartRate') is not None}, arc_col('hr_min'))
cmp_series('hr_max', {d: u['maxHeartRate'] for d, u in uds.items()
                      if u.get('maxHeartRate') is not None}, arc_col('hr_max'))
cmp_series('distance_m', {d: (u.get('wellnessDistanceMeters') or u.get('totalDistanceMeters'))
                          for d, u in uds.items()
                          if (u.get('wellnessDistanceMeters') or u.get('totalDistanceMeters')) is not None},
           arc_col('steps_distance_m'), tol=1)
cmp_series('calories_total', {d: u['totalKilocalories'] for d, u in uds.items()
                              if u.get('totalKilocalories') is not None},
           arc_col('calories_total'), tol=1)
# stress / body battery / respiration / spo2 dans UDS (structures imbriquées)
def nested(u, key, sub):
    v = u.get(key)
    return v.get(sub) if isinstance(v, dict) else None
for label, key, subs in [('uds_allDayStress', 'allDayStress', None),
                         ('uds_bodyBattery', 'bodyBattery', None),
                         ('uds_respiration', 'respiration', None),
                         ('uds_hydration', 'hydration', None)]:
    days = [d for d, u in uds.items() if isinstance(u.get(key), dict) and u[key]]
    keys = collections.Counter()
    for d in days:
        keys.update(uds[d][key].keys())
    R[label] = {'days_nonempty': len(days),
                'range': [min(days), max(days)] if days else None,
                'keys': dict(keys.most_common(15))}
spo2_days = [d for d, u in uds.items() if u.get('averageSpo2Value') is not None]
R['uds_spo2'] = {'days': len(spo2_days),
                 'range': [min(spo2_days), max(spo2_days)] if spo2_days else None}
# archive SpO2 (health_day)
arc_spo2 = set()
for date, raw in db.execute("select date,raw_json from health_day where endpoint like '%spo2%'"):
    d = json.loads(raw)
    if d.get('averageSpO2') or d.get('spO2HourlyAverages') or d.get('latestSpO2'):
        arc_spo2.add(date)
R['uds_spo2'].update({'archive_days_with_measure': len(arc_spo2),
                      'common': len(set(spo2_days) & arc_spo2),
                      'export_only': len(set(spo2_days) - arc_spo2),
                      'archive_only': len(arc_spo2 - set(spo2_days))})

# ---------- Sommeil ----------
sleep_list = load('sleepData')
sleep = {}
for s in sleep_list:
    sleep[s['calendarDate']] = s
def sleep_total(s):
    vals = [s.get(k) for k in ('deepSleepSeconds', 'lightSleepSeconds',
                               'remSleepSeconds', 'awakeSleepSeconds')]
    return sum(v for v in vals if v) if any(vals) else None
R['sleep'] = {'entries': len(sleep_list), 'unique_days': len(sleep),
              'range': [min(sleep), max(sleep)],
              'with_stages': sum(1 for s in sleep.values() if sleep_total(s)),
              'with_scores': sum(1 for s in sleep.values() if s.get('sleepScores')),
              'with_spo2_summary': sum(1 for s in sleep.values() if s.get('spo2SleepSummary')),
              'with_naps': sum(1 for s in sleep.values() if s.get('napList'))}
cmp_series('sleep_seconds',
           {d: (sleep_total(s) - (s.get('awakeSleepSeconds') or 0))
            for d, s in sleep.items() if sleep_total(s)},
           arc_col('sleep_seconds'), tol=60)
cmp_series('sleep_deep', {d: s['deepSleepSeconds'] for d, s in sleep.items()
                          if s.get('deepSleepSeconds') is not None},
           arc_col('sleep_deep_seconds'), tol=60)
cmp_series('sleep_rem', {d: s['remSleepSeconds'] for d, s in sleep.items()
                         if s.get('remSleepSeconds') is not None},
           arc_col('sleep_rem_seconds'), tol=60)

# ---------- Hydratation ----------
hyd = load('HydrationLogFile')
hyd_day = collections.defaultdict(float)
for h in hyd:
    hyd_day[h['calendarDate']] += h.get('valueInML') or 0
R['hydration'] = {'logs': len(hyd), 'sources': dict(collections.Counter(
    h.get('hydrationSource') for h in hyd))}
cmp_series('hydration_ml', dict(hyd_day), arc_col('hydration_ml'), tol=1)

# ---------- Poids / biométrie ----------
bio = load('userBioMetrics.json')
weights = []
for b in bio:
    w = (b.get('weight') or {}).get('weight')
    if w:
        weights.append((b['metaData']['calendarDate'][:10], w))
w_day = {}
for d, w in sorted(weights):
    w_day[d] = w
R['weight'] = {'biometric_entries': len(bio), 'weight_entries': len(weights),
               'weight_days': len(w_day),
               'range': [min(w_day), max(w_day)] if w_day else None,
               'other_fields': {k: sum(1 for b in bio if b.get(k))
                                for k in ('height', 'vo2MaxRunning', 'vo2MaxCycling',
                                          'lactateThresholdSpeed', 'activityClass')}}
cmp_series('weight_g', w_day, arc_col('weight_g'), tol=1)

# ---------- VO2max / max MET ----------
mm = load('MetricsMaxMetData')
mm_day = {}
for m in mm:
    if m.get('vo2MaxValue'):
        mm_day[m['calendarDate']] = m['vo2MaxValue']
R['maxmet'] = {'entries': len(mm), 'days': len(mm_day),
               'range': [min(mm_day), max(mm_day)] if mm_day else None,
               'sports': dict(collections.Counter(m.get('sport') for m in mm))}
cmp_series('vo2max', mm_day, arc_col('vo2max'), tol=0.05)
av = load('ActivityVo2Max')
R['activity_vo2max'] = {'entries': len(av),
                        'range': [min(a['calendarDate'] for a in av),
                                  max(a['calendarDate'] for a in av)] if av else None}

# ---------- Âge fitness ----------
fa = load('fitnessAgeData')
fa_day = {f['asOfDateGmt'][:10]: f.get('currentBioAge') for f in fa}
R['fitness_age'] = {'entries': len(fa), 'days': len(fa_day),
                    'range': [min(fa_day), max(fa_day)] if fa_day else None}
arc_fa = set()
for date, raw in db.execute("select date,raw_json from health_day where endpoint like '%age%'"):
    d = json.loads(raw)
    if d and (d.get('fitnessAge') is not None or d.get('currentBioAge') is not None
              or d.get('biometricVo2Max') is not None):
        arc_fa.add(date)
R['fitness_age'].update({'archive_days': len(arc_fa),
                         'common': len(set(fa_day) & arc_fa),
                         'export_only': len(set(fa_day) - arc_fa),
                         'archive_only': len(arc_fa - set(fa_day))})

# ---------- Nutrition / tension ----------
nut = load('nutritionLogs')
nut_real = [n for n in nut if (n.get('mfpCalorie') or {}).get('consumedCalories')
            or (n.get('mfpCalorie') or {}).get('totalCalories')]
R['nutrition'] = {'entries': len(nut),
                  'range': [min(n['calendarDate'] for n in nut),
                            max(n['calendarDate'] for n in nut)] if nut else None,
                  'keys_mfp': dict(collections.Counter(
                      k for n in nut for k in (n.get('mfpCalorie') or {}))),
                  'with_consumed': len(nut_real)}
bp = load('BloodPressure')
bp_dates = []
for b in bp:
    cd = b['metaData']['calendarDate']
    if isinstance(cd, list):
        bp_dates.append(f'{cd[0]:04d}-{cd[1]:02d}-{cd[2]:02d}')
    else:
        bp_dates.append(str(cd)[:10])
R['blood_pressure'] = {'entries': len(bp), 'range': [min(bp_dates), max(bp_dates)] if bp else None}

# ---------- Nouveautés API absentes ----------
pr = load_inner('personalRecord', 'personalRecords')
gear = load_inner('_gear', 'gearDTOS')
gear_act = {}
for n in z.namelist():
    if '_gear' in n:
        gear_act = json.loads(z.read(n))[0].get('gearActivityDTOs') or {}
workouts = load_inner('_workout', 'workoutList')
courses = load('courses')
goals = load('UserGoal')
well_act = load('wellnessActivities')
R['new_vs_api'] = {
    'personal_records': {'count': len(pr),
                         'current': sum(1 for p in pr if p.get('current')),
                         'types': dict(collections.Counter(
                             p.get('personalRecordType') for p in pr))},
    'gear': {'count': len(gear),
             'status': dict(collections.Counter(g.get('gearStatusName') for g in gear)),
             'gear_with_activities': len(gear_act),
             'activity_links': sum(len(v) for v in gear_act.values())},
    'workouts_saved': len(workouts),
    'courses': len(courses),
    'user_goals': len(goals),
    'wellness_activities_health_snapshot': len(well_act),
    'weekly_training_report_sections': len(load_inner('weekly_training_report',
                                                      'weeklyTrainingReportExport')),
    'heart_rate_zones_profiles': len(load('heartRateZones')),
    'power_zones_profiles': len(load('powerZones')),
    'lactate_threshold': load('bioMetrics_latest'),
    'golf_clubs': len((load('Golf-CLUB.json')[0].get('data') or [])) if load('Golf-CLUB.json') else 0,
}

# ---------- FC export vs API (jours réhydratés + récents) ----------
# extraire la série export pour quelques jours cibles en reparsant les monitoring_b
targets = {'2025-12-17', '2025-12-18', '2026-12-15'}
exp_hr = {t: {} for t in targets}
for part in sorted(n for n in z.namelist() if n.endswith('.zip')):
    zz = zipfile.ZipFile(io.BytesIO(z.read(part)))
    for info in zz.infolist():
        if not info.filename.lower().endswith('.fit'):
            continue
        r = parse_fit(zz.read(info.filename))
        if r['type'] != 32:
            continue
        for ts, bpm in r['hr']:
            d = local_date(ts)
            if d in targets:
                exp_hr[d][ts] = bpm
hr_cmp = {}
for t in sorted(targets):
    api_file = f'{BASE}/data/raw/rehydration/fc-intraday/{t}.json'
    if not os.path.exists(api_file):
        api_file = f'{BASE}/data/raw/health-jour/fc-intraday/{t}.json'
    api = {}
    if os.path.exists(api_file):
        d = json.load(open(api_file))
        for ts_ms, bpm in d.get('heartRateValues') or []:
            if bpm is not None:
                api[ts_ms // 1000] = bpm
    common = set(exp_hr[t]) & set(api)
    # API = échantillonnage 2 min; comparer aux timestamps communs exacts
    diffs = [abs(exp_hr[t][ts] - api[ts]) for ts in common]
    hr_cmp[t] = {'export_points_unique_ts': len(exp_hr[t]), 'api_points': len(api),
                 'common_timestamps': len(common),
                 'equal_bpm': sum(1 for x in diffs if x == 0),
                 'within_2bpm': sum(1 for x in diffs if x <= 2),
                 'max_diff': max(diffs) if diffs else None}
R['hr_export_vs_api'] = hr_cmp

# archive FC intraday API: jours avec série
api_hr_days = 0; api_hr_first = None; api_hr_last = None
for date, raw in db.execute("select date,raw_json from health_day where endpoint like '%fc%'"):
    d = json.loads(raw)
    vals = [v for _, v in (d.get('heartRateValues') or []) if v is not None]
    if len(vals) > 50:
        api_hr_days += 1
        api_hr_first = date if api_hr_first is None or date < api_hr_first else api_hr_first
        api_hr_last = date if api_hr_last is None or date > api_hr_last else api_hr_last
R['hr_archive_api'] = {'days_with_series_gt50pts': api_hr_days,
                       'first': api_hr_first, 'last': api_hr_last}

# ---------- Compléments ----------
# Poids archive depuis les bruts API (daily.weight_g est vide: latestWeight est un dict)
arc_w = {}
arc_w_entries = []
for (raw,) in db.execute("select raw_json from health_range where endpoint='poids-detail'"):
    for day in json.loads(raw).get('dailyWeightSummaries') or []:
        for m in day.get('allWeightMetrics') or []:
            if m.get('calendarDate') and m.get('weight'):
                arc_w_entries.append((m['calendarDate'], m['weight']))
                arc_w[m['calendarDate']] = m['weight']
R['weight_archive_raw'] = {'entries': len(arc_w_entries),
                           'unique_entries': len(set(arc_w_entries)),
                           'days': len(arc_w),
                           'range': [min(arc_w), max(arc_w)] if arc_w else None,
                           'daily_weight_g_nonnull': db.execute(
                               'select count(weight_g) from daily').fetchone()[0]}
cmp_series('weight_g_vs_raw', w_day, arc_w, tol=1)

# Âge fitness: valeurs export (currentBioAge) vs archive (fitnessAge)
arc_fa_val = {}
for date, raw in db.execute("select date,raw_json from health_day where endpoint='age-fitness'"):
    d = json.loads(raw)
    if d.get('fitnessAge') is not None:
        arc_fa_val[date] = d['fitnessAge']
cmp_series('fitness_age_value', {d: v for d, v in fa_day.items() if v is not None},
           arc_fa_val, tol=0.1)

# FC repos: champ UDS alternatif
cmp_series('hr_resting_currentday',
           {d: u['currentDayRestingHeartRate'] for d, u in uds.items()
            if u.get('currentDayRestingHeartRate') is not None},
           arc_col('hr_resting'))

# Stress / Body Battery / respiration: jours UDS vs archive
for label, key, col in [('stress_days', 'allDayStress', 'stress_avg'),
                        ('body_battery_days', 'bodyBattery', 'body_battery_max'),
                        ('respiration_days', 'respiration', 'respiration_avg')]:
    exp_days = {d for d, u in uds.items() if isinstance(u.get(key), dict) and u[key]}
    arc_days = set(arc_col(col))
    R[label] = {'export': len(exp_days), 'archive': len(arc_days),
                'common': len(exp_days & arc_days),
                'export_only': len(exp_days - arc_days),
                'archive_only': len(arc_days - exp_days),
                'archive_only_range': [min(arc_days-exp_days), max(arc_days-exp_days)]
                if arc_days - exp_days else None}
# valeurs Body Battery charged/drained/max UDS vs archive
bb_exp = {d: u['bodyBattery'].get('chargedValue') for d, u in uds.items()
          if isinstance(u.get('bodyBattery'), dict) and u['bodyBattery'].get('chargedValue') is not None}
cmp_series('body_battery_charged', bb_exp, arc_col('body_battery_charged'))

# Hydratation: doublons de logs dans l'export
hyd_keys = [(h['calendarDate'], h.get('timestampLocal'), h.get('valueInML'),
             h.get('hydrationSource')) for h in hyd]
R['hydration']['unique_log_keys'] = len(set(hyd_keys))
R['hydration']['unique_uuids'] = len(set((h.get('uuid') or {}).get('uuid') for h in hyd))

# FIT d'activités appariés par heure de début de session vs archive
arc_by_start = {}
for aid, start_gmt, size in db.execute(
        'select activity_id,start_gmt,fit_size from activities'):
    if start_gmt:
        ts = int(datetime.strptime(start_gmt, '%Y-%m-%d %H:%M:%S')
                 .replace(tzinfo=timezone.utc).timestamp())
        if ts:
            arc_by_start.setdefault(ts, []).append((aid, size))
matched = size_eq = 0
size_ratios = []
unmatched = 0
for f in fit_cls['activity_fits']:
    cands = arc_by_start.get(f.get('session_start') or -1)
    if not cands:
        unmatched += 1
        continue
    matched += 1
    aid, asize = cands[0]
    if asize == f['size']:
        size_eq += 1
    if asize:
        size_ratios.append(f['size'] / asize)
R['activity_fit'].update({
    'matched_by_session_start': matched, 'unmatched': unmatched,
    'same_size': size_eq,
    'size_ratio_median': statistics.median(size_ratios) if size_ratios else None,
    'export_bytes': sum(f['size'] for f in fit_cls['activity_fits']),
    'archive_bytes': db.execute('select sum(fit_size) from activities').fetchone()[0],
    'duplicate_hashes_export': len(fit_cls['activity_fits']) - len(exp_fit_hashes),
})

json.dump(R, open(f'{BASE}/data/export/coherence.json', 'w'), indent=1, default=str)
print(json.dumps(R, indent=1, default=str))
