"""
Songwars - Dagens udfordring.

Hver dag (dansk tid) et beat og et emne - det samme for alle. Man laver et
nummer og afleverer det inden midnat. Bagefter kan man hoere de andres og
give dem flammer. Kraever en konto: et nummer pr. konto pr. dag, og
numrene gemmes, til man selv sletter dem.

    daily           dagens beat og emne, trukket af den foerste der kigger
    daily_entries   numrene (data/daily/<hex>.mp3|wav)
    daily_votes     flammerne

De andres numre kan man foerst hoere, naar man selv har afleveret - eller
naar dagen er slut. Saa ingen laaner idéer.
"""

import os
import re
import secrets
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from flask import (
    Blueprint, abort, flash, jsonify, redirect, render_template, request,
    send_file, url_for,
)

import audio
from accounts import current_user
from admin import is_admin
from core import (
    BEATS, COLORS, DAILY, HEX_RE, MAX_UPLOAD, TOPICS, client_ip, fail, ms, now,
    remove_file, save_upload, too_many, wants_json,
)
from database import db, limited

bp = Blueprint("dagens", __name__)

TZ = ZoneInfo("Europe/Copenhagen")
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
MONTHS = ("januar", "februar", "marts", "april", "maj", "juni", "juli", "august",
          "september", "oktober", "november", "december")
HISTORY_DAYS = 14


def today():
    return datetime.fromtimestamp(now(), TZ).date()


def day_ends(day):
    """Midnat efter dagen, dansk tid, som tidsstempel."""
    nxt = datetime.combine(day + timedelta(days=1), datetime.min.time(), TZ)
    return nxt.timestamp()


def day_text(day):
    return "{0}. {1}".format(day.day, MONTHS[day.month - 1])


def parse_day(text):
    if not DAY_RE.fullmatch(text or ""):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def challenge(conn, day, create=False):
    """Dagens beat og emne. Trækkes foerste gang nogen kigger - et beat og
    et emne der ikke har vaeret brugt de sidste par uger, hvis det kan lade
    sig goere."""
    key = day.isoformat()
    row = conn.execute("SELECT * FROM daily WHERE day = ?", (key,)).fetchone()
    if row is not None or not create:
        return row
    beats = conn.execute("SELECT b.id, b.title, g.name AS genre FROM beats b"
                         " JOIN genres g ON g.id = b.genre_id").fetchall()
    if not beats:
        return None
    recent = conn.execute("SELECT beat_id, topic FROM daily ORDER BY day DESC LIMIT ?",
                          (HISTORY_DAYS,)).fetchall()
    used_beats = {r["beat_id"] for r in recent}
    used_topics = {r["topic"] for r in recent}
    rng = secrets.SystemRandom()
    beat = rng.choice([b for b in beats if b["id"] not in used_beats] or beats)
    topic = rng.choice([t for t in TOPICS if t not in used_topics] or list(TOPICS))
    conn.execute("INSERT OR IGNORE INTO daily (day, beat_id, genre_name, beat_title, topic, created_at)"
                 " VALUES (?,?,?,?,?,?)", (key, beat["id"], beat["genre"], beat["title"], topic, now()))
    conn.commit()
    # To paa samme tid: den der kom foerst, vandt (INSERT OR IGNORE).
    return conn.execute("SELECT * FROM daily WHERE day = ?", (key,)).fetchone()


def my_entry(conn, day, user):
    if user is None:
        return None
    return conn.execute("SELECT * FROM daily_entries WHERE day = ? AND user_id = ?",
                        (day.isoformat(), user["id"])).fetchone()


def may_listen(conn, day, user):
    """De andres numre: naar man selv har afleveret, eller naar dagen er slut."""
    if user is None:
        return False
    return day < today() or my_entry(conn, day, user) is not None


def entries(conn, day, user):
    """Dagens numre med flammer - bedste snit foerst."""
    rows = conn.execute(
        "SELECT e.*, u.name AS user_name, u.nick, u.avatar, u.color,"
        "  (SELECT AVG(flames) FROM daily_votes v WHERE v.entry_id = e.id) AS average,"
        "  (SELECT COUNT(*) FROM daily_votes v WHERE v.entry_id = e.id) AS votes,"
        "  (SELECT flames FROM daily_votes v WHERE v.entry_id = e.id AND v.user_id = ?) AS mine"
        " FROM daily_entries e JOIN users u ON u.id = e.user_id"
        " WHERE e.day = ? AND e.file != ''", (user["id"] if user else -1, day.isoformat())).fetchall()
    out = [{
        "id": r["id"],
        "name": r["nick"] or r["user_name"],
        "avatar": r["avatar"], "color": r["color"],
        "seconds": round(r["seconds"], 1),
        "url": url_for("dagens.track", entry=r["id"]),
        "average": round(r["average"], 2) if r["average"] is not None else None,
        "votes": r["votes"],
        "flames": r["mine"],
        "own": user is not None and r["user_id"] == user["id"],
        "at": r["uploaded_at"],
    } for r in rows]
    out.sort(key=lambda e: (e["average"] is None, -(e["average"] or 0), -e["votes"], e["at"]))
    place, last = 0, object()
    for i, e in enumerate(out, start=1):
        if e["average"] != last:
            place, last = i, e["average"]
        e["place"] = place if e["average"] is not None else None
    return out


def past_days(conn):
    return conn.execute(
        "SELECT d.day, d.topic, d.genre_name, COUNT(e.id) AS n FROM daily d"
        " LEFT JOIN daily_entries e ON e.day = d.day AND e.file != ''"
        " WHERE d.day < ? GROUP BY d.day ORDER BY d.day DESC LIMIT ?",
        (today().isoformat(), HISTORY_DAYS)).fetchall()


# ---------- sider ----------

@bp.get("/dagens")
def page():
    return show(today())


@bp.get("/dagens/<day>")
def old_day(day):
    d = parse_day(day)
    if d is None or d > today():
        abort(404)
    if d == today():
        return redirect(url_for("dagens.page"))
    return show(d)


def show(day):
    conn = db()
    user = current_user()
    is_today = day == today()
    ch = challenge(conn, day, create=is_today)
    if ch is None and not is_today:
        abort(404)
    mine = my_entry(conn, day, user)
    listen = may_listen(conn, day, user)
    return render_template(
        "daily.html", day=day, day_label=day_text(day), is_today=is_today, ch=ch,
        ends=ms(day_ends(day)), now_ms=ms(now()), mine=mine, listen=listen,
        entries=entries(conn, day, user) if listen else [],
        count=conn.execute("SELECT COUNT(*) FROM daily_entries WHERE day = ? AND file != ''",
                           (day.isoformat(),)).fetchone()[0],
        beat_ok=bool(ch and ch["beat_id"] and conn.execute(
            "SELECT 1 FROM beats WHERE id = ?", (ch["beat_id"],)).fetchone()),
        days=past_days(conn), colors=COLORS, max_upload=MAX_UPLOAD, admin=is_admin())


@bp.get("/dagens/beat")
def beat():
    if current_user() is None:
        abort(403)
    ch = challenge(db(), today())
    row = db().execute("SELECT * FROM beats WHERE id = ?", (ch["beat_id"],)).fetchone() if ch else None
    if row is None:
        abort(404)
    download = request.args.get("hent") == "1"
    return send_file(BEATS / row["file"], conditional=True,
                     mimetype="audio/mpeg" if row["kind"] == "mp3" else "audio/wav",
                     as_attachment=download,
                     download_name="Songwars dagens beat {0}.{1}".format(today().isoformat(), row["kind"])
                     if download else None)


@bp.post("/dagens/aflever")
def submit():
    user = current_user()
    back = url_for("dagens.page")
    if user is None:
        return fail(403, "Log ind for at være med i dagens udfordring.", url_for("konto.account"))
    if limited("upload_ip", client_ip()) or limited("upload_player", "u%d" % user["id"]):
        return too_many("Du har afleveret mange gange på kort tid. Vent lidt.")
    day = today()
    conn = db()
    if challenge(conn, day) is None:
        return fail(409, "Der er ingen udfordring i dag endnu.", back)
    storage = request.files.get("track")
    if storage is None or not storage.filename:
        return fail(400, "Vælg en mp3- eller wav-fil.", back)
    try:
        tmp, kind, seconds, size = save_upload(storage, MAX_UPLOAD)
    except audio.NotAudio as exc:
        return fail(415, str(exc), back)
    if today() != day:                               # midnat kom, mens filen blev sendt
        remove_file(tmp)
        return fail(409, "Dagen sluttede, mens filen blev sendt.", back)
    eid = secrets.token_hex(16)
    final = eid + "." + kind
    old = my_entry(conn, day, user)
    os.replace(tmp, DAILY / final)
    if old is not None:
        conn.execute("DELETE FROM daily_entries WHERE id = ?", (old["id"],))   # stemmerne foelger med ud
    conn.execute("INSERT INTO daily_entries (id, day, user_id, file, kind, size, seconds, uploaded_at)"
                 " VALUES (?,?,?,?,?,?,?,?)",
                 (eid, day.isoformat(), user["id"], final, kind, size, seconds, now()))
    conn.commit()
    if old is not None and old["file"]:
        remove_file(DAILY / old["file"])
    if wants_json():
        return jsonify({"ok": True})
    flash("Afleveret. Nu kan du høre de andres." if old is None else "Dit nummer er skiftet ud.")
    return redirect(back)


@bp.get("/dagens/spor/<entry>")
def track(entry):
    user = current_user()
    if user is None or not HEX_RE.fullmatch(entry):
        abort(403 if user is None else 404)
    conn = db()
    row = conn.execute("SELECT * FROM daily_entries WHERE id = ?", (entry,)).fetchone()
    if row is None or not row["file"]:
        abort(404)
    if row["user_id"] != user["id"] and not (may_listen(conn, date.fromisoformat(row["day"]), user)
                                             or is_admin()):
        abort(403)
    return send_file(DAILY / row["file"], conditional=True,
                     mimetype="audio/mpeg" if row["kind"] == "mp3" else "audio/wav",
                     download_name="nummer." + row["kind"])


@bp.post("/dagens/stem")
def vote():
    user = current_user()
    if user is None:
        return fail(403, "Log ind for at give flammer.")
    if limited("vote", "u%d" % user["id"]):
        return too_many()
    data = request.get_json(silent=True) or {}
    eid, flames = str(data.get("entry", "")), data.get("flames")
    if not isinstance(flames, int) or isinstance(flames, bool) or not 1 <= flames <= 5:
        return fail(400, "Giv mellem 1 og 5 flammer.")
    conn = db()
    row = conn.execute("SELECT * FROM daily_entries WHERE id = ? AND file != ''", (eid,)).fetchone()
    if row is None:
        return fail(404, "Nummeret findes ikke.")
    if row["user_id"] == user["id"]:
        return fail(403, "Du kan ikke give flammer til dit eget nummer.")
    if not may_listen(conn, date.fromisoformat(row["day"]), user):
        return fail(403, "Aflever dit eget først.")
    conn.execute(
        "INSERT INTO daily_votes (entry_id, user_id, flames, at) VALUES (?,?,?,?)"
        " ON CONFLICT (entry_id, user_id) DO UPDATE SET flames = excluded.flames, at = excluded.at",
        (eid, user["id"], flames, now()))
    conn.commit()
    return jsonify({"ok": True})


@bp.post("/dagens/spor/<entry>/slet")
def delete(entry):
    """Ens eget nummer - eller et hvilket som helst, hvis man er admin."""
    user = current_user()
    if not HEX_RE.fullmatch(entry):
        abort(404)
    conn = db()
    row = conn.execute("SELECT * FROM daily_entries WHERE id = ?", (entry,)).fetchone()
    if row is None:
        abort(404)
    if not ((user is not None and row["user_id"] == user["id"]) or is_admin()):
        abort(403)
    conn.execute("DELETE FROM daily_entries WHERE id = ?", (entry,))
    conn.commit()
    if row["file"]:
        remove_file(DAILY / row["file"])
    flash("Nummeret er slettet.")
    d = parse_day(row["day"])
    return redirect(url_for("dagens.page") if d == today() else url_for("dagens.old_day", day=row["day"]))


def delete_user_entries(conn, user_id):
    """Naar en konto slettes: dens numre i dagens udfordring forsvinder med."""
    files = [r["file"] for r in conn.execute(
        "SELECT file FROM daily_entries WHERE user_id = ? AND file != ''", (user_id,))]
    conn.execute("DELETE FROM daily_entries WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM daily_votes WHERE user_id = ?", (user_id,))
    conn.commit()
    for f in files:
        remove_file(DAILY / f)
