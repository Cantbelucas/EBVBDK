"""
Songwars - tests.

    python tests/test_songwars.py

Koerer hele appen igennem med Flasks testklient: opret og join, hjulet,
aflevering med frister, afstemning, resultat, admin, YouTube og oprydning.
Uret er falsk, saa frister kan testes uden at vente. Intet rammer nettet:
YouTube-hentningen er skiftet ud med en falsk.

Lydfilerne i fixtures/ er korte toner lavet med ffmpeg. wav-filerne og de
tilfaeldige bytes laves her, saa de ikke skal ligge i git.
"""

import io
import math
import os
import random
import re
import shutil
import struct
import sys
import tempfile
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent
FIX = HERE / "fixtures"
DATA = Path(tempfile.mkdtemp(prefix="songwars-test-"))

os.environ.update({
    "SONGWARS_DATA": str(DATA),
    "SONGWARS_SECRET_KEY": "t" * 64,
    "SONGWARS_ADMIN_PASSWORD": "admin-password-123",
    "SONGWARS_COOKIE_SECURE": "0",
    "SONGWARS_IP_HEADER": "CF-Connecting-IP",
})
sys.path.insert(0, str(APP_DIR))
import accounts as accounts_mod  # noqa: E402
import admin  # noqa: E402
import app  # noqa: E402
import core  # noqa: E402
import database  # noqa: E402
import game  # noqa: E402

clock = [time.time()]
core._clock = lambda: clock[0]

ok_n = bad_n = 0


def check(label, cond, extra=""):
    global ok_n, bad_n
    if cond:
        ok_n += 1
        print("ok  ", label)
    else:
        bad_n += 1
        print("FEJL", label, extra)


def csrf(cl):
    cl.get("/")
    with cl.session_transaction() as s:
        return s["csrf"]


ip_counter = [0]


def client(ip=None):
    cl = app.app.test_client()
    if ip is None:
        ip_counter[0] += 1
        ip = "10.0.0.%d" % ip_counter[0]
    cl.environ_base["HTTP_CF_CONNECTING_IP"] = ip
    cl.token = csrf(cl)
    return cl


def post(cl, url, data=None, **kw):
    data = dict(data or {})
    data.setdefault("csrf", cl.token)
    return cl.post(url, data=data, **kw)


def flashes(cl):
    with cl.session_transaction() as s:
        return [m for _, m in s.pop("_flashes", [])]


def state(cl, code):
    r = cl.get("/l/%s/state" % code)
    return r.status_code, r.get_json()


def make_wav(seconds, width, rate=44100, channels=2):
    """En tone som wav: 16 eller 24 bit."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        peak = 2 ** (8 * width - 1) - 1
        frames = bytearray()
        for i in range(int(seconds * rate)):
            v = int(peak * 0.3 * math.sin(2 * math.pi * 330 * i / rate))
            frames += struct.pack("<i", v)[:width] * channels
        w.writeframes(bytes(frames))
    return buf.getvalue()


wav = make_wav(3, 2)
wav24 = make_wav(3, 3)
mp3 = (FIX / "tone.mp3").read_bytes()
random_bytes = random.Random(7).randbytes(300000)

# ---------- konfiguration ----------
import subprocess  # noqa: E402
env = dict(os.environ, SONGWARS_SECRET_KEY="kort", SONGWARS_ADMIN_PASSWORD="x")
r = subprocess.run([sys.executable, "-c", "import app"], cwd=str(APP_DIR), env=env,
                   capture_output=True, text=True, encoding="utf-8")
check("starter ikke uden hemmeligheder", r.returncode != 0 and "SONGWARS_SECRET_KEY" in r.stderr
      and "SONGWARS_ADMIN_PASSWORD" in r.stderr, r.stderr[-300:])

# ---------- sikkerhedsheaders og CSRF ----------
anon = client()
r = anon.get("/")
check("CSP-header sat", "default-src 'none'" in r.headers.get("Content-Security-Policy", "")
      and "style-src 'self'" in r.headers["Content-Security-Policy"])
html = r.get_data(as_text=True)
check("ingen inline-scripts eller handlers paa forsiden",
      not re.search(r"<script(?![^>]*\bsrc=)|\son[a-z]+=|\sstyle=\"", html))
r = anon.post("/ny", data={"name": "x", "minutes": "5", "team_size": "1"})
check("POST uden CSRF afvises", r.status_code == 302 and "Siden var for gammel" in " ".join(flashes(anon)))

# ---------- admin ----------
adm = client("9.9.9.9")
r = post(adm, "/admin/genre", {"name": "Trap"})
check("admin-handling uden login -> login", r.status_code == 302 and r.headers["Location"].endswith("/admin"))
r = post(adm, "/admin/login", {"password": "forkert"})
check("forkert adgangskode", "Forkert adgangskode." in flashes(adm))
for _ in range(6):
    post(adm, "/admin/login", {"password": "forkert"})
r = post(adm, "/admin/login", {"password": "admin-password-123"})
check("rate limit paa admin-login (ogsaa med rigtig kode)", r.status_code == 429)
clock[0] += 1000
r = post(adm, "/admin/login", {"password": "admin-password-123"})
check("login efter ventetid", r.status_code == 302 and adm.get("/admin").status_code == 200
      and "Beats og genrer" in adm.get("/admin").get_data(as_text=True))
adm.token = csrf(adm)                                  # ny session efter login

post(adm, "/admin/genre", {"name": "Trap"})
post(adm, "/admin/genre", {"name": "Lofi"})
post(adm, "/admin/genre", {"name": "Tom genre"})
r = post(adm, "/admin/genre", {"name": "trap"})
check("genre-navn er unikt uden store/smaa bogstaver", "findes allerede" in " ".join(flashes(adm)))
gid = {r["name"]: r["id"] for r in database.connect().execute("SELECT id, name FROM genres")}

def beat(title, genre, blob, name):
    return post(adm, "/admin/beat", {"title": title, "genre": str(gid[genre]),
                                     "file": (io.BytesIO(blob), name)}, content_type="multipart/form-data")

beat("Trap beat 1", "Trap", mp3, "b1.mp3")
beat("Trap beat 2", "Trap", wav24, "b2.wav")
beat("Lofi beat", "Lofi", wav24, "lofi.wav")
r = beat("Falsk", "Lofi", (FIX / "m4a_as.mp3").read_bytes(), "falsk.mp3")
check("admin: forklaedt m4a afvist", "hverken mp3 eller wav" in " ".join(flashes(adm)))
big = wav + b"\0" * (60 * 1024 * 1024)
big = big[:4] + (len(big) - 8).to_bytes(4, "little") + big[8:]
r = beat("Stor", "Lofi", big, "stor.wav")
check("admin maa uploade beats over 50 MB", r.status_code == 302 and
      database.connect().execute("SELECT COUNT(*) FROM beats WHERE title='Stor'").fetchone()[0] == 1, r.status_code)
files = sorted(p.name for p in core.BEATS.iterdir())
check("beats gemt under tilfaeldige navne", all(re.fullmatch(r"[0-9a-f]{32}\.(mp3|wav)", f) for f in files) and len(files) == 4, files)
r = post(adm, "/admin/genre/%d/slet" % gid["Trap"])
check("genre med beats kan ikke slettes", "har beats" in " ".join(flashes(adm)))

# ---------- opret og join ----------
owner = client()
r = post(owner, "/ny", {"name": "Lucas", "minutes": "5", "team_size": "2", "genre": "",
                        "avatar": "🦊", "color": "blaa"})
code = r.headers["Location"].rsplit("/", 1)[-1]
check("lobby oprettet med 5-tegns kode", r.status_code == 302 and re.fullmatch(r"[A-Z2-9]{5}", code), code)
s, st = state(owner, code)
check("ejer ser lobby-fasen", s == 200 and st["phase"] == "lobby" and st["me"]["owner"])
check("start blokeret: for faa spillere", "mindst 4 spillere" in (st["start_problem"] or ""), st["start_problem"])

players = {"Lucas": owner}
for name in ("Fjolli", "Cc", "Mads", "Sofie"):
    cl = client()
    extra = {"avatar": "<script>", "color": "url(x)"} if name == "Fjolli" else {"avatar": "🎧", "color": "groen"}
    r = post(cl, "/join", dict({"code": code.lower(), "name": name}, **extra))
    players[name] = cl
check("join med kode i smaa bogstaver", state(players["Sofie"], code)[0] == 200)
faces = {p_["name"]: (p_["avatar"], p_["color"]) for p_ in state(owner, code)[1]["players"]}
check("avatar og farve gemmes - kun dem fra listen", faces["Lucas"] == ("🦊", "blaa")
      and faces["Cc"] == ("🎧", "groen") and faces["Fjolli"] == (None, None), faces)

# Storskaerm: kobles paa med koden, foer runden starter.
scr = client()
r = post(scr, "/skaerm", {"code": code})
check("storskaerm kobles paa foer start", r.status_code == 302 and r.headers["Location"].endswith("/l/%s/skaerm" % code))
r = scr.get("/l/%s/skaerm" % code)
check("storskaermens side svarer", r.status_code == 200 and "is-screen" in r.get_data(as_text=True)
      and "upload-form" not in r.get_data(as_text=True) and "start-btn" not in r.get_data(as_text=True))
r = scr.get("/l/%s/skaerm/state" % code)
check("storskaermen faar /state uden at vaere spiller", r.status_code == 200 and r.get_json()["screen"]
      and r.get_json()["me"]["name"] == "Storskærm" and not r.get_json()["me"]["owner"])
check("storskaermen er ikke med paa spillerlisten", len(r.get_json()["players"]) == 5)
check("storskaermen kan ikke spille", scr.get("/l/%s/state" % code).status_code == 403
      and post(scr, "/l/%s/start" % code).status_code == 403)
outsider = client()
check("en tilfaeldig kan ikke se skaermens state", outsider.get("/l/%s/skaerm/state" % code).status_code == 403)
dup = client()
post(dup, "/join", {"code": code, "name": "fjolli"})
check("navnet er unikt i lobbyen", "er taget" in " ".join(flashes(dup)))
nope = client()
post(nope, "/join", {"code": "ZZZZZ", "name": "x"})
check("ukendt kode", "ingen lobby med koden" in " ".join(flashes(nope)))
s, _ = state(nope, code)
check("ikke-medlem faar 403 paa /state", s == 403)

spammer = client("6.6.6.6")
for i in range(14):
    r = post(spammer, "/join", {"code": "AAAA%d" % (i % 8 + 2), "name": "s"})
check("rate limit paa join", r.status_code == 429)

s, st = state(owner, code)
check("alle ser hvem der er med", [p["name"] for p in st["players"]] == ["Lucas", "Fjolli", "Cc", "Mads", "Sofie"])
s, st2 = state(players["Cc"], code)
check("andre er ikke ejer", not st2["me"]["owner"] and st2["players"][0]["owner"])

r = post(players["Cc"], "/l/%s/start" % code)
check("kun ejeren kan starte", r.status_code == 403)
r = post(players["Cc"], "/l/%s/indstillinger" % code, {"minutes": "1", "team_size": "1"})
check("kun ejeren kan aendre indstillinger", r.status_code == 403)

# smid ud
r = post(owner, "/l/%s/smid-ud" % code, {"player": str(st["players"][4]["id"])})
check("ejeren smider Sofie ud", len(state(owner, code)[1]["players"]) == 4)
s, _ = state(players["Sofie"], code)
check("Sofie faar 403 bagefter", s == 403)

post(owner, "/l/%s/indstillinger" % code, {"minutes": "3", "team_size": "2"})
s, st = state(owner, code)
check("indstillinger gemt", st["settings"] == {"minutes": 3, "team_size": 2}, st["settings"])

# ---------- start og genrehjulet ----------
r = post(owner, "/l/%s/start" % code)
s, st = state(owner, code)
check("hjulet efter start", st["phase"] == "spin" and st["spin"]["wheel"] == ["Lofi", "Trap"]
      and len(st["spin"]["order"]) == 2 and st["spin"]["current"] in (1, 2), st.get("spin"))
order = [o["number"] for o in st["spin"]["order"]]
check("raekkefoelgen er hvert hold en gang", sorted(order) == [1, 2], order)
turn = {}
for name, cl in players.items():
    if name == "Sofie":
        continue
    turn[name] = state(cl, code)[1]["spin"]["my_turn"]
spinner = [n for n, mine in turn.items() if mine]
waiter = [n for n, mine in turn.items() if not mine]
check("kun det hold der har tur, kan dreje", len(spinner) == 2 and len(waiter) == 2, turn)

def spin_req(cl):
    return cl.post("/l/%s/spin" % code, headers={"X-CSRF-Token": cl.token, "X-Requested-With": "fetch"})

r = spin_req(players[waiter[0]])
check("dreje uden for tur afvises", r.status_code == 409 and "ikke din tur" in r.get_json()["error"], r.get_json())
r = spin_req(players[spinner[0]])
check("dreje foer intro er forbi afvises", r.status_code == 409 and "står stille" in r.get_json()["error"], r.get_json())
clock[0] += core.SPIN_INTRO
r = spin_req(players[spinner[0]])
check("holdet der har tur, drejer", r.status_code == 200, r.get_json())
r = spin_req(players[spinner[1]])
check("samme hold kan ikke dreje to gange", r.status_code == 409)
s, st = state(owner, code)
first = st["spin"]["order"][0]
check("foerste hold har en genre, drejet af en spiller", first["genre"] in ("Trap", "Lofi") and not first["auto"]
      and st["spin"]["current"] == st["spin"]["order"][1]["number"], st["spin"])
r = spin_req(players[waiter[0]])
check("naeste hold venter til hjulet staar stille", r.status_code == 409 and "står stille" in r.get_json()["error"])

# Ingen drejer: serveren goer det efter SPIN_SECONDS.
clock[0] += core.SPIN_MS / 1000 + core.SPIN_REST + core.SPIN_SECONDS + 0.1
s, st = state(owner, code)
genres = [o["genre"] for o in st["spin"]["order"]]
check("serveren drejer selv for holdet der ikke goer", st["spin"]["order"][1]["auto"] and st["phase"] == "spin", st["spin"])
check("alle hold har hver sin genre", sorted(genres) == ["Lofi", "Trap"], genres)
row = database.connect().execute("SELECT turn_at FROM lobbies WHERE code=?", (code,)).fetchone()
clock[0] = row[0] + 0.1
s, st = state(owner, code)
mine_genre = [t["genre"] for t in st["round"]["teams"] if t["mine"]][0]
beats_in = {"Trap": ("Trap beat 1", "Trap beat 2"), "Lofi": ("Lofi beat", "Stor")}
check("reveal efter hjulet: holdets egen genre og et beat i den", st["phase"] == "reveal"
      and st["round"]["genre"] == mine_genre and st["round"]["beat"] in beats_in[mine_genre], st.get("round"))
teams = st["round"]["teams"]
check("to hold af to", len(teams) == 2 and sorted(len(t["members"]) for t in teams) == [2, 2], teams)
r = post(owner, "/l/%s/start" % code)
check("dobbelt start goer intet", len(state(owner, code)[1]["round"]["teams"]) == 2)
late = client()
post(late, "/join", {"code": code, "name": "Sen"})
check("join efter start afvises", "allerede gået i gang" in " ".join(flashes(late)))
r = post(players["Mads"], "/l/%s/forlad" % code)
check("man kan ikke forlade en runde", "Runden er i gang" in " ".join(flashes(players["Mads"]))
      and state(players["Mads"], code)[0] == 200)

# beat kan hentes
cc_genre = state(players["Cc"], code)[1]["round"]["genre"]
r = players["Cc"].get(st["round"]["beat_url"] + "?hent=1")
check("beatet kan hentes som fil, i holdets genre", r.status_code == 200 and "attachment" in r.headers.get("Content-Disposition", "")
      and "Songwars - " + cc_genre in r.headers["Content-Disposition"], r.headers.get("Content-Disposition"))
r = nope.get(st["round"]["beat_url"])
check("ikke-medlem kan ikke hente beatet", r.status_code == 403)
r = post(adm, "/admin/beat/%s/slet" % database.connect().execute(
    "SELECT t.beat_id FROM teams t JOIN lobbies l ON l.id = t.lobby_id WHERE l.code=? LIMIT 1", (code,)).fetchone()[0])
check("beat i brug kan ikke slettes", "bruges i en runde" in " ".join(flashes(adm)))

# ---------- aflevering ----------
clock[0] += core.REVEAL_SECONDS + 1
s, st = state(owner, code)
check("make-fase efter reveal", st["phase"] == "make" and st["make"]["delivered"] == [])

by_team = {}
for name, cl in players.items():
    if name == "Sofie":
        continue
    by_team.setdefault(state(cl, code)[1]["me"]["team"], []).append(name)
t1, t2 = sorted(by_team)
a, b = by_team[t1]
c, d = by_team[t2]

def upload(cl, blob, filename):
    return cl.post("/l/%s/aflever" % code, data={"track": (io.BytesIO(blob), filename)},
                   headers={"X-CSRF-Token": cl.token, "X-Requested-With": "fetch"},
                   content_type="multipart/form-data")

r = upload(players[a], random_bytes, "nummer.mp3")
check("tilfaeldige bytes med .mp3 afvises", r.status_code == 415, r.get_json())
r = upload(players[a], (FIX / "ogg_as.mp3").read_bytes(), "nummer.mp3")
check("ogg forklaedt som mp3 afvises", r.status_code == 415)
r = upload(players[a], (FIX / "truncated.mp3").read_bytes(), "halv.mp3")
check("ufuldstaendig mp3 afvises", r.status_code == 415 and "ufuldstændig" in r.get_json()["error"])
r = upload(players[a], wav24, "../../etc/passwd.wav")
check("gyldig wav godtages", r.status_code == 200 and r.get_json()["ok"], r.get_json())
files = [p.name for p in core.SUBS.iterdir()]
check("gemt under tilfaeldigt navn, aldrig brugerens", len(files) == 1 and re.fullmatch(r"[0-9a-f]{32}\.wav", files[0])
      and not any("passwd" in p.name for p in DATA.rglob("*")), files)
first_file = files[0]
r = upload(players[b], mp3, "v2.mp3")
files = [p.name for p in core.SUBS.iterdir()]
check("nyt upload fra holdkammerat erstatter", r.status_code == 200 and len(files) == 1 and files[0] != first_file
      and files[0].endswith(".mp3"), files)
s, st = state(players[a], code)
check("holdet ser sin aflevering", st["make"]["mine"]["by"] == b and st["make"]["delivered"] == [t1])
s, st_other = state(players[c], code)
check("andet hold ser kun at der er afleveret", st_other["make"]["mine"] is None and st_other["make"]["delivered"] == [t1])
r = players[c].get(st["make"]["mine"]["url"])
check("andet hold kan ikke lytte med under runden", r.status_code == 403)
r = players[a].get(st["make"]["mine"]["url"])
check("eget hold kan lytte", r.status_code == 200 and r.mimetype == "audio/mpeg")

big = b"x" * (51 * 1024 * 1024)
r = upload(players[c], big, "stor.wav")
check("over 50 MB afvises med 413", r.status_code == 413, r.status_code)
check("ingen rester i tmp efter afviste filer", list(core.TMP.iterdir()) == [], list(core.TMP.iterdir()))

for _ in range(12):
    upload(players[d], random_bytes, "x.mp3")
r = upload(players[d], wav24, "ok.wav")
check("rate limit paa upload pr. spiller", r.status_code == 429)

# fristen haandhaeves paa serveren - med ekstra tid efter den
deadline = database.connect().execute("SELECT deadline FROM lobbies WHERE code=?", (code,)).fetchone()[0]
clock[0] = deadline + 1
s, st = state(players[c], code)
check("ekstra tid naar tiden er gaaet", st["phase"] == "extra"
      and st["round"]["closes"] == core.ms(deadline + core.EXTRA_SECONDS) and st["make"]["delivered"] == [t1], st.get("round"))
clock[0] = deadline + core.EXTRA_SECONDS + core.GRACE_SECONDS - 1
r = upload(players[c], wav24, "lige-i-tide.wav")
check("upload i den ekstra tid (inkl. graceperioden) godtages", r.status_code == 200, r.get_json())
s, st = state(players[c], code)
check("alle hold har afleveret -> afstemning med det samme", st["phase"] == "vote", st["phase"])
late_scr = client()
r = post(late_scr, "/skaerm", {"code": code})
check("storskaerm kan ikke kobles paa efter start", "allerede gået i gang" in " ".join(flashes(late_scr)))
r = players[a].get("/l/%s/skaerm" % code)
check("en spiller kan aabne storskaermen bagefter", r.status_code == 200)
st_scr = scr.get("/l/%s/skaerm/state" % code).get_json()
r = scr.get(st_scr["vote"]["tracks"][0]["url"])
check("storskaermen kan afspille numrene under afstemningen", r.status_code == 200
      and st_scr["vote"]["my_need"] == 0 and not any(t_["mine"] for t_ in st_scr["vote"]["tracks"]))
check("en udenforstaaende kan ikke afspille numrene", nope.get(st_scr["vote"]["tracks"][0]["url"]).status_code == 403)
r = upload(players[c], wav, "for-sent.wav")
check("upload efter fristen afvises", r.status_code == 409 and "lukket" in r.get_json()["error"], r.get_json())

# ---------- afstemning ----------
s, st = state(players[a], code)
check("afstemning starter af sig selv efter fristen", st["phase"] == "vote" and len(st["vote"]["tracks"]) == 2)
labels = [t["label"] for t in st["vote"]["tracks"]]
check("numrene er anonyme: kun Nummer N", labels == ["Nummer 1", "Nummer 2"]
      and not any(k in str(st["vote"]) for k in (a, b, c, d, "by")), st["vote"])
mine_id = [t["id"] for t in st["vote"]["tracks"] if t["mine"]][0]
theirs_id = [t["id"] for t in st["vote"]["tracks"] if not t["mine"]][0]
r = players[c].get([t["url"] for t in st["vote"]["tracks"]][0])
cd = r.headers.get("Content-Disposition", "")
check("lydfilen siger ikke hvem der lavede den", r.status_code == 200 and re.fullmatch(r"inline; filename=nummer\.(mp3|wav)", cd)
      and not any(n in cd for n in (a, b, c, d)), cd)

def vote(cl, track, flames):
    return cl.post("/l/%s/stem" % code, json={"track": track, "flames": flames},
                   headers={"X-CSRF-Token": cl.token, "X-Requested-With": "fetch"})


def skip(cl, position):
    return cl.post("/l/%s/spring-over" % code, json={"position": position},
                   headers={"X-CSRF-Token": cl.token, "X-Requested-With": "fetch"})


# ---------- lyt sammen ----------
lst = st["vote"]["listen"]
voting_at = database.connect().execute("SELECT voting_at FROM lobbies WHERE code=?", (code,)).fetchone()[0]
check("lyt sammen: Nummer 1 starter om et ojeblik - ingen frist endnu", lst["position"] == 1 and not lst["done"]
      and lst["started"] == core.ms(voting_at + core.LISTEN_INTRO) and st["vote"]["deadline"] is None
      and lst["needed"] == 2 and lst["skips"] == 0, lst)
track2 = [t_ for t_ in st["vote"]["tracks"] if t_["position"] == 2][0]
judge = c if track2["mine"] else a
r = vote(players[judge], track2["id"], 4)
check("lyt sammen: man kan ikke stemme paa et nummer, der ikke er spillet endnu",
      r.status_code == 409 and "ikke spillet" in r.get_json()["error"], r.get_json())
clock[0] = voting_at + core.LISTEN_INTRO + 1
r = skip(players[a], 1)
check("spring over: en af fire er ikke nok", r.status_code == 200 and r.get_json()["skipped"] is False)
skip(players[a], 1)
lst = state(players[a], code)[1]["vote"]["listen"]
check("spring over: taeller kun en gang pr. spiller", lst["skips"] == 1 and lst["skipped"] and lst["position"] == 1, lst)
r = skip(players[b], 1)
skip_at = clock[0]
lst = state(players[c], code)[1]["vote"]["listen"]
check("spring over: halvdelen -> naeste nummer med det samme, for alle", r.get_json()["skipped"]
      and lst["position"] == 2 and lst["started"] == core.ms(skip_at) and lst["skips"] == 0 and not lst["skipped"], lst)
r = skip(players[c], 1)
check("spring over: et nummer der er forbi, kan ikke springes over", r.status_code == 409)
secs2 = database.connect().execute("SELECT seconds FROM submissions WHERE id = ?", (track2["id"],)).fetchone()[0]
clock[0] = skip_at + secs2 + core.LISTEN_GAP + 0.1
s, st = state(players[a], code)
end2 = skip_at + secs2 + core.LISTEN_GAP
check("lyt sammen: efter sidste nummer kommer fristen for de sidste flammer", st["vote"]["listen"]["done"]
      and st["vote"]["deadline"] == core.ms(end2 + core.VOTE_AFTER_SECONDS),
      (st["vote"]["deadline"], core.ms(end2 + core.VOTE_AFTER_SECONDS), track2["seconds"]))

r = vote(players[a], mine_id, 5)
check("kan ikke stemme paa eget hold", r.status_code == 403)
r = vote(players[a], theirs_id, 6)
check("6 flammer afvises", r.status_code == 400)
r = vote(players[a], theirs_id, True)
check("true som flammer afvises", r.status_code == 400)
check("stem 4", vote(players[a], theirs_id, 4).status_code == 200)
check("skift stemme til 3", vote(players[a], theirs_id, 3).status_code == 200)
s, st = state(players[a], code)
check("min stemme vises, fremdrift taelles", [t["flames"] for t in st["vote"]["tracks"] if not t["mine"]] == [3]
      and st["vote"]["done_players"] == 1 and st["vote"]["voters"] == 4, st["vote"])
vote(players[b], theirs_id, 4)
vote(players[c], mine_id, 5)
s, st = state(owner, code)
check("ikke faerdig foer alle har stemt", st["phase"] == "vote")
vote(players[d], mine_id, 2)
s, st = state(owner, code)
check("resultat naar alle har stemt", st["phase"] == "result", st["phase"])
rk = st["result"]["ranking"]
check("rangliste efter gennemsnit", [r["average"] for r in rk] == [3.5, 3.5] and [r["place"] for r in rk] == [1, 1], rk)
check("navne afsloeres i resultatet", sorted(rk[0]["members"] + rk[1]["members"]) == sorted([a, b, c, d]))
stats = {s_["label"]: s_["text"] for s_ in st["result"]["stats"]}
check("rundens tal: hårdeste dommer og gavmildeste", stats.get("Hårdeste dommer") == d + " gav i snit 2,0"
      and stats.get("Gavmildeste") == c + " gav i snit 5,0", stats)
check("rundens tal: mest uenige", stats.get("Mest uenige") == "Hold %d fik både 2 og 5 flammer" % t1, stats)
check("rundens tal: først færdig og sidst ind", "Først færdig" in stats and "afleverede" in stats["Først færdig"]
      and any(k in stats for k in ("Lige på stregen", "Sidst ind")), stats)
r = vote(players[a], theirs_id, 5)
check("kan ikke stemme efter resultatet", r.status_code == 409)

# ---------- ny runde med samme spillere ----------
not_owner = next(n for n in (a, b, c, d) if n != "Lucas")
r = post(players[not_owner], "/l/%s/ny-runde" % code)
check("kun ejeren kan starte en ny runde", r.status_code == 403)
r = post(owner, "/l/%s/ny-runde" % code)
code_r2 = r.headers["Location"].rsplit("/", 1)[-1]
check("ny runde: ny lobby", r.status_code == 302 and code_r2 != code and re.fullmatch(r"[A-Z2-9]{5}", code_r2), code_r2)
r = post(owner, "/l/%s/ny-runde" % code)
check("ny runde to gange giver samme lobby", r.headers["Location"].rsplit("/", 1)[-1] == code_r2)
s, st = state(players[c], code)
check("den gamle runde peger paa den nye", st["next"] and st["next"]["code"] == code_r2, st.get("next"))
s, st = state(players[c], code_r2)
check("spillerne er med i den nye runde uden at joine", s == 200 and st["phase"] == "lobby"
      and st["round_no"] == 2 and sorted(p_["name"] for p_ in st["players"]) == sorted([a, b, c, d])
      and st["me"]["name"] == c and st["me"]["owner"] == (c == "Lucas"), (s, st and st.get("players")))
check("ejeren er stadig ejer", state(owner, code_r2)[1]["me"]["owner"])
check("indstillingerne foelger med", st["settings"] == {"minutes": 3, "team_size": 2}, st["settings"])
ser = st["series"]
check("stillingen: begge hold delte 1. plads -> 3 point til alle", ser and ser["rounds"] == 1
      and all(row["points"] == 3 and row["wins"] == 1 for row in ser["standings"]) and len(ser["standings"]) == 4
      and [row["me"] for row in ser["standings"]].count(True) == 1, ser)
s, _ = state(nope, code_r2)
check("en udenforstaaende er ikke med i den nye runde", s == 403)
# Pladserne regnes rigtigt: gennemsnit 4, 2 og 2 giver plads 1, 2 og 2 - og et nummer uden stemmer ingen plads.
conn = database.connect()
lid_x = conn.execute("INSERT INTO lobbies (code, minutes, team_size, created_at, status) VALUES ('PLADS', 1, 1, ?, 'done')",
                     (clock[0],)).lastrowid
tids = [conn.execute("INSERT INTO teams (lobby_id, number) VALUES (?, ?)", (lid_x, n)).lastrowid for n in (1, 2, 3, 4)]
voter = conn.execute("INSERT INTO players (lobby_id, name, joined_at, seen_at) VALUES (?, 'V', 0, 0)", (lid_x,)).lastrowid
for i, (tid, flames) in enumerate(zip(tids, (4, 2, 2, None))):
    sid = "%032x" % (900 + i)
    conn.execute("INSERT INTO submissions (id, lobby_id, team_id, file, kind, size, seconds, uploaded_at)"
                 " VALUES (?,?,?,?,?,?,?,?)", (sid, lid_x, tid, sid + ".wav", "wav", 1, 3, 0))
    if flames:
        conn.execute("INSERT INTO votes (submission_id, player_id, flames, at) VALUES (?,?,?,0)", (sid, voter, flames))
conn.commit()
pl = game.team_places(conn, lid_x)
check("pladser: 4 -> 1, 2 og 2 -> delt 2., ingen stemmer -> ingen plads",
      [pl[tid][2] for tid in tids] == [1, 2, 2, None], [pl[tid] for tid in tids])
conn.execute("DELETE FROM lobbies WHERE id = ?", (lid_x,)); conn.commit(); conn.close()

ny = client(); post(ny, "/join", {"code": code_r2, "name": "Ny"})
check("en ny spiller kan joine runde 2 med koden", any(p_["name"] == "Ny" for p_ in state(ny, code_r2)[1]["players"]))

# ---------- tidligere wars ----------
html = owner.get("/tidligere").get_data(as_text=True)
urls = re.findall(r'src="(/l/%s/spor/[0-9a-f]{32})"' % code, html)
check("tidligere wars: den faerdige runde med alle numrene", code in html and len(set(urls)) == 2
      and "flammer" in html and "Hold %d" % t1 in html, (code in html, urls))
check("tidligere wars: en runde der ikke er faerdig, er ikke med", code_r2 not in html)
check("tidligere wars: numrene kan afspilles", owner.get(urls[0]).status_code == 200 if urls else False)
r = nope.get("/tidligere")
check("tidligere wars: man ser kun sine egne", r.status_code == 200 and code not in r.get_data(as_text=True)
      and "ikke været med" in r.get_data(as_text=True))
check("tidligere wars: ingen inline-scripts eller style=", not re.search(
      r"<script(?![^>]*\bsrc=)|\son[a-z]+=|\sstyle=\"", html))
check("avataren foelger med i den nye runde", {p_["name"]: p_["avatar"] for p_ in state(owner, code_r2)[1]["players"]}["Lucas"] == "🦊")
r = scr.get("/l/%s/skaerm/state" % code_r2)
check("storskaermen foelger med i den nye runde", r.status_code == 200 and r.get_json()["round_no"] == 2)
check("skaermens 'naeste runde' peger paa skaermen", scr.get("/l/%s/skaerm/state" % code).get_json()["next"]["url"]
      == "/l/%s/skaerm" % code_r2)

# ---------- solo, tom runde og ejer der lukker ----------
o2 = client()
r = post(o2, "/ny", {"name": "Ejer", "minutes": "10", "team_size": "1", "genre": ""})
code2 = r.headers["Location"].rsplit("/", 1)[-1]
p2 = client(); post(p2, "/join", {"code": code2, "name": "Anden"})
p3 = client(); post(p3, "/join", {"code": code2, "name": "Tredje"})
s, st = state(o2, code2)
check("start blokeret: flere hold end genrer med beats", "hver sin" in (st["start_problem"] or ""), st["start_problem"])
post(o2, "/l/%s/forlad" % code2)
s, st = state(p2, code2)
check("ejer forlader lobby: ejerskab gaar videre", s == 200 and st["me"]["owner"] and len(st["players"]) == 2)
p2.token = csrf(p2)
post(p2, "/l/%s/start" % code2)
clock[0] += core.SPIN_INTRO + 2 * (core.SPIN_SECONDS + core.SPIN_MS / 1000 + core.SPIN_REST) + 1
s, st = state(p2, code2)
check("solo: et hold pr. spiller, og ingen der drejer -> serveren drejer for alle", st["phase"] == "reveal"
      and st["round"]["solo"] and sorted(t["genre"] for t in st["round"]["teams"]) == ["Lofi", "Trap"], st.get("round"))
clock[0] += core.REVEAL_SECONDS + 1
post(p2, "/l/%s/afslut" % code2)
s, st = state(p3, code2)
check("ejer stopper tiden tidligt -> ekstra tid", st["phase"] == "extra"
      and st["round"]["closes"] == core.ms(clock[0] + core.EXTRA_SECONDS), st.get("round"))
deadline_before = database.connect().execute("SELECT deadline FROM lobbies WHERE code=?", (code2,)).fetchone()[0]
post(p2, "/l/%s/afslut" % code2)
check("at lukke den ekstra tid flytter ikke fristen (rundens tal bruger den)", database.connect().execute(
      "SELECT deadline FROM lobbies WHERE code=?", (code2,)).fetchone()[0] == deadline_before)
s, st = state(p3, code2)
check("ejer lukker den ekstra tid; ingen afleveringer -> direkte resultat", st["phase"] == "result"
      and st["result"]["ranking"] == [] and len(st["result"]["missing"]) == 2, st.get("result"))

# ---------- ekstra tid der loeber ud, og afstemningens frist ----------
o5 = client()
r = post(o5, "/ny", {"name": "Ejer5", "minutes": "5", "team_size": "1"})
code5 = r.headers["Location"].rsplit("/", 1)[-1]
p5 = client(); post(p5, "/join", {"code": code5, "name": "Femte"})
post(o5, "/l/%s/start" % code5)
clock[0] += core.SPIN_INTRO + 2 * (core.SPIN_SECONDS + core.SPIN_MS / 1000 + core.SPIN_REST) + core.REVEAL_SECONDS + 2
check("frist-lobby: lav-fase", state(o5, code5)[1]["phase"] == "make")
r = p5.post("/l/%s/aflever" % code5, data={"track": (io.BytesIO(wav24), "x.wav")},
            headers={"X-CSRF-Token": p5.token, "X-Requested-With": "fetch"}, content_type="multipart/form-data")
check("frist-lobby: den ene afleverer", r.status_code == 200)
deadline5 = database.connect().execute("SELECT deadline FROM lobbies WHERE code=?", (code5,)).fetchone()[0]
clock[0] = deadline5 + core.EXTRA_SECONDS + core.GRACE_SECONDS + 0.5
r = o5.post("/l/%s/aflever" % code5, data={"track": (io.BytesIO(wav24), "x.wav")},
            headers={"X-CSRF-Token": o5.token, "X-Requested-With": "fetch"}, content_type="multipart/form-data")
check("upload efter den ekstra tid afvises", r.status_code == 409 and "lukket" in r.get_json()["error"], r.get_json())
s, st = state(o5, code5)
check("den ekstra tid loeber ud -> afstemning, lyt sammen foerst", st["phase"] == "vote"
      and st["vote"]["listen"]["position"] == 1 and st["vote"]["deadline"] is None, st.get("vote"))
clock[0] += core.LISTEN_INTRO + 3 + core.LISTEN_GAP + 0.1        # nummeret er 3 sekunder
s, st = state(o5, code5)
row5 = database.connect().execute("SELECT listen_at, vote_deadline FROM lobbies WHERE code=?", (code5,)).fetchone()
check("naar nummeret er spillet: frist for de sidste flammer", st["vote"]["listen"]["done"]
      and row5[1] - row5[0] == core.VOTE_AFTER_SECONDS and st["vote"]["deadline"] == core.ms(row5[1]), tuple(row5))
clock[0] = row5[1] + 1
s, st = state(p5, code5)
check("afstemningen lukker af sig selv, selvom ingen har stemt", st["phase"] == "result", st["phase"])

# ---------- singleplayer ----------
solo = client()
r = post(solo, "/alene", {"name": "Ene", "minutes": "5", "avatar": "🌙", "color": "lilla"})
code_s = r.headers["Location"].rsplit("/", 1)[-1]
s, st = state(solo, code_s)
check("spil alene: hjulet gaar i gang med det samme", s == 200 and st["phase"] == "spin" and st["practice"]
      and len(st["spin"]["order"]) == 1 and st["players"][0]["avatar"] == "🌙", st.get("phase"))
clock[0] += core.SPIN_INTRO
r = solo.post("/l/%s/spin" % code_s, headers={"X-CSRF-Token": solo.token, "X-Requested-With": "fetch"})
check("spil alene: man drejer selv", r.status_code == 200, r.get_json())
clock[0] += core.SPIN_MS / 1000 + core.SPIN_REST + core.REVEAL_SECONDS + 1
s, st = state(solo, code_s)
check("spil alene: egen genre og beat, saa lav-fasen", st["phase"] == "make" and st["round"]["genre"]
      and st["round"]["beat_url"], st.get("phase"))
clock[0] = database.connect().execute("SELECT make_at FROM lobbies WHERE code=?", (code_s,)).fetchone()[0] + 90
r = solo.post("/l/%s/aflever" % code_s, data={"track": (io.BytesIO(wav24), "x.wav")},
              headers={"X-CSRF-Token": solo.token, "X-Requested-With": "fetch"}, content_type="multipart/form-data")
check("spil alene: aflevering", r.status_code == 200)
post(solo, "/l/%s/afslut" % code_s)
s, st = state(solo, code_s)
check("spil alene: 'Jeg er færdig' -> resultat uden afstemning", st["phase"] == "result"
      and len(st["result"]["ranking"]) == 1 and st["result"]["ranking"][0]["place"] is None, st.get("phase"))
check("spil alene: rundens tal viser kun tiden", st["result"]["stats"]
      == [{"label": "Tiden", "text": "Afleveret efter 1:30 af 5:00"}], st["result"]["stats"])
check("spil alene: opsummering i stedet for point", st["series"] is None
      and st["practice_summary"] == {"rounds": 1, "delivered": 1, "best": 90, "round_no": 1}, st.get("practice_summary"))
r = post(solo, "/l/%s/ny-runde" % code_s)
code_s2 = r.headers["Location"].rsplit("/", 1)[-1]
s, st = state(solo, code_s2)
check("spil alene: ny runde gaar i gang med det samme", st["phase"] == "spin" and st["practice"]
      and st["round_no"] == 2 and st["spin"]["current"] == 1, st.get("phase"))

# Alene i en almindelig lobby: ejeren kan vaelge at spille alene.
o6 = client()
r = post(o6, "/ny", {"name": "Ejer6", "minutes": "5", "team_size": "2"})
code6 = r.headers["Location"].rsplit("/", 1)[-1]
check("alene i en lobby: runden kan ikke starte som normalt", "mindst" in (state(o6, code6)[1]["start_problem"] or ""))
post(o6, "/l/%s/start" % code6, {"solo": "1"})
s, st = state(o6, code6)
check("alene i en lobby: 'Spil alene' starter singleplayer", st["phase"] == "spin" and st["practice"]
      and len(st["spin"]["order"]) == 1, st.get("phase"))
o7 = client()
r = post(o7, "/ny", {"name": "Ejer7", "minutes": "5", "team_size": "1"})
code7 = r.headers["Location"].rsplit("/", 1)[-1]
p7 = client(); post(p7, "/join", {"code": code7, "name": "Anden7"})
post(o7, "/l/%s/start" % code7, {"solo": "1"})
check("spil alene afvises, naar der er andre i lobbyen", "kun spille alene" in " ".join(flashes(o7))
      and state(o7, code7)[1]["phase"] == "lobby")

# ---------- udloeb og oprydning ----------
o3 = client()
r = post(o3, "/ny", {"name": "Ejer3", "minutes": "60", "team_size": "1"})
code3 = r.headers["Location"].rsplit("/", 1)[-1]
clock[0] += core.LOBBY_SECONDS - 30 * 60
x = client(); post(x, "/join", {"code": code3, "name": "X"})
s, st = state(o3, code3)
check("start blokeret naar lobbyen udloeber foer runden kan blive faerdig", "udløber om" in (st["start_problem"] or ""), st["start_problem"])
clock[0] += 31 * 60
s, st = state(o3, code3)
check("lobby lukker efter 24 timer", st["phase"] == "closed")
y = client(); post(y, "/join", {"code": code3, "name": "Y"})
check("join i udloebet lobby afvises", "allerede gået i gang" in " ".join(flashes(y)) or "slut" in " ".join(flashes(y)))
s, st = state(owner, code)
check("resultatet kan stadig ses efter 24 timer", st["phase"] == "result")

subs_before = len(list(core.SUBS.iterdir()))
clock[0] += core.KEEP_SECONDS
app._next_cleanup[0] = 0
conn = database.connect(); conn.execute("UPDATE meta SET value='0' WHERE key='cleanup_at'"); conn.commit()
owner.get("/")
conn = database.connect()
check("efter 7 dage: lobbyer og afleveringer slettet", subs_before == 4 and list(core.SUBS.iterdir()) == []
      and conn.execute("SELECT COUNT(*) FROM lobbies").fetchone()[0] == 0
      and conn.execute("SELECT COUNT(*) FROM players").fetchone()[0] == 0
      and conn.execute("SELECT COUNT(*) FROM votes").fetchone()[0] == 0, (subs_before, list(core.SUBS.iterdir())))
check("beats bliver liggende", len(list(core.BEATS.iterdir())) == 4)
s, _ = state(owner, code)
check("slettet lobby giver 404", s == 404)


# ---------- konti ----------
def run_cleanup(cl):
    app._next_cleanup[0] = 0
    c_ = database.connect(); c_.execute("UPDATE meta SET value='0' WHERE key='cleanup_at'"); c_.commit()
    cl.get("/")


def solo_round(cl, name="Ene"):
    """Spil alene en runde igennem, med en aflevering. Returnerer koden."""
    r_ = post(cl, "/alene", {"name": name, "minutes": "5"})
    c_ = r_.headers["Location"].rsplit("/", 1)[-1]
    clock[0] += core.SPIN_INTRO
    cl.post("/l/%s/spin" % c_, headers={"X-CSRF-Token": cl.token, "X-Requested-With": "fetch"})
    clock[0] += core.SPIN_MS / 1000 + core.SPIN_REST + core.REVEAL_SECONDS + 1
    cl.post("/l/%s/aflever" % c_, data={"track": (io.BytesIO(wav), "x.wav")},
            headers={"X-CSRF-Token": cl.token, "X-Requested-With": "fetch"}, content_type="multipart/form-data")
    post(cl, "/l/%s/afslut" % c_)
    return c_


def wars_html(cl):
    return cl.get("/tidligere").get_data(as_text=True)


pc = client()
guest_code = solo_round(pc, "Lucas")
check("konto: gaesten ser sin runde i historikken", guest_code in wars_html(pc))
r = post(pc, "/konto/ny", {"username": "lu", "password": "hemmelig-1", "password2": "hemmelig-1"})
check("konto: for kort brugernavn afvises", "3–20 tegn" in " ".join(flashes(pc)))
r = post(pc, "/konto/ny", {"username": "lucas", "password": "kort", "password2": "kort"})
check("konto: for kort adgangskode afvises", "mindst 8" in " ".join(flashes(pc)))
r = post(pc, "/konto/ny", {"username": "lucas", "password": "hemmelig-1", "password2": "hemmelig-2"})
check("konto: forskellige adgangskoder afvises", "ikke ens" in " ".join(flashes(pc)))
r = post(pc, "/konto/ny", {"username": "lucas", "password": "hemmelig-1", "password2": "hemmelig-1"})
flashes(pc)
row = database.connect().execute("SELECT * FROM users WHERE name = 'lucas'").fetchone()
check("konto: oprettet, og adgangskoden er hashet", row is not None and "hemmelig" not in row["pw_hash"]
      and row["pw_hash"].startswith(("scrypt:", "pbkdf2:")))
check("konto: gaestens runde fra browseren kommer med paa kontoen", database.connect().execute(
      "SELECT COUNT(*) FROM players WHERE user_id = ?", (row["id"],)).fetchone()[0] == 1)
dup = client()
post(dup, "/konto/ny", {"username": "LUCAS", "password": "hemmelig-1", "password2": "hemmelig-1"})
check("konto: brugernavnet er unikt uden store/smaa", "er taget" in " ".join(flashes(dup)))

account_code = solo_round(pc, "Lucas")
laptop = client()
post(laptop, "/konto/log-ind", {"username": "lucas", "password": "forkert-kode"})
check("konto: forkert adgangskode", "Forkert brugernavn eller adgangskode" in " ".join(flashes(laptop)))
post(laptop, "/konto/log-ind", {"username": "ingen-her", "password": "forkert-kode"})
check("konto: ukendt navn giver samme besked", "Forkert brugernavn eller adgangskode" in " ".join(flashes(laptop)))
r = post(laptop, "/konto/log-ind", {"username": "Lucas", "password": "hemmelig-1"})
html = wars_html(laptop)
check("konto: en anden enhed ser begge runder", r.status_code == 302 and guest_code in html and account_code in html)
s, st = state(laptop, account_code)
check("konto: den anden enhed er samme spiller i lobbyen", s == 200 and st["phase"] == "result"
      and st["me"]["name"] == "Lucas", s)
track_url = st["result"]["ranking"][0]["url"]
check("konto: nummeret kan afspilles fra den anden enhed", laptop.get(track_url).status_code == 200)
check("konto: forsiden har kontoens profil og menupunktet", 'data-account=' in laptop.get("/").get_data(as_text=True))
r = laptop.post("/konto/profil", data={"name": "Lu", "avatar": "🎧", "color": "blaa"},
                headers={"X-CSRF-Token": laptop.token, "X-Requested-With": "fetch"})
row = database.connect().execute("SELECT nick, avatar, color FROM users WHERE name = 'lucas'").fetchone()
check("konto: profilen gemmes paa kontoen", tuple(row) == ("Lu", "🎧", "blaa"), tuple(row))
r = laptop.post("/konto/profil", data={"name": "Lu", "avatar": "<b>", "color": "url(x)"},
                headers={"X-CSRF-Token": laptop.token, "X-Requested-With": "fetch"})
row = database.connect().execute("SELECT avatar, color FROM users WHERE name = 'lucas'").fetchone()
check("konto: kun avatarer og farver fra listen", tuple(row) == (None, None), tuple(row))

# Oprydningen: en runde med konto gemmes, en uden slettes.
stranger = client()
stranger_code = solo_round(stranger, "Fremmed")
clock[0] += core.KEEP_SECONDS + 60
run_cleanup(stranger)
codes_left = {r_[0] for r_ in database.connect().execute("SELECT code FROM lobbies")}
check("konto: efter 7 dage er kontoens runder der stadig", {guest_code, account_code} <= codes_left, codes_left)
check("konto: ... og en gaests runde er slettet", stranger_code not in codes_left)
check("konto: ... og numrene kan stadig afspilles", laptop.get(track_url).status_code == 200)

# Slet sit nummer.
sid = track_url.rsplit("/", 1)[-1]
other = client()
r = post(other, "/tidligere/%s/spor/%s/slet" % (account_code, sid))
check("konto: en fremmed kan ikke slette nummeret", r.status_code == 403)
files_before = len(list(core.SUBS.iterdir()))
post(laptop, "/tidligere/%s/spor/%s/slet" % (account_code, sid)); flashes(laptop)
check("konto: eget nummer slettes - filen er vaek", len(list(core.SUBS.iterdir())) == files_before - 1
      and laptop.get(track_url).status_code == 404)
s, st = state(laptop, account_code)
check("konto: resultatet viser nummeret som slettet", st["result"]["ranking"][0]["url"] is None)
check("konto: historikken viser det som slettet", "Nummeret er slettet" in wars_html(laptop))

# Slet en runde fra historikken: den forsvinder, og oprydningen tager den.
post(pc, "/tidligere/%s/slet" % guest_code); flashes(pc)
check("konto: runden er vaek fra historikken paa alle enheder", guest_code not in wars_html(pc)
      and guest_code not in wars_html(laptop))
check("konto: og man kan ikke laengere aabne den", state(laptop, guest_code)[0] == 403)
run_cleanup(pc)
codes_left = {r_[0] for r_ in database.connect().execute("SELECT code FROM lobbies")}
check("konto: en glemt runde over 7 dage slettes ved oprydningen", guest_code not in codes_left
      and account_code in codes_left, codes_left)

# Log ud.
post(laptop, "/konto/log-ud")
check("konto: efter log ud ser browseren ikke kontoens runder", account_code not in wars_html(laptop)
      and state(laptop, account_code)[0] == 403)
post(laptop, "/konto/log-ind", {"username": "lucas", "password": "hemmelig-1"})
check("konto: log ind igen", account_code in wars_html(laptop))
post(pc, "/konto/log-ud-alle"); flashes(pc)
check("konto: log ud alle steder rammer ogsaa den anden enhed", account_code not in wars_html(laptop)
      and account_code not in wars_html(pc))

# Ny adgangskode og slet konto.
post(pc, "/konto/log-ind", {"username": "lucas", "password": "hemmelig-1"})
post(pc, "/konto/adgangskode", {"old": "forkert", "password": "ny-kode-123", "password2": "ny-kode-123"})
check("konto: ny adgangskode kraever den gamle", "forkert" in " ".join(flashes(pc)))
post(pc, "/konto/adgangskode", {"old": "hemmelig-1", "password": "ny-kode-123", "password2": "ny-kode-123"})
flashes(pc)
check("konto: ny adgangskode - man er stadig logget ind", account_code in wars_html(pc))
post(laptop, "/konto/log-ind", {"username": "lucas", "password": "hemmelig-1"}); flashes(laptop)
check("konto: den gamle adgangskode virker ikke mere", account_code not in wars_html(laptop))
post(pc, "/konto/slet", {"password": "forkert"})
check("konto: sletning kraever adgangskoden", "ikke slettet" in " ".join(flashes(pc)))
post(pc, "/konto/slet", {"password": "ny-kode-123"}); flashes(pc)
c_ = database.connect()
check("konto: slettet - og runderne har ikke laengere en konto", c_.execute(
      "SELECT COUNT(*) FROM users").fetchone()[0] == 0 and c_.execute(
      "SELECT COUNT(*) FROM players WHERE user_id IS NOT NULL AND user_id NOT IN (SELECT id FROM users)").fetchone()[0] == 0)
run_cleanup(pc)
check("konto: uden konto foelger runden den almindelige regel", account_code not in
      {r_[0] for r_ in database.connect().execute("SELECT code FROM lobbies")})
r = laptop.post("/konto/log-ind", data={"username": "x", "password": "y", "csrf": laptop.token})
for _ in range(12):
    r = post(laptop, "/konto/log-ind", {"username": "lucas", "password": "y"})
check("konto: rate limit paa log ind", r.status_code == 429)
check("konto: next-adresser ud af huset afvises", not accounts_mod._safe_next("//evil.com")
      and not accounts_mod._safe_next("https://evil.com") and accounts_mod._safe_next("/tidligere"))
c_.execute("DELETE FROM users"); c_.commit()


# ---------- byt ----------
def fetch_post(cl, url, **kw):
    return cl.post(url, headers={"X-CSRF-Token": cl.token, "X-Requested-With": "fetch"}, **kw)


def upload_to(cl, code_, blob=None):
    return fetch_post(cl, "/l/%s/aflever" % code_, data={"track": (io.BytesIO(blob or wav), "x.wav")},
                      content_type="multipart/form-data")


def lobby_row(code_):
    return database.connect().execute("SELECT * FROM lobbies WHERE code = ?", (code_,)).fetchone()


bo = client()
r = post(bo, "/ny", {"name": "Anna", "minutes": "5", "team_size": "3", "mode": "byt"})
code_b = r.headers["Location"].rsplit("/", 1)[-1]
bp1, bp2 = client(), client()
post(bp1, "/join", {"code": code_b, "name": "Bo"}); post(bp2, "/join", {"code": code_b, "name": "Cia"})
byters = {"Anna": bo, "Bo": bp1, "Cia": bp2}
s, st = state(bo, code_b)
check("byt: lobbyen er i byt-tilstand, og holdstoerrelsen gaelder ikke", st["mode"] == "byt"
      and st["start_problem"] is None, st.get("start_problem"))
post(bo, "/l/%s/start" % code_b)
s, st = state(bo, code_b)
check("byt: hjulet - alle drejer for sig", st["phase"] == "spin" and len(st["spin"]["order"]) == 3)
clock[0] += core.SPIN_INTRO + 3 * (core.SPIN_SECONDS + core.SPIN_MS / 1000 + core.SPIN_REST) + 1
first_song = {}
parts1 = {}
for n, cl in byters.items():
    s, st = state(cl, code_b)
    b = st["round"]["byt"]
    first_song[n] = [t for t in st["round"]["teams"] if t["mine"]][0]["number"]
    parts1[n] = b["part"]
check("byt: reveal med emne og del", st["phase"] == "reveal" and b["turn"] == 1 and b["topic"]
      and b["part"] in ("hook", "vers") and b["first"] is None, b)
check("byt: baade hook og vers er givet ud", set(parts1.values()) == {"hook", "vers"}, parts1)
clock[0] = lobby_row(code_b)["make_at"] + 30
upload_to(bo, code_b); upload_to(bp1, code_b)                  # Cia afleverer ikke i tur 1
s, st = state(bo, code_b)
check("byt: tur 1 - 2 af 3 har afleveret", st["phase"] == "make" and len(st["make"]["delivered"]) == 2
      and st["make"]["teams"] == 3, st.get("make"))
anna_part1 = st["make"]["mine"]["url"]
clock[0] = lobby_row(code_b)["deadline"] + core.EXTRA_SECONDS + core.GRACE_SECONDS + 1
s, st = state(bo, code_b)
check("byt: efter tur 1 byttes der - reveal af tur 2", st["phase"] == "reveal"
      and st["round"]["byt"]["turn"] == 2, (st["phase"], st["round"].get("byt")))
second_song, got_first = {}, {}
for n, cl in byters.items():
    s, st = state(cl, code_b)
    b = st["round"]["byt"]
    second_song[n] = [t for t in st["round"]["teams"] if t["mine"]][0]["number"]
    got_first[n] = b["first"]
    check("byt: %s faar den anden del end den der blev lavet" % n,
          b["part"] != [parts1[m] for m in byters if first_song[m] == second_song[n]][0], b)
check("byt: ingen faar sin egen sang", all(first_song[n] != second_song[n] for n in byters),
      (first_song, second_song))
check("byt: alle tre sange er givet videre", sorted(second_song.values()) == [1, 2, 3])
cia_song_taker = [n for n in byters if second_song[n] == first_song["Cia"]][0]
check("byt: sangen uden del 1 siger det", got_first[cia_song_taker]["url"] is None)
anna_taker = [n for n in byters if second_song[n] == first_song["Anna"]][0]
url1 = got_first[anna_taker]["url"]
check("byt: den der fik Annas sang, kan hoere del 1", url1 == anna_part1
      and byters[anna_taker].get(url1).status_code == 200)
outsider = [n for n in byters if n not in ("Anna", anna_taker)][0]
check("byt: de andre kan ikke hoere den endnu", byters[outsider].get(url1).status_code == 403)
r = byters[anna_taker].get("/l/%s/beat?hent=1" % code_b)
check("byt: beatet i tur 2 er sangens beat", r.status_code == 200)
clock[0] = lobby_row(code_b)["make_at"] + 20
for cl in byters.values():
    upload_to(cl, code_b, wav24)
clock[0] = lobby_row(code_b)["deadline"] + 1
s, st = state(bo, code_b)
check("byt: alle har afleveret tur 2 -> sangene, uden afstemning", st["phase"] == "result"
      and len(st["result"]["songs"]) == 3, st["phase"])
songs = {sg["number"]: sg for sg in st["result"]["songs"]}
anna_song = songs[first_song["Anna"]]
check("byt: en sang har to dele med hvem der lavede dem", [p_["by"] for p_ in anna_song["parts"]]
      == ["Anna", anna_taker] and anna_song["parts"][0]["label"] != anna_song["parts"][1]["label"]
      and all(p_["url"] for p_ in anna_song["parts"]), anna_song["parts"])
cia_song = songs[first_song["Cia"]]
check("byt: Cias manglende del staar som ikke afleveret - med hendes navn",
      cia_song["parts"][0]["missing"] and cia_song["parts"][0]["by"] == "Cia", cia_song["parts"][0])
check("byt: alle kan hoere alle dele bagefter", byters[outsider].get(url1).status_code == 200)
html = wars_html(bo)
check("byt: historikken viser sangene med emne", code_b in html and anna_song["topic"] in html
      and "Slet din del" in html)
sid1 = url1.rsplit("/", 1)[-1]
r = post(byters[anna_taker], "/tidligere/%s/spor/%s/slet" % (code_b, sid1))
check("byt: man kan ikke slette en andens del", "kun slette dit eget" in " ".join(flashes(byters[anna_taker]))
      and bo.get(url1).status_code == 200)
post(bo, "/tidligere/%s/spor/%s/slet" % (code_b, sid1)); flashes(bo)
check("byt: man kan slette sin egen del", bo.get(url1).status_code == 404)
r = post(bo, "/l/%s/ny-runde" % code_b)
check("byt: ny runde er ogsaa byt", lobby_row(r.headers["Location"].rsplit("/", 1)[-1])["mode"] == "byt")

# Byt alene: man laver selv begge dele.
ab = client()
r = post(ab, "/alene", {"name": "Ene", "minutes": "5", "mode": "byt"})
code_ab = r.headers["Location"].rsplit("/", 1)[-1]
clock[0] += core.SPIN_INTRO
fetch_post(ab, "/l/%s/spin" % code_ab)
clock[0] += core.SPIN_MS / 1000 + core.SPIN_REST + core.REVEAL_SECONDS + 1
s, st = state(ab, code_ab)
part_a = st["round"]["byt"]["part"]
upload_to(ab, code_ab)
post(ab, "/l/%s/afslut" % code_ab)
s, st = state(ab, code_ab)
check("byt alene: 'Jeg er færdig' i tur 1 -> tur 2 med sin egen sang",
      st["phase"] == "reveal" and st["round"]["byt"]["turn"] == 2 and st["round"]["byt"]["first"]["url"]
      and st["round"]["byt"]["part"] != part_a, st["round"].get("byt"))
clock[0] = lobby_row(code_ab)["make_at"] + 5
upload_to(ab, code_ab, wav24)
post(ab, "/l/%s/afslut" % code_ab)
s, st = state(ab, code_ab)
check("byt alene: faerdig - en sang med begge dele", st["phase"] == "result"
      and len(st["result"]["songs"]) == 1 and [p_["by"] for p_ in st["result"]["songs"][0]["parts"]] == ["Ene", "Ene"],
      st["phase"])

# ---------- dagens udfordring ----------
import daily as daily_mod  # noqa: E402
anon_d = client()
html = anon_d.get("/dagens").get_data(as_text=True)
check("dagens: kan ses uden konto, men kraever konto for at vaere med", "kræver en konto" in html)
da, db_ = client(), client()
post(da, "/konto/ny", {"username": "dagA", "password": "hemmelig-1", "password2": "hemmelig-1"}); flashes(da)
post(db_, "/konto/ny", {"username": "dagB", "password": "hemmelig-1", "password2": "hemmelig-1"}); flashes(db_)
html = da.get("/dagens").get_data(as_text=True)
ch = database.connect().execute("SELECT * FROM daily").fetchone()
check("dagens: dagens beat og emne er trukket", ch is not None and ch["topic"] in core.TOPICS
      and ch["topic"] in html and ch["day"] == daily_mod.today().isoformat())
check("dagens: beatet kan hentes med konto", da.get("/dagens/beat?hent=1").status_code == 200
      and anon_d.get("/dagens/beat").status_code == 403)
r = post(anon_d, "/dagens/aflever", {"track": (io.BytesIO(wav), "x.wav")}, content_type="multipart/form-data")
check("dagens: uden konto kan man ikke aflevere", "Log ind" in " ".join(flashes(anon_d)))
post(da, "/dagens/aflever", {"track": (io.BytesIO(wav), "x.wav")}, content_type="multipart/form-data"); flashes(da)
ea = database.connect().execute("SELECT * FROM daily_entries WHERE user_id = (SELECT id FROM users WHERE name='dagA')").fetchone()
check("dagens: aflevering gemt i sin egen mappe", ea is not None and (core.DAILY / ea["file"]).is_file())
check("dagens: B kan ikke hoere A foer B selv har afleveret", db_.get("/dagens/spor/" + ea["id"]).status_code == 403
      and "Aflever dit eget først" in db_.get("/dagens").get_data(as_text=True))
r = db_.post("/dagens/stem", json={"entry": ea["id"], "flames": 4},
             headers={"X-CSRF-Token": db_.token, "X-Requested-With": "fetch"})
check("dagens: ... og kan ikke stemme", r.status_code == 403)
post(db_, "/dagens/aflever", {"track": (io.BytesIO(wav24), "x.wav")}, content_type="multipart/form-data"); flashes(db_)
check("dagens: efter sin egen aflevering kan B hoere A", db_.get("/dagens/spor/" + ea["id"]).status_code == 200)
r = db_.post("/dagens/stem", json={"entry": ea["id"], "flames": 4},
             headers={"X-CSRF-Token": db_.token, "X-Requested-With": "fetch"})
eb = database.connect().execute("SELECT * FROM daily_entries WHERE user_id = (SELECT id FROM users WHERE name='dagB')").fetchone()
r2 = db_.post("/dagens/stem", json={"entry": eb["id"], "flames": 5},
              headers={"X-CSRF-Token": db_.token, "X-Requested-With": "fetch"})
check("dagens: flammer til de andre, ikke til sig selv", r.status_code == 200 and r2.status_code == 403)
html = da.get("/dagens").get_data(as_text=True)
check("dagens: A ser sit nummer med 4 flammer", "4,0 flammer" in html)
post(da, "/dagens/aflever", {"track": (io.BytesIO(wav24), "y.wav")}, content_type="multipart/form-data"); flashes(da)
ea2 = database.connect().execute("SELECT * FROM daily_entries WHERE user_id = (SELECT id FROM users WHERE name='dagA')").fetchone()
check("dagens: et nyt upload erstatter - den gamle fil er vaek", ea2["id"] != ea["id"]
      and not (core.DAILY / ea["file"]).exists() and (core.DAILY / ea2["file"]).is_file())
yesterday = ch["day"]
clock[0] += 86400
run_cleanup(da)
check("dagens: oprydningen roerer ikke dagens numre", (core.DAILY / ea2["file"]).is_file())
dc = client()
post(dc, "/konto/ny", {"username": "dagC", "password": "hemmelig-1", "password2": "hemmelig-1"}); flashes(dc)
html = dc.get("/dagens").get_data(as_text=True)
check("dagens: naeste dag er der en ny udfordring", database.connect().execute("SELECT COUNT(*) FROM daily").fetchone()[0] == 2
      and yesterday in html)
check("dagens: en afsluttet dag kan hoeres af alle med konto", dc.get("/dagens/spor/" + ea2["id"]).status_code == 200
      and "dagA" in dc.get("/dagens/" + yesterday).get_data(as_text=True))
r = post(da, "/dagens/aflever", {"track": (io.BytesIO(wav), "x.wav")}, content_type="multipart/form-data"); flashes(da)
check("dagens: gaarsdagens nummer staar der stadig efter dagens aflevering", database.connect().execute(
      "SELECT COUNT(*) FROM daily_entries WHERE user_id = (SELECT id FROM users WHERE name='dagA')").fetchone()[0] == 2)
post(dc, "/dagens/spor/%s/slet" % ea2["id"])
check("dagens: man kan ikke slette en andens", (core.DAILY / ea2["file"]).is_file())
post(da, "/dagens/spor/%s/slet" % ea2["id"]); flashes(da)
check("dagens: man kan slette sit eget", not (core.DAILY / ea2["file"]).exists())
check("dagens: ugyldig dato giver 404", da.get("/dagens/2026-13-45").status_code == 404
      and da.get("/dagens/../../etc").status_code == 404)
post(db_, "/konto/slet", {"password": "hemmelig-1"}); flashes(db_)
check("dagens: en slettet konto tager sine numre med", not (core.DAILY / eb["file"]).exists()
      and database.connect().execute("SELECT COUNT(*) FROM daily_entries WHERE id = ?", (eb["id"],)).fetchone()[0] == 0)

# ---------- beats fra YouTube ----------
import youtube  # noqa: E402
check("youtube: link-formater", youtube.video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1") == "dQw4w9WgXcQ"
      and youtube.video_id("youtu.be/dQw4w9WgXcQ?t=4") == "dQw4w9WgXcQ"
      and youtube.video_id("https://m.youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ")
check("youtube: andre sider og playlister afvises", all(youtube.video_id(u) is None for u in (
      "https://evil.com/watch?v=dQw4w9WgXcQ", "https://www.youtube.com.evil.com/watch?v=dQw4w9WgXcQ",
      "file:///etc/passwd", "https://www.youtube.com/playlist?list=PL1", "javascript:alert(1)", "")))
check("youtube: titlen renses", youtube.clean_title('(FREE) Afro Trap Type Beat 2026 - \uff02Global\uff02') == "Global"
      and youtube.clean_title("Mobb Deep - Shook Ones, Pt II [Instrumental]") == "Mobb Deep - Shook Ones, Pt II")

adm.token = csrf(adm)
post(adm, "/admin/login", {"password": "admin-password-123"}); flashes(adm)   # uret er skruet frem siden
adm.token = csrf(adm)
fake = {"mode": "ok"}
def fake_fetch(vid, workdir, max_bytes, max_seconds):
    if fake["mode"] == "bot":
        raise youtube.FetchError(youtube.explain("ERROR: [youtube] x: Sign in to confirm you're not a bot"))
    out = workdir / (vid + ".mp3")
    out.write_bytes(mp3 if fake["mode"] == "ok" else b"ikke lyd" * 100)
    return out, "(FREE) Drill Type Beat - \uff02Kold\uff02"
youtube.fetch = fake_fetch
admin.spawn = lambda fn, *a: fn(*a)                     # med det samme i testen

r = post(anon, "/admin/youtube", {"url": "https://youtu.be/aaaaaaaaaaa", "genre": str(gid["Trap"])})
check("youtube: kun admin", r.status_code == 302 and r.headers["Location"].endswith("/admin")
      and not database.connect().execute("SELECT COUNT(*) FROM imports").fetchone()[0])
r = post(adm, "/admin/youtube", {"url": "https://vimeo.com/123", "genre": str(gid["Trap"])})
check("youtube: andet end youtube afvises", "ikke et link til en YouTube-video" in " ".join(flashes(adm)))
r = post(adm, "/admin/youtube", {"url": "https://youtu.be/aaaaaaaaaaa", "genre": "999"})
check("youtube: genre skal findes", "Vælg en genre" in " ".join(flashes(adm)))

beats_before = len(list(core.BEATS.iterdir()))
r = post(adm, "/admin/youtube", {"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa", "title": "", "genre": str(gid["Lofi"])})
flashes(adm)
row = database.connect().execute("SELECT * FROM beats WHERE source = 'youtube:aaaaaaaaaaa'").fetchone()
check("youtube: beatet hentes og laegges op, titel fra videoen", row is not None and row["title"] == "Kold"
      and row["kind"] == "mp3" and row["genre_id"] == gid["Lofi"] and len(list(core.BEATS.iterdir())) == beats_before + 1, dict(row) if row else None)
imp = adm.get("/admin/hentninger").get_json()["imports"]
check("youtube: status vises som faerdig", imp and imp[0]["status"] == "done" and "Kold er lagt op" in imp[0]["message"], imp)
r = post(adm, "/admin/youtube", {"url": "youtu.be/aaaaaaaaaaa", "title": "Igen", "genre": str(gid["Lofi"])})
check("youtube: samme video to gange afvises", "lagt op før" in " ".join(flashes(adm)))

post(adm, "/admin/youtube", {"url": "youtu.be/bbbbbbbbbbb", "title": "Med titel", "genre": str(gid["Trap"])})
flashes(adm)
check("youtube: egen titel bruges", database.connect().execute(
      "SELECT title FROM beats WHERE source = 'youtube:bbbbbbbbbbb'").fetchone()[0] == "Med titel")

fake["mode"] = "bot"
post(adm, "/admin/youtube", {"url": "youtu.be/ccccccccccc", "genre": str(gid["Trap"])}); flashes(adm)
imp = adm.get("/admin/hentninger").get_json()["imports"]
check("youtube: bot-tjek forklares paa dansk", imp[0]["status"] == "failed" and "bot-tjek" in imp[0]["message"], imp[0])
fake["mode"] = "junk"
post(adm, "/admin/youtube", {"url": "youtu.be/ddddddddddd", "genre": str(gid["Trap"])}); flashes(adm)
imp = adm.get("/admin/hentninger").get_json()["imports"]
check("youtube: fil der ikke er lyd, afvises og slettes", imp[0]["status"] == "failed"
      and "kunne ikke bruges" in imp[0]["message"] and not (core.TMP / "ddddddddddd.mp3").exists(), imp[0])

conn = database.connect()
conn.execute("INSERT INTO imports (video, genre_id, created_at, updated_at) VALUES ('eeeeeeeeeee', ?, ?, ?)",
             (gid["Trap"], clock[0] - core.YT_STALE_SECONDS - 5, clock[0] - core.YT_STALE_SECONDS - 5))
conn.commit()
imp = adm.get("/admin/hentninger").get_json()["imports"]
check("youtube: haengende hentning markeres som afbrudt", any(i["status"] == "failed" and "afbrudt" in i["message"] for i in imp))
html = adm.get("/admin").get_data(as_text=True)
check("youtube: admin-siden viser formular og hentninger", "Hent fra YouTube" in html and "imports-list" in html)
# Ryd op, saa resten af testene ser samme beats som foer.
for r_ in database.connect().execute("SELECT id FROM beats WHERE source LIKE 'youtube:%'").fetchall():
    post(adm, "/admin/beat/%s/slet" % r_[0]); flashes(adm)

# ---------- type beats fra YouTube (kun links og indlejring) ----------
import json as json_mod  # noqa: E402
import urllib.error  # noqa: E402
import urllib.parse  # noqa: E402
import ytbeats  # noqa: E402

YT_KEY = "test-noegle-HEMMELIG-123"
yt_calls = []


class FakeResp:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


def yt_item(vid, title, channel="Prod &amp; Co", cid="UCabcdefghijklmnopqrstuv"):
    return {"id": {"kind": "youtube#video", "videoId": vid},
            "snippet": {"title": title, "channelTitle": channel, "channelId": cid,
                        "publishedAt": "2026-06-01T12:00:00Z"}}


def fake_yt(req, timeout=None):
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)
    yt_calls.append(q)
    genre = q["q"][0].rsplit(" type beat", 1)[0]
    n = len(yt_calls)
    items = [yt_item("dup00000000", "Delt &quot;beat&quot;"),           # samme video i alle genrer
             yt_item(("g%d" % n).ljust(11, "x"), "%s type beat &#39;Natlys&#39;" % genre),
             yt_item("for-kort", "Ugyldigt id"),
             {"id": {"kind": "youtube#channel", "channelId": "UCx"}, "snippet": {}}]
    return FakeResp(json_mod.dumps({"items": items}).encode())


def yt_db():
    return database.connect()


yt_db_conn = yt_db()
yt_genres = [r["name"] for r in yt_db_conn.execute("SELECT name FROM genres ORDER BY name")]
cols = {r["name"] for r in yt_db_conn.execute("PRAGMA table_info(yt_beats)")}
check("yt_beats-tabellen findes efter opstart",
      {"genre", "video_id", "title", "channel", "published_at", "added_at"} <= cols, cols)
check("der er genrer at soege paa", len(yt_genres) >= 2, yt_genres)

ytbeats._urlopen = fake_yt
os.environ.pop("YOUTUBE_API_KEY", None)
try:
    ytbeats.fetch_all(yt_db_conn)
    no_key = None
except ytbeats.FetchError as exc:
    no_key = str(exc)
check("uden YOUTUBE_API_KEY: klar besked og ingen soegning", no_key and "YOUTUBE_API_KEY" in no_key and not yt_calls, no_key)
check("en koersel uden noegle taeller ikke som dagens koersel", ytbeats._last_run(yt_db_conn) == 0.0)

os.environ["YOUTUBE_API_KEY"] = YT_KEY
added, known, errors = ytbeats.fetch_all(yt_db_conn)
q0 = yt_calls[0]
year_ago = time.strftime("%Y-%m-%d", time.gmtime(clock[0] - 365 * 86400))
check("en soegning pr. genre", len(yt_calls) == len(yt_genres), len(yt_calls))
check("soegningen: <genre> type beat, video, relevans, 10 resultater, noeglen fra miljoeet",
      q0["q"] == [yt_genres[0] + " type beat"] and q0["type"] == ["video"] and q0["order"] == ["relevance"]
      and q0["maxResults"] == ["10"] and q0["key"] == [YT_KEY] and q0["part"] == ["snippet"], q0)
check("kun fra det seneste aar (publishedAfter)", q0["publishedAfter"][0].startswith(year_ago), q0["publishedAfter"])
check("nye og kendte taelles: den delte video gemmes kun en gang",
      added == len(yt_genres) + 1 and known == len(yt_genres) - 1 and not errors, (added, known, errors))
rows = yt_db_conn.execute("SELECT * FROM yt_beats ORDER BY id").fetchall()
check("ugyldige id'er og kanaler springes over", all(len(r["video_id"]) == 11 for r in rows)
      and not any(r["video_id"] == "for-kort" for r in rows))
check("titler og kanalnavne afkodes (html.unescape)",
      rows[0]["title"] == 'Delt "beat"' and rows[0]["channel"] == "Prod & Co"
      and any("'Natlys'" in r["title"] for r in rows), [r["title"] for r in rows])

before = len(yt_calls)
try:
    ytbeats.fetch_all(yt_db_conn)
    again = None
except ytbeats.FetchError as exc:
    again = str(exc)
check("hoejst en koersel i doegnet (kvoten)", again and "doegnet" in again and len(yt_calls) == before, again)
clock[0] += 21 * 3600
added2, known2, _ = ytbeats.fetch_all(yt_db_conn)
check("naeste dag: kendte videoer springes over", added2 == len(yt_genres) and known2 == len(yt_genres), (added2, known2))
ytbeats.fetch_all(yt_db_conn, force=True)
check("--force springer doegngraensen over", len(yt_calls) == before + 2 * len(yt_genres))


def quota_yt(req, timeout=None):
    yt_calls.append(req.full_url)
    body = json_mod.dumps({"error": {"code": 403, "errors": [{"reason": "quotaExceeded"}]}}).encode()
    raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(body))


ytbeats._urlopen = quota_yt
before = len(yt_calls)
added3, known3, errors3 = ytbeats.fetch_all(yt_db_conn, force=True)
check("kvoten brugt op: stopper efter foerste genre og siger hvorfor",
      len(yt_calls) == before + 1 and len(errors3) == 1 and "quotaExceeded" in errors3[0], errors3)
check("noeglen staar aldrig i en fejlbesked", YT_KEY not in " ".join(errors3))
out = io.StringIO()
real_stdout, sys.stdout = sys.stdout, out
try:
    code_yt = ytbeats.cli(force=True)
finally:
    sys.stdout = real_stdout
check("fetch-yt: exit 1 naar intet lykkes, og noeglen skrives ikke ud",
      code_yt == 1 and YT_KEY not in out.getvalue() and "quotaExceeded" in out.getvalue(), out.getvalue())
ytbeats._urlopen = fake_yt

pub = client()
r = pub.get("/type-beats")
body = r.get_data(as_text=True)
check("siden /type-beats svarer", r.status_code == 200)
check("afspilleren er youtube-nocookie.com/embed/<id>",
      'src="https://www.youtube-nocookie.com/embed/dup00000000"' in body)
check("kanalnavnet linker til kanalen", 'href="https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv"' in body
      and "Prod &amp; Co" in body)
check("afspilleren faar en referrer (ellers afviser YouTube den)", 'referrerpolicy="strict-origin-when-cross-origin"' in body)
check("ingen inline-scripts eller -styles paa siden",
      not re.search(r"<script(?![^>]*\bsrc=)|\son[a-z]+=|\sstyle=\"", body))
check("CSP tillader kun youtube-nocookie.com i iframes",
      "frame-src https://www.youtube-nocookie.com;" in r.headers["Content-Security-Policy"])
check("menuen linker til type beats", 'href="/type-beats"' in pub.get("/").get_data(as_text=True))
check("en gaest faar ingen fjern-knap", "/slet" not in body)

hide_id = rows[0]["id"]
r = post(pub, "/type-beats/%d/slet" % hide_id)
check("kun admin kan fjerne en video", yt_db_conn.execute(
    "SELECT hidden FROM yt_beats WHERE id = ?", (hide_id,)).fetchone()["hidden"] == 0, r.status_code)
post(adm, "/admin/login", {"password": "admin-password-123"})   # uret er skruet et doegn frem
adm.token = csrf(adm)                                              # login giver en ny session
r = post(adm, "/type-beats/%d/slet" % hide_id)
body = pub.get("/type-beats").get_data(as_text=True)
check("admin fjerner en video: den forsvinder fra siden", r.status_code == 302 and "dup00000000" not in body)
ytbeats.fetch_all(yt_db_conn, force=True)
check("og naeste koersel henter den ikke frem igen", "dup00000000" not in pub.get("/type-beats").get_data(as_text=True))

# "Tilfoej til Songwars": admins almindelige hentning, fra listen.
check("en gaest ser ingen Tilfoej-knap", "Tilføj til Songwars" not in pub.get("/type-beats").get_data(as_text=True))
pick = yt_db_conn.execute("SELECT y.video_id, y.genre, g.name FROM yt_beats y JOIN genres g ON g.id = y.genre"
                          " WHERE y.hidden = 0 AND y.video_id LIKE 'g%' ORDER BY y.id LIMIT 1").fetchone()
body = adm.get("/type-beats").get_data(as_text=True)
check("admin ser Tilfoej til Songwars med videoens link og genre",
      "Tilføj til Songwars" in body and 'value="https://www.youtube.com/watch?v=%s"' % pick["video_id"] in body
      and 'name="genre" value="%d"' % pick["genre"] in body and 'action="/admin/youtube"' in body)
fake["mode"] = "ok"
r = post(adm, "/admin/youtube", {"url": "https://www.youtube.com/watch?v=" + pick["video_id"],
                                 "genre": str(pick["genre"]), "title": "", "from": "type-beats"})
added_beat = yt_db_conn.execute("SELECT genre_id FROM beats WHERE source = ?", ("youtube:" + pick["video_id"],)).fetchone()
check("Tilfoej: beatet hentes ind i den rigtige genre, og man kommer tilbage til listen",
      r.status_code == 302 and r.headers["Location"].endswith("/type-beats")
      and added_beat and added_beat["genre_id"] == pick["genre"], (r.status_code, r.headers.get("Location"), added_beat))
flashes(adm)
body = adm.get("/type-beats").get_data(as_text=True)
item = body.split(pick["video_id"])[-1][:1500]
check("bagefter staar videoen som I hjulet", "I hjulet" in item and "Tilføj til Songwars" not in item.split("</li>")[0])
r = post(adm, "/admin/youtube", {"url": "https://www.youtube.com/watch?v=" + pick["video_id"],
                                 "genre": str(pick["genre"]), "from": "https://ond.example"})
check("from kan ikke sende en videre til en anden side", r.headers["Location"].endswith("/admin"))
flashes(adm)

# "Hent alle til hjulet": afkryds flere, de hentes et ad gangen fra en koe.
body = pub.get("/type-beats").get_data(as_text=True)
check("en gaest ser ingen afkrydsning eller Hent alle", 'name="pick"' not in body and "Hent alle til hjulet" not in body)
body = adm.get("/type-beats").get_data(as_text=True)
check("admin ser afkrydsning (form=pick-form) og Hent alle til hjulet",
      'name="pick"' in body and 'form="pick-form"' in body and "Hent alle til hjulet" in body
      and 'id="pick-form"' in body and "typebeats.js" in body)
free = yt_db_conn.execute(
    "SELECT y.id, y.video_id, y.genre FROM yt_beats y WHERE y.hidden = 0 AND y.video_id NOT IN"
    " (SELECT substr(source, 9) FROM beats WHERE source LIKE 'youtube:%') ORDER BY y.id LIMIT 3").fetchall()
wheel_row = yt_db_conn.execute("SELECT id FROM yt_beats WHERE video_id = ?", (pick["video_id"],)).fetchone()
hidden_row = yt_db_conn.execute("SELECT id FROM yt_beats WHERE hidden = 1 LIMIT 1").fetchone()

r = post(pub, "/type-beats/hent", {"pick": [str(free[0]["id"])]})
check("kun admin kan hente alle", not yt_db_conn.execute(
    "SELECT 1 FROM imports WHERE video = ?", (free[0]["video_id"],)).fetchone())
r = post(adm, "/type-beats/hent", {})
check("intet valgt: en besked, ingen koe", "Vælg mindst ét" in " ".join(flashes(adm)))

real_spawn = admin.spawn
spawned = []
admin.spawn = lambda fn, *a: spawned.append(fn)              # koeen staar stille, saa den kan ses
r = post(adm, "/type-beats/hent", {"pick": [str(free[0]["id"]), str(free[1]["id"]),
                                            str(wheel_row["id"]), str(hidden_row["id"]), "x"]})
msg = " ".join(flashes(adm))
queued = yt_db_conn.execute("SELECT video, genre_id, status FROM imports WHERE status = 'queued' ORDER BY id").fetchall()
check("de valgte saettes i koe med deres genre; i hjulet og skjulte springes over",
      [(q["video"], q["genre_id"]) for q in queued] == [(free[0]["video_id"], free[0]["genre"]),
                                                        (free[1]["video_id"], free[1]["genre"])]
      and spawned == [admin.run_queue] and r.headers["Location"].endswith("/type-beats"), (queued, msg))
check("beskeden siger hvor mange og hvor mange der blev sprunget over", "2 beats er sat i kø" in msg and "2 var allerede" in msg, msg)
body = adm.get("/type-beats").get_data(as_text=True)
item = body.split(free[0]["video_id"])[-1].split("</li>")[0]
check("en video i koeen staar som I koe og kan ikke vaelges igen", "I kø" in item and 'name="pick" value="%d"' % free[0]["id"] not in body)
r = post(adm, "/type-beats/hent", {"pick": [str(free[0]["id"])]})
check("valgt igen mens den er i koe: ikke to gange", "allerede i hjulet eller ved at blive hentet" in " ".join(flashes(adm))
      and yt_db_conn.execute("SELECT COUNT(*) FROM imports WHERE video = ?", (free[0]["video_id"],)).fetchone()[0] == 1)

clock[0] += admin.QUEUE_IDLE_SECONDS + 5                     # "serveren blev genstartet midt i koeen"
spawned.clear()
adm.get("/admin/hentninger")
check("en koe der staar stille, startes igen", spawned == [admin.run_queue], spawned)
admin.spawn = real_spawn
fake["mode"] = "ok"
admin.run_queue()
done = yt_db_conn.execute("SELECT status FROM imports WHERE video IN (?, ?)",
                          (free[0]["video_id"], free[1]["video_id"])).fetchall()
landed = yt_db_conn.execute("SELECT genre_id FROM beats WHERE source IN (?, ?) ORDER BY source",
                            ("youtube:" + free[0]["video_id"], "youtube:" + free[1]["video_id"])).fetchall()
check("koeen hentes faerdig: begge er beats i hjulet i deres genre",
      [d["status"] for d in done] == ["done", "done"] and len(landed) == 2, (done, landed))
check("og staar som I hjulet bagefter", adm.get("/type-beats").get_data(as_text=True)
      .split(free[1]["video_id"])[-1].split("</li>")[0].count("I hjulet") == 1)
r = post(adm, "/type-beats/hent", {"pick": [str(i) for i in range(1, 60)]})
check("hoejst 50 ad gangen", "Højst 50" in " ".join(flashes(adm)))

yt_db_conn.execute("INSERT INTO genres (name, created_at) VALUES ('Typebeat-testgenre', 0)")
gid = yt_db_conn.execute("SELECT id FROM genres WHERE name = 'Typebeat-testgenre'").fetchone()["id"]
yt_db_conn.execute("INSERT INTO yt_beats (genre, video_id, title, channel, added_at) VALUES (?, 'zzzzzzzzzzz', 't', 'c', 0)", (gid,))
yt_db_conn.commit()
post(adm, "/admin/genre/%d/slet" % gid)
check("slettes genren, gaar dens type beats med", not yt_db_conn.execute(
    "SELECT 1 FROM yt_beats WHERE video_id = 'zzzzzzzzzzz'").fetchone())
yt_db_conn.close()

# ---------- migrering ----------
import sqlite3  # noqa: E402
old_db = DATA / "gammel.db"
c = sqlite3.connect(old_db)
c.executescript("CREATE TABLE teams (id INTEGER PRIMARY KEY, lobby_id INTEGER NOT NULL, number INTEGER NOT NULL);"
                "CREATE TABLE lobbies (id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, owner_id INTEGER,"
                " minutes INTEGER NOT NULL, team_size INTEGER NOT NULL, genre_id INTEGER,"
                " status TEXT NOT NULL DEFAULT 'lobby', beat_id TEXT, genre_name TEXT NOT NULL DEFAULT '',"
                " beat_title TEXT NOT NULL DEFAULT '', started_at REAL, make_at REAL, deadline REAL,"
                " voting_at REAL, done_at REAL, created_at REAL NOT NULL);")
c.commit(); c.close()
real_db = core.DB_PATH
core.DB_PATH = old_db
database.init_db(); database.init_db()
c = database.connect()
cols = {r["name"] for r in c.execute("PRAGMA table_info(teams)")} | {r["name"] for r in c.execute("PRAGMA table_info(lobbies)")}
c.close()
core.DB_PATH = real_db
check("gammel database faar hjulets kolonner (og to gange er ufarligt)",
      {"spin_order", "genre_name", "beat_id", "spun_at", "spun_by", "turn_at"} <= cols, cols)

# ---------- sider ----------
fresh = client()
r = post(fresh, "/ny", {"name": "Sidetest", "minutes": "5", "team_size": "1"})
c4 = r.headers["Location"].rsplit("/", 1)[-1]
pages = [fresh.get(u) for u in ("/", "/l/" + c4)] + [adm.get("/admin")]
check("sider svarer 200", [p.status_code for p in pages] == [200, 200, 200])
check("ingen inline-scripts eller -handlers nogen steder", not any(
    re.search(r"<script(?![^>]*\bsrc=)|\son[a-z]+=|\sstyle=\"", p.get_data(as_text=True)) for p in pages))
check("healthz", fresh.get("/healthz").get_data(as_text=True) == "ok")

print("\n%d ok, %d fejl" % (ok_n, bad_n))
shutil.rmtree(DATA, ignore_errors=True)
sys.exit(1 if bad_n else 0)
