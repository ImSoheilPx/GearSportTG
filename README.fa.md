# 🫀 GearSportTG

[English](README.md) | **فارسی**

ضربان قلب ساعت **Samsung Gear Sport (SM-R600)** → به‌صورت زنده در **بیوگرافی اکانت تلگرام** شما.

```
┌──────────────────┐   HTTP POST (هر ~15s)   ┌──────────────────────┐   Telethon (هر 60s)   ┌─────────────┐
│  Gear Sport      │ ───────────────────────►│  server.py روی VPS   │ ─────────────────────►│  بیوگرافی   │
│  (Tizen 4.0 اپ)  │  /api/heart-rate + key  │  Telethon Selfbot    │  UpdateProfileRequest │  تلگرام شما │
└──────────────────┘                         └──────────────────────┘                       └─────────────┘
```

- **ساعت:** اپ Tizen Web App — سنسور HRM، بافر و ارسال دسته‌ای (پوشه `watch/`)
- **سرور:** `server.py` — ویزارد اتصال اکانت تلگرام با **Telethon** + API دریافت دیتا + حلقه‌ی آپدیت بیوگرافی (پوشه `server/`)

---

## ۱) راه‌اندازی سرور (روی VPS)

پیش‌نیاز: Python 3.8+ (تست‌شده تا 3.13) و پورتی که فایروال اجازه‌ی عبورش را بدهد.

```bash
git clone https://github.com/ImSoheilPx/GearSportTG.git
cd GearSportTG/server
pip install -r requirements.txt      # فقط telethon (+ tzdata روی ویندوز)
python3 server.py
```

ویزارد اولین اجرا **به ترتیب** این‌ها را می‌پرسد:

| مرحله | توضیح |
|---|---|
| 1. `api_id` | از [my.telegram.org](https://my.telegram.org) → **API development tools** |
| 2. `api_hash` | همان صفحه |
| 3. شماره تلفن | فرمت بین‌المللی مثل `+98912...` |
| 4. کد تلگرام | تلگرام برایتان می‌فرستد (کد را در ترمینال وارد کنید) |
| 5. رمز دومرحله‌ای | فقط اگر 2FA فعال دارید |

بعد از ورود، خروجی این شکلی می‌بینید:

```
==================================================
  API listening on 0.0.0.0:8080
  Endpoint : http://<IP-سرور>:8080/api/heart-rate
  API key  : 9f3c1a… (خودکار ساخته می‌شود)
  Status   : http://<IP-سرور>:8080/   (در مرورگر باز کنید)
==================================================
```

حالا دو چیز را بردارید: **Server URL** و **API Key**.

### اجرای دائمی با systemd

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
journalctl -u gearsporttg -f     # دیدن لاگ [HR] و [BIO]
```

> فایل `gear_sport_tg.session` = **دسترسی کامل به اکانت** و `config.json` شامل api_hash است — هر دو را خصوصی نگه دارید (در `.gitignore` هستند و هرگز کامیت نمی‌شوند).

---

## ۲) راه‌اندازی اپ ساعت

### نصب (sideload)

1. **Developer mode:** `Settings → About Gear → Software info` → ۵ بار روی **Software version** بزنید → `Settings → Developer options → Debugging` روشن → ری‌استارت
2. **اتصال:** ساعت و PC روی یک Wi-Fi؛ IP ساعت را بردارید؛ سپس:
   ```bash
   sdb connect <IP-ساعت>:26101
   sdb devices        # باید SM-R600 ببینید
   ```
3. **بیلد:** Tizen Studio + بسته‌ی **Wearable 4.0** (Package Manager → Main SDK) → پروژه‌ی `watch/` را Import کنید (`File → Import → Tizen → Tizen Project`) → Run As → Tizen Web Application؛ یا با CLI:
   ```bash
   cd watch
   tizen build-web
   tizen package -t wgt -s <پروفایل-گواهی> -- .buildResult
   sdb install GearSportTG.wgt
   ```
4. **گواهی (مهم — وضعیت ۲۰۲۶):** سرور گواهی Samsung تغییر کرده و روی Gearهای قدیمی ممکن است `-12/-32 Non trusted certificate` بدهد. راه‌حل‌ها به ترتیب: (الف) Samsung Certificate معمولی در Certificate Manager، (ب) Clock rollback ویندوز به ~Jan 2021 + گواهی Distributor باندل `tizen-distributor-signer.p12`، (ج) WatchManager++ (تأییدشده برای Gear Sport)، (د) TizenInstaller، (هـ) پروژه Tizen Archive. جزئیات کامل هر مسیر در تاپیک‌های XDA بخش ۹ (منابع).

### تنظیم اپ

1. اپ **GearSportTG** را باز کنید → **Settings**
2. **Server URL** = `http://<IP-سرور>:8080/api/heart-rate`
3. **API Key** = کلیدی که سرور چاپ کرد
4. `Test` → باید «test OK (HTTP 200)» ببینید → `Save`
5. **Start** → از این به بعد هر ۱۵ ثانیه یک بسته به سرور می‌رود و سرور **هر ۶۰ ثانیه** بیوگرافی را آپدیت می‌کند

---

## ۳) بک‌گراند — برنامه متوقف نمی‌شود (چهار لایه)

اپ‌های وب Tizen 4.0 سرویس پس‌زمینه‌ی واقعی ندارند؛ این پروژه با ۴ مکانیسم ترکیبی بیشترین پیوستگی ممکن را می‌دهد:

| لایه | مکانیسم | اثر |
|---|---|---|
| 1 | `background-support="enable"` در config.xml + دکمه‌ی Back = **minimize** (`hide()`, نه exit) | اپ بعد از minimized شدن هم resident می‌ماند |
| 2 | **Keep screen on** → `tizen.power.request('SCREEN','SCREEN_NORMAL')` | اپ همیشه foreground می‌ماند؛ نمونه‌برداری ۱Hz بدون وقفه (مصرف باتری بیشتر) |
| 3 | **Anti-sleep mode** → `tizen.power.request('CPU','CPU_AWAKE')` + listener تغییر وضعیت صفحه + self-relaunch | حتی با خاموش‌شدن صفحه، بعد از بیدار شدن (حرکت مچ) اپ خودش دوباره foreground می‌شود |
| 4 | **Back-fill از رکورد سیستم** → `readRecorderData('HRM', …)` | اگر سیستم اپ را suspend کرده باشد، بعد از هر بیداری، داده‌های ثبت‌شده توسط Samsung Health (تنظیم **Auto HR** باید روشن باشد) خوانده، بافر تکمیل و فوراً ارسال می‌شود |

**صادقانه:** سیستم Tizen ممکن است هر اپ وب مخفی‌شده را بعد از مدتی suspend کند (مستند رسمی: "even if background-support is enable, a web app process can be suspended"). لایه‌ی ۴ دقیقاً برای همین است — هیچ نمونه‌ای گم نمی‌شود، فقط بین دو بیداری فاصله می‌افتد. `CPU_AWAKE` طولانی ممکن است پاپ‌آپ «app using more battery» بیاورد؛ آن را تأیید کنید یا Anti-sleep را خاموش نگه دارید و به لایه‌ی ۴ تکیه کنید.

**توصیه:** در Samsung Health ساعت گزینه‌ی اندازه‌گیری خودکار ضربان (Auto HR) را روشن کنید تا لایه‌ی back-fill همیشه داده داشته باشد.

---

## ۴) فرمت بیوگرافی

- **اکانت عادی (۷۰ نویسه):** `🫀 72 BPM ↑ ⌚ 21:34`
- **اکانت Premium (۱۴۰ نویسه):** `🫀 72 BPM ↑ ❤️❤️❤️🤍🤍 | avg 74 (68-81) | ⌚ 21:34`
- **اگر ساعت آفلاین شود (>15 دقیقه):** `🫀 72 BPM • 23m ago` — صادقانه قدری آخرین داده را نشان می‌دهد
- فلش روند `↑ ↓ →` از مقایسه با ~۱ دقیقه قبل

### تمپلیت سفارشی

در `server/config.json` مقدار `bio_template` را بگذارید؛ placeholderهای مجاز:

```
{bpm} {trend} {bar} {avg} {min} {max} {time} {age} {count}
```

مثال: `"⌚ {time} | ♥ {bpm}{trend} | μ{avg}"` — طول متن به‌طور خودکار به سقف ۷۰/۱۴۰ نویسه (به فرمت UTF-16 تلگرام) clamp می‌شود.

تنظیم فاصله‌ی آپدیت: `bio_interval_sec` (پیش‌فرض ۶۰). اگر تلگرام FloodWait داد، سرور خودش صبر می‌کند و ادامه می‌دهد؛ در آن صورت interval را بالا ببرید.

---

## ۵) قرارداد API (برای سرور خودتان)

`POST /api/heart-rate` با هدر `X-API-Key` (یا `?key=`)، بدنه:

```json
{
  "device": { "model": "SM-R600", "platform": "Tizen", "platformVersion": "4.0.0.7", "appVersion": "1.1.0" },
  "sentAt": "2026-12-09T10:00:00.000Z",
  "count": 12,
  "samples": [ { "t": 1765276800123, "bpm": 72, "rr": [812.5, 798.0] } ]
}
```

- پاسخ موفق: هر HTTP 2xx، مثلاً `{"ok":true,"accepted":12,"total":240}`
- نمونه‌ی تکراری (همان `t`) نادیده گرفته می‌شود؛ BPM خارج از ۲۰–۲۵۰ رد می‌شود
- سایر مسیرها: `GET /api/latest` (نیازمند key) — `GET /health` و `GET /` (بدون key، صفحه وضعیت)

تست سریع سرور بدون اکانت تلگرام: `python3 server.py --test-api --port 8080`

---

## ۶) نکات امنیتی

- `X-API-Key` از باز بودن API شما برای همه جلوگیری می‌کند — حتماً در اپ ساعت واردش کنید.
- `*.session` و `config.json` را به هیچ‌کس بدهید (session = کل اکانت). روی لینوکس سرور این‌ها را `chmod 600` می‌کند.
- اتصال ساعت به سرور HTTP ساده است (ساعت گواهی self-signed را نمی‌پذیرد)؛ در بدترین حالت فقط دیتای ضربان قابل مشاهده/جعل است، نه اکانت تلگرام.
- خودکارسازی اکانت کاربری تلگرام برخلاف روحیه‌ی قوانین تلگرام است؛ این ابزار برای اکانت **خودتان** و استفاده‌ی شخصی است — با این چشم‌انداز بسازید.

---

## ۷) ساختار ریپو

```
GearSportTG/
├── server/
│   ├── server.py            # ویزارد + API (asyncio) + Telethon + حلقه‌ی بیو
│   ├── config.example.json
│   └── requirements.txt     # telethon
├── watch/                   # اپ Tizen Web (Gear Sport / Tizen 4.0)
│   ├── config.xml           # privileges + background-support
│   ├── index.html
│   ├── css/style.css
│   ├── js/main.js           # HRM + بافر + بک‌گراند ۴ لایه
│   └── icon.png
├── .gitignore               # config.json / *.session هرگز کامیت نمی‌شوند
└── README.md
```

---

## ۸) عیب‌یابی

| مشکل | راه‌حل |
|---|---|
| نصب WGT: `-12/-32 Non trusted certificate` | بخش ۲ گام ۴ — مسیرهای گواهی ۲۰۲۶ |
| نصب: `-27` | WatchManager++ یا TizenInstaller |
| اپ: `permission denied` | دیالوگ مجوز اولین اجرا را Allow کنید؛ یا Settings → Apps → GearSportTG → Permissions |
| اپ: `test failed: HTTP 401` | API Key اشتباه — دوباره از خروجی سرور کپی کنید |
| اپ: `send failed: network error` | IP/پورت سرور، فایروال VPS (`ufw allow 8080`)، ساعت روی Wi-Fi باشد (نه فقط بلوتوث) |
| سرور: ویزارد کد نگرفت | شماره را با `+` بین‌المللی وارد کنید؛ کد داخل خود تلگرام می‌آید (نه SMS) |
| سرور: `[BIO] FloodWait` | طبیعی؛ سرور خودش صبر می‌کند. اگر تکرار شد `bio_interval_sec` را بالاتر ببرید |
| بیو آپدیت نمی‌شود ولی `[HR]` می‌آید | تنظیم `timezone` را چک کنید؛ متن تمپلیت را ساده کنید |
| بایو قدیمی می‌ماند (`Xm ago`) | ساعت آفلاین/suspend شده — اپ را باز کنید؛ لایه‌ی back-fill جبران می‌کند؛ Auto HR در Samsung Health روشن باشد |
| ساعت data نمی‌فرستد بعد از مدتی | طبیعیِ suspend وب‌اپ Tizen؛ Anti-sleep را روشن کنید یا به back-fill وابسته باشید |

---

## ۹) منابع فنی

- Tizen Human Activity Monitor (HRM): `https://github.com/Samsung/tizen-docs/blob/master/docs/application/web/guides/sensors/ham.md`
- لزوم `tizen.ppm.requestPermission` در Tizen 4: `https://stackoverflow.com/questions/55873698/`
- Telethon: `https://docs.telethon.dev/`
- sdb over Wi-Fi (پورت 26101): `https://developer.samsung.com/gear/develop/testing-your-app-on-gear`
- وضعیت گواهی Samsung در ۲۰۲۶: `https://xdaforums.com/t/gear-s3-sideloading-wgt-non-trusted-certificate-samsung-cert-api-returns-vd-chain-not-trusted-by-device.4782488` و `https://xdaforums.com/t/guide-fix-error-27-easily-sideload-apps-on-tizen-galaxy-watches-gear-s2-s3-sport-watch-46mm-no-root.4793370`
