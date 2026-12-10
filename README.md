# 🫀 GearSportTG

**English** | [فارسی](README.fa.md)

Live heart rate from your **Samsung Gear Sport (SM-R600)** watch → posted straight into your **Telegram bio**.

```
┌──────────────────┐  HTTP POST (~every 15s)  ┌──────────────────────┐  Telethon (every 60s)  ┌──────────────┐
│    Gear Sport    │ ────────────────────────►│   server.py on VPS   │ ──────────────────────►│ Your Telegram│
│ (Tizen 4.0 app)  │  /api/heart-rate + key   │   Telethon selfbot   │  UpdateProfileRequest  │     bio      │
└──────────────────┘                          └──────────────────────┘                        └──────────────┘
```

- **Watch:** a Tizen Web App — HRM sensor, buffering and batched uploads (`watch/`)
- **Server:** `server.py` — a **Telethon** login wizard for your Telegram account, the data-receiving API, and the bio update loop (`server/`)

---

## 1) Server setup (on a VPS)

Requirements: Python 3.8+ (tested up to 3.13) and a port your firewall lets through.

```bash
git clone https://github.com/ImSoheilPx/GearSportTG.git
cd GearSportTG/server
pip install -r requirements.txt      # telethon only (+ tzdata on Windows)
python3 server.py
```

The first-run wizard asks **in order**:

| Step | What |
|---|---|
| 1. `api_id` | from [my.telegram.org](https://my.telegram.org) → **API development tools** |
| 2. `api_hash` | same page |
| 3. Phone number | international format, e.g. `+98912...` |
| 4. Telegram code | Telegram sends it to you (enter it in the terminal) |
| 5. 2FA password | only if you have two-step verification enabled |

After login you get:

```
==================================================
  API listening on 0.0.0.0:8080
  Endpoint : http://<SERVER-IP>:8080/api/heart-rate
  API key  : 9f3c1a… (auto-generated)
  Status   : http://<SERVER-IP>:8080/   (open in a browser)
==================================================
```

Grab the **Server URL** and the **API Key**.

### Run permanently with systemd

```ini
# /etc/systemd/system/gearsporttg.service
[Unit]
Description=GearSportTG - watch heart rate -> Telegram bio
After=network-online.target

[Service]
WorkingDirectory=/opt/GearSportTG/server
ExecStart=/usr/bin/python3 server.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now gearsporttg
journalctl -u gearsporttg -f     # watch the [HR] and [BIO] logs
```

> `gear_sport_tg.session` = **full account access**, and `config.json` contains your api_hash — keep both private (both are in `.gitignore` and never committed).

---

## 2) Watch app setup

### Install (sideload)

1. **Developer mode:** `Settings → About Gear → Software info` → tap **Software version** 5× → `Settings → Developer options → Debugging` ON → restart the watch
2. **Connect:** watch and PC on the same Wi-Fi; grab the watch IP; then:
   ```bash
   sdb connect <WATCH-IP>:26101
   sdb devices        # you should see SM-R600
   ```
3. **Build:** Tizen Studio + the **Wearable 4.0** package (Package Manager → Main SDK) → Import `watch/` (`File → Import → Tizen → Tizen Project`) → Run As → Tizen Web Application; or via CLI:
   ```bash
   cd watch
   tizen build-web
   tizen package -t wgt -s <CERT-PROFILE> -- .buildResult
   sdb install GearSportTG.wgt
   ```
4. **Certificates (important — the 2026 reality):** Samsung's certificate server changed and old Gear watches may reject freshly issued certs with `-12/-32 Non trusted certificate`. Fallbacks, in order: (a) a regular Samsung Certificate in Certificate Manager, (b) roll the Windows clock back to ~Jan 2021 + the bundled `tizen-distributor-signer.p12` distributor cert, (c) WatchManager++ (confirmed working on Gear Sport), (d) TizenInstaller, (e) the Tizen Archive project. Full details for every path in the XDA threads listed in section 9.

### Configure the app

1. Open **GearSportTG** on the watch → **Settings**
2. **Server URL** = `http://<SERVER-IP>:8080/api/heart-rate`
3. **API Key** = the key the server printed
4. `Test` → you should see "test OK (HTTP 200)" → `Save`
5. **Start** → from now on a batch goes to the server every ~15 s, and the server updates your bio **every 60 s**

---

## 3) Background — the app keeps running (4 layers)

Web apps on Tizen 4.0 have no real background service; this project stacks four mechanisms for the maximum achievable continuity:

| Layer | Mechanism | Effect |
|---|---|---|
| 1 | `background-support="enable"` in config.xml + Back key = **minimize** (`hide()`, not exit) | the app stays resident after being minimized |
| 2 | **Keep screen on** → `tizen.power.request('SCREEN','SCREEN_NORMAL')` | the app always stays foreground; uninterrupted 1 Hz sampling (higher battery drain) |
| 3 | **Anti-sleep mode** → `tizen.power.request('CPU','CPU_AWAKE')` + screen-state listener + self-relaunch | even when the screen turns off, the app re-launches itself to the foreground on wake (wrist gesture) |
| 4 | **System recorder back-fill** → `readRecorderData('HRM', …)` | if the system suspended the app, every wake-up reads the samples Samsung Health kept recording (turn **Auto HR** on), refills the buffer and sends immediately |

**Honest limits:** Tizen may still suspend any hidden web app after a while (official docs: *"even if background-support is enable, a web app process can be suspended"*). Layer 4 exists exactly for that — no sample is lost, there is just a gap between two wake-ups. Long-running `CPU_AWAKE` may trigger the "app using more battery" popup — confirm it, or keep Anti-sleep off and rely on layer 4.

**Recommendation:** enable automatic heart-rate monitoring (Auto HR) in Samsung Health on the watch so layer 4 always has data.

---

## 4) Bio format

- **Regular account (70 chars):** `🫀 72 BPM ↑ ⌚ 21:34`
- **Premium account (140 chars):** `🫀 72 BPM ↑ ❤️❤️❤️🤍🤍 | avg 74 (68-81) | ⌚ 21:34`
- **Watch offline (>15 min):** `🫀 72 BPM • 23m ago` — honestly shows the age of the last sample
- Trend arrows `↑ ↓ →` compare against ~1 minute ago

### Custom template

Set `bio_template` in `server/config.json`; allowed placeholders:

```
{bpm} {trend} {bar} {avg} {min} {max} {time} {age} {count}
```

Example: `"⌚ {time} | ♥ {bpm}{trend} | μ{avg}"` — the text length is automatically clamped to the 70/140 char limit (Telegram counts UTF-16 code units).

Update interval: `bio_interval_sec` (default 60). If Telegram sends a FloodWait the server sleeps and continues; if it keeps happening, raise the interval.

---

## 5) API contract (for your own server)

`POST /api/heart-rate` with the `X-API-Key` header (or `?key=`), body:

```json
{
  "device": { "model": "SM-R600", "platform": "Tizen", "platformVersion": "4.0.0.7", "appVersion": "1.1.0" },
  "sentAt": "2026-12-09T10:00:00.000Z",
  "count": 12,
  "samples": [ { "t": 1765276800123, "bpm": 72, "rr": [812.5, 798.0] } ]
}
```

- Success: any HTTP 2xx reply, e.g. `{"ok":true,"accepted":12,"total":240}`
- Duplicate samples (same `t`) are ignored; BPM outside 20–250 is rejected
- Other routes: `GET /api/latest` (requires the key) — `GET /health` and `GET /` (open status pages)

Test the server without a Telegram account: `python3 server.py --test-api --port 8080`

---

## 6) Security notes

- `X-API-Key` keeps your API closed to strangers — always set it in the watch app.
- Never share `*.session` or `config.json` (the session = the whole account). The server chmods them 600 on Linux.
- The watch→server link is plain HTTP (the watch rejects self-signed TLS); worst case only heart-rate data is exposed/spoofable — never the Telegram account.
- Automating a user account is outside Telegram's intended use; this tool is for **your own** account and personal use — build with that in mind.

---

## 7) Repository layout

```
GearSportTG/
├── server/
│   ├── server.py            # wizard + API (asyncio) + Telethon + bio loop
│   ├── config.example.json
│   └── requirements.txt     # telethon
├── watch/                   # Tizen Web app (Gear Sport / Tizen 4.0)
│   ├── config.xml           # privileges + background-support
│   ├── index.html
│   ├── css/style.css
│   ├── js/main.js           # HRM + buffer + 4-layer background
│   └── icon.png
├── .gitignore               # config.json / *.session are never committed
├── README.md                # this file (English)
└── README.fa.md             # Persian guide
```

---

## 8) Troubleshooting

| Problem | Fix |
|---|---|
| WGT install: `-12/-32 Non trusted certificate` | Section 2 step 4 — the 2026 certificate paths |
| Install: `-27` | WatchManager++ or TizenInstaller |
| App: `permission denied` | Allow the first-run permission dialog; or Settings → Apps → GearSportTG → Permissions |
| App: `test failed: HTTP 401` | Wrong API Key — copy it again from the server output |
| App: `send failed: network error` | Server IP/port, VPS firewall (`ufw allow 8080`), the watch must be on Wi-Fi (not just Bluetooth) |
| Server: wizard gets no code | Enter the phone in international `+` format; the code arrives inside Telegram itself (not SMS) |
| Server: `[BIO] FloodWait` | Normal; the server sleeps on its own. If it repeats, raise `bio_interval_sec` |
| Bio not updating but `[HR]` appears | Check `timezone`; simplify the template |
| Bio stays old (`Xm ago`) | Watch offline/suspended — open the app; the back-fill layer compensates; keep Auto HR enabled in Samsung Health |
| Watch stops sending after a while | Normal for suspended Tizen web apps; enable Anti-sleep or rely on the back-fill |

---

## 9) Technical references

- Tizen Human Activity Monitor (HRM): https://github.com/Samsung/tizen-docs/blob/master/docs/application/web/guides/sensors/ham.md
- Runtime `tizen.ppm.requestPermission` requirement on Tizen 4: https://stackoverflow.com/questions/55873698/
- Telethon: https://docs.telethon.dev/
- sdb over Wi-Fi (port 26101): https://developer.samsung.com/gear/develop/testing-your-app-on-gear
- The 2026 Samsung certificate situation: https://xdaforums.com/t/gear-s3-sideloading-wgt-non-trusted-certificate-samsung-cert-api-returns-vd-chain-not-trusted-by-device.4782488 and https://xdaforums.com/t/guide-fix-error-27-easily-sideload-apps-on-tizen-galaxy-watches-gear-s2-s3-sport-watch-46mm-no-root.4793370
