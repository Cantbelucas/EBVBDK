"""
Songwars - spillets regler.

Faserne i en runde gemmes som status + tidsstempler, og den aktuelle fase
regnes ud ved hver forespoergsel (advance). Der er ingen baggrundsjob og
ingen timer i klienten der bestemmer noget - fristen haandhaeves her.

    status    fase
    lobby     lobby       venter paa spillere
    spinning  spin        holdene drejer hjulet paa skift
    running   spin        det sidste hjul staar ikke stille endnu (turn_at)
              reveal      hver sin genre og sit beat        (indtil make_at)
              make        nedtaelling til deadline
              extra       ekstra tid til at aflevere       (indtil deadline + EXTRA + grace)
    voting    vote        alle stemmer                     (indtil vote_deadline)
    done      result      ranglisten
    closed    closed      udloebet foer runden blev faerdig

Her er ogsaa hjulet, holdene, pladserne, stillingen over flere runder og
det /state sender til klienten. Ruterne ligger i app.py.

Byt-tilstanden (lobbies.mode = 'byt') bruger de samme faser to gange:
hjulet giver hver spiller et beat, et emne og en del (hooket eller
verset). Tur 1: lav din del. Saa byttes der (swap): hver sang gaar videre
til en anden, der faar et nyt hold (teams.turn = 2) med samme beat og
emne og laver resten. Efter tur 2 er runden slut - ingen afstemning, alle
sangene afsloeres.
"""

import secrets

from flask import url_for

from core import LISTEN_GAP, LISTEN_INTRO, LISTEN_MAX, VOTE_AFTER_SECONDS, clock

from core import (
    CODE_ALPHABET, CODE_LEN, EXTRA_SECONDS, GRACE_SECONDS, LOBBY_SECONDS,
    MAX_UPLOAD, ONLINE_SECONDS, OTHER_PART, PARTS, PLACE_POINTS, REVEAL_SECONDS,
    SPIN_INTRO, SPIN_MS, SPIN_REST, SPIN_SECONDS, SWAP_REVEAL_SECONDS, TOPICS,
    ms, now,
)
from database import db


def new_code(conn):
    for _ in range(50):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))
        if not conn.execute("SELECT 1 FROM lobbies WHERE code = ?", (code,)).fetchone():
            return code
    raise RuntimeError("kunne ikke finde en ledig kode")


def phase_of(lobby, t=None):
    t = now() if t is None else t
    status = lobby["status"]
    if status == "running":
        if lobby["turn_at"] is not None and t < lobby["turn_at"]:
            return "spin"                             # det sidste hjul drejer stadig
        if t < lobby["make_at"]:
            return "reveal"
        return "make" if t < lobby["deadline"] else "extra"
    return {"lobby": "lobby", "spinning": "spin", "voting": "vote", "done": "result",
            "closed": "closed"}[status]


def closes_at(lobby):
    """Sidste chance for at aflevere: tiden + den ekstra tid. Graceperioden
    for en upload der er undervejs, kommer oven i."""
    return lobby["deadline"] + EXTRA_SECONDS


def all_delivered(conn, lid):
    """Har alle hold i den tur der koerer nu, afleveret? (Kun byt har to ture.)"""
    turn = conn.execute("SELECT turn FROM lobbies WHERE id = ?", (lid,)).fetchone()[0]
    teams = conn.execute("SELECT COUNT(*) FROM teams WHERE lobby_id = ? AND turn = ?",
                         (lid, turn)).fetchone()[0]
    subs = conn.execute("SELECT COUNT(*) FROM submissions s JOIN teams t ON t.id = s.team_id"
                        " WHERE s.lobby_id = ? AND t.turn = ?", (lid, turn)).fetchone()[0]
    return teams > 0 and subs >= teams


def genres_with_beats(conn):
    return conn.execute(
        "SELECT g.id, g.name, COUNT(b.id) AS beats FROM genres g"
        " JOIN beats b ON b.genre_id = g.id GROUP BY g.id ORDER BY g.name").fetchall()


def advance(lobby):
    """Flytter lobbyen videre hvis tiden eller stemmerne siger det. Kaldes
    ved hver forespoergsel. Hver overgang er en UPDATE ... WHERE status =
    den gamle, saa kun en forespoergsel vinder den - ogsaa naar to workers
    poller paa samme tid."""
    conn = db()
    t = now()
    lid, status = lobby["id"], lobby["status"]

    if status in ("lobby", "spinning", "running", "voting") and t >= lobby["created_at"] + LOBBY_SECONDS:
        # En afstemning i gang faar sit resultat; alt andet lukker bare.
        new = "done" if status == "voting" else "closed"
        conn.execute("UPDATE lobbies SET status = ?, done_at = ? WHERE id = ? AND status = ?",
                     (new, t, lid, status))
        conn.commit()

    elif status == "running" and (t >= closes_at(lobby) + GRACE_SECONDS
                                  or (t >= lobby["deadline"] and all_delivered(conn, lid))):
        # Afleveringen lukker naar den ekstra tid er gaaet - eller med det
        # samme naar tiden er gaaet, hvis alle hold allerede har afleveret.
        close_turn(conn, lid, t)

    elif status == "spinning" and lobby["turn_at"] is not None \
            and t >= lobby["turn_at"] + SPIN_SECONDS:
        # Holdet der har tur, har ikke drejet. Serveren goer det - ogsaa for
        # flere hold i traek, hvis ingen har kigget i et stykke tid. Hvert
        # spin faar det tidspunkt, det skulle have haft.
        turn_at = lobby["turn_at"]
        while isinstance(turn_at, float) and t >= turn_at + SPIN_SECONDS:
            turn_at = spin(conn, lid, turn_at + SPIN_SECONDS, by=None)

    elif status == "voting" and lobby["listen_idx"] is not None and t >= listen_ends(conn, lobby):
        # Det nummer der spiller nu, er faerdigt - videre til det naeste.
        # Ogsaa flere i traek, hvis ingen har kigget i et stykke tid.
        listen_step(conn, lobby, t)
        conn.commit()

    elif status == "voting" and ((lobby["vote_deadline"] is not None and t >= lobby["vote_deadline"])
                                 or voting_complete(conn, lid)):
        conn.execute("UPDATE lobbies SET status = 'done', done_at = ? WHERE id = ? AND status = 'voting'",
                     (t, lid))
        conn.commit()

    return conn.execute("SELECT * FROM lobbies WHERE id = ?", (lid,)).fetchone()


def team_on_turn(conn, lid):
    return conn.execute(
        "SELECT * FROM teams WHERE lobby_id = ? AND spun_at IS NULL"
        " ORDER BY spin_order LIMIT 1", (lid,)).fetchone()


def wheel_genres(conn, lid):
    """Det hjulet viser: alle genrer med beats, plus dem der allerede er
    trukket i lobbyen (hvis en admin har fjernet et beat siden)."""
    names = {r["name"] for r in genres_with_beats(conn)}
    names |= {r["genre_name"] for r in conn.execute(
        "SELECT genre_name FROM teams WHERE lobby_id = ? AND genre_name != ''", (lid,))}
    return sorted(names, key=str.casefold)


def spin(conn, lid, at, by=None, team_id=None):
    """Drejer hjulet for holdet der har tur, og giver det en genre ingen
    andre har, og et tilfaeldigt beat i den. Hjulet viser bare det
    resultat - det er serveren der trækker.

    Returnerer hvornaar naeste tur begynder, None naar alle har drejet,
    eller False hvis det ikke var `team_id`s tur (eller hjulet ikke stod
    stille endnu). Det hele sker i en BEGIN IMMEDIATE, saa to workers
    ikke kan dreje samme tur."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    lobby = conn.execute("SELECT * FROM lobbies WHERE id = ?", (lid,)).fetchone()
    team = team_on_turn(conn, lid)
    if (lobby["status"] != "spinning" or team is None or at < lobby["turn_at"]
            or (team_id is not None and team["id"] != team_id)):
        conn.rollback()
        return False

    rng = secrets.SystemRandom()
    taken = {r["genre_id"] for r in conn.execute(
        "SELECT genre_id FROM teams WHERE lobby_id = ? AND genre_id IS NOT NULL", (lid,))}
    available = genres_with_beats(conn)
    free = [g for g in available if g["id"] not in taken]
    if not free:
        # Kun hvis en admin har fjernet beats midt i hjulet: saa hellere
        # en genre to gange end en runde der sidder fast.
        free = available
    if not free:
        conn.execute("UPDATE lobbies SET status = 'closed', done_at = ? WHERE id = ?", (at, lid))
        conn.commit()
        return None
    genre = rng.choice(free)
    beat = rng.choice(conn.execute("SELECT * FROM beats WHERE genre_id = ?", (genre["id"],)).fetchall())
    conn.execute(
        "UPDATE teams SET genre_id = ?, genre_name = ?, beat_id = ?, beat_title = ?,"
        " spun_at = ?, spun_by = ? WHERE id = ?",
        (genre["id"], genre["name"], beat["id"], beat["title"], at, by, team["id"]))

    still = at + SPIN_MS / 1000 + SPIN_REST         # hjulet staar stille igen
    if team_on_turn(conn, lid) is None:
        make_at = still + REVEAL_SECONDS
        conn.execute(
            "UPDATE lobbies SET status = 'running', turn_at = ?, make_at = ?, deadline = ?"
            " WHERE id = ?", (still, make_at, make_at + lobby["minutes"] * 60, lid))
        conn.commit()
        return None
    conn.execute("UPDATE lobbies SET turn_at = ? WHERE id = ?", (still, lid))
    conn.commit()
    return still


def close_turn(conn, lid, t):
    """Afleveringen lukker. Almindelig runde: til afstemningen. Byt: efter
    tur 1 byttes sangene, efter tur 2 er runden slut."""
    lobby = conn.execute("SELECT * FROM lobbies WHERE id = ?", (lid,)).fetchone()
    if lobby["mode"] != "byt":
        open_voting(conn, lid, t)
    elif lobby["turn"] == 1:
        swap(conn, lobby, t)
    else:
        won = conn.execute("UPDATE lobbies SET status = 'done', voting_at = ?, done_at = ?"
                           " WHERE id = ? AND status = 'running' AND turn = 2", (t, t, lid)).rowcount
        if won:
            # Sangene vises i nummerorden - position bruges af lyt sammen.
            for i, r in enumerate(conn.execute(
                    "SELECT s.id FROM submissions s JOIN teams tm ON tm.id = s.team_id"
                    " WHERE s.lobby_id = ? ORDER BY tm.number, tm.turn", (lid,)).fetchall(), start=1):
                conn.execute("UPDATE submissions SET position = ? WHERE id = ?", (i, r["id"]))
        conn.commit()


def swap(conn, lobby, t):
    """Byt: hver sang gaar videre til en anden spiller. Spillerne stilles op
    i en tilfaeldig raekke, og hver faar sangen fra den foer sig - saa ingen
    faar sin egen, naar der er mindst to. Alene faar man sin egen sang
    tilbage og laver resten selv. Kun en forespoergsel vinder den."""
    lid = lobby["id"]
    make_at = t + SWAP_REVEAL_SECONDS
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    won = conn.execute(
        "UPDATE lobbies SET turn = 2, make_at = ?, deadline = ? WHERE id = ? AND status = 'running' AND turn = 1",
        (make_at, make_at + lobby["minutes"] * 60, lid)).rowcount
    if not won:
        conn.rollback()
        return
    firsts = conn.execute("SELECT * FROM teams WHERE lobby_id = ? AND turn = 1", (lid,)).fetchall()
    maker = {}
    for p in conn.execute("SELECT id, team_id FROM players WHERE lobby_id = ? AND team_id IS NOT NULL", (lid,)):
        maker.setdefault(p["team_id"], p["id"])
    order = [tm for tm in firsts if tm["id"] in maker]
    secrets.SystemRandom().shuffle(order)
    for i, own in enumerate(order):
        song = order[i - 1]                           # sangen fra den foer en i raekken
        tid = conn.execute(
            "INSERT INTO teams (lobby_id, number, spin_order, genre_id, genre_name, beat_id, beat_title,"
            " spun_at, spun_by, turn, topic, part, maker) VALUES (?,?,?,?,?,?,?,?,?,2,?,?,?)",
            (lid, song["number"], song["spin_order"], song["genre_id"], song["genre_name"], song["beat_id"],
             song["beat_title"], t, None, song["topic"], OTHER_PART.get(song["part"], "vers"),
             maker[own["id"]])).lastrowid
        conn.execute("UPDATE teams SET maker = ? WHERE id = ?", (maker[own["id"]], own["id"]))
        conn.execute("UPDATE players SET team_id = ? WHERE id = ?", (tid, maker[own["id"]]))
    conn.commit()


def open_voting(conn, lid, t):
    """Afleveringen lukker, og afstemningen gaar i gang - med en frist og
    numrene i tilfaeldig raekkefoelge. Kun en forespoergsel vinder den.
    Rydder ikke ved fristen (deadline): den bruges bagefter til at se, hvem
    der afleverede i den ekstra tid."""
    lobby = conn.execute("SELECT practice FROM lobbies WHERE id = ?", (lid,)).fetchone()
    if lobby and lobby["practice"]:
        # Singleplayer: der er ingen at stemme med. Nummeret faar sit
        # "Nummer 1", og runden er slut.
        won = conn.execute(
            "UPDATE lobbies SET status = 'done', voting_at = ?, done_at = ? WHERE id = ? AND status = 'running'",
            (t, t, lid)).rowcount
        if won:
            conn.execute("UPDATE submissions SET position = 1 WHERE lobby_id = ?", (lid,))
        conn.commit()
        return
    won = conn.execute(
        "UPDATE lobbies SET status = 'voting', voting_at = ? WHERE id = ? AND status = 'running'",
        (t, lid)).rowcount
    if won:
        subs = [r["id"] for r in conn.execute(
            "SELECT id FROM submissions WHERE lobby_id = ?", (lid,))]
        # Lyt sammen: Nummer 1 starter om et ojeblik. Fristen for at stemme
        # saettes foerst, naar det sidste nummer er spillet.
        conn.execute("UPDATE lobbies SET listen_idx = 1, listen_at = ?, vote_deadline = NULL"
                     " WHERE id = ?", (t + LISTEN_INTRO, lid))
        # Raekkefoelgen i afstemningen er tilfaeldig - ikke den
        # raekkefoelge numrene blev afleveret i, og ikke holdnumrene.
        secrets.SystemRandom().shuffle(subs)
        for position, sid in enumerate(subs, start=1):
            conn.execute("UPDATE submissions SET position = ? WHERE id = ?", (position, sid))
        if not subs:
            conn.execute("UPDATE lobbies SET status = 'done', done_at = ? WHERE id = ?", (t, lid))
    conn.commit()


def listen_track(conn, lid, position):
    return conn.execute("SELECT * FROM submissions WHERE lobby_id = ? AND position = ?",
                        (lid, position)).fetchone()


def listen_ends(conn, lobby):
    """Hvornaar nummeret der spiller nu, er spillet faerdigt (plus pausen)."""
    sub = listen_track(conn, lobby["id"], lobby["listen_idx"])
    seconds = min(sub["seconds"], LISTEN_MAX) if sub else 0
    return lobby["listen_at"] + seconds + LISTEN_GAP


def listen_step(conn, lobby, t, skipped_at=None):
    """Lyt sammen rykker frem: et nummer ad gangen, med hvert sit tidspunkt
    - saa alle klienter ved, hvor langt nummeret er, uanset hvornaar de
    spoerger. Efter det sidste: fristen for at stemme. Et spring over
    (skipped_at) starter det naeste nummer med det samme."""
    idx, at = lobby["listen_idx"], lobby["listen_at"]
    total = conn.execute("SELECT COUNT(*) FROM submissions WHERE lobby_id = ?",
                         (lobby["id"],)).fetchone()[0]
    while idx is not None:
        if skipped_at is not None:
            end, skipped_at = skipped_at, None
        else:
            sub = listen_track(conn, lobby["id"], idx)
            end = at + (min(sub["seconds"], LISTEN_MAX) if sub else 0) + LISTEN_GAP
            if t < end:
                break
        idx, at = idx + 1, end
        if idx > total:
            conn.execute("UPDATE lobbies SET listen_idx = NULL, listen_at = ?, vote_deadline = ?"
                         " WHERE id = ? AND status = 'voting'", (end, end + VOTE_AFTER_SECONDS, lobby["id"]))
            return
    conn.execute("UPDATE lobbies SET listen_idx = ?, listen_at = ? WHERE id = ? AND status = 'voting'",
                 (idx, at, lobby["id"]))


def listen_state(conn, lobby, me, t):
    """Det klienten skal bruge for at spille med: hvilket nummer, hvornaar
    det startede, og hvor mange der vil springe det over."""
    total = conn.execute("SELECT COUNT(*) FROM players WHERE lobby_id = ? AND team_id IS NOT NULL",
                         (lobby["id"],)).fetchone()[0]
    screens = conn.execute("SELECT COUNT(*) FROM screens WHERE lobby_id = ?", (lobby["id"],)).fetchone()[0]
    if lobby["listen_idx"] is None:
        return {"position": None, "done": True, "screen": screens > 0}
    skips = conn.execute("SELECT player_id FROM skips WHERE lobby_id = ? AND position = ?",
                         (lobby["id"], lobby["listen_idx"])).fetchall()
    return {
        "position": lobby["listen_idx"],
        "started": ms(lobby["listen_at"]),
        "done": False,
        "skips": len(skips),
        "needed": skips_needed(total),
        "skipped": any(s["player_id"] == me["id"] for s in skips),
        "screen": screens > 0,
    }


def skips_needed(players):
    """Halvdelen af spillerne (rundet op) skal trykke "Spring over"."""
    return max(1, (players + 1) // 2)


def vote_progress(conn, lid):
    """(spillere der er faerdige, spillere der skal stemme, stemmer der
    mangler i alt). Man stemmer paa alle numre undtagen sit eget holds."""
    voters = conn.execute(
        "SELECT p.id, p.team_id,"
        "  (SELECT COUNT(*) FROM submissions s WHERE s.lobby_id = p.lobby_id"
        "     AND s.team_id != p.team_id) AS need,"
        "  (SELECT COUNT(*) FROM votes v JOIN submissions s ON s.id = v.submission_id"
        "     WHERE v.player_id = p.id AND s.team_id != p.team_id) AS have"
        " FROM players p WHERE p.lobby_id = ? AND p.team_id IS NOT NULL", (lid,)).fetchall()
    voting = [v for v in voters if v["need"] > 0]
    done = sum(1 for v in voting if v["have"] >= v["need"])
    return done, len(voting), {v["id"]: (v["have"], v["need"]) for v in voters}


def voting_complete(conn, lid):
    done, total, _ = vote_progress(conn, lid)
    return done >= total


def make_teams(player_ids, size):
    """Tilfaeldige hold. Antallet er spillere // stoerrelse, og de der er
    tilovers fordeles ud - saa intet hold er mindre end den valgte
    stoerrelse, og ingen to hold er mere end en fra hinanden."""
    ids = list(player_ids)
    secrets.SystemRandom().shuffle(ids)
    count = max(1, len(ids) // size)
    teams = [[] for _ in range(count)]
    for i, pid in enumerate(ids):
        teams[i % count].append(pid)
    return teams


def begin_round(conn, lobby, players, practice=False):
    """Runden gaar i gang: holdene trækkes, og hjulet venter paa foerste
    tur. Kun en forespoergsel vinder den (dobbeltklik). Returnerer om den
    vandt. Byt: alle spiller for sig, og hver sang faar et emne og en del
    (halvdelen starter med hooket, halvdelen med verset)."""
    t = now()
    won = conn.execute(
        "UPDATE lobbies SET status = 'spinning', started_at = ?, turn_at = ?, practice = ?"
        " WHERE id = ? AND status = 'lobby'",
        (t, t + SPIN_INTRO, 1 if practice else 0, lobby["id"])).rowcount
    if not won:
        conn.rollback()
        return False
    byt = lobby["mode"] == "byt"
    teams = make_teams([p["id"] for p in players], 1 if practice or byt else lobby["team_size"])
    rng = secrets.SystemRandom()
    # Hvem der drejer hjulet foerst, er trukket for sig - ikke holdnumrene.
    order = list(range(1, len(teams) + 1))
    rng.shuffle(order)
    topics = rng.sample(TOPICS, min(len(teams), len(TOPICS)))
    parts = [("hook", "vers")[i % 2] for i in range(len(teams))]
    rng.shuffle(parts)
    for number, members in enumerate(teams, 1):
        tid = conn.execute(
            "INSERT INTO teams (lobby_id, number, spin_order, topic, part) VALUES (?, ?, ?, ?, ?)",
            (lobby["id"], number, order[number - 1],
             topics[(number - 1) % len(topics)] if byt else "",
             parts[number - 1] if byt else "")).lastrowid
        conn.executemany("UPDATE players SET team_id = ? WHERE id = ?", [(tid, pid) for pid in members])
    conn.commit()
    return True


def start_problem(conn, lobby, players, practice=False):
    """Hvorfor runden ikke kan starte endnu, eller None. I singleplayer
    (practice) er man alene - og der skal heller ikke vaere andre."""
    byt = lobby["mode"] == "byt"
    size = 1 if byt else lobby["team_size"]
    need = 2 * size
    if practice:
        if len(players) != 1:
            return "Man kan kun spille alene, når man er alene i lobbyen."
    elif len(players) < need:
        return ("Der skal være mindst {0} spillere, så der er to hold at stemme på."
                .format(need) if size > 1 else
                "Der skal være mindst 2 spillere.")
    available = genres_with_beats(conn)
    if not available:
        return "Der er ingen beats endnu. En admin skal lægge nogle op."
    teams = 1 if practice else max(1, len(players) // size)
    if teams > len(available) and not byt:
        return ("Der bliver {0} hold, men der er kun {1} genrer med beats, og alle skal have "
                "hver sin. En admin kan lægge beats op i flere genrer, eller I kan spille på "
                "større hold.".format(teams, len(available)))
    left = lobby["created_at"] + LOBBY_SECONDS - now()
    spinning = SPIN_INTRO + teams * (SPIN_SECONDS + SPIN_MS / 1000 + SPIN_REST)
    turns = 2 if byt else 1
    if left < spinning + REVEAL_SECONDS + turns * (lobby["minutes"] * 60 + EXTRA_SECONDS) + 15 * 60:
        return ("Lobbyen udløber om {0} min., så der er ikke tid til en runde på {1} min. "
                "Lav en ny lobby.".format(max(0, int(left // 60)), lobby["minutes"]))
    return None


# Den der kigger paa en storskaerm: ingen spiller, intet hold.
VIEWER = {"id": -1, "name": "Storskærm", "team_id": None}


def state_for(conn, lobby, me, t, screen=False):
    lid = lobby["id"]
    phase = phase_of(lobby, t)
    is_owner = me["id"] == lobby["owner_id"]

    teams = {r["id"]: r["number"] for r in conn.execute(
        "SELECT id, number FROM teams WHERE lobby_id = ?", (lid,))}
    players = conn.execute(
        "SELECT * FROM players WHERE lobby_id = ? ORDER BY joined_at", (lid,)).fetchall()
    my_team = me["team_id"]

    state = {
        "phase": phase,
        "now": ms(t),
        "code": lobby["code"],
        "expires": ms(lobby["created_at"] + LOBBY_SECONDS),
        "me": {"id": me["id"], "name": me["name"], "owner": is_owner,
               "team": teams.get(my_team)},
        "settings": {"minutes": lobby["minutes"], "team_size": lobby["team_size"]},
        "round_no": lobby["round_no"],
        "practice": bool(lobby["practice"]),
        "mode": lobby["mode"],
        "players": [{
            "id": p["id"], "name": p["name"],
            "owner": p["id"] == lobby["owner_id"],
            "me": p["id"] == me["id"],
            "online": t - p["seen_at"] < ONLINE_SECONDS,
            "team": teams.get(p["team_id"]),
            "avatar": p["avatar"],
            "color": p["color"],
        } for p in players],
        "screen": screen,
    }

    if phase == "lobby":
        state["start_problem"] = start_problem(conn, lobby, players)
        state["series"] = standings(conn, lobby, me)
        return state

    if phase == "closed":
        return state

    # Fra hjulet og frem: holdene er trukket, og genrerne kommer en ad gangen.
    members = {}
    for p in players:
        if p["team_id"] in teams:
            members.setdefault(teams[p["team_id"]], []).append(p["name"])
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM teams WHERE lobby_id = ?", (lid,))}
    genre_of = {r["number"]: team_genre(lobby, r) for r in rows.values()}
    mine_row = rows.get(my_team)
    genre, beat_title, beat_id = team_genre(lobby, mine_row) if mine_row else ("", "", None)
    state["round"] = {
        "genre": genre,
        "beat": beat_title,
        "beat_url": url_for("beat_file", code=lobby["code"]) if beat_id else None,
        "beat_seconds": beat_seconds(conn, beat_id),
        "make_at": ms(lobby["make_at"]),
        "deadline": ms(lobby["deadline"]),
        "closes": ms(closes_at(lobby)) if lobby["deadline"] else None,
        "extra": EXTRA_SECONDS,
        "grace": GRACE_SECONDS,
        "minutes": lobby["minutes"],
        "teams": [{"number": n, "members": members.get(n, []), "genre": genre_of[n][0],
                   "mine": n == teams.get(my_team)} for n in sorted(set(teams.values()))],
        "solo": lobby["team_size"] == 1 or lobby["mode"] == "byt",
    }
    byt = lobby["mode"] == "byt"
    if byt:
        state["round"]["byt"] = byt_info(conn, lobby, mine_row, phase)

    if phase == "spin":
        on_turn = team_on_turn(conn, lid)
        state["spin"] = {
            "wheel": wheel_genres(conn, lid),
            "order": [{
                "number": r["number"],
                "members": members.get(r["number"], []),
                "mine": r["id"] == my_team,
                "genre": r["genre_name"] or None,
                "spun_at": ms(r["spun_at"]),
                "auto": r["spun_at"] is not None and r["spun_by"] is None,
            } for r in sorted(rows.values(), key=lambda r: r["spin_order"] or 0)],
            "current": on_turn["number"] if on_turn else None,
            "my_turn": bool(on_turn) and on_turn["id"] == my_team,
            "turn_at": ms(lobby["turn_at"]),
            "turn_seconds": SPIN_SECONDS,
            "spin_ms": SPIN_MS,
            "spin_url": url_for("spin_wheel", code=lobby["code"]),
        }
        return state

    subs = conn.execute(
        "SELECT s.*, p.name AS by_name FROM submissions s"
        " LEFT JOIN players p ON p.id = s.player_id WHERE s.lobby_id = ?", (lid,)).fetchall()

    if phase in ("reveal", "make", "extra"):
        mine = next((s for s in subs if s["team_id"] == my_team), None)
        now_teams = teams
        if byt:                                       # kun turen der koerer nu
            now_teams = {r["id"]: r["number"] for r in rows.values() if r["turn"] == lobby["turn"]}
        state["make"] = {
            "delivered": sorted(now_teams[s["team_id"]] for s in subs if s["team_id"] in now_teams),
            "teams": len(now_teams),
            "mine": None if mine is None else {
                "at": ms(mine["uploaded_at"]), "by": mine["by_name"],
                "seconds": round(mine["seconds"], 1), "size": mine["size"],
                "url": url_for("track_file", code=lobby["code"], sid=mine["id"]),
            },
            "max_bytes": MAX_UPLOAD,
            "upload_url": url_for("submit", code=lobby["code"]),
        }
        return state

    if phase == "vote":
        mine = {r["submission_id"]: r["flames"] for r in conn.execute(
            "SELECT submission_id, flames FROM votes WHERE player_id = ?", (me["id"],))}
        done, total, per = vote_progress(conn, lid)
        have, need = per.get(me["id"], (0, 0))
        state["vote"] = {
            "tracks": [{
                "id": s["id"],
                "label": "Nummer {0}".format(s["position"]),
                "url": url_for("track_file", code=lobby["code"], sid=s["id"]),
                "seconds": round(s["seconds"], 1),
                "mine": s["team_id"] == my_team,
                "flames": mine.get(s["id"]),
                "position": s["position"],
            } for s in sorted(subs, key=lambda s: s["position"] or 0)],
            "done_players": done,
            "voters": total,
            "my_have": have,
            "my_need": need,
            "deadline": ms(lobby["vote_deadline"]),
            "listen": listen_state(conn, lobby, me, t),
            "after": VOTE_AFTER_SECONDS,
            "skip_url": url_for("skip_track", code=lobby["code"]),
            "vote_url": url_for("vote", code=lobby["code"]),
        }
        return state

    if byt:
        # Byt: ingen afstemning og ingen pladser - alle sangene, del for del.
        state["result"] = {"songs": byt_songs(conn, lobby, me), "ranking": [], "missing": [], "stats": []}
        state["series"] = None
        child = conn.execute("SELECT code FROM lobbies WHERE parent_id = ?", (lid,)).fetchone()
        state["next"] = ({"code": child["code"],
                          "url": url_for("screen_page" if screen else "lobby_page", code=child["code"])}
                         if child else None)
        return state

    # Resultat. Navnene kommer frem.
    places = team_places(conn, lid)
    ranked = []
    for s in subs:
        average, n, place = places.get(s["team_id"], (None, 0, None))
        ranked.append({
            "id": s["id"],
            "label": "Nummer {0}".format(s["position"]) if s["position"] else "",
            "team": teams[s["team_id"]],
            "genre": genre_of[teams[s["team_id"]]][0],
            "members": members.get(teams[s["team_id"]], []),
            "by": s["by_name"],
            "average": average,
            "votes": n,
            "place": place,
            "seconds": round(s["seconds"], 1),
            "url": url_for("track_file", code=lobby["code"], sid=s["id"]) if s["file"] else None,
            "mine": s["team_id"] == my_team,
        })
    ranked.sort(key=lambda r: (r["average"] is None, -(r["average"] or 0), -r["votes"]))
    delivered = {teams[s["team_id"]] for s in subs}
    state["result"] = {
        "ranking": ranked,
        "missing": [{"team": n, "members": members.get(n, [])}
                    for n in sorted(set(teams.values())) if n not in delivered],
    }
    state["result"]["stats"] = round_stats(conn, lobby, subs, players, teams)
    if lobby["practice"]:
        # Alene er der ingen at sammenligne med - kun tiden.
        state["result"]["stats"] = practice_stats(lobby, subs)
        state["practice_summary"] = practice_summary(conn, lobby)
    state["series"] = None if lobby["practice"] else standings(conn, lobby, me)
    child = conn.execute("SELECT code FROM lobbies WHERE parent_id = ?", (lid,)).fetchone()
    state["next"] = ({"code": child["code"],
                      "url": url_for("screen_page" if screen else "lobby_page", code=child["code"])}
                     if child else None)
    return state


def byt_info(conn, lobby, team, phase):
    """Byt: turen, emnet og ens del - og i tur 2 den del, man har faaet."""
    info = {"turn": lobby["turn"], "topic": team["topic"] if team else "",
            "part": team["part"] if team else "", "first": None}
    if team is not None:
        info["part_label"] = PARTS.get(team["part"], "")
        info["other_label"] = PARTS.get(OTHER_PART.get(team["part"], ""), "")
    if team is not None and lobby["turn"] == 2 and phase in ("reveal", "make", "extra"):
        sub = conn.execute(
            "SELECT s.* FROM submissions s JOIN teams t ON t.id = s.team_id"
            " WHERE t.lobby_id = ? AND t.turn = 1 AND t.number = ?", (lobby["id"], team["number"])).fetchone()
        first = conn.execute("SELECT part FROM teams WHERE lobby_id = ? AND turn = 1 AND number = ?",
                             (lobby["id"], team["number"])).fetchone()
        info["first"] = {
            "label": PARTS.get(first["part"] if first else "", ""),
            # Hvem der lavede den, afsloeres foerst til sidst - som i Gartic Phone.
            "url": url_for("track_file", code=lobby["code"], sid=sub["id"]) if sub and sub["file"] else None,
            "seconds": round(sub["seconds"], 1) if sub else None,
        }
    return info


def byt_songs(conn, lobby, me):
    """Sangene i en byt-runde: for hver sang beatet, emnet og de to dele med
    hvem der lavede dem. Ogsaa til "Tidligere wars"."""
    lid = lobby["id"]
    who = {}
    for p in conn.execute("SELECT * FROM players WHERE lobby_id = ?", (lid,)):
        who[p["id"]] = {"name": p["name"], "avatar": p["avatar"], "color": p["color"]}
    # Hvem lavede hvad: teams.maker (sat ved byttet). Er runden ikke naaet
    # dertil, er det den der staar paa holdet.
    makers = {}
    for p in conn.execute("SELECT id, team_id FROM players WHERE lobby_id = ? AND team_id IS NOT NULL", (lid,)):
        makers[p["team_id"]] = p["id"]
    subs = {r["team_id"]: r for r in conn.execute("SELECT * FROM submissions WHERE lobby_id = ?", (lid,))}
    teams = conn.execute("SELECT * FROM teams WHERE lobby_id = ? ORDER BY number, turn", (lid,)).fetchall()
    second_of = {t["number"]: t for t in teams if t["turn"] == 2}
    songs = []
    for t in teams:
        if t["turn"] != 1:
            continue
        song = {"number": t["number"], "genre": t["genre_name"], "beat": t["beat_title"],
                "topic": t["topic"], "parts": [], "mine": False}
        for part_team in (t, second_of.get(t["number"])):
            if part_team is None:
                continue
            sub = subs.get(part_team["id"])
            pid = part_team["maker"] or makers.get(part_team["id"]) or (sub["player_id"] if sub else None)
            mine = pid == me["id"]
            song["mine"] = song["mine"] or mine
            song["parts"].append({
                "turn": part_team["turn"],
                "label": PARTS.get(part_team["part"], ""),
                "by": who.get(pid, {}).get("name") or "Ukendt",
                "face": who.get(pid),
                "id": sub["id"] if sub else None,
                "url": url_for("track_file", code=lobby["code"], sid=sub["id"]) if sub and sub["file"] else None,
                "seconds": round(sub["seconds"], 1) if sub else None,
                "missing": sub is None,
                "removed": bool(sub) and not sub["file"],
                "mine": mine,
            })
        songs.append(song)
    return songs


def practice_stats(lobby, subs):
    """Singleplayer: hvor lang tid det tog, af hvor meget."""
    if not subs or not lobby["make_at"]:
        return [{"label": "Tiden", "text": "Du nåede ikke at aflevere."}]
    took = max(s["uploaded_at"] for s in subs) - lobby["make_at"]
    return [{"label": "Tiden", "text": "Afleveret efter {0} af {1}".format(
        seconds_text(took), clock(lobby["minutes"] * 60))}]


def seconds_text(seconds):
    seconds = max(0, int(round(seconds)))
    return "{0} sek.".format(seconds) if seconds < 60 else clock(seconds)


def round_stats(conn, lobby, subs, players, teams):
    """Et par tal fra runden til resultatskaermen - dem man griner af bagefter.
    Kun det der er noget at sige om: to dommere med samme snit giver ingen
    "hårdeste dommer"."""
    solo = lobby["team_size"] == 1
    names = {p["id"]: p["name"] for p in players}
    team_names = {}
    for p in players:
        team_names.setdefault(p["team_id"], []).append(p["name"])

    def who(team_id):
        if solo:
            return (team_names.get(team_id) or ["Nogen"])[0]
        return "Hold {0}".format(teams.get(team_id, "?"))

    stats = []
    votes = conn.execute(
        "SELECT v.player_id, v.flames, s.team_id FROM votes v JOIN submissions s ON s.id = v.submission_id"
        " WHERE s.lobby_id = ?", (lobby["id"],)).fetchall()

    by_voter = {}
    for v in votes:
        by_voter.setdefault(v["player_id"], []).append(v["flames"])
    judged = sorted((sum(f) / len(f), names.get(pid, "?")) for pid, f in by_voter.items())
    if len(judged) >= 2 and judged[0][0] != judged[-1][0]:
        stats.append({"label": "Hårdeste dommer",
                      "text": "{0} gav i snit {1:.1f}".format(judged[0][1], judged[0][0]).replace(".", ",")})
        stats.append({"label": "Gavmildeste",
                      "text": "{0} gav i snit {1:.1f}".format(judged[-1][1], judged[-1][0]).replace(".", ",")})

    by_team = {}
    for v in votes:
        by_team.setdefault(v["team_id"], []).append(v["flames"])
    spread = max(((max(f) - min(f), team) for team, f in by_team.items() if len(f) >= 2), default=None)
    if spread and spread[0] >= 3:
        f = by_team[spread[1]]
        stats.append({"label": "Mest uenige",
                      "text": "{0} fik både {1} og {2} flammer".format(who(spread[1]), min(f), max(f))})

    if len(subs) >= 2 and lobby["make_at"]:
        first = min(subs, key=lambda s: s["uploaded_at"])
        stats.append({"label": "Først færdig",
                      "text": "{0} afleverede efter {1}".format(
                          first["by_name"] or who(first["team_id"]),
                          seconds_text(first["uploaded_at"] - lobby["make_at"]))})
    if subs and lobby["deadline"]:
        last = max(subs, key=lambda s: s["uploaded_at"])
        late = last["uploaded_at"] - lobby["deadline"]
        by = last["by_name"] or who(last["team_id"])
        stats.append({"label": "Lige på stregen" if late > -30 else "Sidst ind",
                      "text": ("{0} afleverede i ekstratiden, {1} efter tiden".format(by, seconds_text(late))
                               if late > 0 else
                               "{0} afleverede {1} før tiden".format(by, seconds_text(-late)))})
    return stats


def team_places(conn, lid):
    """{hold-id: (gennemsnit, stemmer, plads)} for numrene i en runde. Lige
    gennemsnit giver samme plads; et nummer uden stemmer har ingen plads."""
    rows = conn.execute(
        "SELECT s.id, s.team_id, SUM(v.flames) AS total, COUNT(v.flames) AS n FROM submissions s"
        " LEFT JOIN votes v ON v.submission_id = s.id WHERE s.lobby_id = ? GROUP BY s.id",
        (lid,)).fetchall()
    scored = [(r["team_id"], round(r["total"] / r["n"], 2) if r["n"] else None, r["n"]) for r in rows]
    scored.sort(key=lambda r: (r[1] is None, -(r[1] or 0), -r[2]))
    places, place, last = {}, 0, object()
    for i, (team, average, n) in enumerate(scored, start=1):
        if average != last:
            place, last = i, average
        places[team] = (average, n, place if average is not None else None)
    return places


def series_of(conn, lobby):
    """Runderne i samme serie, aeldste foerst."""
    chain, cur = [lobby], lobby
    while cur["parent_id"] and len(chain) < 50:
        cur = conn.execute("SELECT * FROM lobbies WHERE id = ?", (cur["parent_id"],)).fetchone()
        if cur is None:
            break
        chain.append(cur)
    return chain[::-1]


def standings(conn, lobby, me):
    """Stillingen i en serie af runder: point efter plads (PLACE_POINTS) til
    alle paa holdet. Holdene trækkes paa ny hver runde, saa pointene foelger
    personen - fulgt gennem players.from_id. None hvis der kun er en runde."""
    chain = series_of(conn, lobby)
    if len(chain) < 2:
        return None
    root, names, points, wins, rounds = {}, {}, {}, {}, 0
    for lb in chain:
        players = conn.execute("SELECT id, name, team_id, from_id FROM players WHERE lobby_id = ?"
                               " ORDER BY joined_at", (lb["id"],)).fetchall()
        for pl in players:
            person = root.get(pl["from_id"], pl["id"])
            root[pl["id"]] = person
            names[person] = pl["name"]
            points.setdefault(person, 0)
            wins.setdefault(person, 0)
        if lb["status"] != "done":
            continue
        rounds += 1
        places = team_places(conn, lb["id"])
        for pl in players:
            place = places.get(pl["team_id"], (None, 0, None))[2]
            if place:
                points[root[pl["id"]]] += PLACE_POINTS.get(place, 0)
                wins[root[pl["id"]]] += 1 if place == 1 else 0
    me_person = root.get(me["id"])
    table = [{"name": names[p], "points": points[p], "wins": wins[p], "me": p == me_person}
             for p in names]
    table.sort(key=lambda r: (-r["points"], -r["wins"], r["name"].casefold()))
    return {"rounds": rounds, "round_no": lobby["round_no"], "standings": table}


def practice_summary(conn, lobby):
    """Singleplayer over flere runder: hvor mange runder, hvor mange af dem
    man naaede at aflevere i, og den hurtigste tid (fra tiden startede til
    den sidste aflevering)."""
    rounds = delivered = 0
    best = None
    for lb in series_of(conn, lobby):
        if lb["status"] != "done":
            continue
        rounds += 1
        sub = conn.execute("SELECT MAX(uploaded_at) AS at FROM submissions WHERE lobby_id = ?",
                           (lb["id"],)).fetchone()
        if sub and sub["at"] and lb["make_at"]:
            delivered += 1
            took = sub["at"] - lb["make_at"]
            best = took if best is None else min(best, took)
    return {"rounds": rounds, "delivered": delivered, "best": round(best) if best is not None else None,
            "round_no": lobby["round_no"]}


def war_summary(conn, lobby, me):
    """En faerdig runde til "Tidligere wars": alle numrene med hvem, genre,
    plads og flammer - bedste foerst. Byt: sangene, del for del."""
    lid = lobby["id"]
    if lobby["mode"] == "byt":
        return {"code": lobby["code"], "at": lobby["started_at"] or lobby["created_at"],
                "round_no": lobby["round_no"] or 1, "practice": bool(lobby["practice"]),
                "solo": True, "minutes": lobby["minutes"], "rows": [], "byt": True,
                "songs": byt_songs(conn, lobby, me)}
    solo = lobby["team_size"] == 1
    teams = {r["id"]: r for r in conn.execute("SELECT * FROM teams WHERE lobby_id = ?", (lid,))}
    members = {}
    for p in conn.execute("SELECT * FROM players WHERE lobby_id = ? ORDER BY joined_at", (lid,)):
        members.setdefault(p["team_id"], []).append(
            {"name": p["name"], "avatar": p["avatar"], "color": p["color"]})
    places = team_places(conn, lid)
    rows = []
    for s in conn.execute("SELECT * FROM submissions WHERE lobby_id = ?", (lid,)):
        team = teams.get(s["team_id"])
        faces = members.get(s["team_id"], [])
        average, votes, place = places.get(s["team_id"], (None, 0, None))
        rows.append({
            "who": (faces[0]["name"] if faces else "Ukendt") if solo
                   else "Hold {0}".format(team["number"] if team else "?"),
            "faces": faces,
            "members": ", ".join(f["name"] for f in faces),
            "genre": team_genre(lobby, team)[0] if team else "",
            "average": average,
            "votes": votes,
            "place": place,
            "seconds": round(s["seconds"], 1),
            "id": s["id"],
            "removed": not s["file"],
            "url": url_for("track_file", code=lobby["code"], sid=s["id"]) if s["file"] else None,
            "mine": s["team_id"] == me["team_id"],
        })
    rows.sort(key=lambda r: (r["place"] is None, r["place"] or 0, -(r["average"] or 0)))
    return {
        "code": lobby["code"],
        # Hvornaar runden blev spillet - ikke hvornaar den blev lukket (en
        # runde ingen kiggede paa, lukkes foerst naeste gang nogen spoerger).
        "at": lobby["started_at"] or lobby["created_at"],
        "round_no": lobby["round_no"] or 1,
        "practice": bool(lobby["practice"]),
        "solo": solo,
        "minutes": lobby["minutes"],
        "rows": rows,
        "byt": False,
    }


def beat_seconds(conn, beat_id):
    row = conn.execute("SELECT seconds FROM beats WHERE id = ?", (beat_id,)).fetchone() if beat_id else None
    return round(row["seconds"], 1) if row else None


def team_genre(lobby, team):
    """(genre, beattitel, beat-id) for et hold. Runder fra foer hjulet havde
    en genre for hele lobbyen - de bruger den."""
    if team["genre_name"]:
        return team["genre_name"], team["beat_title"], team["beat_id"]
    return lobby["genre_name"], lobby["beat_title"], lobby["beat_id"]
