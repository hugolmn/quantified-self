"""Verrou d'exclusion partagé des passages Garmin (quotidien + révisions).

Les deux passages reconstruisent la même base SQLite et touchent les
mêmes bruts : ils ne doivent jamais tourner en même temps (le lundi,
le quotidien de 7 h peut encore tourner à 7 h 36). Verrou fichier
non bloquant : le second passage échoue proprement avec un message
explicite plutôt que de corrompre un état partagé ; le passage
suivant reprend le travail (tout est reprenable par fichier présent).
"""
import fcntl
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parent.parent  # pipelines/garmin
# Données personnelles gitignored, hors du repo public (modèle Spotify).
ROOT = CODE_ROOT.parents[1] / "data" / "garmin-archive"
LOCK_PATH = ROOT / "state" / ".garmin.lock"


class GarminLockBusy(RuntimeError):
    pass


def acquire():
    """Retourne le handle à garder ouvert pendant tout le passage."""
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    fh = open(LOCK_PATH, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        raise GarminLockBusy(
            "un autre passage Garmin est déjà en cours : passage sauté, "
            "repris au prochain créneau")
    return fh
