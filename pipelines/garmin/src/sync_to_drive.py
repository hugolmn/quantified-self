#!/usr/bin/env python3
"""Synchro du projet garmin-archive vers Drive Muse/Garmin.

Miroir exact fichier par fichier (demandé par Hugo le 17/12/2026),
sauf data/raw/ : depuis le 19/12/2026, les ~15 200 bruts partent en
lots mensuels bundles/raw-AAAA-MM.tar.gz (voir bundle_garmin.py), la
limite du connecteur Drive étant en nombre de requêtes (~2 700-5 400
fichiers/jour observés). Les fichiers locaux ne changent pas. Le
reste — src/, state/, data/processed/, data/export/, README,
requirements, bundles/ (lots + manifeste) — garde le miroir exact.

Idempotent et reprenable : l'inventaire Drive est relu (pagination),
un fichier déjà présent avec le même MD5 est sauté, un fichier modifié
est mis à jour en place, un nouveau fichier est envoyé. Envois en
parallèle. Passage quotidien type : lot du mois en cours, manifeste,
base SQLite, état — quelques fichiers.

Corbeille (jamais suppression définitive) : le dossier Drive
data/raw/ de l'ancien miroir fichier-par-fichier est mis à la
corbeille en une requête dès que les lots mensuels sont vérifiés
côté Drive (aucune erreur d'envoi). Avec --prune, tout élément Drive
sans équivalent local part aussi à la corbeille.
Exclusions locales : __pycache__, *.pyc, data/raw/ (en lots).
"""
import hashlib
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parent.parent  # pipelines/garmin
ROOT = CODE_ROOT.parents[1] / "data" / "garmin-archive"  # données gitignored
# Layout Drive inchangé depuis la migration dans quantified-self
# (31/12/2026) : le code (pipelines/garmin/) et les données
# (data/garmin-archive/) sont fusionnés sous leurs anciens chemins
# relatifs (src/, data/, state/, bundles/, README...) pour que le
# miroir Muse/Garmin ne voie que les fichiers réellement modifiés.
MIRROR_ROOTS = (CODE_ROOT, ROOT)
DRIVE_FOLDER = "1O2l9j2M8EexjgR1KoMk6NWx7kwx3wPg7"  # Muse/Garmin
CLI = "/opt/hatch/bin/hatch_gws_cli"
FOLDER_MIME = "application/vnd.google-apps.folder"
EXCLUDE_DIRS = {"__pycache__", ".git", ".venv", ".ruff_cache", ".ty_cache",
                ".github", "tests", ".pytest_cache", "htmlcov", "scripts"}
EXCLUDE_FILES = {".pre-commit-config.yaml", ".editorconfig", ".gitattributes",
                 ".coverage",
                 # Diagnostic outputs: local only, never mirrored.
                 "last-run.json", "last-run.md", "last-run-daily.json",
                 "last-run-daily.md", "last-run-monday.json",
                 "last-run-monday.md", "runs.jsonl",
                 "bilan-quotidien.md", "bilan-lundi.md"}
WORKERS = 12
import time as _time
CLI_STATS = {"requests": 0, "latency_ms": 0.0, "errors": 0}


def run_cli(*args, timeout=900):
    CLI_STATS["requests"] += 1
    _t0 = _time.monotonic()
    try:
        proc = subprocess.run([CLI, "drive", *args], capture_output=True,
                              text=True, timeout=timeout)
    except BaseException:
        CLI_STATS["errors"] += 1
        raise
    finally:
        CLI_STATS["latency_ms"] += (_time.monotonic() - _t0) * 1000.0
    if proc.returncode != 0:
        CLI_STATS["errors"] += 1
        raise RuntimeError(
            f"CLI échec {' '.join(args[:3])} : "
            f"{proc.stderr.strip() or proc.stdout.strip()}")
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


def list_children(folder_id):
    """Tous les enfants directs, pagination comprise."""
    out, token = [], None
    while True:
        params = {"q": f"'{folder_id}' in parents and trashed=false",
                  "pageSize": 1000,
                  "fields": "nextPageToken,files(id,name,mimeType,size,md5Checksum)"}
        if token:
            params["pageToken"] = token
        data = run_cli("files", "list", "--params", json.dumps(params))
        out.extend(data.get("files", []))
        token = data.get("nextPageToken")
        if not token:
            return out


def local_inventory():
    """{chemin relatif Drive: Path} fusionnant code et données, hors
    data/raw/ (en lots mensuels dans bundles/) et exclusions."""
    items = {}
    for root in MIRROR_ROOTS:
        for p in sorted(root.rglob("*")):
            if any(part in EXCLUDE_DIRS for part in p.relative_to(root).parts):
                continue
            rel = str(p.relative_to(root))
            if rel == "data/raw" or rel.startswith("data/raw/"):
                continue
            if p.is_file() and p.name not in EXCLUDE_FILES and p.suffix not in (".pyc", ".pyo"):
                if rel in items:
                    raise RuntimeError(f"collision miroir Drive : {rel}")
                items[rel] = p
    return items


def drive_inventory():
    """Parcourt Drive : ({rel: fichier}, {rel_dossier: id})."""
    files, folders = {}, {"": DRIVE_FOLDER}
    queue = [""]
    while queue:
        rel = queue.pop()
        for f in list_children(folders[rel]):
            child = f"{rel}/{f['name']}" if rel else f["name"]
            if f["mimeType"] == FOLDER_MIME:
                folders[child] = f["id"]
                queue.append(child)
            else:
                files[child] = f
    return files, folders


def ensure_folders(local_files, folders):
    """Crée les dossiers Drive manquants (parents avant enfants)."""
    needed = set()
    for rel in local_files:
        parts = rel.split("/")[:-1]
        for i in range(len(parts)):
            needed.add("/".join(parts[:i + 1]))
    for rel in sorted(needed, key=lambda r: r.count("/")):
        if rel in folders:
            continue
        parent_rel, _, name = rel.rpartition("/")
        created = run_cli(
            "files", "create",
            "--params", json.dumps({"ignoreDefaultVisibility": True}),
            "--json", json.dumps({"name": name, "mimeType": FOLDER_MIME,
                                  "parents": [folders[parent_rel]]}))
        folders[rel] = created["id"]
    return folders


def md5_of(path):
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def mirror(prune=False, progress=True, exclude=()):
    # Lots mensuels des bruts d'abord : régénère ceux dont le contenu a
    # changé (mois en cours chaque jour ; mois fermé seulement si une
    # révision le touche, signalé dans les stats).
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import bundle_garmin
    bundle_stats = bundle_garmin.build_monthly_bundles(progress=progress)
    local = {r: pth for r, pth in local_inventory().items()
             if r not in set(exclude)}
    remote, folders = drive_inventory()
    folders = ensure_folders(local, folders)

    todo, skipped = [], 0
    for rel, path in local.items():
        ex = remote.get(rel)
        if ex and ex.get("md5Checksum") == md5_of(path):
            skipped += 1
        else:
            todo.append((rel, path, ex))

    def send(job):
        rel, path, ex = job
        if ex:
            run_cli("files", "update",
                    "--params", json.dumps({"fileId": ex["id"]}),
                    "--upload", str(path))
            return rel, "updated"
        parent_rel, _, name = rel.rpartition("/")
        run_cli("+upload", str(path), "--parent", folders[parent_rel],
                "--name", name)
        return rel, "uploaded"

    stats = {"uploaded": 0, "updated": 0, "skipped": skipped,
             "trashed": 0, "bytes": 0, "errors": [],
             "bundles": bundle_stats, "stopped_early": False,
             "not_attempted": 0, "drive_requests": 0, "drive_latency_ms": 0.0}
    # Arrêt net sur quota/rate-limit : ne pas brûler le quota restant
    # en tentant toute la liste (constaté les 18-19/12/2026). Les
    # envois déjà en vol se terminent ; les suivants ne partent pas.
    # Reprise au prochain passage via l'inventaire MD5.
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(_safe_send, send, j, stats): j for j in todo}
        done = 0
        for fut in as_completed(futures):
            rel, kind = fut.result()
            done += 1
            if kind:
                stats[kind] += 1
                stats["bytes"] += local[rel].stat().st_size
            if progress and done % 500 == 0:
                print(f"  miroir: {done}/{len(todo)}", flush=True)
            if not stats["stopped_early"] and any(
                    _is_quota_error(e["error"]) for e in stats["errors"]):
                stats["stopped_early"] = True
                for other in futures:
                    if other.cancel():
                        stats["not_attempted"] += 1

    # Ancien miroir brut fichier-par-fichier : corbeille du dossier
    # data/raw/ en une requête, seulement si tous les lots mensuels
    # sont bien arrivés (aucune erreur d'envoi).
    if not stats["errors"] and "data/raw" in folders:
        run_cli("files", "update",
                "--params", json.dumps({"fileId": folders["data/raw"]}),
                "--json", json.dumps({"trashed": True}))
        stats["trashed"] += 1
        stats["raw_folder_trashed"] = sum(
            1 for rel in remote if rel.startswith("data/raw/"))
        if progress:
            print(f"  corbeille: data/raw/ "
                  f"({stats['raw_folder_trashed']} fichiers bruts "
                  f"remplacés par les lots mensuels)", flush=True)

    if prune:
        # Éléments Drive sans équivalent local : corbeille, jamais
        # suppression définitive. Dossiers obsolètes après leurs fichiers.
        # (data/raw/ déjà traité ci-dessus en une requête.)
        local_dirs = set()
        for rel in local:
            parts = rel.split("/")[:-1]
            for i in range(len(parts)):
                local_dirs.add("/".join(parts[:i + 1]))
        extras = [(rel, f["id"]) for rel, f in remote.items()
                  if rel not in local
                  and not rel.startswith("data/raw/")]
        extras += [(rel, fid) for rel, fid in folders.items()
                   if rel and rel not in local_dirs
                   and rel != "data/raw"
                   and not rel.startswith("data/raw/")]
        for rel, fid in sorted(extras, key=lambda x: -x[0].count("/")):
            run_cli("files", "update",
                    "--params", json.dumps({"fileId": fid}),
                    "--json", json.dumps({"trashed": True}))
            stats["trashed"] += 1
            if progress:
                print(f"  corbeille: {rel}", flush=True)

    stats["drive_requests"] = CLI_STATS["requests"]
    stats["drive_latency_ms"] = round(CLI_STATS["latency_ms"], 3)
    stats["local_files"] = len(local)
    if progress:
        print(f"Miroir Drive: {len(local)} fichiers locaux, "
              f"envoyés {stats['uploaded']}, mis à jour {stats['updated']}, "
              f"inchangés {stats['skipped']}, corbeille {stats['trashed']}, "
              f"{stats['bytes'] / 1e6:.1f} Mo, erreurs {len(stats['errors'])}",
              flush=True)
    return stats


QUOTA_MARKERS = ("429", "quota", "rate limit", "rate_limit",
                 "connector_rate_limited", "provider_rate_limit_stop",
                 "daily limit", "userRateLimitExceeded",
                 "rateLimitExceeded")


def _is_quota_error(message):
    low = str(message).lower()
    return any(m.lower() in low for m in QUOTA_MARKERS)


def _safe_send(send, job, stats):
    try:
        return send(job)
    except Exception as e:  # reprenable : relancer le miroir suffit
        stats["errors"].append({"path": job[0], "error": str(e)[:200]})
        return job[0], None


def verify():
    """Compare inventaires local et Drive (chemins, tailles, MD5)."""
    local = local_inventory()
    remote, _folders = drive_inventory()
    missing = sorted(set(local) - set(remote))
    extra = sorted(set(remote) - set(local))
    differ = [rel for rel in sorted(set(local) & set(remote))
              if remote[rel].get("md5Checksum") != md5_of(local[rel])]
    return {"local": len(local), "remote": len(remote),
            "missing": missing, "extra": extra, "differ": differ}


if __name__ == "__main__":
    if "--dry-run" in sys.argv:
        inv = local_inventory()
        for rel in sorted(inv):
            print(rel)
        print(f"--dry-run : {len(inv)} fichiers, aucun appel Drive")
        sys.exit(0)
    if "--verify" in sys.argv:
        result = verify()
        print(json.dumps({k: (len(v) if isinstance(v, list) else v)
                          for k, v in result.items()}, indent=2))
        for key in ("missing", "extra", "differ"):
            for rel in result[key][:20]:
                print(key, rel)
        sys.exit(0 if not (result["missing"] or result["extra"]
                           or result["differ"]) else 1)
    stats = mirror(prune="--prune" in sys.argv)
    if stats["errors"]:
        print(json.dumps(stats["errors"][:20], indent=2))
        sys.exit(7 if any(_is_quota_error(e["error"]) for e in stats["errors"]) else 1)
