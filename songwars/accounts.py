"""
Songwars - konti.

Valgfrie. Man kan stadig spille som et kaldenavn i en cookie, men med en
konto foelger ens runder med paa alle ens enheder, og de gemmes for altid
(SONGWARS_ACCOUNT_KEEP_DAYS, 0 = for altid) - indtil man selv sletter dem.

    users.name      brugernavnet, unikt uden store/smaa bogstaver
    users.pw_hash   werkzeug (scrypt) - adgangskoden gemmes aldrig
    users.gen       taelles op ved "log ud alle steder" og ny adgangskode;
                    en cookie med et gammelt tal er logget ud
    players.user_id spilleren i en lobby hoerer til kontoen
    players.forgotten  1 = slettet fra ens egen historik

Der er ingen e-mail, saa en glemt adgangskode nulstilles af admin paa
serveren:  python app.py adgangskode <brugernavn>
"""

import re

from flask import (
    Blueprint, abort, flash, g, jsonify, redirect, render_template, request,
    session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from core import (
    AVATARS, COLORS, NAME_MAX, clean_text, client_ip, fail, now, read_avatar,
    too_many, wants_json,
)
from database import db, limited

bp = Blueprint("konto", __name__)

USER_RE = re.compile(r"[\w.\-]{3,20}")
PW_MIN, PW_MAX = 8, 200

# Bruges naar brugernavnet ikke findes, saa et forkert navn tager lige saa
# lang tid som en forkert adgangskode - ellers kan man maale sig frem til,
# hvilke navne der findes.
_DUMMY = generate_password_hash("songwars-dummy-password")


def current_user():
    """Kontoen bag cookien, eller None. Gemmes i g for resten af forespoergslen."""
    if "user" in g:
        return g.user
    g.user = None
    raw = session.get("u")
    if isinstance(raw, list) and len(raw) == 2:
        row = db().execute("SELECT * FROM users WHERE id = ?", (raw[0],)).fetchone()
        if row is not None and row["gen"] == raw[1]:
            g.user = row
        else:
            # Slettet, eller logget ud alle steder / ny adgangskode. Cookien
            # glemmer ogsaa kontoens lobbyer - ellers kunne en enhed, der er
            # logget ud paa afstand, stadig aabne dem.
            if row is not None:
                _forget_my_cookie_players(row["id"])
            session.pop("u", None)
    return g.user


def _log_in(user):
    """Logger ind og tager de runder med, den her browser allerede kender
    (cookien "p") - saa ens historik fra foer kontoen kommer med."""
    session["u"] = [user["id"], user["gen"]]
    session.permanent = True
    g.user = user
    claim_cookie_players(user["id"])


def claim_cookie_players(user_id):
    ids = [pid for pid in session.get("p", {}).values() if isinstance(pid, int)]
    if ids:
        conn = db()
        conn.execute("UPDATE players SET user_id = ? WHERE user_id IS NULL AND id IN ({0})"
                     .format(",".join("?" * len(ids))), [user_id] + ids)
        conn.commit()


def _forget_my_cookie_players(user_id):
    """Ved log ud: cookien glemmer de lobbyer, der hoerer til kontoen. Ellers
    kunne den naeste paa samme computer se dem."""
    mine = dict(session.get("p", {}))
    if not mine:
        return
    ids = list(mine.values())
    owned = {r["id"] for r in db().execute(
        "SELECT id FROM players WHERE user_id = ? AND id IN ({0})".format(",".join("?" * len(ids))),
        [user_id] + ids)}
    session["p"] = {code: pid for code, pid in mine.items() if pid not in owned}


def check_username(name):
    if not USER_RE.fullmatch(name):
        return "Brugernavnet skal være 3–20 tegn: bogstaver, tal, punktum, - og _."
    return None


def check_password(pw):
    if len(pw) < PW_MIN:
        return "Adgangskoden skal være mindst {0} tegn.".format(PW_MIN)
    if len(pw) > PW_MAX:
        return "Adgangskoden er for lang."
    return None


def stats(user_id):
    conn = db()
    wars = conn.execute(
        "SELECT COUNT(DISTINCT p.lobby_id) FROM players p JOIN lobbies l ON l.id = p.lobby_id"
        " WHERE p.user_id = ? AND p.forgotten = 0 AND l.status = 'done'", (user_id,)).fetchone()[0]
    tracks = conn.execute(
        "SELECT COUNT(*) FROM submissions s JOIN players p ON p.team_id = s.team_id"
        " JOIN lobbies l ON l.id = s.lobby_id"
        " WHERE p.user_id = ? AND p.forgotten = 0 AND l.status = 'done' AND s.file != ''",
        (user_id,)).fetchone()[0]
    return {"wars": wars, "tracks": tracks}


# ---------- sider ----------

@bp.get("/konto")
def account():
    user = current_user()
    return render_template("account.html", user=user, stats=stats(user["id"]) if user else None,
                           name_max=NAME_MAX, pw_min=PW_MIN, avatars=AVATARS, colors=COLORS,
                           tab=request.args.get("vis", ""))


@bp.post("/konto/ny")
def signup():
    back = url_for("konto.account", vis="ny")
    if limited("signup", client_ip()):
        return too_many("Der er oprettet mange konti herfra på kort tid. Vent lidt.")
    name = clean_text(request.form.get("username"), 40)
    pw = request.form.get("password", "")
    problem = check_username(name) or check_password(pw)
    if not problem and pw != request.form.get("password2", ""):
        problem = "De to adgangskoder er ikke ens."
    if problem:
        return fail(400, problem, back)
    conn = db()
    if conn.execute("SELECT 1 FROM users WHERE name = ?", (name,)).fetchone():
        return fail(409, "Brugernavnet {0} er taget.".format(name), back)
    avatar, color = read_avatar(request.form)
    uid = conn.execute(
        "INSERT INTO users (name, pw_hash, avatar, color, created_at) VALUES (?,?,?,?,?)",
        (name, generate_password_hash(pw), avatar, color, now())).lastrowid
    conn.commit()
    _log_in(conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone())
    flash("Velkommen, {0}. Dine wars gemmes nu på kontoen.".format(name))
    return redirect(url_for("konto.account"))


@bp.post("/konto/log-ind")
def login():
    back = url_for("konto.account")
    name = clean_text(request.form.get("username"), 40)
    pw = request.form.get("password", "")
    # Graensen taeller pr. IP og pr. brugernavn - ogsaa forsoeg der lykkes.
    if limited("login", client_ip()) or limited("login_user", name.casefold()):
        return too_many("For mange forsøg på at logge ind. Vent et kvarter.")
    row = db().execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone() if name else None
    good = check_password_hash(row["pw_hash"] if row else _DUMMY, pw[:PW_MAX])
    if row is None or not good:
        return fail(401, "Forkert brugernavn eller adgangskode.", back)
    _log_in(row)
    return redirect(request.form.get("next") if _safe_next(request.form.get("next"))
                    else url_for("past_wars"))


def _safe_next(target):
    """Kun stier paa siden selv - ingen omdirigering ud af huset."""
    return bool(target) and target.startswith("/") and not target.startswith("//") \
        and "\\" not in target


@bp.post("/konto/log-ud")
def logout():
    user = current_user()
    if user is not None:
        _forget_my_cookie_players(user["id"])
    session.pop("u", None)
    return redirect(url_for("home"))


@bp.post("/konto/log-ud-alle")
def logout_everywhere():
    user = current_user()
    if user is None:
        return redirect(url_for("konto.account"))
    conn = db()
    conn.execute("UPDATE users SET gen = gen + 1 WHERE id = ?", (user["id"],))
    conn.commit()
    _forget_my_cookie_players(user["id"])
    session.pop("u", None)
    flash("Du er logget ud på alle enheder.")
    return redirect(url_for("konto.account"))


@bp.post("/konto/adgangskode")
def change_password():
    user = current_user()
    if user is None:
        return redirect(url_for("konto.account"))
    back = url_for("konto.account")
    if limited("login", client_ip()):
        return too_many()
    if not check_password_hash(user["pw_hash"], request.form.get("old", "")[:PW_MAX]):
        return fail(401, "Den nuværende adgangskode er forkert.", back)
    pw = request.form.get("password", "")
    problem = check_password(pw)
    if not problem and pw != request.form.get("password2", ""):
        problem = "De to adgangskoder er ikke ens."
    if problem:
        return fail(400, problem, back)
    conn = db()
    # Ny adgangskode logger alle andre enheder ud - ogsaa en der har gaettet den gamle.
    conn.execute("UPDATE users SET pw_hash = ?, gen = gen + 1 WHERE id = ?",
                 (generate_password_hash(pw), user["id"]))
    conn.commit()
    session["u"] = [user["id"], user["gen"] + 1]
    flash("Adgangskoden er skiftet. Andre enheder er logget ud.")
    return redirect(back)


@bp.post("/konto/profil")
def profile():
    """Kaldenavn, avatar og farve fra "Tilpas" - saa de foelger kontoen."""
    user = current_user()
    if user is None:
        return jsonify({"ok": False})
    avatar, color = read_avatar(request.form)
    nick = clean_text(request.form.get("name"), NAME_MAX) or None
    conn = db()
    conn.execute("UPDATE users SET nick = ?, avatar = ?, color = ? WHERE id = ?",
                 (nick, avatar, color, user["id"]))
    conn.commit()
    return jsonify({"ok": True})


@bp.post("/konto/slet")
def delete_account():
    """Kontoen slettes. Runderne mister deres tilknytning og foelger saa den
    almindelige regel: de slettes efter SONGWARS_KEEP_DAYS."""
    user = current_user()
    if user is None:
        return redirect(url_for("konto.account"))
    if limited("login", client_ip()):
        return too_many()
    if not check_password_hash(user["pw_hash"], request.form.get("password", "")[:PW_MAX]):
        return fail(401, "Forkert adgangskode. Kontoen er ikke slettet.", url_for("konto.account"))
    conn = db()
    _forget_my_cookie_players(user["id"])
    from daily import delete_user_entries          # daily importerer accounts
    delete_user_entries(conn, user["id"])
    conn.execute("UPDATE players SET user_id = NULL WHERE user_id = ?", (user["id"],))
    conn.execute("DELETE FROM users WHERE id = ?", (user["id"],))
    conn.commit()
    session.pop("u", None)
    g.user = None
    flash("Kontoen er slettet.")
    return redirect(url_for("home"))


def profile_for_page():
    """Til forsiden: kontoens profil, saa "Tilpas" er ens paa alle enheder."""
    user = current_user()
    if user is None:
        return None
    return {"name": user["nick"] or "", "avatar": user["avatar"] or "",
            "color": user["color"] or "", "user": user["name"]}


def require_user():
    user = current_user()
    if user is None:
        if wants_json():
            abort(403)
        flash("Log ind for at gøre det.")
        abort(redirect(url_for("konto.account")))
    return user
