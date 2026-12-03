"""Where live data comes from.

Two sources fill the same RaceState:
  LiveSource   - F1's live-timing SignalR feed (the stream the official live timing app uses).
                 Signs in with a free formula1.com account (F1_USERNAME / F1_PASSWORD); no F1 TV needed.
                 If sign-in fails it still tries without a token, which F1 may or may not allow.
  ReplaySource - the same messages from F1's archive of a finished session, played back at any speed.
                 Used to test and demo the live page when no session is running.

F1 sends a full snapshot per topic when you subscribe, then small diffs. A diff is merged into the
snapshot recursively; lists arrive as dicts keyed by index ("Stints": {"1": {...}}).
"""
import json
import logging
import os
import threading
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
LIVE_RAW = ROOT / "data" / "raw" / "live"
STATIC = "https://livetiming.formula1.com/static/"
HUB = "wss://livetiming.formula1.com/signalrcore"
NEGOTIATE = "https://livetiming.formula1.com/signalrcore/negotiate"

TOPICS = ["SessionInfo", "SessionStatus", "LapCount", "DriverList", "TimingData", "TimingAppData",
          "TrackStatus", "WeatherData", "RaceControlMessages", "ExtrapolatedClock"]

log = logging.getLogger("pitwall.live")


# ------------------------------------------------------------------ credentials
def load_credentials():
    """F1 account from env vars; locally fall back to the project's .f1creds.env loader."""
    if os.environ.get("F1_USERNAME") and os.environ.get("F1_PASSWORD"):
        return True
    try:
        import sys
        sys.path.insert(0, str(ROOT))
        import _creds  # noqa: F401  (gitignored, local only)
        _creds.load()
    except Exception:
        pass
    return bool(os.environ.get("F1_USERNAME"))


def f1_token():
    """Bearer token for livetiming.formula1.com, or None. A free F1 account is enough."""
    if not load_credentials():
        return None
    try:
        from fastf1.internals.f1account import get_token
        return get_token().value
    except Exception as exc:                       # wrong password, F1 login change, no network
        log.warning("F1 sign-in failed (%s); trying without a token", type(exc).__name__)
        return None


def auth_headers():
    tok = f1_token()
    return {"Authorization": f"Bearer {tok}"} if tok else {}


def static_get(path, headers=None, timeout=60):
    r = requests.get(STATIC + path, headers=headers if headers is not None else auth_headers(), timeout=timeout)
    r.raise_for_status()
    return r.content.decode("utf-8-sig")


# ------------------------------------------------------------------ state
def merge(dst, src):
    """Merge an F1 diff into the current snapshot, in place. Returns the merged value."""
    if isinstance(src, dict) and isinstance(dst, list):
        for k, v in src.items():
            if not str(k).isdigit():
                continue
            i = int(k)
            while len(dst) <= i:
                dst.append({})
            dst[i] = merge(dst[i], v)
        return dst
    if isinstance(src, dict) and isinstance(dst, dict):
        for k, v in src.items():
            if k == "_kf":
                continue
            dst[k] = merge(dst.get(k), v) if k in dst else _clean(v)
        return dst
    return _clean(src)


def _clean(v):
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items() if k != "_kf"}
    return v


class RaceState:
    """Thread-safe store of the latest snapshot per topic."""

    def __init__(self):
        self._lock = threading.Lock()
        self.topics = {}
        self.updated = 0.0
        self.source = "none"
        self.status = "idle"          # idle / connecting / live / replay / ended / error
        self.detail = ""
        self.version = 0

    def apply(self, topic, data):
        if topic.endswith(".z") or data is None:
            return
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                return
        with self._lock:
            self.topics[topic] = merge(self.topics.get(topic, {}), data)
            self.updated = time.time()
            self.version += 1

    def reset(self, source, status, detail=""):
        with self._lock:
            self.topics, self.source, self.status, self.detail = {}, source, status, detail
            self.updated, self.version = time.time(), self.version + 1

    def set_status(self, status, detail=""):
        with self._lock:
            self.status, self.detail = status, detail

    def snapshot(self):
        with self._lock:
            return json.loads(json.dumps(self.topics)), dict(source=self.source, status=self.status,
                                                               detail=self.detail, updated=self.updated,
                                                               version=self.version)


# ------------------------------------------------------------------ live source
class LiveSource(threading.Thread):
    """Keeps a SignalR connection open, reconnecting on drops, until stop() or `until` (epoch s)."""

    def __init__(self, state, until=None):
        super().__init__(daemon=True, name="pitwall-live")
        self.state, self.until = state, until
        self._stop_evt = threading.Event()
        self._conn = None
        self._last_msg = 0.0

    def stop(self):
        self._stop_evt.set()
        self._close()

    def _close(self):
        try:
            if self._conn:
                self._conn.stop()
        except Exception:
            pass
        self._conn = None

    def _on_feed(self, msg):
        # msg = [topic, data, timestamp]
        self._last_msg = time.time()
        if isinstance(msg, list) and len(msg) >= 2:
            self.state.apply(msg[0], msg[1])

    def _on_result(self, msg):
        self._last_msg = time.time()
        result = getattr(msg, "result", None) or {}
        for topic, data in result.items():
            self.state.apply(topic, data)
        self.state.set_status("live", "connected to F1 live timing")

    def _connect(self):
        from signalrcore.hub_connection_builder import HubConnectionBuilder
        tok = f1_token()
        r = requests.options(NEGOTIATE, timeout=20)
        headers = {"Cookie": f"AWSALBCORS={r.cookies.get('AWSALBCORS', '')}"}
        opts = {"verify_ssl": True, "headers": headers}
        if tok:
            opts["access_token_factory"] = lambda: tok
        conn = HubConnectionBuilder().with_url(HUB, options=opts).configure_logging(logging.ERROR).build()
        opened = threading.Event()
        conn.on_open(opened.set)
        conn.on_close(lambda: log.info("live connection closed"))
        conn.on("feed", self._on_feed)
        conn.start()
        if not opened.wait(20):
            conn.stop()
            raise ConnectionError("SignalR did not open within 20 s")
        conn.send("Subscribe", [TOPICS], on_invocation=self._on_result)
        self._conn = conn
        self._last_msg = time.time()

    def run(self):
        self.state.reset("live", "connecting", "signing in to F1 live timing")
        backoff = 5
        while not self._stop_evt.is_set() and (self.until is None or time.time() < self.until):
            try:
                if self._conn is None:
                    self._connect()
                    backoff = 5
                # no message for 90 s in a running session = dead socket; reconnect
                if time.time() - self._last_msg > 90:
                    log.info("no live data for 90 s, reconnecting")
                    self._close()
                self._stop_evt.wait(2)
            except Exception as exc:
                self._close()
                self.state.set_status("error", f"live feed: {type(exc).__name__}; retrying in {backoff}s")
                self._stop_evt.wait(backoff)
                backoff = min(backoff * 2, 120)
        self._close()
        if self.state.status != "error":
            self.state.set_status("ended", "live feed stopped")


# ------------------------------------------------------------------ replay source
def season_index(year, headers=None):
    return json.loads(static_get(f"{year}/Index.json", headers))


def latest_session_path(year, kind="Race"):
    """Archive path of the most recent finished session of a kind (Race, Qualifying, ...)."""
    idx = season_index(year)
    for meeting in reversed(idx.get("Meetings", [])):
        for s in reversed(meeting.get("Sessions", [])):
            if s.get("Name") == kind and s.get("Path"):
                return s["Path"]
    return None


def _ts(s):
    h, m, rest = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(rest)


def load_archive(path, topics=TOPICS):
    """All messages of an archived session, sorted by time: [(seconds, topic, data)]. Cached on disk."""
    out_dir = LIVE_RAW / path.strip("/").replace("/", "__")
    out_dir.mkdir(parents=True, exist_ok=True)
    headers = auth_headers()
    events = []
    for t in topics:
        f = out_dir / f"{t}.jsonStream"
        if not f.exists():
            try:
                f.write_text(static_get(f"{path}{t}.jsonStream", headers), encoding="utf-8")
            except requests.HTTPError:
                continue
        for line in f.read_text(encoding="utf-8").splitlines():
            if len(line) > 12 and line[12] == "{":
                try:
                    events.append((_ts(line[:12]), t, json.loads(line[12:])))
                except ValueError:
                    pass
    events.sort(key=lambda e: e[0])
    return events


class ReplaySource(threading.Thread):
    """Plays an archived session into the state. speed=20 plays a 90-minute race in ~5 minutes."""

    def __init__(self, state, path=None, speed=20.0, year=None, skip_to_start=True):
        super().__init__(daemon=True, name="pitwall-replay")
        self.state, self.path, self.speed, self.year = state, path, float(speed), year
        self.skip_to_start = skip_to_start
        self._stop_evt = threading.Event()

    def stop(self):
        self._stop_evt.set()

    def run(self):
        try:
            self.state.reset("replay", "connecting", "loading archive")
            if not self.path:
                from config import CURRENT_SEASON
                self.path = latest_session_path(self.year or CURRENT_SEASON)
            events = load_archive(self.path)
            if not events:
                raise RuntimeError("archive returned no messages")
            # fast-forward the build-up: apply everything before the session starts instantly.
            # (LapCount already says lap 1 when the stream opens, ~1 h before the start, so use SessionStatus.)
            start = 0.0
            if self.skip_to_start:
                go = [e[0] for e in events if e[1] == "SessionStatus" and e[2].get("Status") == "Started"]
                start = max(go[0] - 30, 0.0) if go else 0.0
            self.state.set_status("replay", f"replaying {self.path.strip('/').split('/')[-2]} at {self.speed:g}x")
            t0, wall0 = None, time.time()
            for ts, topic, data in events:
                if self._stop_evt.is_set():
                    return
                if ts > start:
                    if t0 is None:
                        t0, wall0 = ts, time.time()
                    wait = (ts - t0) / self.speed - (time.time() - wall0)
                    if wait > 0 and self._stop_evt.wait(wait):
                        return
                self.state.apply(topic, data)
            self.state.set_status("ended", "replay finished")
        except Exception as exc:
            log.exception("replay failed")
            self.state.set_status("error", f"replay: {type(exc).__name__}: {exc}")
