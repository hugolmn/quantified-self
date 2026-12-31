#!/usr/bin/env python3
"""Regroupe les bruts Garmin (data/raw/) en lots mensuels tar.gz.

Décision de Hugo le 19/12/2026 : côté Drive, les ~15 200 fichiers bruts
partent en lots mensuels (bundles/raw-AAAA-MM.tar.gz) au lieu d'un miroir
fichier par fichier, la limite du connecteur Drive étant en nombre de
requêtes. Les fichiers locaux ne changent pas. Le reste du projet
(src/, state/, data/processed/, data/export/, README, requirements,
bundles/) garde le miroir exact via sync_to_drive.py.

Règle d'affectation au mois (date du contenu, jamais date de fichier) :
- incremental/<AAAA-MM-JJ>/...        -> mois du dossier jour
- health-jour/<type>/<AAAA-MM-JJ>.json, rehydration/.../<AAAA-MM-JJ>.json
                                       -> mois du nom
- snapshots/<nom>_<AAAA-MM-JJ>.json    -> mois du nom
- activities/search/<début>_<fin>.json -> mois de début de plage
- health/<type>/<début>_<fin>.json     -> mois de début de plage
  (plages de 28 jours à ~1 an, fichier indivisible)
- activities/detail|workouts/<id>.json, fit/<id>.zip
                                       -> mois de startTimeLocal de
                                          l'activité (lu dans le détail)
- activities/revisions/<id>/<AAAA-MM-JJ>[.json|.fit.zip]
                                       -> mois du constat de révision
- tout autre fichier : date AAAA-MM-JJ trouvée dans le chemin, sinon
  erreur explicite (aucun brut perdu en silence).

Mois fermés : lots immuables, régénérés seulement si leur contenu a
changé (révision détectée touchant ce mois) — signalé dans le résultat.
Mois en cours : régénéré dès que son contenu change (chaque passage
quotidien en pratique). Lots déterministes (tri, mtime=0) : même
contenu = même SHA-256, donc pas de ré-envoi Drive inutile.

Manifeste : bundles/MANIFESTE-MENSUEL.json (par lot : fichiers internes
avec taille et SHA-256, taille et SHA-256 du lot). Vérification
d'exhaustivité intégrée : chaque fichier de data/raw/ est dans
exactement un lot.
"""
import gzip
import hashlib
import io
import json
import os
import re
import tarfile
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parent.parent  # pipelines/garmin
BASE = CODE_ROOT.parents[1] / "data" / "garmin-archive"
RAW = BASE / "data/raw"
OUT = BASE / "bundles"
MANIFEST = OUT / "MANIFESTE-MENSUEL.json"

DATE_RE = re.compile(r"(20\d\d)-(\d\d)-\d\d")


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def activity_months():
    """{activityId: 'AAAA-MM'} depuis startTimeLocal des détails."""
    months = {}
    detail_dir = RAW / "activities/detail"
    if detail_dir.exists():
        for p in detail_dir.glob("*.json"):
            try:
                d = json.loads(p.read_text())
                start = (d.get("summaryDTO") or {}).get("startTimeLocal") or ""
                if len(start) >= 7:
                    months[p.stem] = start[:7]
            except Exception:
                pass
    return months


def month_of(rel, act_months):
    """Mois 'AAAA-MM' d'un brut, chemin relatif à data/raw/."""
    parts = rel.split("/")
    if parts[0] == "incremental" and len(parts) > 1:
        return parts[1][:7]
    if parts[:2] == ["activities", "revisions"] and len(parts) > 3:
        m = DATE_RE.search(parts[3])
        if m:
            return f"{m.group(1)}-{m.group(2)}"
    if (parts[0] in ("activities", "fit") and len(parts) == 2) or \
       (parts[:2] in (["activities", "detail"], ["activities", "workouts"])
            and len(parts) == 3):
        stem = Path(parts[-1]).stem
        if stem in act_months:
            return act_months[stem]
        raise ValueError(f"activité sans date connue : {rel}")
    # Plages et journées : première date du chemin = début du contenu.
    m = DATE_RE.search(rel)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    raise ValueError(f"aucune date de contenu pour : {rel}")


def assign_months():
    """{mois: [chemins relatifs à la racine du projet]} + exhaustivité."""
    act_months = activity_months()
    by_month, seen = {}, []
    for p in sorted(RAW.rglob("*")):
        if not p.is_file():
            continue
        rel_raw = str(p.relative_to(RAW))
        month = month_of(rel_raw, act_months)
        by_month.setdefault(month, []).append(str(p.relative_to(BASE)))
        seen.append(rel_raw)
    total = sum(len(v) for v in by_month.values())
    assert total == len(seen), "affectation non exhaustive"
    return by_month


def write_bundle(month, rel_paths):
    """Écrit bundles/raw-<mois>.tar.gz de façon déterministe."""
    dest = OUT / f"raw-{month}.tar.gz"
    tmp_dest = dest.with_suffix(dest.suffix + ".tmp")
    inner = []
    with open(tmp_dest, "wb") as raw_fh:
        with gzip.GzipFile(filename="", mode="wb", compresslevel=6,
                           fileobj=raw_fh, mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w") as tar:
                for rel in sorted(rel_paths):
                    p = BASE / rel
                    data = p.read_bytes()
                    info = tarfile.TarInfo(rel)
                    info.size = len(data)
                    info.mtime = 0
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    info.mode = 0o644
                    tar.addfile(info, io.BytesIO(data))
                    inner.append({"path": rel, "size": len(data),
                                  "sha256": sha256_bytes(data)})
    try:
        os.replace(tmp_dest, dest)
    except BaseException:
        tmp_dest.unlink(missing_ok=True)
        raise
    return dest, inner


def build_monthly_bundles(progress=True):
    """Génère/régénère les lots dont le contenu a changé.

    Retourne un dict de stats, dont 'regenerated' (mois régénérés,
    mois fermés inclus = révision touchant un mois passé) et
    'raw_files' (total exhaustif).
    """
    OUT.mkdir(exist_ok=True)
    by_month = assign_months()
    old = {}
    if MANIFEST.exists():
        try:
            old = {b["month"]: b for b in
                   json.loads(MANIFEST.read_text()).get("bundles", [])}
        except Exception:
            old = {}
    current_month = datetime.now(ZoneInfo("Europe/Paris")).strftime("%Y-%m")
    bundles, regenerated = [], []
    for month in sorted(by_month):
        rel_paths = sorted(by_month[month])
        # Empreinte du contenu attendu, sans réécrire le lot.
        expected = [{"path": rel, "size": (BASE / rel).stat().st_size,
                     "sha256": sha256_file(BASE / rel)} for rel in rel_paths]
        prev = old.get(month)
        dest = OUT / f"raw-{month}.tar.gz"
        if prev and prev.get("inner_files") == expected and dest.exists() \
                and sha256_file(dest) == prev.get("sha256"):
            bundles.append(prev)
            continue
        dest, inner = write_bundle(month, rel_paths)
        assert inner == expected
        bundles.append({
            "month": month, "file": dest.name,
            "size": dest.stat().st_size, "sha256": sha256_file(dest),
            "inner_file_count": len(inner),
            "inner_total_bytes": sum(f["size"] for f in inner),
            "inner_files": inner,
        })
        regenerated.append(month)
        if progress:
            print(f"raw-{month}.tar.gz: {len(inner)} fichiers, "
                  f"{dest.stat().st_size/1e6:.2f} Mo"
                  f"{' (mois fermé régénéré)' if month < current_month else ''}")
    # Lots de mois disparus (ne devrait pas arriver) : signalés, pas
    # supprimés en silence.
    vanished = sorted(set(old) - set(by_month))
    manifest = {
        "dataset": "Garmin — bruts mensuels",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "note": "data/raw/ en lots mensuels tar.gz ; affectation par date "
                "du contenu ; voir src/bundle_garmin.py.",
        "raw_file_count": sum(b["inner_file_count"] for b in bundles),
        "bundles": bundles,
    }
    # Contract gate + reconciliation: raw = bundled + exclusions (none).
    import sys as _sys
    _sys.path.insert(0, str(CODE_ROOT))
    from contracts.validators import validate_raw_manifest
    _raw_total = sum(len(v) for v in by_month.values())
    _gate = validate_raw_manifest(manifest, raw_count=_raw_total, exclusions=())
    if not _gate.ok:
        raise SystemExit(5)
    if regenerated or vanished or not MANIFEST.exists():
        tmp_manifest = MANIFEST.with_suffix(MANIFEST.suffix + ".tmp")
        tmp_manifest.write_text(json.dumps(manifest, indent=2,
                                           ensure_ascii=False))
        try:
            os.replace(tmp_manifest, MANIFEST)
        except BaseException:
            tmp_manifest.unlink(missing_ok=True)
            raise
    stats = {
        "bundles": len(bundles),
        "raw_files": manifest["raw_file_count"],
        "bundles_bytes": sum(b["size"] for b in bundles),
        "regenerated": regenerated,
        "closed_months_regenerated": [m for m in regenerated
                                      if m < current_month],
        "vanished_months": vanished,
    }
    if progress:
        print(f"LOTS MENSUELS: {stats['raw_files']} bruts en "
              f"{stats['bundles']} lots, "
              f"{stats['bundles_bytes']/1e6:.1f} Mo, "
              f"régénérés {regenerated or 'aucun'}")
    return stats


def verify_bundles(sample_months=3):
    """Vérifie manifeste vs lots : comptes, hash des lots, et
    décompression comparée aux originaux sur un échantillon de mois."""
    manifest = json.loads(MANIFEST.read_text())
    problems = []
    by_month = assign_months()
    if manifest["raw_file_count"] != sum(len(v) for v in by_month.values()):
        problems.append("compte total manifeste != bruts présents")
    months = [b["month"] for b in manifest["bundles"]]
    sample = set(months[:1] + months[len(months)//2:len(months)//2+1]
                 + months[-1:]) if months else set()
    checked_inner = 0
    for b in manifest["bundles"]:
        dest = OUT / b["file"]
        if not dest.exists() or sha256_file(dest) != b["sha256"]:
            problems.append(f"lot absent ou hash différent : {b['file']}")
            continue
        if b["month"] in sample:
            with tarfile.open(dest, "r:gz") as tar:
                names = tar.getnames()
                if names != [f["path"] for f in b["inner_files"]]:
                    problems.append(f"contenu lot != manifeste : {b['file']}")
                for f in b["inner_files"]:
                    data = tar.extractfile(f["path"]).read()
                    if sha256_bytes(data) != f["sha256"] or \
                            data != (BASE / f["path"]).read_bytes():
                        problems.append(f"fichier différent : {f['path']}")
                    checked_inner += 1
    return {"problems": problems, "sample_months": sorted(sample),
            "inner_files_checked": checked_inner,
            "bundles": len(months),
            "raw_files": manifest["raw_file_count"]}


if __name__ == "__main__":
    import sys
    stats = build_monthly_bundles()
    if "--verify" in sys.argv:
        result = verify_bundles()
        print(json.dumps(result, indent=2, ensure_ascii=False))
        sys.exit(1 if result["problems"] else 0)
