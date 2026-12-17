"""
Songwars - type beats fra YouTube.

Kun links og indlejring, aldrig download af lyd. En gang i doegnet soeger
`python app.py fetch-yt` YouTube Data API v3 efter "<genre> type beat" for
hver genre og gemmer video-id, titel og kanal. Siden /type-beats viser dem
under hver genre i YouTubes egen afspiller (youtube-nocookie.com), og
kanalnavnet linker til kanalen, saa produceren faar aeren.

    yt_beats    genre, video_id (unik), title, channel, channel_id,
                published_at, added_at, hidden (fjernet af admin)

Kvoten: hver soegning koster 100 af de 10.000 enheder YouTube giver om
dagen. Derfor maa kommandoen hoejst koere en gang i doegnet (meta-noeglen
yt_fetch_at); --force springer den graense over.

Noeglen kommer fra miljoevariablen YOUTUBE_API_KEY og skrives aldrig ud:
fejlbeskeder naevner kun YouTubes svar, ikke adressen der blev kaldt.
"""

import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from flask import Blueprint, flash, redirect, render_template, url_for

from admin import admin_required, is_admin
from core import now
from database import db

bp = Blueprint("typebeats", __name__)

API = "https://www.googleapis.com/youtube/v3/search"
EMBED = "https://www.youtube-nocookie.com/embed/"
WATCH = "https://www.youtube.com/watch?v="          # til admins "Tilfoej til Songwars"
CHANNEL = "https://www.youtube.com/channel/"
PER_SEARCH = 10            # maxResults pr. genre
SHOW_PER_GENRE = 12        # de nyeste pr. genre paa siden
MIN_GAP = 20 * 3600        # "en gang i doegnet", med luft til at cron driver lidt
VIDEO_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
CHANNEL_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
STOP_REASONS = {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded",
                "keyInvalid", "keyExpired", "accessNotConfigured", "forbidden"}

# Testene skifter den ud, saa intet rammer nettet.
_urlopen = urllib.request.urlopen


class FetchError(Exception):
    """En fejl der kan vises som den er - uden noeglen."""

    def __init__(self, message, stop=False):
        super().__init__(message)
        self.stop = stop       # True: de andre genrer vil fejle paa samme maade


def _reason(exc):
    """YouTubes egen grund (fx quotaExceeded) fra fejlsvarets JSON."""
    try:
        body = json.loads(exc.read().decode("utf-8", "replace"))
        errors = body.get("error", {}).get("errors") or [{}]
        return str(errors[0].get("reason") or body["error"].get("status") or "")[:60]
    except Exception:  # noqa: BLE001 - et uventet svar maa ikke vaelte koerslen
        return ""


def search(genre, key, since):
    """En soegning: de mest relevante type beats i genren fra det seneste aar."""
    params = {
        "part": "snippet",
        "q": "{0} type beat".format(genre),
        "type": "video",
        "videoEmbeddable": "true",      # kun videoer der maa vises paa andre sider
        "order": "relevance",
        "publishedAfter": since,
        "maxResults": str(PER_SEARCH),
        "key": key,
    }
    req = urllib.request.Request(API + "?" + urllib.parse.urlencode(params),
                                 headers={"Accept": "application/json", "User-Agent": "songwars"})
    try:
        with _urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        reason = _reason(exc)
        raise FetchError("YouTube svarede {0}{1}.".format(exc.code, " (" + reason + ")" if reason else ""),
                         stop=reason in STOP_REASONS or exc.code in (400, 401, 403))
    except (urllib.error.URLError, OSError) as exc:
        # Kun typen: en URLError kan i sjaeldne tilfaelde baere adressen med noeglen.
        raise FetchError("Kunne ikke naa YouTube ({0}).".format(type(exc).__name__), stop=True)
    except ValueError:
        raise FetchError("YouTube svarede med noget der ikke er JSON.")


def parse(data):
    """Videoerne i et soegesvar. Titler og kanalnavne kommer HTML-kodede
    (&amp;, &#39;) og afkodes; alt der ikke ligner et rigtigt id, springes over."""
    out = []
    for item in (data or {}).get("items", []):
        try:
            vid = item["id"]["videoId"]
            sn = item["snippet"]
        except (KeyError, TypeError):
            continue
        if not isinstance(vid, str) or not VIDEO_RE.match(vid):
            continue
        channel_id = str(sn.get("channelId") or "")
        out.append({
            "video_id": vid,
            "title": html.unescape(str(sn.get("title") or ""))[:200] or "Uden titel",
            "channel": html.unescape(str(sn.get("channelTitle") or ""))[:100] or "Ukendt kanal",
            "channel_id": channel_id if CHANNEL_RE.match(channel_id) else "",
            "published_at": str(sn.get("publishedAt") or "")[:40],
        })
    return out


def _last_run(conn):
    row = conn.execute("SELECT value FROM meta WHERE key = 'yt_fetch_at'").fetchone()
    try:
        return float(row["value"]) if row else 0.0
    except ValueError:
        return 0.0


def fetch_all(conn, key=None, force=False):
    """Soeg for hver genre og gem de nye. Returnerer (nye, kendte, fejl).

    Koerslen tælles, foer den foerste soegning: en der fejler halvvejs, har
    ogsaa brugt kvote."""
    key = (key if key is not None else os.environ.get("YOUTUBE_API_KEY", "")).strip()
    if not key:
        raise FetchError("YOUTUBE_API_KEY mangler i .env.", stop=True)
    t = now()
    last = _last_run(conn)
    if not force and last and t - last < MIN_GAP:
        hours = (t - last) / 3600
        raise FetchError("Koert for {0:.1f} timer siden. Hoejst en gang i doegnet "
                         "(--force springer graensen over).".format(hours), stop=True)
    conn.execute("INSERT INTO meta (key, value) VALUES ('yt_fetch_at', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (repr(t),))
    conn.commit()

    since = (datetime.fromtimestamp(t, timezone.utc) - timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")
    added = known = 0
    errors = []
    for genre in conn.execute("SELECT id, name FROM genres ORDER BY name").fetchall():
        try:
            videos = parse(search(genre["name"], key, since))
        except FetchError as exc:
            errors.append("{0}: {1}".format(genre["name"], exc))
            if exc.stop:
                break
            continue
        for v in videos:
            cur = conn.execute(
                "INSERT OR IGNORE INTO yt_beats (genre, video_id, title, channel, channel_id,"
                " published_at, added_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (genre["id"], v["video_id"], v["title"], v["channel"], v["channel_id"],
                 v["published_at"], t))
            if cur.rowcount:
                added += 1
            else:
                known += 1
        conn.commit()
    return added, known, errors


def cli(force=False):
    """`python app.py fetch-yt [--force]`. Exit 1, hvis intet lykkedes."""
    from database import connect
    conn = connect()
    try:
        added, known, errors = fetch_all(conn, force=force)
    except FetchError as exc:
        print("Type beats: " + str(exc))
        return 1
    finally:
        conn.close()
    print("Type beats: {0} nye, {1} kendte i forvejen.".format(added, known))
    for e in errors:
        print("  " + e)
    return 1 if errors and not added and not known else 0


@bp.get("/type-beats")
def page():
    conn = db()
    admin = is_admin()
    # Admin kan goere en type beat til et beat i hjulet. Det er admins
    # almindelige hentning fra YouTube (admin.admin_youtube), som henter
    # lyden - listen her henter aldrig noget selv.
    in_wheel = fetching = set()
    if admin:
        in_wheel = {r["source"][len("youtube:"):] for r in conn.execute(
            "SELECT source FROM beats WHERE source LIKE 'youtube:%'")}
        fetching = {r["video"] for r in conn.execute(
            "SELECT video FROM imports WHERE status = 'running'")}
    genres = []
    for g in conn.execute("SELECT id, name FROM genres ORDER BY name").fetchall():
        rows = conn.execute(
            "SELECT id, video_id, title, channel, channel_id FROM yt_beats WHERE genre = ?"
            " AND hidden = 0 ORDER BY added_at DESC, published_at DESC LIMIT ?", (g["id"], SHOW_PER_GENRE)).fetchall()
        genres.append({"id": g["id"], "name": g["name"], "beats": [dict(
            r, embed=EMBED + r["video_id"], watch=WATCH + r["video_id"],
            channel_url=CHANNEL + r["channel_id"] if r["channel_id"] else "",
            in_wheel=r["video_id"] in in_wheel, fetching=r["video_id"] in fetching) for r in rows]})
    return render_template("typebeats.html", genres=genres, admin=admin,
                           any_beats=any(g["beats"] for g in genres))


@bp.post("/type-beats/<int:bid>/slet")
@admin_required
def delete(bid):
    """Admin fjerner en video, der ikke hoerer til. Raekken bliver staaende
    som skjult, saa naeste koersel ikke finder den igen."""
    db().execute("UPDATE yt_beats SET hidden = 1 WHERE id = ?", (bid,))
    db().commit()
    flash("Videoen er fjernet fra listen.")
    return redirect(url_for("typebeats.page"))
