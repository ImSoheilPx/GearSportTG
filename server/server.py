#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GearSportTG server - heart rate from a Samsung Gear Sport watch -> Telegram bio.

Flow:
  1) Run `python3 server.py` on your VPS. The setup wizard asks (in order) for
     api_id / api_hash (from https://my.telegram.org) and your phone number;
     Telethon then asks for the login code (and 2FA password if you have one).
  2) The server prints the API endpoint and a generated API key.
  3) Put both into the GearSportTG watch app (Settings). The watch posts
     heart-rate batches; every bio_interval_sec (default 60) the server
     rewrites your Telegram bio (About) with a live heart-rate line.

Run modes:
  python3 server.py                 normal run (wizard on first start)
  python3 server.py --setup         re-run the setup wizard
  python3 server.py --test-api      run the HTTP API WITHOUT Telegram (smoke test)
  python3 server.py --port N        override the listen port
  python3 server.py --config PATH   use a different config file

Files created next to this script:
  config.json                        settings incl. credentials - keep private!
  gear_sport_tg.session(+journal)    Telethon session = FULL account access

API:
  POST /api/heart-rate   body: {"device":{...},"sentAt":"...","count":N,
                               "samples":[{"t":ms,"bpm":int,"rr":[...]}]}
                         auth: X-API-Key header (or ?key=)
                         reply: {"ok":true,"accepted":N,"total":M}
  GET  /api/latest       recent samples + 10-min stats (auth required)
  GET  /health           JSON status (open)
  GET  /                 HTML status page (open)

Bio text: emoji + BPM + trend arrow + (premium: bar, avg, range) + time.
Placeholders for a custom bio_template: {bpm} {trend} {bar} {avg} {min}
{max} {time} {age} {count}. Telegram limits: 70 chars (140 for premium),
counted as UTF-16 code units - the server clamps automatically.
"""

import argparse
import asyncio
import html
import json
import os
import secrets
import socket
import sys
import time
from collections import deque
from datetime import datetime, timezone
from urllib.parse import parse_qs

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_CONFIG = {
    "api_id": 0,
    "api_hash": "",
    "phone": "",
    "listen_host": "0.0.0.0",
    "listen_port": 8080,
    "api_key": "",
    "bio_interval_sec": 60,
    "bio_template": "",
    "timezone": "Asia/Tehran",
    "session_name": "gear_sport_tg",
}

MIN_BPM = 20
MAX_BPM = 250
BIO_LIMIT_NORMAL = 70
BIO_LIMIT_PREMIUM = 140
MAX_BODY = 262144

STATUS_TEXT = {
    200: "OK", 204: "No Content", 400: "Bad Request", 401: "Unauthorized",
    404: "Not Found", 405: "Method Not Allowed", 413: "Payload Too Large",
    500: "Internal Server Error",
}


# ----------------------------------------------------------------- helpers

def utf16_len(text):
    """Telegram counts bio length in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def clamp_bio(text, limit):
    if utf16_len(text) <= limit:
        return text
    cut = text
    while cut and utf16_len(cut + "...") > limit:
        cut = cut[:-1]
    return cut + "..."


def detect_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def load_config(path):
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            cfg.update(data)
    except (OSError, ValueError):
        pass
    return cfg


def save_config(path, cfg):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # Windows: skip


def ask(prompt, default=""):
    suffix = " [%s]: " % default if default != "" else ": "
    raw = input(prompt + suffix).strip()
    return raw or default


def setup_wizard(cfg, cfg_path):
    print("=" * 52)
    print("  GearSportTG setup")
    print("=" * 52)
    print("1) Open https://my.telegram.org -> API development tools")
    print("2) Copy your api_id and api_hash")
    while True:
        raw = ask("api_id", str(cfg.get("api_id") or ""))
        if raw.isdigit() and int(raw) > 0:
            cfg["api_id"] = int(raw)
            break
        print("   api_id must be a positive integer")
    while True:
        cfg["api_hash"] = ask("api_hash", cfg.get("api_hash") or "")
        if cfg["api_hash"]:
            break
        print("   api_hash must not be empty")
    cfg["phone"] = ask("phone number (E.164, e.g. +98912...)", cfg.get("phone") or "")
    cfg["listen_port"] = int(ask("listen port", str(cfg.get("listen_port") or 8080)) or 8080)
    cfg["bio_interval_sec"] = max(20, int(
        ask("bio update interval in seconds", str(cfg.get("bio_interval_sec") or 60)) or 60))
    cfg["timezone"] = ask("timezone (IANA, e.g. Asia/Tehran)", cfg.get("timezone") or "Asia/Tehran")
    if not cfg.get("api_key"):
        cfg["api_key"] = secrets.token_hex(16)
    save_config(cfg_path, cfg)
    print("Saved -> %s" % cfg_path)


# ----------------------------------------------------------------- storage

class HeartRateStore(object):
    """In-memory ring of HR samples with de-duplication by timestamp."""

    def __init__(self, max_samples=20000):
        self.samples = deque(maxlen=max_samples)
        self._seen = set()
        self._seen_order = deque()
        self._latest = None

    def add_samples(self, raw_samples):
        accepted = 0
        for s in raw_samples or []:
            if not isinstance(s, dict):
                continue
            try:
                t = int(s["t"])
                bpm = int(s["bpm"])
            except (KeyError, TypeError, ValueError):
                continue
            if not (MIN_BPM <= bpm <= MAX_BPM):
                continue
            if t in self._seen:
                continue
            item = {"t": t, "bpm": bpm}
            rr = s.get("rr")
            if isinstance(rr, list) and rr:
                item["rr"] = rr[:8]
            self.samples.append(item)
            self._seen.add(t)
            self._seen_order.append(t)
            while len(self._seen_order) > 8192:
                self._seen.discard(self._seen_order.popleft())
            if self._latest is None or t >= self._latest["t"]:
                self._latest = item
            accepted += 1
        return accepted

    def latest(self):
        return self._latest

    def count(self):
        return len(self.samples)

    def stats(self, window_sec=600, now_ms=None):
        now_ms = now_ms or int(time.time() * 1000)
        bpms = [s["bpm"] for s in self.samples if s["t"] >= now_ms - window_sec * 1000]
        if not bpms:
            return None
        return {
            "count": len(bpms),
            "min": min(bpms),
            "max": max(bpms),
            "avg": sum(bpms) / float(len(bpms)),
        }

    def last_age_sec(self, now_ms=None):
        now_ms = now_ms or int(time.time() * 1000)
        if self._latest is None:
            return None
        return max(0.0, (now_ms - self._latest["t"]) / 1000.0)


# ----------------------------------------------------------------- bio text

def heart_bar(bpm):
    filled = max(0, min(5, int(round((bpm - 50) / 16.0))))
    return "❤️" * filled + "🤍" * (5 - filled)


def compute_trend(store):
    latest = store.latest()
    if latest is None:
        return "→"
    base = None
    for s in reversed(store.samples):
        if latest["t"] - s["t"] >= 60000:
            base = s
            break
    if base is None:
        return "→"
    delta = latest["bpm"] - base["bpm"]
    if delta >= 3:
        return "↑"
    if delta <= -3:
        return "↓"
    return "→"


def now_local(tz_name):
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(tz_name))
    except Exception:
        return datetime.now(timezone.utc)


def format_bio(store, premium, template, tz_name, now_ms=None):
    """Returns the bio text, or None when there is nothing to show yet."""
    now_ms = now_ms or int(time.time() * 1000)
    latest = store.latest()
    if latest is None:
        return None
    bpm = latest["bpm"]
    trend = compute_trend(store)
    stats = store.stats(600, now_ms)
    time_str = now_local(tz_name).strftime("%H:%M")
    age_sec = store.last_age_sec(now_ms) or 0.0
    age_min = int(age_sec // 60)
    limit = BIO_LIMIT_PREMIUM if premium else BIO_LIMIT_NORMAL

    if template:
        vals = {
            "bpm": bpm,
            "trend": trend,
            "bar": heart_bar(bpm),
            "avg": ("%.0f" % stats["avg"]) if stats else "-",
            "min": str(stats["min"]) if stats else "-",
            "max": str(stats["max"]) if stats else "-",
            "time": time_str,
            "age": ("%dm" % age_min) if age_min >= 1 else "now",
            "count": stats["count"] if stats else 0,
        }
        try:
            return clamp_bio(template.format(**vals), limit)
        except (KeyError, IndexError, ValueError):
            pass  # bad template -> fall through to built-in styles

    if age_min >= 15:
        # watch offline: keep the bio honest with the sample age
        if premium:
            text = "🫀 %d BPM • %dm ago | ⌚ %s" % (bpm, age_min, time_str)
        else:
            text = "🫀 %d BPM • %dm ago" % (bpm, age_min)
        return clamp_bio(text, limit)

    if premium:
        avg_s = ("%.0f" % stats["avg"]) if stats else str(bpm)
        rng = ("%d-%d" % (stats["min"], stats["max"])) if stats else str(bpm)
        text = "🫀 %d BPM %s %s | avg %s (%s) | ⌚ %s" % (
            bpm, trend, heart_bar(bpm), avg_s, rng, time_str)
    else:
        text = "🫀 %d BPM %s ⌚ %s" % (bpm, trend, time_str)
    return clamp_bio(text, limit)


# ----------------------------------------------------------------- telegram

async def connect_telegram(cfg):
    try:
        from telethon import TelegramClient
    except ImportError:
        print("telethon is not installed.  Run:  pip install -r requirements.txt",
              file=sys.stderr)
        sys.exit(1)
    session_path = os.path.join(BASE_DIR, cfg["session_name"])
    client = TelegramClient(session_path, cfg["api_id"], cfg["api_hash"])
    await client.start(phone=cfg.get("phone") or None)  # interactive code/2FA
    me = await client.get_me()
    return client, me


async def bio_loop(client, store, cfg, me, state):
    from telethon.errors import FloodWaitError
    from telethon.tl.functions.account import UpdateProfileRequest

    premium = bool(getattr(me, "premium", False))
    interval = max(20, int(cfg["bio_interval_sec"]))
    limit = BIO_LIMIT_PREMIUM if premium else BIO_LIMIT_NORMAL
    last_set = state.get("last_set_bio")
    print("[BIO] loop started (every %ds, limit %d chars%s)" % (
        interval, limit, ", premium" if premium else ""), flush=True)
    while True:
        try:
            text = format_bio(store, premium, cfg.get("bio_template") or "",
                              cfg.get("timezone") or "UTC")
            if text is not None and text != last_set:
                await client(UpdateProfileRequest(about=text))
                last_set = text
                state["last_set_bio"] = text
                state["bio_updates"] = state.get("bio_updates", 0) + 1
                print("[BIO] %s" % text, flush=True)
        except FloodWaitError as exc:
            wait_s = int(exc.seconds) + 3
            print("[BIO] FloodWait %ds - sleeping" % wait_s, flush=True)
            await asyncio.sleep(wait_s)
            continue
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            print("[BIO] error: %s" % exc, flush=True)
        await asyncio.sleep(interval)


# ----------------------------------------------------------------- HTTP API

class ApiServer(object):
    def __init__(self, store, cfg, state):
        self.store = store
        self.cfg = cfg
        self.state = state
        self._server = None

    async def start(self):
        self._server = await asyncio.start_server(
            self._handle, self.cfg["listen_host"], int(self.cfg["listen_port"]))

    # -- auth
    def _authorized(self, headers, query):
        want = self.cfg.get("api_key")
        if not want:
            return True
        got = headers.get("x-api-key") or query.get("key", "")
        return secrets.compare_digest(str(got), str(want))

    # -- connection handling
    async def _handle(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=15)
            if not line:
                return
            try:
                parts = line.decode("latin-1").strip().split(" ")
                method, raw_path = parts[0], parts[1]
            except (IndexError, UnicodeDecodeError):
                self._respond(writer, 400, "application/json", b'{"ok":false,"error":"bad request"}')
                return
            headers = {}
            total = 0
            while True:
                h = await reader.readline()
                total += len(h)
                if total > 32768:
                    self._respond(writer, 400, "application/json", b'{"ok":false,"error":"headers too large"}')
                    return
                if h in (b"\r\n", b"\n", b""):
                    break
                key, _, val = h.decode("latin-1").partition(":")
                headers[key.strip().lower()] = val.strip()
            clen = int(headers.get("content-length") or 0)
            if clen > MAX_BODY:
                self._respond(writer, 413, "application/json", b'{"ok":false,"error":"body too large"}')
                return
            body = b""
            if clen:
                body = await asyncio.wait_for(reader.readexactly(clen), timeout=30)
            path, _, qs = raw_path.partition("?")
            query = {k: v[0] for k, v in parse_qs(qs).items()}
            status, ctype, payload = self._route(method, path, headers, body, query)
            self._respond(writer, status, ctype, payload)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError,
                OSError):
            pass
        except Exception as exc:  # noqa: BLE001 - answer 500, never crash the server
            try:
                msg = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
                self._respond(writer, 500, "application/json", msg)
            except Exception:
                pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    def _respond(self, writer, status, ctype, body):
        head = "HTTP/1.1 %d %s\r\n" % (status, STATUS_TEXT.get(status, "OK"))
        head += "Content-Type: %s\r\n" % ctype
        head += "Content-Length: %d\r\n" % len(body)
        head += "Access-Control-Allow-Origin: *\r\n"
        head += "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
        head += "Access-Control-Allow-Headers: Content-Type, X-API-Key\r\n"
        head += "Connection: close\r\n\r\n"
        writer.write(head.encode("latin-1") + body)

    # -- routing
    def _route(self, method, path, headers, body, query):
        self.state["requests"] = self.state.get("requests", 0) + 1
        if method == "OPTIONS":
            return 204, "application/json", b""
        norm = path.rstrip("/") or "/"
        if norm == "/" and method == "GET":
            return 200, "text/html; charset=utf-8", status_html(self.store, self.cfg, self.state).encode("utf-8")
        if norm == "/health" and method == "GET":
            return 200, "application/json", json.dumps(self._health()).encode("utf-8")
        if norm.startswith("/api/"):
            if method not in ("GET", "POST"):
                return 405, "application/json", json.dumps({"ok": False, "error": "method not allowed"}).encode("utf-8")
            if not self._authorized(headers, query):
                return 401, "application/json", json.dumps({"ok": False, "error": "unauthorized"}).encode("utf-8")
            if norm == "/api/heart-rate" and method == "POST":
                return self._handle_hr(body)
            if norm == "/api/latest" and method == "GET":
                return 200, "application/json", json.dumps(self._latest_payload()).encode("utf-8")
        return 404, "application/json", json.dumps({"ok": False, "error": "not found"}).encode("utf-8")

    # -- endpoints
    def _handle_hr(self, body):
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return 400, "application/json", json.dumps({"ok": False, "error": "invalid json"}).encode("utf-8")
        if not isinstance(payload, dict) or not isinstance(payload.get("samples"), list):
            return 400, "application/json", json.dumps({"ok": False, "error": "missing samples array"}).encode("utf-8")
        accepted = self.store.add_samples(payload["samples"])
        device = payload.get("device")
        self.state["last_device"] = device if isinstance(device, dict) else {}
        self.state["batches"] = self.state.get("batches", 0) + 1
        latest = self.store.latest()
        model = (self.state.get("last_device") or {}).get("model") or "?"
        print("[HR] +%d samples (total %d, latest %s bpm, device %s)" % (
            accepted, self.store.count(),
            latest["bpm"] if latest else "-", model), flush=True)
        reply = {"ok": True, "accepted": accepted, "total": self.store.count()}
        return 200, "application/json", json.dumps(reply).encode("utf-8")

    def _health(self):
        latest = self.store.latest()
        age = self.store.last_age_sec()
        return {
            "ok": True,
            "service": "GearSportTG",
            "account": self.state.get("account"),
            "test_mode": bool(self.state.get("test_mode")),
            "bio_interval_sec": self.cfg["bio_interval_sec"],
            "bio_last": self.state.get("last_set_bio"),
            "bio_updates": self.state.get("bio_updates", 0),
            "samples_total": self.store.count(),
            "latest_bpm": latest["bpm"] if latest else None,
            "latest_age_sec": round(age, 1) if age is not None else None,
            "uptime_sec": int(time.time() - self.state["started_at"]),
        }

    def _latest_payload(self):
        recent = list(self.store.samples)[-50:]
        return {
            "ok": True,
            "latest": self.store.latest(),
            "stats_10min": self.store.stats(600),
            "samples": recent,
        }


def status_html(store, cfg, state):
    latest = store.latest()
    stats = store.stats(600)
    age = store.last_age_sec()
    account = state.get("account") or ("TEST MODE" if state.get("test_mode") else "-")
    rows = [
        ("Account", html.escape(str(account))),
        ("Bio (last set)", html.escape(str(state.get("last_set_bio") or "-"))),
        ("Bio updates", str(state.get("bio_updates", 0))),
        ("Update interval", "%ds" % cfg["bio_interval_sec"]),
        ("Samples stored", str(store.count())),
        ("Latest BPM", ("<b>%d</b>" % latest["bpm"]) if latest else "-"),
        ("Last sample age", ("%.0fs" % age) if age is not None else "-"),
        ("10-min min/avg/max", ("%d / %.1f / %d" % (stats["min"], stats["avg"], stats["max"])) if stats else "-"),
        ("Uptime", "%ds" % int(time.time() - state["started_at"])),
    ]
    trs = "".join("<tr><th>%s</th><td>%s</td></tr>" % (k, v) for k, v in rows)
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>GearSportTG</title><style>"
        "body{background:#0b0f14;color:#e8edf2;font-family:system-ui,sans-serif;margin:0;padding:24px}"
        "h1{font-size:20px;color:#ff4d5a}"
        "table{border-collapse:collapse;width:100%;max-width:520px}"
        "th,td{border:1px solid #223244;padding:8px 10px;text-align:left;font-size:14px}"
        "th{color:#9fb3c8;background:#10161d;font-weight:600}"
        ".hint{color:#5f7284;font-size:12px;margin-top:14px}"
        "</style></head><body><h1>🫀 GearSportTG</h1>"
        "<table>" + trs + "</table>"
        "<div class='hint'>Auto-refresh every 30s. The watch posts to /api/heart-rate with your API key.</div>"
        "<script>setTimeout(function(){location.reload();},30000);</script>"
        "</body></html>"
    )


# ----------------------------------------------------------------- main

async def amain(args, cfg):
    store = HeartRateStore()
    state = {"started_at": time.time(), "test_mode": bool(args.test_api)}
    api = ApiServer(store, cfg, state)
    await api.start()

    ip = detect_lan_ip()
    print("=" * 52)
    print("  API listening on %s:%d" % (cfg["listen_host"], cfg["listen_port"]))
    print("  Endpoint : http://%s:%d/api/heart-rate" % (ip, cfg["listen_port"]))
    print("  API key  : %s" % cfg["api_key"])
    print("  Status   : http://%s:%d/  (open in a browser)" % (ip, cfg["listen_port"]))
    print("=" * 52)

    client = None
    bio_task = None
    try:
        if args.test_api:
            print("[TEST MODE] Telegram disabled - no bio updates.", flush=True)
        else:
            client, me = await connect_telegram(cfg)
            username = ("@" + me.username) if me.username else (me.first_name or "unknown")
            premium = bool(getattr(me, "premium", False))
            state["account"] = username
            print("Logged in as %s (premium=%s, bio limit %d)" % (
                username, premium,
                BIO_LIMIT_PREMIUM if premium else BIO_LIMIT_NORMAL), flush=True)
            print("Bio updates every %ds. Press Ctrl+C to stop." % cfg["bio_interval_sec"], flush=True)
            bio_task = asyncio.ensure_future(bio_loop(client, store, cfg, me, state))
        await asyncio.Event().wait()
    finally:
        if bio_task is not None:
            bio_task.cancel()
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass


def main():
    parser = argparse.ArgumentParser(description="GearSportTG server (Telethon selfbot)")
    parser.add_argument("--setup", action="store_true", help="re-run the setup wizard")
    parser.add_argument("--test-api", action="store_true",
                        help="run the HTTP API without Telegram (smoke test)")
    parser.add_argument("--port", type=int, default=None, help="override the listen port")
    parser.add_argument("--config", default=os.path.join(BASE_DIR, "config.json"),
                        help="path to config.json")
    args = parser.parse_args()

    cfg = load_config(args.config)
    if args.test_api:
        if not cfg.get("api_key"):
            cfg["api_key"] = secrets.token_hex(16)
            save_config(args.config, cfg)
    else:
        need_setup = args.setup or not cfg.get("api_id") or not cfg.get("api_hash")
        if need_setup:
            setup_wizard(cfg, args.config)
        if not cfg.get("api_key"):
            cfg["api_key"] = secrets.token_hex(16)
            save_config(args.config, cfg)
    if args.port:
        cfg["listen_port"] = args.port

    print("GearSportTG server starting (config: %s)" % args.config, flush=True)
    try:
        asyncio.run(amain(args, cfg))
    except KeyboardInterrupt:
        print("\nBye.")


if __name__ == "__main__":
    main()
