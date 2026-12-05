"""PitWall web server: the dashboard behind a login, with live timing and automatic refreshes.

Run locally:   python -m uvicorn server:app --app-dir pitwall/live --port 8770
In Docker:     see Dockerfile (port 7860 for Hugging Face Spaces).

Settings (environment variables; locally they may also live in a gitignored .pitwall.env file):
  PITWALL_USER, PITWALL_PASSWORD_HASH   login (make the hash with: python pitwall/live/hashpw.py)
  PITWALL_SECRET                        signs the login cookie; set it so logins survive restarts
  F1_USERNAME, F1_PASSWORD              free formula1.com account for the live feed
  PITWALL_MODE                          auto (default: live during every session) | replay | off
  PITWALL_REPLAY, PITWALL_REPLAY_SPEED  archive path or "latest", and playback speed (replay mode)
  PITWALL_PIPELINE                      1 (default) = rerun the data pipeline after sessions
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
from datetime import timezone
from pathlib import Path
from urllib.parse import parse_qs

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))                 # pitwall/ (config.py, ...)
ROOT = HERE.parents[1]


def _load_env_file():
    f = ROOT / ".pitwall.env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_env_file()

import bcrypt                                          # noqa: E402
from fastapi import FastAPI, Request                   # noqa: E402
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse  # noqa: E402

from config import CURRENT_SEASON                      # noqa: E402
from live import model                                 # noqa: E402
from live import inrace                                # noqa: E402
from live.feed import LiveSource, RaceState, ReplaySource  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("pitwall.server")

PREVIEW = ROOT / "powerbi" / "preview"
USER = os.environ.get("PITWALL_USER", "")
PW_HASH = os.environ.get("PITWALL_PASSWORD_HASH", "").encode()
SECRET = os.environ.get("PITWALL_SECRET", "").encode() or secrets.token_bytes(32)
if not os.environ.get("PITWALL_SECRET"):
    log.warning("PITWALL_SECRET not set: logins will not survive a restart")
MODE = os.environ.get("PITWALL_MODE", "auto")
SESSION_HOURS = 12
COOKIE = "pitwall_session"

# session length + margin, per session type (hours after the scheduled start)
WINDOW_H = {"Race": 3.0, "Sprint": 1.5, "Qualifying": 1.75, "Sprint Qualifying": 1.5, "Sprint Shootout": 1.5}
PIPELINE_AFTER = {"Race", "Sprint", "Qualifying"}     # sessions whose results change the dashboard
PIPELINE_DELAYS_H = (1.0, 6.0)                        # results APIs publish with some delay

state = RaceState()
ref = model.Reference()
app = FastAPI(title="PitWall", docs_url=None, redoc_url=None, openapi_url=None)


# ------------------------------------------------------------------ login
def sign(user, expires):
    msg = f"{user}|{expires}".encode()
    mac = hmac.new(SECRET, msg, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(msg + b"|" + mac).decode()


def verify(token):
    try:
        raw = base64.urlsafe_b64decode(token.encode())
        user, expires, mac = raw.split(b"|", 2)
        good = hmac.new(SECRET, user + b"|" + expires, hashlib.sha256).digest()
        return hmac.compare_digest(mac, good) and int(expires) > time.time() and user.decode() == USER
    except Exception:
        return False


FAILS = {}                       # ip -> [timestamps of failed logins]
MAX_FAILS, FAIL_WINDOW = 5, 15 * 60


def locked(ip):
    recent = [t for t in FAILS.get(ip, []) if time.time() - t < FAIL_WINDOW]
    FAILS[ip] = recent
    return len(recent) >= MAX_FAILS


def client_ip(request):
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")


LOGIN_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>PitWall - sign in</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;font-family:'Segoe UI',system-ui,sans-serif;
color:#F4F4F6;background:#07070A url(/static/pitwall_bg.png) center/cover}
form{width:320px;padding:28px;border-radius:14px;background:rgba(255,255,255,.08);border:1px solid rgba(255,255,255,.16);
backdrop-filter:blur(14px)}h1{margin:0 0 4px;font-size:28px;letter-spacing:1px}h1 b{color:#E10600}
p{margin:0 0 18px;color:#A9A9B3;font-size:13px}label{display:block;font-size:12px;color:#C9C9CF;margin:10px 0 4px}
input{width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #3B3B46;background:#111117;color:#fff;font-size:14px}
button{margin-top:18px;width:100%;padding:11px;border:0;border-radius:8px;background:#E10600;color:#fff;font-weight:600;font-size:14px;cursor:pointer}
.err{color:#FF6B66;font-size:13px;margin-top:12px}</style></head><body>
<form method="post" action="/login"><h1><b>PIT</b>WALL</h1><p>Private race-engineering dashboard</p>
<label for="u">Username</label><input id="u" name="username" autocomplete="username" required autofocus>
<label for="p">Password</label><input id="p" name="password" type="password" autocomplete="current-password" required>
<button type="submit">Sign in</button>{err}</form></body></html>"""


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    open_paths = ("/login", "/static/pitwall_bg.png", "/healthz")
    if path in open_paths or verify(request.cookies.get(COOKIE, "")):
        resp = await call_next(request)
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        return resp
    if path.startswith("/api/"):
        return JSONResponse({"error": "login required"}, status_code=401)
    return RedirectResponse("/login", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_page():
    if not USER or not PW_HASH:
        return HTMLResponse(LOGIN_HTML.replace("{err}", '<div class="err">Login is not configured on the server '
                                               '(PITWALL_USER / PITWALL_PASSWORD_HASH).</div>'), status_code=503)
    return LOGIN_HTML.replace("{err}", "")


@app.post("/login")
async def login(request: Request):
    ip = client_ip(request)
    if locked(ip):
        return HTMLResponse(LOGIN_HTML.replace("{err}", '<div class="err">Too many attempts. Try again in 15 minutes.'
                                               '</div>'), status_code=429)
    body = (await request.body())[:4096].decode("utf-8", "replace")   # plain urlencoded form, no extra package
    form = {k: v[0] for k, v in parse_qs(body).items()}
    user, pw = form.get("username", ""), form.get("password", "")
    ok = bool(USER and PW_HASH) and hmac.compare_digest(user, USER)
    try:
        ok = bcrypt.checkpw(pw.encode(), PW_HASH) and ok     # always run bcrypt: same timing for bad users
    except ValueError:
        ok = False
    if not ok:
        FAILS.setdefault(ip, []).append(time.time())
        return HTMLResponse(LOGIN_HTML.replace("{err}", '<div class="err">Wrong username or password.</div>'),
                            status_code=401)
    FAILS.pop(ip, None)
    resp = RedirectResponse("/", status_code=303)
    https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    resp.set_cookie(COOKIE, sign(USER, int(time.time()) + SESSION_HOURS * 3600), max_age=SESSION_HOURS * 3600,
                    httponly=True, samesite="lax", secure=https)
    return resp


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


@app.get("/healthz")
def healthz():
    return {"ok": True}


# ------------------------------------------------------------------ dashboard files
@app.get("/")
def index():
    return FileResponse(PREVIEW / "team_overview.html", headers={"Cache-Control": "no-cache"})


@app.get("/static/{name}")
def static(name: str):
    f = (PREVIEW / name).resolve()
    if f.parent != PREVIEW.resolve() or not f.is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(f, headers={"Cache-Control": "no-cache"})


@app.get("/data.js")
def data_js():
    return FileResponse(PREVIEW / "data.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/pitwall_bg.png")
def bg():
    return FileResponse(PREVIEW / "pitwall_bg.png")


# ------------------------------------------------------------------ live API
_cache = {"version": -1, "payload": None}


@app.get("/api/live")
def api_live():
    topics, meta = state.snapshot()
    if meta["version"] != _cache["version"]:
        payload = model.build(topics, meta, ref, CURRENT_SEASON) if topics else {"meta": meta}
        _cache.update(version=meta["version"], payload=payload)
    out = dict(_cache["payload"])
    out["meta"] = meta
    out["schedule"] = scheduler.public()
    out["pred"] = model._safe(predictor.public()) if topics else None
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


@app.get("/api/version")
def api_version():
    f = PREVIEW / "data.js"
    return {"data": int(f.stat().st_mtime) if f.exists() else 0, "pipeline": pipeline.public()}


@app.post("/api/replay")
def api_replay(speed: float = 20.0, path: str = ""):
    if scheduler.live_now():
        return JSONResponse({"error": "a session is live; replay disabled"}, status_code=409)
    scheduler.start_replay(path or None, max(1.0, min(speed, 120.0)))
    return {"ok": True}


@app.post("/api/stop")
def api_stop():
    scheduler.stop_source()
    state.set_status("idle", "stopped")
    return {"ok": True}


# ------------------------------------------------------------------ pipeline refresh
class Pipeline:
    """Reruns pitwall/run_all.py (mining is cached, so only new data is fetched) after sessions."""

    def __init__(self):
        self.lock = threading.Lock()
        self.status, self.last_run, self.last_ok, self.pending = "idle", None, None, []

    def schedule(self, at_epoch, reason):
        self.pending.append((at_epoch, reason))
        self.pending.sort()

    def due(self):
        now = time.time()
        if self.pending and self.pending[0][0] <= now and not self.lock.locked():
            _, reason = self.pending.pop(0)
            threading.Thread(target=self.run, args=(reason,), daemon=True).start()

    def run(self, reason):
        if os.environ.get("PITWALL_PIPELINE", "1") != "1":
            return
        with self.lock:
            self.status, self.last_run = f"running ({reason})", time.time()
            log.info("pipeline start: %s", reason)
            r = subprocess.run([sys.executable, str(ROOT / "pitwall" / "run_all.py")], cwd=str(ROOT),
                               capture_output=True, text=True, timeout=4 * 3600)
            if r.returncode == 0:
                ref.load()
                self.status, self.last_ok = "ok", time.time()
            else:
                self.status = "failed: " + (r.stderr or r.stdout)[-300:]
            log.info("pipeline end: %s", self.status[:120])

    def public(self):
        return dict(status=self.status, lastRun=self.last_run, lastOk=self.last_ok,
                    pending=[dict(at=a, reason=r) for a, r in self.pending])


pipeline = Pipeline()


# ------------------------------------------------------------------ scheduler
class Scheduler(threading.Thread):
    """Starts the live feed shortly before each session and stops it after; queues pipeline reruns."""

    def __init__(self):
        super().__init__(daemon=True, name="pitwall-scheduler")
        self.sessions, self.loaded_at = [], 0
        self.source, self.window = None, None
        self.lock = threading.Lock()

    def load_schedule(self):
        try:
            import warnings
            warnings.filterwarnings("ignore")
            import fastf1
            fastf1.set_log_level("ERROR")
            sched = fastf1.get_event_schedule(CURRENT_SEASON, include_testing=False)
            out = []
            for r in sched.itertuples():
                for i in range(1, 6):
                    name, utc = getattr(r, f"Session{i}"), getattr(r, f"Session{i}DateUtc")
                    if name and str(utc) != "NaT":
                        start = utc.to_pydatetime().replace(tzinfo=timezone.utc).timestamp()
                        out.append(dict(event=r.EventName, session=name, start=start,
                                        end=start + WINDOW_H.get(name, 1.5) * 3600))
            self.sessions, self.loaded_at = out, time.time()
        except Exception as exc:
            log.warning("schedule load failed: %s", exc)

    def current_window(self):
        now = time.time()
        for s in self.sessions:
            if s["start"] - 10 * 60 <= now <= s["end"]:
                return s
        return None

    def live_now(self):
        return isinstance(self.source, LiveSource) and self.source.is_alive()

    def stop_source(self):
        with self.lock:
            if self.source:
                self.source.stop()
            self.source = None

    def start_replay(self, path, speed):
        self.stop_source()
        with self.lock:
            self.source = ReplaySource(state, path=path, speed=speed)
            self.source.start()

    def public(self):
        now = time.time()
        nxt = next((s for s in self.sessions if s["end"] > now), None)
        return dict(mode=MODE, window=self.window, next=nxt)

    def run(self):
        if MODE == "replay":
            p = os.environ.get("PITWALL_REPLAY", "latest")
            self.start_replay(None if p == "latest" else p, float(os.environ.get("PITWALL_REPLAY_SPEED", "20")))
        while True:
            try:
                if time.time() - self.loaded_at > 6 * 3600:
                    self.load_schedule()
                if MODE == "auto":
                    win = self.current_window()
                    if win and not self.live_now():
                        log.info("session window open: %s %s", win["event"], win["session"])
                        self.stop_source()
                        with self.lock:
                            self.window = win
                            self.source = LiveSource(state, until=win["end"])
                            self.source.start()
                    elif not win and self.window:
                        done = self.window
                        self.window = None
                        if done["session"] in PIPELINE_AFTER:
                            for h in PIPELINE_DELAYS_H:
                                pipeline.schedule(done["end"] + h * 3600, f"after {done['event']} {done['session']}")
                pipeline.due()
            except Exception:
                log.exception("scheduler tick failed")
            time.sleep(30)


scheduler = Scheduler()
predictor = inrace.Predictor(state, ref, model.build, CURRENT_SEASON)


@app.on_event("startup")
def _start():
    if MODE != "off":
        scheduler.start()
    predictor.start()
    log.info("PitWall up (mode=%s, login %s)", MODE, "configured" if USER and PW_HASH else "NOT configured")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8770")))
