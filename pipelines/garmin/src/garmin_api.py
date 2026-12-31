#!/usr/bin/env python3
"""Client minimal pour l'API personnelle Garmin Connect.

La clé personnelle reste dans le coffre Muse : seul un substitut (surrogate)
transite ici, remplacé par la vraie clé sur la requête sortante approuvée.
Le jeton JWT de 24 h obtenu en échange n'est gardé qu'en mémoire.
"""
import base64
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import dynamic_credential_entry, ensure_allowed_url

BASE = "https://personal.connectapi.garmin.com"
HOST = "personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirection refusée sur une requête authentifiée")


OPENER = urllib.request.build_opener(NoRedirect())
import time as _time
STATS = {"requests": 0, "latency_ms": 0.0, "errors": 0}


class GarminError(RuntimeError):
    def __init__(self, status, body):
        super().__init__(f"Garmin HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


def _request(method, path, headers, params=None):
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    ensure_allowed_url(url, [HOST])
    req = urllib.request.Request(url, method=method)
    for k, v in headers.items():
        req.add_header(k, v)
    req.add_header("Accept", "*/*")
    STATS["requests"] += 1
    _t0 = _time.monotonic()
    try:
        with OPENER.open(req, timeout=60) as resp:
            return resp.status, resp.headers.get_content_type(), resp.read()
    except urllib.error.HTTPError as e:
        STATS["errors"] += 1
        raise GarminError(e.code, e.read().decode("utf-8", "replace")) from None
    finally:
        STATS["latency_ms"] += (_time.monotonic() - _t0) * 1000.0


def exchange_token():
    """Échange la clé personnelle contre un JWT de 24 h (texte brut)."""
    entry = dynamic_credential_entry("custom.garmin")
    surrogate = str(entry["surrogate"]).strip()
    # La valeur stockée inclut le préfixe « ApiKey » exigé par Garmin :
    # la substitution du coffre remplace l'en-tête entier.
    status, _ctype, body = _request(
        "POST", TOKEN_PATH, {"Authorization": surrogate}
    )
    token = body.decode("utf-8").strip().strip('"')
    if status != 200 or token.count(".") != 2:
        raise RuntimeError(f"échange de jeton inattendu (HTTP {status})")
    return token


def token_expiry(token):
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    claims = json.loads(base64.urlsafe_b64decode(payload))
    exp = claims.get("exp")
    return datetime.fromtimestamp(exp, timezone.utc) if exp else None


class GarminClient:
    def __init__(self):
        self.token = exchange_token()

    def get_bytes(self, path, params=None):
        _status, ctype, body = _request(
            "GET", path, {"Authorization": f"Bearer {self.token}"}, params
        )
        return ctype, body

    def post_bytes(self, path, params=None):
        _status, ctype, body = _request(
            "POST", path, {"Authorization": f"Bearer {self.token}"}, params
        )
        return ctype, body

    def get_json(self, path, params=None):
        _ctype, body = self.get_bytes(path, params)
        return json.loads(body.decode("utf-8")) if body.strip() else None


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "test"
    client = GarminClient()
    exp = token_expiry(client.token)
    print(f"jeton OK, expire le {exp.isoformat() if exp else '?'}")
    if cmd == "test":
        acts = client.get_json(
            "/activitylist-service/activities/search/activities",
            {"start": 0, "limit": 1},
        )
        if acts:
            a = acts[0]
            print(json.dumps({
                "activityId": a.get("activityId"),
                "startTimeLocal": a.get("startTimeLocal"),
                "activityType": (a.get("activityType") or {}).get("typeKey"),
                "distance_m": a.get("distance"),
                "duration_s": a.get("duration"),
            }, ensure_ascii=False))
        else:
            print("aucune activité")


def probe():
    from datetime import date, timedelta
    client = GarminClient()
    today = date.today()
    week_ago = today - timedelta(days=6)
    oldest = client.get_json(
        "/activitylist-service/activities/search/activities",
        {"start": 0, "limit": 1, "sortBy": "startLocal", "sortOrder": "asc"},
    )
    if oldest:
        a = oldest[0]
        print("plus ancienne activité:", a.get("startTimeLocal"),
              (a.get("activityType") or {}).get("typeKey"), a.get("activityId"))
    checks = [
        ("résumés quotidiens", "/usersummary-service/v2/dailysummaries",
         {"startDate": str(week_ago), "endDate": str(today)}),
        ("sommeil", "/sleep-service/sleep/dailySleepSummariesByDate",
         {"startDate": str(week_ago), "endDate": str(today)}),
        ("HRV", f"/hrv-service/hrv/daily/{week_ago}/{today}", None),
        ("stress", f"/usersummary-service/stats/stress/daily/{week_ago}/{today}", None),
        ("pas", f"/usersummary-service/stats/steps/daily/{week_ago}/{today}", None),
        ("hydratation", f"/usersummary-service/stats/hydration/daily/{week_ago}/{today}", None),
        ("Body Battery", "/wellness-service/wellness/bodyBattery/reports/daily",
         {"startDate": str(week_ago), "endDate": str(today)}),
        ("poids", f"/weight-service/weight/range/{week_ago}/{today}", None),
        ("max MET", f"/metrics-service/metrics/maxmet/daily/{week_ago}/{today}", None),
        ("FC quotidienne", "/wellness-service/wellness/dailyHeartRate",
         {"date": str(today)}),
        ("SpO2", f"/wellness-service/wellness/daily/spo2acclimation/{today}", None),
        ("âge fitness", f"/fitnessage-service/fitnessage/v2/{today}", None),
        ("nutrition", f"/nutrition-service/food/logs/{today}", None),
        ("zones FC", "/biometric-service/heartRateZones/v2", None),
    ]
    for label, path, params in checks:
        try:
            data = client.get_json(path, params)
            if isinstance(data, list):
                info = f"{len(data)} éléments"
            elif isinstance(data, dict):
                info = "clés: " + ",".join(list(data)[:8])
            else:
                info = repr(data)[:60]
            print(f"{label}: OK, {info}")
        except Exception as e:
            print(f"{label}: ÉCHEC {e}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "probe":
        probe()
    else:
        main()
