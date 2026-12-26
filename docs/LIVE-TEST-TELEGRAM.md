# Live test: Telegram

> **جایگزین ساده‌تر (v0.5.0):** session را می‌توانید از خود سرویس بگیرید: `POST /v1/sessions/login` با `{"platform": "telegram", "phone": "09..."}` و بعد `POST /v1/sessions/login/{login_id}/verify` با `{"code": "..."}` (docs/API.md). ابزار زیر دیگر لازم نیست. **این مسیر هم هنوز live-test نشده است.**

هیچ قابلیت Telegram هنوز روی حساب واقعی تست نشده است. این چک‌لیست برای مالک حساب است. بعد از هر مورد موفق، وضعیت همان قابلیت در `docs/ADAPTERS.md` و در `TelegramAdapter.capabilities` از `UNVERIFIED` به `SUPPORTED` تغییر می‌کند.

**قواعد ایمنی:** فقط یک **حساب آزمایشی** (نه حساب اصلی کسب‌وکار)، حجم کم (چند پیام)، و گیرنده‌ها فقط حساب‌های خودتان. ارسال خودکار از حساب شخصی ممکن است باعث محدودیت یا مسدود شدن شود.

> زیرمجموعهٔ خودکار و بی‌خطر (فقط به «Saved Messages» خودِ حساب پیام می‌دهد): `python -m unittest tests.live.test_telegram_live -v` با `GATEWAY_LIVE_TELEGRAM_SESSION` و `GATEWAY_TELEGRAM_API_ID/HASH`. چک‌لیست زیر کامل‌تر و دستی است.

## پیش‌نیاز: Python ≥ 3.9 (توصیه: 3.12)

`python --version` را بزنید. اگر 3.6/3.7/3.8 است **اجرا نکنید**: Telethon و این پروژه نصب می‌شوند ولی هنگام اجرا `SyntaxError` می‌دهند. ساده‌ترین راه، اجرا در Docker است (همان Python 3.12 ایمیج سرویس). از ریشهٔ پروژه:

```bash
# اگر سرور به pypi.org نمی‌رسد، از میرور استفاده کنید. Liara را خود کاربر روی سرور خودش تست کرده؛
# جایگزین: https://mirror-pypi.runflare.com/simple/ (آدرس از منابع عمومی؛ من آن را اجرا نکرده‌ام)
M=https://package-mirror.liara.ir/repository/pypi/simple
RUN='pip install -q --default-timeout=60 -i '$M' pyaes rsa "python-socks[asyncio]" && pip install -q --default-timeout=60 -i '$M' --no-deps --require-hashes -r requirements-telegram.txt'

# گرفتن session (تعاملی: شماره، کد، رمز دومرحله‌ای را در ترمینال بزنید)
docker run --rm -it -v "$PWD":/app:Z -w /app -e PYTHONPATH=/app -e GATEWAY_TELEGRAM_PROXY python:3.12-slim \
  sh -c "$RUN && python tools/make_telegram_session.py"

# تست زنده (فقط به Saved Messages خودِ حساب پیام می‌دهد)
export GATEWAY_TELEGRAM_API_ID=... GATEWAY_TELEGRAM_API_HASH=... GATEWAY_LIVE_TELEGRAM_SESSION='<session>'
docker run --rm -it -v "$PWD":/app:Z -w /app -e PYTHONPATH=/app \
  -e GATEWAY_TELEGRAM_API_ID -e GATEWAY_TELEGRAM_API_HASH -e GATEWAY_LIVE_TELEGRAM_SESSION -e GATEWAY_TELEGRAM_PROXY \
  python:3.12-slim sh -c "$RUN && python -m unittest tests.live.test_telegram_live -v"
```

**چرا دو مرحله؟** Telethon کنترل کامل حساب را در دست دارد؛ پس خودِ آن با `--require-hashes` و hash رسمی PyPI نصب می‌شود تا میرور نتواند آن را عوض کند. وابستگی‌هایش (`pyaes`, `rsa`) فعلاً hash ندارند (Not Verified). اگر hash خطا داد، **متوقف شوید** و میرور را عوض کنید.
**`--trusted-host` نزنید** مگر خطای گواهی بگیرید: آن اعتبارسنجی TLS را برای آن میزبان خاموش می‌کند.

**دسترسی به خود Telegram:** پس از نصب موفق، اتصال به Telegram جداست و از ایران معمولاً بدون پروکسی ممکن نیست. `GATEWAY_TELEGRAM_PROXY=socks5://host:port` را بدهید (نیاز به `python-socks[asyncio]` که در دستور بالا نصب می‌شود). اگر پروکسی روی خودِ میزبان (`127.0.0.1`) گوش می‌دهد، به دستور Docker `--network host` اضافه کنید. **MTProxy پشتیبانی نمی‌شود.**

`:Z` برای سیستم‌های دارای SELinux (خانوادهٔ RHEL/CentOS) لازم است و در بقیه بی‌اثر است. اگر Docker ندارید، یک Python جدید نصب کنید و در venv تازه اجرا کنید (نام بسته به سیستم‌عامل متفاوت است؛ مثلاً در خانوادهٔ RHEL 8/9 ممکن است `dnf install python3.12` موجود باشد: **Not Verified** برای سیستم شما). اگر سرور شما مستقیم به Telegram دسترسی ندارد، `GATEWAY_TELEGRAM_PROXY` را هم بدهید (و `-e GATEWAY_TELEGRAM_PROXY` در دستور Docker).

## آماده‌سازی
1. `api_id` و `api_hash` را از https://my.telegram.org بگیرید.
2. `python tools/make_telegram_session.py` را روی دستگاه خودتان اجرا کنید (خروجی = session؛ مثل رمز عبور محافظت شود).
3. `.env`: `GATEWAY_ADAPTER_MODULES=gateway.adapters.telegram`، `GATEWAY_TELEGRAM_API_ID/HASH`، کلید API، و یک webhook قابل دسترس (مثلاً `https://webhook.site`).
4. `docker compose up -d --build` و `curl $GW/v1/platforms` باید `telegram` را با قابلیت‌های `unverified` نشان دهد.

```bash
export GW=http://127.0.0.1:8080 KEY=gw_... S='<session>' ME='+98...'   # ME = شمارهٔ حساب دوم خودتان
send() { curl -s -X POST $GW/v1/messages -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d "$1"; echo; }
```

## موارد (انتظار → ثبت نتیجه)

| # | آزمون | انتظار |
|---|---|---|
| 1 | `PUT /v1/listeners/t1` با session معتبر | `status: connected` و `account.phone` درست |
| 2 | همان با session مخدوش (یک نویسه را عوض کنید) | `422 SESSION_INVALID` |
| 3 | `send '{"platform":"telegram","session":"'$S'","to":"'$ME'","text":"سلام"}'` | `sent`، پیام در Telegram حساب دوم می‌رسد (و شمارهٔ شما به مخاطبین اضافه می‌شود) |
| 4 | متن با `*bold* _it_ \`code\` [a](b)` | **عیناً** همان متن، بدون قالب‌بندی |
| 5 | ارسال دوباره به همان شماره | بدون import دوباره مخاطب (سریع‌تر) |
| 6 | شمارهٔ بدون Telegram | `404 RECIPIENT_NOT_FOUND` |
| 7 | `type: image` / `file` / `video` / `voice` (OGG/Opus) با `media.base64` | هر کدام با نوع درست نمایش داده شود (voice به‌صورت پیام صوتی) |
| 8 | `type: image` با `media.url` (https) | ارسال یا خطای `UPSTREAM_REJECTED` (ثبت کنید) |
| 9 | `type: location` | موقعیت مکانی نمایش داده شود |
| 10 | `reply_to` با شناسهٔ یک پیام | به‌صورت reply نمایش داده شود |
| 11 | از حساب دوم به حساب تست پیام بدهید | رویداد `message.received` در webhook با `sender`، `chat`، `message` درست |
| 12 | پیام را ویرایش کنید | `message.updated` با `edit_marker` جدید (فقط یک بار) |
| 13 | پیام را حذف کنید | `message.deleted` (در چت خصوصی `chat.id` تهی است؛ قابل‌اعتماد نیست) |
| 14 | عکس/ویس/فایل بفرستید | `message.type` و `message.media` درست |
| 15 | بعد از ۱۱: با `chat.id` رویداد، `send` با `chat_id` بزنید | `sent` |
| 16 | سرویس را restart کنید و فوراً با همان `chat_id` بفرستید | `sent` (بازسازی cache با dialogs) یا `RECIPIENT_NOT_FOUND`؛ ثبت کنید |
| 17 | شبکه را موقتاً قطع کنید (یا کانتینر را از شبکه جدا کنید) | رویداد `listener.status: disconnected` سپس `connected` بعد از بازگشت |
| 18 | در اپ Telegram: Settings → Devices → همین session را Terminate کنید | `listener.status: session_invalid` و تلاش بی‌پایان نکند؛ ارسال بعدی `422 SESSION_INVALID` |
| 19 | `GATEWAY_TELEGRAM_DELETE_IMPORTED_CONTACTS=1` و ارسال به شمارهٔ جدید | مخاطب اضافه‌شده بعد از ارسال حذف شود |
| 20 | (اختیاری) با `GATEWAY_TELEGRAM_PROXY` | کار کند |

## نکاتی که باید حتماً با چشم دیده شود (فرض‌های تأییدنشدهٔ کد)
- `flood_sleep_threshold=0` واقعاً باعث `FloodWaitError` فوری می‌شود (نه خوابیدن تا ۶۰ ثانیه).
- `client.disconnected` در قطع‌شدن شبکه (بعد از تلاش‌های داخلی Telethon) تکمیل می‌شود.
- `send_file` آرگومان‌های `file_name` و `mime_type` را برای bytes می‌پذیرد؛ و `InputMediaGeoPoint` از طریق `send_file` موقعیت می‌فرستد.
- `DeleteContactsRequest(id=[InputPeerUser])` بدون خطا مخاطب را حذف می‌کند.
- `get_dialogs` cache را واقعاً برای ارسال با `chat_id` بازسازی می‌کند.
- هیچ‌جا متن خطای Telethon یا session در لاگ‌های سرویس (`docker compose logs`) دیده نشود.


## ثبت نتیجه

- **۲۰۲۶-۱۲-۰۸:** مالک گزارش داد «کل تلگرام چک شد، همه‌چیز عالی کار می‌کند». خروجی/لاگ دیده نشد. در manifest همهٔ قابلیت‌ها `supported` شدند، به‌جز `receive_deleted` که عمداً `unverified` ماند (دلیل: بخش «پیام حذف‌شده» در ADAPTERS.md). برای تأیید آن: در یک چت خصوصی و یک کانال/سوپرگروه پیامی بفرستید و حذفش کنید و رویداد `message.deleted` را در webhook بررسی کنید.
