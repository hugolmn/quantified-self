#!/usr/bin/env python3
"""Parseur FIT rapide + classification des FIT de l'export Garmin.
Extrait par fichier: type file_id, time_created, comptes de messages,
points FC (monitoring.heart_rate) horodates, stress, hr.
Sortie: fit-classification.json (agrege, sans noms de fichiers personnels)."""
import zipfile, io, json, collections, statistics, hashlib, time
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

from pathlib import Path
ROOT = Path(__file__).resolve().parents[4] / 'data' / 'garmin-archive'
EXPORT = str(ROOT / 'data/export/garmin-export-2026-12-17.zip')
OUT = str(ROOT / 'data/export/fit-classification.json')
FIT_EPOCH = 631065600  # 1989-12-31 00:00 UTC
PARIS = ZoneInfo('Europe/Paris')

TYPE_NAMES = {1:'device',2:'settings',3:'sport',4:'activity',5:'workout',6:'course',
 7:'schedules',9:'weight',10:'totals',11:'goals',14:'blood_pressure',15:'monitoring_a',
 20:'activity_summary',28:'monitoring_daily',32:'monitoring_b',34:'segment',
 35:'segment_list',40:'exd_configuration'}
MSG_NAMES = {0:'file_id',20:'record',21:'event',23:'device_info',34:'activity',
 49:'file_creator',51:'blood_pressure',55:'monitoring',72:'training_file',78:'hrv',
 103:'monitoring_info',132:'hr',160:'gps_metadata',227:'stress_level',30:'weight_scale',
 18:'session',19:'lap',26:'workout',27:'workout_step',31:'course',32:'course_point',
 35:'software',37:'file_capabilities',38:'mesg_capabilities',39:'field_capabilities',
 207:'ohr_settings'}

# champs d'interet: (global, def_num)
WANT = {(0,0),(0,4),(55,253),(55,27),(55,26),(227,0),(227,1),(132,6),(132,253),
        (103,0),(103,1),(34,253),(18,253),(18,2),(20,253),(20,3),(78,0)}

_offset_cache = {}
def local_date(ts):
    """date locale Europe/Paris pour un timestamp unix (cache par jour UTC)."""
    d = ts // 86400
    off = _offset_cache.get(d)
    if off is None:
        dt = datetime.fromtimestamp(d*86400+43200, tz=timezone.utc).astimezone(PARIS)
        off = int(dt.utcoffset().total_seconds())
        _offset_cache[d] = off
    return datetime.fromtimestamp(ts+off, tz=timezone.utc).date().isoformat()

def parse_fit(data):
    """Retourne dict: type, time_created, msg_counts, hr_points [(ts,bpm)],
    stress_points, hr_msg_bpm count, ts_min, ts_max, erreur eventuelle."""
    res = {'type': None, 'time_created': None, 'msgs': collections.Counter(),
           'hr': [], 'stress': 0, 'stress_ts': [], 'hr_msg': 0,
           'session_start': None, 'record_count': 0,
           'ts_min': None, 'ts_max': None, 'error': None}
    if len(data) < 14 or data[8:12] != b'.FIT':
        res['error'] = 'header'; return res
    hdr = data[0]
    data_size = int.from_bytes(data[4:8], 'little')
    end = min(len(data), hdr + data_size)
    pos = hdr
    defs = {}  # local -> (global, total_size, {defnum:(offset,size,endian)})
    last_ts = None
    try:
        while pos < end:
            b = data[pos]; pos += 1
            if b & 0x80:  # compressed timestamp header
                local = (b >> 5) & 0x3
                offset = b & 0x1F
                if last_ts is not None:
                    ts = (last_ts & ~0x1F) | offset
                    if ts < last_ts:
                        ts += 0x20
                    last_ts = ts
                compressed = True
            elif b & 0x40:  # definition
                local = b & 0x0F
                arch = data[pos+1]
                endian = 'big' if arch else 'little'
                gnum = int.from_bytes(data[pos+2:pos+4], endian)
                nfields = data[pos+4]
                pos += 5
                fields = {}
                off = 0
                for _ in range(nfields):
                    fnum, fsize = data[pos], data[pos+1]
                    if (gnum, fnum) in WANT:
                        fields[fnum] = (off, fsize, endian)
                    off += fsize
                    pos += 3
                if b & 0x20:  # developer fields
                    ndev = data[pos]; pos += 1
                    for _ in range(ndev):
                        off += data[pos+1]
                        pos += 3
                defs[local] = (gnum, off, fields)
                continue
            else:
                local = b & 0x0F
                compressed = False
            d = defs.get(local)
            if d is None:
                res['error'] = 'undef_local'; break
            gnum, size, fields = d
            start = pos
            pos += size
            if pos > end + 2:
                res['error'] = 'overflow'; break
            res['msgs'][gnum] += 1
            if not fields:
                continue
            def val(fnum):
                f = fields.get(fnum)
                if f is None:
                    return None
                o, s, e = f
                return int.from_bytes(data[start+o:start+o+s], e)
            ts_field = val(253)
            if ts_field is not None and ts_field != 0xFFFFFFFF and ts_field > 0x10000000:
                last_ts = ts_field + FIT_EPOCH
            ts16 = val(26) if gnum == 55 else None
            if ts16 is not None and ts16 != 0xFFFF and last_ts is not None:
                fit_last = last_ts - FIT_EPOCH
                cand = (fit_last & ~0xFFFF) | ts16
                if cand < fit_last - 32768:
                    cand += 0x10000
                elif cand > fit_last + 32768:
                    cand -= 0x10000
                last_ts = cand + FIT_EPOCH
            cur_ts = last_ts
            if gnum == 0:
                t = val(0)
                if t is not None and t != 0xFF:
                    res['type'] = t
                tc = val(4)
                if tc and tc != 0xFFFFFFFF:
                    res['time_created'] = tc + FIT_EPOCH
            elif gnum == 55:
                hr = val(27)
                if hr is not None and hr != 0xFF and hr > 0 and cur_ts:
                    res['hr'].append((cur_ts, hr))
            elif gnum == 227:
                sv = val(0)
                st = val(1)
                if sv is not None and sv != 0x7FFF:
                    # sint16
                    if sv >= 0x8000:
                        sv -= 0x10000
                    if sv >= 0:
                        res['stress'] += 1
                        if st and st != 0xFFFFFFFF:
                            res['stress_ts'].append(st + FIT_EPOCH)
            elif gnum == 18:
                st = val(2)
                if st and st != 0xFFFFFFFF:
                    res['session_start'] = st + FIT_EPOCH
            elif gnum == 20:
                res['record_count'] += 1
            elif gnum == 132:
                bpm = val(6)
                if bpm is not None and bpm != 0xFF:
                    res['hr_msg'] += 1
            if cur_ts and gnum in (55, 20, 34, 18, 227):
                if res['ts_min'] is None or cur_ts < res['ts_min']:
                    res['ts_min'] = cur_ts
                if res['ts_max'] is None or cur_ts > res['ts_max']:
                    res['ts_max'] = cur_ts
    except Exception as e:
        res['error'] = type(e).__name__
    return res

def main():
    t0 = time.time()
    z = zipfile.ZipFile(EXPORT)
    by_type = {}
    hr_ts_by_day = collections.defaultdict(set)  # jour local -> timestamps FC uniques
    hr_raw_by_day = collections.Counter()
    hr_bpm_by_day = collections.defaultdict(list)  # pour min/max jour (echantillon borne)
    stress_by_day = collections.Counter()
    activity_fits = []  # (sha256, size, time_created) pour comparaison archive
    errors = collections.Counter()
    total = 0
    for part in sorted(n for n in z.namelist() if n.endswith('.zip')):
        zz = zipfile.ZipFile(io.BytesIO(z.read(part)))
        for info in zz.infolist():
            if not info.filename.lower().endswith('.fit'):
                continue
            total += 1
            data = zz.read(info.filename)
            r = parse_fit(data)
            if r['error']:
                errors[r['error']] += 1
            t = r['type']
            name = TYPE_NAMES.get(t, f'type_{t}')
            e = by_type.setdefault(name, {'count': 0, 'bytes': 0, 'msgs': collections.Counter(),
                'tc_min': None, 'tc_max': None, 'ts_min': None, 'ts_max': None,
                'hr_points': 0, 'stress_points': 0, 'hr_msg_bpm': 0, 'files_with_hr': 0})
            e['count'] += 1
            e['bytes'] += info.file_size
            for g, c in r['msgs'].items():
                e['msgs'][MSG_NAMES.get(g, f'unknown_{g}')] += c
            for key, v in (('tc_min', r['time_created']), ('ts_min', r['ts_min'])):
                if v and (e[key] is None or v < e[key]):
                    e[key] = v
            for key, v in (('tc_max', r['time_created']), ('ts_max', r['ts_max'])):
                if v and (e[key] is None or v > e[key]):
                    e[key] = v
            e['hr_points'] += len(r['hr'])
            e['stress_points'] += r['stress']
            e['hr_msg_bpm'] += r['hr_msg']
            if r['hr']:
                e['files_with_hr'] += 1
            if name == 'activity':
                activity_fits.append({'sha256': hashlib.sha256(data).hexdigest(),
                                      'size': info.file_size,
                                      'time_created': r['time_created'],
                                      'session_start': r['session_start'],
                                      'record_count': r['record_count']})
            for ts, bpm in r['hr']:
                d = local_date(ts)
                hr_raw_by_day[d] += 1
                hr_ts_by_day[d].add(ts)
                lst = hr_bpm_by_day[d]
                if len(lst) < 4:
                    lst.append(bpm)
                else:
                    if bpm < lst[0]: lst[0] = bpm
                    if bpm > lst[1]: lst[1] = bpm
            for ts in r['stress_ts']:
                stress_by_day[local_date(ts)] += 1
    # agregats FC par jour
    hr_by_day = {d: len(s) for d, s in hr_ts_by_day.items()}
    days = sorted(hr_by_day)
    counts = [hr_by_day[d] for d in days]
    by_year = {}
    for d in days:
        y = by_year.setdefault(d[:4], {'days': 0, 'points': 0})
        y['days'] += 1; y['points'] += hr_by_day[d]
    by_month = {}
    for d in days:
        m = by_month.setdefault(d[:7], {'days': 0, 'points': 0})
        m['days'] += 1; m['points'] += hr_by_day[d]
    # trous > 7 jours entre jours avec FC
    gaps = []
    prev = None
    for d in days:
        cur = datetime.fromisoformat(d).date()
        if prev and (cur - prev).days > 7:
            gaps.append({'from': prev.isoformat(), 'to': cur.isoformat(),
                         'days': (cur - prev).days - 1})
        prev = cur
    def iso(ts):
        return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(PARIS).isoformat() if ts else None
    out = {
        'total_fit': total,
        'parse_seconds': round(time.time() - t0, 1),
        'errors': dict(errors),
        'by_type': {k: {**{kk: vv for kk, vv in v.items() if kk != 'msgs'},
                        'msgs': dict(v['msgs'].most_common()),
                        'tc_min_iso': iso(v['tc_min']), 'tc_max_iso': iso(v['tc_max']),
                        'ts_min_iso': iso(v['ts_min']), 'ts_max_iso': iso(v['ts_max'])}
                    for k, v in sorted(by_type.items(), key=lambda x: -x[1]['count'])},
        'hr_monitoring': {
            'days_with_hr': len(days),
            'first_day': days[0] if days else None,
            'last_day': days[-1] if days else None,
            'total_points_unique_ts': sum(counts),
            'total_points_raw': sum(hr_raw_by_day.values()),
            'points_per_day': {'median': statistics.median(counts) if counts else None,
                               'min': min(counts) if counts else None,
                               'max': max(counts) if counts else None,
                               'mean': round(statistics.mean(counts), 1) if counts else None},
            'by_year': by_year,
            'by_month': by_month,
            'gaps_over_7d': gaps,
            'days_counts': {d: hr_by_day[d] for d in days},
        },
        'stress_monitoring': {
            'days': len(stress_by_day),
            'first_day': min(stress_by_day) if stress_by_day else None,
            'last_day': max(stress_by_day) if stress_by_day else None,
            'total_points': sum(stress_by_day.values()),
        },
        'activity_fits': activity_fits,
    }
    with open(OUT, 'w') as f:
        json.dump(out, f, indent=1)
    print(json.dumps({k: v for k, v in out.items()
                      if k not in ('activity_fits',)}, indent=1)[:6000])
    print('activity_fits:', len(activity_fits))

if __name__ == '__main__':
    main()
