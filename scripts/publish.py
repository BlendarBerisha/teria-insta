#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Publie sur Instagram (compte professionnel de Teria) les posts de queue/ arrivés à échéance.

API : Instagram API avec connexion unifiée (graph.facebook.com, jeton d'utilisateur système), publication de contenu.
Pour un jeton « Instagram Login » classique, mettre IG_BASE=https://graph.instagram.com/v23.0.
Aucune dépendance : bibliothèque standard seulement (pas d'installation, donc peu de minutes de CI).

Variables d'environnement (secrets GitHub, jamais dans le dépôt) :
  IG_ACCESS_TOKEN   jeton d'accès Instagram (obligatoire pour publier)
  IG_USER_ID        identifiant du compte Instagram (obligatoire avec un jeton d'utilisateur système)
  IG_API_VERSION    version de l'API (facultatif, v25.0 par défaut)
  GITHUB_REPOSITORY propriétaire/dépôt (fourni par GitHub Actions) pour construire les adresses des médias

Utilisation :
  python3 scripts/publish.py            publie ce qui est dû
  python3 scripts/publish.py --check    vérifie la file sans rien publier (fichiers, formats, légendes)
  python3 scripts/publish.py --dry-run  montre ce qui serait publié maintenant, sans appeler Instagram
  --now 2026-12-10T18:30:00+01:00       simule l'heure (essais)

Une entrée de queue/*.json :
  {"id": "...", "type": "carousel|image|reel|story", "publish_at": "2026-12-10T18:30:00+01:00",
   "media": ["media/.../01.jpg", ...], "caption": "...", "status": "pending"}
Statuts : pending -> publishing -> published | error | missed | cancelled.
Pas de nouvelle tentative automatique après « publishing » ou « error » : on évite tout doublon.
"""
import argparse, glob, json, os, struct, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUEUE = os.path.join(ROOT, "queue")
API_VERSION = os.environ.get("IG_API_VERSION", "v25.0")
BASE = os.environ.get("IG_BASE") or f"https://graph.facebook.com/{API_VERSION}"
GRACE = timedelta(hours=6)          # au-delà, un post en retard n'est plus publié (statut « missed »)
TYPES = {"carousel", "image", "reel", "story"}


def now_utc(arg=None):
    if arg:
        return datetime.fromisoformat(arg).astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def media_url(path):
    repo = os.environ.get("GITHUB_REPOSITORY", "BlendarBerisha/teria-insta")
    branch = os.environ.get("MEDIA_BRANCH", "main")
    return f"https://raw.githubusercontent.com/{repo}/{branch}/{urllib.parse.quote(path)}"


def jpeg_size(path):
    with open(path, "rb") as f:
        data = f.read()
    if data[:2] != b"\xff\xd8":
        return None
    i = 2
    while i < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def load_queue():
    items = []
    for p in sorted(glob.glob(os.path.join(QUEUE, "*.json"))):
        with open(p, encoding="utf-8") as f:
            items.append((p, json.load(f)))
    return items


def save(path, item):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(item, f, ensure_ascii=False, indent=2)
        f.write("\n")


def problems(item):
    """Liste des défauts d'une entrée (vide si publiable)."""
    out = []
    t = item.get("type")
    if t not in TYPES:
        out.append(f"type inconnu : {t}")
        return out
    try:
        datetime.fromisoformat(item["publish_at"])
    except Exception:
        out.append("publish_at absent ou illisible (attendu : 2026-12-10T18:30:00+01:00)")
    media = item.get("media") or []
    if not media:
        out.append("aucun média")
    if t == "carousel" and not 2 <= len(media) <= 10:
        out.append("un carrousel a de 2 à 10 médias")
    if t in ("image", "reel", "story") and len(media) != 1:
        out.append("un seul média attendu")
    for m in media:
        p = os.path.join(ROOT, m)
        if not os.path.isfile(p):
            out.append(f"fichier absent : {m}")
            continue
        ext = os.path.splitext(m)[1].lower()
        if t == "reel" or (t == "story" and ext == ".mp4"):
            if ext != ".mp4":
                out.append(f"vidéo attendue en .mp4 : {m}")
        else:
            if ext not in (".jpg", ".jpeg"):
                out.append(f"image attendue en JPEG (Instagram refuse le PNG) : {m}")
            else:
                size = jpeg_size(p)
                if not size:
                    out.append(f"JPEG illisible : {m}")
                else:
                    w, h = size
                    lo = 0.5 if t == "story" else 0.8     # une story accepte le 9:16 ; un post, 4:5 à 1,91:1
                    if not lo - 0.01 <= w / h <= 1.91 + 0.01:
                        out.append(f"proportions hors limites ({'9:16' if t == 'story' else '4:5'} à 1,91:1) : {m} ({w}x{h})")
    cap = item.get("caption", "")
    if len(cap) > 2200:
        out.append(f"légende trop longue : {len(cap)} caractères (max 2200)")
    if cap.count("#") > 30:
        out.append("plus de 30 hashtags")
    return out


class ApiError(Exception):
    pass


def call(method, path, token, params=None):
    params = dict(params or {})
    url = f"{BASE}/{path}"
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if method == "GET":
        if params:
            url += "?" + urllib.parse.urlencode(params)
    else:
        data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        raise ApiError(f"HTTP {e.code} sur {method} {path} : {body[:600]}")
    except urllib.error.URLError as e:
        raise ApiError(f"réseau sur {method} {path} : {e}")


def wait_ready(container, token, timeout=600):
    """Attend que le conteneur soit FINISHED (les vidéos peuvent prendre plusieurs minutes)."""
    t0 = time.time()
    while True:
        r = call("GET", container, token, {"fields": "status_code,status"})
        code = r.get("status_code")
        if code == "FINISHED":
            return
        if code in ("ERROR", "EXPIRED"):
            raise ApiError(f"conteneur {container} : {code} {r.get('status', '')}")
        if time.time() - t0 > timeout:
            raise ApiError(f"conteneur {container} : toujours « {code} » après {timeout} s")
        time.sleep(10)


def create_container(owner, token, params):
    return call("POST", f"{owner}/media", token, params)["id"]


def publish(item, token):
    owner = os.environ.get("IG_USER_ID") or "me"
    t, media, cap = item["type"], item["media"], item.get("caption", "")
    if t == "image":
        cid = create_container(owner, token, {"image_url": media_url(media[0]), "caption": cap})
    elif t == "carousel":
        kids = []
        for m in media:
            kids.append(create_container(owner, token, {"image_url": media_url(m), "is_carousel_item": "true"}))
        for k in kids:
            wait_ready(k, token)
        cid = create_container(owner, token, {"media_type": "CAROUSEL", "children": ",".join(kids), "caption": cap})
    elif t == "reel":
        cid = create_container(owner, token, {"media_type": "REELS", "video_url": media_url(media[0]), "caption": cap})
    else:  # story
        key = "video_url" if media[0].lower().endswith(".mp4") else "image_url"
        cid = create_container(owner, token, {"media_type": "STORIES", key: media_url(media[0])})
    item["container_id"] = cid
    wait_ready(cid, token)
    return cid


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--now")
    a = ap.parse_args()
    now = now_utc(a.now)
    items = load_queue()
    rc = 0

    if a.check:
        for p, it in items:
            pb = problems(it)
            print(("OK   " if not pb else "ERR  ") + os.path.basename(p) + f" [{it.get('status')}]")
            for x in pb:
                print("      -", x)
            rc |= 1 if pb else 0
        return rc

    token = os.environ.get("IG_ACCESS_TOKEN", "")
    for p, it in items:
        if it.get("status") != "pending":
            continue
        due = datetime.fromisoformat(it["publish_at"]).astimezone(timezone.utc)
        if due > now:
            continue
        name = os.path.basename(p)
        if now - due > GRACE:
            it["status"] = "missed"
            it["note"] = f"échéance dépassée de plus de 6 h le {now.isoformat(timespec='minutes')}"
            save(p, it)
            print(f"{name} : manqué")
            continue
        pb = problems(it)
        if pb:
            it["status"], it["note"] = "error", "; ".join(pb)
            save(p, it)
            print(f"{name} : refusé ({it['note']})")
            rc = 1
            continue
        if a.dry_run:
            print(f"{name} : serait publié ({it['type']}, {len(it['media'])} média(s))")
            continue
        if not token:
            print(f"{name} : IG_ACCESS_TOKEN absent, rien publié (statut inchangé)")
            rc = 1
            continue
        it["status"] = "publishing"          # écrit avant l'appel : jamais deux publications
        save(p, it)
        try:
            cid = publish(it, token)
            res = call("POST", f"{os.environ.get('IG_USER_ID') or 'me'}/media_publish", token, {"creation_id": cid})
            it["media_id"] = res["id"]
            try:
                it["permalink"] = call("GET", res["id"], token, {"fields": "permalink"}).get("permalink")
            except ApiError:
                pass
            it["status"] = "published"
            it["published_at"] = now_utc().isoformat(timespec="seconds")
            print(f"{name} : publié {it.get('permalink', '')}")
        except ApiError as e:
            it["status"], it["note"] = "error", str(e)
            print(f"{name} : ERREUR {e}")
            rc = 1
        save(p, it)
    return rc


if __name__ == "__main__":
    sys.exit(main())
