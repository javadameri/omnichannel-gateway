# Adapters: وضعیت و ارزیابی کتابخانه‌ها

وضعیت ستون آخر یعنی **پیاده‌سازی در این سرویس**. تا اینجا فقط `mock` پیاده شده؛ بقیه نوشته نشده‌اند.
نتایج ارزیابی از README/صفحهٔ بستهٔ خود پروژه‌ها و جست‌وجوی دسامبر ۲۰۲۶ است، نه از اجرای من. هیچ قابلیتی **Tested Live** نیست.

| پیام‌رسان | کتابخانهٔ کاندید (GitHub) | مجوز | یافته‌ها | وضعیت adapter |
|---|---|---|---|---|
| Mock | (داخلی) | — | فقط برای تست | Implemented · Tested with Mock |
| Telegram | Telethon 1.46.0 (`LonamiWebs/Telethon`) | MIT | مخزن GitHub در فوریه ۲۰۲۶ بایگانی شد و توسعه به Codeberg رفت؛ انتشار PyPI ادامه دارد (۱.۴۶.۰: نوامبر ۲۰۲۶). تصمیم: PyPI با نسخهٔ pin‌شده | **Implemented · Tested with Fake · Tested Live (گزارش مالک، ۲۰۲۶-۱۲-۰۸)**؛ فقط «حذف پیام» unverified |
| WhatsApp | `WhiskeySockets/Baileys` (Node) | MIT | فقط مخزن رسمی؛ فورک‌های متعدد مشکوک‌اند. نسخهٔ ۷ تغییر ناسازگار دارد؛ پایدار بودنش Not Verified. credential حین کار عوض می‌شود ⇒ `session.updated` حیاتی است. نیاز به Node در همان ایمیج | Not Implemented |
| Bale | `balelink` (پدرام خادمی، روی `aiobale`) | MIT | پژوهش شروع شد؛ **adapter نوشته نشده**. session فایل `~/.balelink/<name>.bale` است و هویت بستهٔ `aiobale` مبهم است (بخش «Bale» پایین) | **Not Implemented (منتظر خواندن سورس)** |
| Eitaa | `fnceitaa` v0.2.1 @ `fe5555b` (پین‌شده؛ غیررسمی) | MIT | adapter **نوشته و با Eitaa جعلی تست شد**؛ session درون‌حافظه‌ای؛ دریافت = polling؛ ارسال به شماره و موقعیت مکانی unsupported | **Implemented · Tested with Fake · Not Verified live** |
| Rubika | `rubpy` (shayanheidari01) | LGPLv3 (نسخهٔ ۶.۳.۱؛ ۷.x تأیید نشد) | بسیار پرتغییر (حدود ۷۰ انتشار در ۲۰۲۵)؛ pin دقیق لازم است | Not Implemented |
| Soroush Plus | `SPlusthon` (shayanheidari01) و فورک‌های `NSplusthon`، `SplusLib`، `Samyarpy`؛ `SoroPy` | SPlusthon: GPLv3 | شبیه Telethon با StringSession، ۲۲ ستاره، اکوسیستم پراکنده. `SoroPy` حالت Selenium دارد (مناسب نیست). **GPLv3 باید پیش از انتخاب بررسی حقوقی شود** | Not Implemented |
| iGap | `RooyeKhat-Media/iGap-API` (مستند رسمی، AGPL) | AGPL | کلاینت حساب شخصی نگه‌داری‌شده‌ای پیدا نشد. `ighap-bot` (MIT) فقط توکن ربات است | **Unsupported** برای حساب شخصی؛ ربات: Not Verified |
| Gap (gap.im) | `GapBot` (`Py-GapBot/GapBot`) | LGPLv3 | فقط توکن ربات | **Unsupported** برای حساب شخصی؛ ربات: Not Verified |

**محدودیت روش ربات:** ربات نمی‌تواند به شماره‌ای که با آن گفتگو نداشته پیام اولیه بدهد؛ پس برای «ارسال به شمارهٔ مشخص» کافی نیست و فقط پاسخ به کاربرانی است که خودشان شروع کرده‌اند.

**ارسال با شماره:** در Telegram/Bale/Rubika/Soroush ارسال با شماره فقط به شمارهٔ ثبت‌شده در پلتفرم ممکن است و گاهی نیاز به import مخاطب دارد. نبودنِ آن شماره `RECIPIENT_NOT_FOUND` است.

**فرمت `session` هر پیام‌رسان** (برای adapterهای واقعی؛ همه Not Verified تا نوشته شوند): Telethon/SPlusthon `StringSession`؛ Baileys حالت احراز هویت (JSON، base64)؛ بقیه بسته به کتابخانه. هر adapter فرمت دقیق را در همین فایل مستند می‌کند.

**ساخت session خارج از این سرویس است** (کد پیامکی/QR). اگر ابزار کمکی جدا برای گرفتن session لازم دارید، می‌تواند به‌صورت CLI مستقل اضافه شود، نه داخل سرویس.


---

# Telegram (adapter v0.1.0)

`platform: "telegram"`. `session` = **Telethon StringSession**. `api_id`/`api_hash` در env هستند و باید همان‌هایی باشند که session با آن‌ها ساخته شده. ساخت session: `tools/make_telegram_session.py` (خارج از سرویس). فعال‌سازی: `GATEWAY_ADAPTER_MODULES=gateway.adapters.telegram`.

**وضعیت راستی‌آزمایی (صادقانه):** منطق adapter با یک Telethon جعلی (`tests/fake_telethon.py`) تست شده و `TelethonBackend` با یک ماژول stub (فقط آرگومان‌ها را قفل می‌کند). **تست زنده روی Telegram واقعی را مالک حساب انجام داد و اعلام کرد «کل تلگرام چک شد و همه‌چیز عالی کار می‌کند» (۲۰۲۶-۱۲-۰۸).** این نتیجه گزارش مالک است؛ من لاگ یا خروجی تست را ندیده‌ام و فهرست دقیق موارد آزموده‌شده را ندارم.

| قابلیت | Implemented | Tested with Mock | Tested Live (گزارش مالک) |
|---|---|---|---|
| send text / reply / to_phone / to_chat_id | ✔ | ✔ | ✔ |
| send image / file / video / voice / location | ✔ | ✔ | ✔ |
| receive / edited / media_info | ✔ | ✔ | ✔ |
| receive **deleted** | ✔ | ✔ | **✘ (عمداً unverified)**: Telethon آن را ناقابل‌اعتماد و در چت خصوصی بدون `chat.id` می‌داند؛ آزمایش صریحی گزارش نشد |
| نگاشت خطا، ترمیم قطع اتصال، session باطل‌شده | ✔ | ✔ | ✔ (در حدی که حین تست رخ داده؛ سناریوهای خطا یک‌به‌یک گزارش نشد) |
| پروکسی SOCKS | ✔ | آرگومان‌ها | وابسته به تنظیم شما |


## رفتار

| موضوع | رفتار |
|---|---|
| متن | **عیناً** ارسال می‌شود. Telethon پیش‌فرض Markdown دارد و `*_\`` را خراب می‌کند؛ خاموش شده (`parse_mode=None`). |
| ارسال با شماره | Telegram فقط به شمارهٔ **مخاطب** اجازه می‌دهد. اگر مخاطب نیست، شماره **به‌عنوان مخاطب import می‌شود** (عارضهٔ جانبی: به دفترچهٔ حساب اضافه می‌شود). با `GATEWAY_TELEGRAM_DELETE_IMPORTED_CONTACTS=1` بعد از ارسال حذف می‌شود (فقط مخاطبی که خودمان اضافه کردیم). شمارهٔ بدون حساب یا پنهان با تنظیم حریم خصوصی: `RECIPIENT_NOT_FOUND`. import انبوه شماره‌ها خطر `FloodWait`/`PEER_FLOOD` دارد. |
| ارسال با `chat_id` | عددی (شناسهٔ کاربر/گروه) یا `@username`. بعد از reconnect cache موجودیت‌ها خالی است؛ در این حالت cache از dialogها بازسازی می‌شود (حداکثر دقیقه‌ای یک‌بار)، و اگر باز هم پیدا نشد `RECIPIENT_NOT_FOUND`. |
| `reply_to` | شناسهٔ عددی پیام Telegram؛ در غیر این صورت `INVALID_REQUEST` پیش از هر تماس شبکه. |
| رسانه | `base64` به‌صورت bytes با `file_name` پیش‌فرض (`image.jpg`، `video.mp4`، `voice.ogg`، `file.bin`) ارسال می‌شود. `file` با `force_document`، `video` با `supports_streaming`، `voice` با `voice_note` (باید **OGG/Opus** باشد). `media.url` به Telegram سپرده می‌شود (سرورهای Telegram آن را می‌گیرند، نه سرویس ما). |
| موقعیت | `InputMediaGeoPoint` از طریق `send_file`. |
| FloodWait | Telethon پیش‌فرض تا ۶۰ ثانیه را خودش می‌خوابد؛ خاموش شده (`flood_sleep_threshold=0`). نتیجه: `429 RATE_LIMITED` با `retry_after`؛ بدون retry خودکار. |
| `PEER_FLOOD` | `UPSTREAM_REJECTED`؛ یعنی Telegram حساب را از پیام به غیرمخاطب محدود کرده. با retry حل نمی‌شود. |
| هم‌زمانی | یک اتصال برای هر session (Hub). **هرگز همان session را در پروسهٔ دیگری هم باز نکنید**: Telegram آن را باطل می‌کند (`AUTH_KEY_DUPLICATED`). |
| پروکسی | `GATEWAY_TELEGRAM_PROXY=socks5://host:port` (نیاز به `python-socks[asyncio]` طبق مستندات Telethon؛ در requirements.txt هست). MTProxy پشتیبانی نمی‌شود. |

## نگاشت خطا (طبقه‌بندی بر اساس نام کلاس، با فاز ارسال)

| Telethon | کد استاندارد | نکته |
|---|---|---|
| `UnauthorizedError`، `AuthKeyError` و زیرکلاس‌ها (`AuthKeyUnregistered`، `SessionRevoked`، `UserDeactivated(Ban)`، `AuthKeyDuplicated`…) | `SESSION_INVALID` | |
| `FloodWaitError`، `SlowModeWaitError`، `FloodError` | `RATE_LIMITED` + `retry_after` | |
| `PhoneNumberInvalid`، `UsernameNotOccupied`، `PeerIdInvalid`، `InputUserDeactivated`… | `RECIPIENT_NOT_FOUND` | |
| `PeerFloodError` | `UPSTREAM_REJECTED` | محدودیت حساب |
| سایر `RPCError` (حریم خصوصی، بلاک، `MessageTooLong`…) | `UPSTREAM_REJECTED` | پاسخ صریح سرور = ارسال نشده |
| `ServerError` / `RpcCallFailError` | **`OUTCOME_UNKNOWN`** اگر پس از ارسال؛ وگرنه `TRANSIENT` | سرور شاید پردازش کرده باشد |
| `ConnectionError`، `TimeoutError`، `OSError` | **`OUTCOME_UNKNOWN`** پس از ارسال؛ `TRANSIENT` هنگام resolve/اتصال | |
| هر استثنای دیگر | `OUTCOME_UNKNOWN` پس از ارسال؛ `INTERNAL` پیش از آن | مثلاً `ValueError` هنگام پارس پاسخ، *بعد از* رسیدن پیام |

متن خطا فقط نام کلاس را دارد (متن استثنای کتابخانه ممکن است جزئیات درخواست داشته باشد).

## دریافت

`message.received` / `message.updated` (با `edit_marker` از `edit_date`) / `message.deleted`.
- `chat.type`: `private` | `group` | `channel`. **پیام‌های گروه و کانال هم می‌آیند**؛ اگر فقط چت خصوصی می‌خواهید در CRM روی `chat.type` فیلتر کنید.
- فقط پیام‌های ورودی (`incoming=True`)؛ پیام‌های خودِ حساب گزارش نمی‌شوند.
- `sender.phone` فقط وقتی هست که Telegram شماره را نشان دهد (مخاطب یا حریم خصوصی باز)؛ وگرنه `null`. هویت قطعی همان `sender.user_id` است.
- **حذف**: Telegram در چت خصوصی `chat_id` نمی‌دهد (`chat.id: null`) و قابل‌اعتماد نیست.
- فایل رسانه دانلود نمی‌شود؛ فقط `media` (mime، size، filename، duration).
- اگر Telethon credential را عوض کند (مثلاً DC)، `session_updated` / `session.updated` می‌آید.

---

# ایتا: پژوهش و تاریخچه (۲۰۲۶-۱۲-۰۸)

> **تاریخچه‌ی پژوهش.** بخش‌های «چرا adapter را ننوشتم» و «probe اول/دوم» وضعیت *همان زمان* را ثبت می‌کنند؛ مانع session بعداً با خواندن سورس برطرف شد. **نتیجهٔ نهایی و وضعیت فعلی در بخش «نتایج probe سوم و adapter نهایی» (انتهای فایل) است.**

ایتا API رسمی برای حساب شخصی ندارد. هر کتابخانه‌ای که حساب شخصی را پوشش می‌دهد **مهندسی معکوس وب ایتا** (TL روی HTTPS، لایه ۱۳۵) است. منبع این بخش، مستندات خود پروژه‌هاست (نسخه‌های ذخیره‌شدهٔ ۲۰۲۶-۱۰)، نه اجرای من.

| کتابخانه | مجوز | حساب شخصی | رویداد دریافت | session | وضعیت |
|---|---|---|---|---|---|
| `fnceitaa` (`Mehrab-dev/Fnc-Eitaa`، v0.2.1، async، فقط از GitHub) | MIT | ✔ `AccountClient`: OTP، reply، رسانه، تاریخچه، edit/delete/forward | **polling** (`AccountUpdates`: new/edit/delete، checkpoint جدا) | **فایل `.eitaa` رمزنگاری‌شده؛ کلید در Keychain/Secret Service یا DPAPI؛ «معمولاً قابل انتقال به دستگاه دیگر نیست»؛ بدون مخزن امن عمداً fallback ندارد** | ۸ کامیت، ۰ ستاره، یک نگه‌دارنده. ورود واقعی/reconnect و بخشی از قابلیت‌ها را خود نگه‌دارنده تأیید کرده؛ رمز دوم (SRP) «آزمایشی» |
| `eitaa-cli` (سه مخزن با سه مالک: `Miladkhan1379` v0.9.0، `EhsanAhmadzadeh`@685a71e 0.5.0، `MokhtariF1`؛ در PyPI نیست) | **Not Verified** | ✔ | طبق یک پروژهٔ مصرف‌کننده: **ندارد، باید polling شود**؛ طبق Miladkhan1379 v0.9: «hybrid updates»؛ این دو گزارش با هم نمی‌خوانند | فایل `~/.config/eitaa-cli/sessions.json` (۰۶۰۰، متن ساده) | **ورود فقط OTP، رمز دومرحله‌ای پشتیبانی نمی‌شود.** مبدأ اصلی معلوم نیست (سه مالک) |
| `EitaaSharp` (.NET) | GPL-3.0 | ✔ | — | رشتهٔ session دارد | C# است؛ فقط مرجع پروتکل، نه قابل استفاده در این سرویس |
| `eitaa`، `eitaapykit`، `pyeitaa`، `eitaayarbot`، `EitaaAPI`، `fnceitaa.Client` | MIT و غیره | ✘ | ✘ | توکن کانال/ربات ایتایار | **رد شد**: ارسال به کانال/گروه با ربات است، نه حساب شخصی |

## چرا adapter در ابتدا نوشته نشد (تاریخچه)

۱. **session:** سرویس ما session را به‌صورت رشته در هر درخواست می‌گیرد و هرگز روی دیسک نمی‌نویسد. `fnceitaa` فایل وابسته به Keychain سیستم‌عامل می‌خواهد که در Docker بدون رابط وجود ندارد. تنها راه این است که کتابخانه یک نقطهٔ تزریق session (حافظه/ذخیره‌ساز سفارشی) داشته باشد. در مستندات چنین چیزی دیده نشد و کد را نتوانستم بخوانم (GitHub برای fetch خودکار محدودیت نرخ/robots دارد).
۲. **امضای واقعی API** (نام پارامترها، خطاها، شکل `Message`) دیده نشد. نوشتن adapter روی حدس، همان کاری است که در قواعد این پروژه «هرگز» نمی‌کنیم.
۳. **دریافت پیام لحظه‌ای نیست:** هر دو کتابخانه polling دارند؛ تأخیر برابر فاصلهٔ polling است و پیام‌هایی که بین دو poll از پنجره خارج شوند ممکن است از دست بروند.

## ریسک‌های ذاتی (مستقل از انتخاب کتابخانه)
- مهندسی معکوس: هر تغییر سمت ایتا می‌تواند کتابخانه را بشکند. `fnceitaa` مستند کرده که سرور ایتا درخواست با هدر پیش‌فرض `python-requests` را با `401` رد کرد و فقط با `User-Agent` اختصاصی پذیرفت. یعنی ایتا کلاینت‌های ناشناس را فیلتر می‌کند.
- `fnceitaa` به‌طور پیش‌فرض با `api_id`/`api_hash` برنامهٔ **وب خود ایتا** خودش را معرفی می‌کند؛ نقض احتمالی شرایط استفاده و ریسک مسدود شدن حساب.
- بلوغ: هر دو پروژه چند هفته‌ای، تک‌نگه‌دارنده و بدون جامعه‌اند.
- ورود با رمز دوم: در `eitaa-cli` ناممکن، در `fnceitaa` آزمایشی.

## ابزار `tools/eitaa_probe.py`
این ابزار سورس کتابخانه را فقط **parse** می‌کند (`ast`؛ هرگز import/اجرا نمی‌کند، شبکه ندارد، مقدار هیچ ثابتی را چاپ نمی‌کند) و امضای واقعی کلاس‌ها، محل ذخیرهٔ session و وابستگی‌ها را می‌دهد. با این خروجی adapter را روی واقعیت می‌نویسم.

```bash
git clone https://github.com/Mehrab-dev/Fnc-Eitaa.git /tmp/fnc
git -C /tmp/fnc rev-parse HEAD
docker run --rm -v /tmp/fnc:/src:ro -v "$PWD/tools":/tools:ro python:3.12-slim python /tools/eitaa_probe.py /src > probe.txt
```
نیازی به pip و میرور نیست. اگر `fnceitaa` نقطهٔ تزریق session نداشت، همین کار را برای `eitaa-cli` (یکی از مخازن) تکرار می‌کنیم.

## نتایج probe اول: `fnceitaa` v0.2.1 @ `fe5555b0a6ead5fe6d1154960b4d60956e7ae75f`

مجوز MIT؛ Python ≥ 3.10؛ وابستگی‌ها: `av` (PyAV، سنگین)، `requests`، `beautifulsoup4`، `cryptography`، `keyring`. endpoint پیش‌فرض `https://hasan.eitaa.ir/eitaa/` (آپلود/دانلود: دو میزبان جدا).

| موضوع | یافته (از امضاهای واقعی) | اثر روی adapter |
|---|---|---|
| خطا | `SendMessageUncertainError`، `AccountTransportError` («نتیجه‌ی عملیات ارسال‌شده ممکن است نامعلوم باشد»)، `UploadInterruptedError` («هیچ RPC ارسالی شروع نشده»)، `SessionRevokedError`، `PeerResolveError`، `AccountRPCError.retry_after`، `AccountStateError` | نگاشت مستقیم به `OUTCOME_UNKNOWN` / `TRANSIENT`(قطعاً ارسال نشده) / `SESSION_INVALID` / `RECIPIENT_NOT_FOUND` / `RATE_LIMITED` |
| ارسال | `send_message(chat_id, text, *, reply_to_msg_id, silent, no_webpage, random_id)`؛ `send_photo/video/voice/file(chat_id, <مسیر فایل>, caption, ...)` | `random_id` را از idempotency key می‌سازیم؛ رسانه = `bytes` مستقیم (probe سوم)؛ `media.url` رد می‌شود (SSRF) |
| ارسال با شماره | متد resolve شماره دیده نشد (فقط `resolve_peer(id/username/peer)`) | `send_to_phone` = **unsupported** تا خلافش از سورس ثابت شود |
| موقعیت مکانی | متدی ندارد | `send_location` = **unsupported** |
| دریافت | فقط polling: `AccountUpdates(client, checkpoint_path, *, store=)`، `poll`، `ack`، `run_polling(interval=5)`؛ رویداد `AccountEvent(kind, event_id, peer, message, message_ids, ...)` | تأخیر = فاصلهٔ poll؛ `store=` یعنی checkpoint درون‌حافظه‌ای ممکن است |
| session | `AccountSession(token, device_id, user_id, endpoint, api_id, version)`؛ `SessionStore(path)`؛ محافظت با `keyring`/DPAPI (`SessionProtection`)؛ `AccountClient.__init__(session_path, *, api_id, api_hash, endpoint, auto_login)` | **نقطهٔ تزریق session هنوز نامعلوم** (بدنهٔ `__init__`/`connect` دیده نشد) ⇒ probe دوم |
| ورود | `request_code(phone)`، `sign_in(code)`، `sign_in_password(password)`، `PasswordRequiredError` | ابزار ساخت session باید جدا باشد (نیاز به keyring در محل ورود) |

**هنوز دیده نشده (probe دوم):** بدنهٔ `AccountClient.__init__/connect/start/disconnect/is_authorized`، مقادیر `kind` رویدادها و `PeerKind`، اینکه آپلود بایت خام می‌پذیرد یا نه، و اینکه token چگونه تازه و ذخیره می‌شود (چرخش token ⇒ `session_updated` حیاتی است).

```bash
docker run --rm -v /tmp/fnc:/src:ro -v "$PWD/tools":/tools:ro python:3.12-slim python /tools/eitaa_probe.py /src \
  --defs fnceitaa/account_client.py \
  --show fnceitaa/enums.py fnceitaa/session.py fnceitaa/account_login.py \
    fnceitaa/session_crypto.py:SessionProtection.prepare,SessionProtection.seal,SessionProtection.open \
    fnceitaa/account_client.py:AccountClient.__init__,AccountClient.connect,AccountClient.start,AccountClient.disconnect,AccountClient.is_authorized,AccountClient.get_me,AccountClient.request_code,AccountClient.sign_in,AccountClient.resolve_peer,AccountClient.send_message \
    fnceitaa/account_updates.py:AccountUpdates.__init__,AccountUpdates.initialize,AccountUpdates.poll,AccountUpdates.ack,AccountUpdates.run_polling,UpdateCheckpointStore \
    fnceitaa/account_media.py:AccountMedia.upload_file,AccountMedia.send_file \
  > probe2.txt; wc -c probe2.txt
```

## نتایج probe دوم (متن واقعی توابع) و طراحی adapter ایتا

از سورس `fnceitaa@fe5555b` (۲۰۲۶-۱۲-۰۹). همه‌ی موارد زیر از **کد خوانده‌شده** است، نه از مستندات.

**۱. تزریق session ممکن است (مسئلهٔ اصلی حل شد).** `AccountClient.__init__` فقط `self._store = SessionStore(path)` می‌سازد. `connect()` فقط `self._store.load()` را صدا می‌زند و `AccountSession` را به `AccountHTTPTransport(device_id, token, endpoint)` می‌دهد. پس `client._store` را با یک ذخیره‌ساز درون‌حافظه‌ای عوض می‌کنیم که `load()`، `save(session)` و `.path` دارد: نه فایل، نه Keychain. `save()` هنگام تازه‌شدن token صدا می‌شود ⇒ همان‌جا `session_updated` را به درخواست‌دهنده برمی‌گردانیم. `AccountUpdates(client, store=...)` هم ذخیره‌ساز سفارشی می‌پذیرد (با دو شرط: `store.path` و `client._store.path` باید `.resolve()` داشته و **متفاوت** باشند). *ریسک:* این دست‌کاری یک صفت خصوصی (`_store`) است؛ با pin روی commit و یک بررسی هنگام `open` (پیام خطای روشن اگر ساختار عوض شده) مهار می‌شود.

**۲. قالب session ما:** `eitaa1:` + base64url(JSON از `AccountSession`: token, device_id, user_id, endpoint, api_id, version). `endpoint` فقط `https://*.eitaa.ir|*.eitaa.com` پذیرفته می‌شود (وگرنه token به هر آدرسی که درخواست‌دهنده بدهد فرستاده می‌شد).

**۳. ارسال (تأییدشده از سورس).**
- `send_message(chat_id|AccountPeer, text, reply_to_msg_id, silent, no_webpage, random_id)`: حداکثر ۴۰۹۶ واحد UTF-16؛ `ValueError` فقط **پیش از** هر نوشتنی؛ هر استثنای بعد از نوشتن ⇒ `SendMessageUncertainError` (⇒ `OUTCOME_UNKNOWN`)؛ `AccountRPCError` صریح ⇒ ارسال نشده؛ revoked ⇒ `SessionRevokedError`.
- `resolve_peer` شماره را **نمی‌شناسد** (فقط `self`، `@username`، شناسهٔ cache‌شده، `kind:ID`) ⇒ `send_to_phone` = **unsupported**. شناسهٔ عددی خام فقط از cache درون‌حافظه‌ای کتابخانه resolve می‌شود؛ برای پاسخ به مشتری، `AccountPeer` رویداد دریافتی را نگه می‌داریم و مستقیم به `send_message` می‌دهیم. `chat.id` در رویدادها به شکل `user:123` / `chat:123` / `channel:123` خواهد بود (همان قالب خود کتابخانه).
- رسانه: متدهای `send_photo/video/voice/file` طبق امضا مسیر فایل می‌گیرند، ولی `AccountMedia._open` (probe سوم) مستقیماً `bytes` را هم می‌پذیرد ⇒ base64 **بدون فایل موقت** فرستاده می‌شود (*قبلاً فایل موقت در tmpfs پیش‌بینی شده بود؛ منسوخ*). `media.url` رد می‌شود (SSRF). موقعیت مکانی متدی ندارد ⇒ **unsupported**.

**۴. دریافت = polling.** `AccountUpdates.poll()` همان batch را تا `ack()` برمی‌گرداند؛ checkpoint درون‌حافظه‌ای ⇒ بعد از restart از «اکنون» شروع می‌شود و پیام‌های زمان خاموشی **از دست می‌روند** (قابل‌پذیرش؟ باید تأیید شما باشد). `UpdateGapError` ⇒ اتصال دوباره (snapshot تازه). پیام‌های کانال/ابرگروه فقط با `watch_dialogs()` (گزینهٔ اختیاری) دریافت می‌شوند؛ چت‌های خصوصی با common-difference.

**۵. وابستگی و ساخت:** Python ≥ 3.10، `av` (سنگین)، `requests`، `beautifulsoup4`، `cryptography`، `keyring`. نصب با commit pin (`.../archive/fe5555b0….tar.gz`، بدون نیاز به git)، با build-arg اختیاری تا ایمیج بدون ایتا سبک بماند.

## نتایج probe سوم و adapter نهایی (۲۰۲۶-۱۲-۰۹)

| موضوع | یافته از سورس | تصمیم |
|---|---|---|
| انواع رویداد | `kind` فقط `new` / `edit` / `delete` / `raw` | `new→received`، `edit→updated`، `delete→deleted`، `raw` نادیده |
| پیام‌های خودمان | فهرست پیام‌های جدید پیام‌های `outgoing` را هم شامل می‌شود | **فیلتر می‌شوند**؛ وگرنه هر پیام ارسالی «دریافتی» حساب می‌شد. پیام‌های `is_service` هم رد می‌شوند |
| edit | با محتوای خام hash می‌شود؛ ویرایش‌های متفاوت `event_id` متفاوت دارند | `edit_marker` = ۱۶ نویسهٔ اول `event_id` |
| delete | `peer` فقط وقتی هست که پیام را همین مصرف‌کننده قبلاً دیده؛ وگرنه `None` | `chat.id` می‌تواند `null` باشد |
| تازه‌کردن token | `_refresh_token` ⇒ `self._store.save(...)` ⇒ فقط در **خواندن‌ها** (`_get_me`, `_read_rpc`) خودکار است | `save()` ذخیره‌ساز ما ⇒ `session_updated`. چون `send_message` token منقضی را تازه **نمی‌کند** (نتیجه را مبهم اعلام می‌کند)، اگر اتصال بیش از ۳۰ ثانیه بی‌کار بوده، پیش از ارسال یک `get_me` می‌زنیم |
| `_finish_login` | `self._store.save(AccountSession(...))` | ابزار ورود با همین ذخیره‌ساز درون‌حافظه‌ای کار می‌کند (بدون keyring) |
| checkpoint | `AccountUpdates` ذخیره‌ساز سفارشی می‌پذیرد؛ `initialize()` با `getState` baseline می‌گیرد | **درون‌حافظه‌ای**: بعد از restart/اتصال مجدد از «اکنون» شروع می‌شود |
| خطاها | `AccountRPCError(code, rpc_type)` با `retry_after`؛ `SessionRevokedError` زیرکلاس `AuthenticationError` است | ترتیب طبقه‌بندی: session پیش از authentication (تست‌شده) |

**تصمیم‌های طراحی**
- **قرارداد جدید `Connection.set_listening(on)`**: Hub آن را وقتی اولین listener اضافه یا آخرین حذف شود صدا می‌زند؛ اتصال‌های فقط‌ارسال هرگز poll نمی‌کنند. (برای Telegram/mock بی‌اثر است.)
- **session:** `eitaa1:` + base64url(JSON). `endpoint` فقط `https://*.eitaa.ir|*.eitaa.com` (وگرنه token به هر آدرس دلخواهی می‌رفت).
- **ارسال با شماره:** unsupported (کتابخانه شماره را resolve نمی‌کند). پاسخ فقط با `chat_id` رویداد دریافتی (`user:123`) یا `@username`.
- **کانال/ابرگروه:** پیش‌فرض دریافت نمی‌شود؛ `GATEWAY_EITAA_WATCH_DIALOGS=1` (Not Verified).

**تنظیمات:** `GATEWAY_ADAPTER_MODULES=gateway.adapters.eitaa`، `GATEWAY_EITAA_POLL_INTERVAL` (۱ تا ۳۶۰۰ ثانیه، پیش‌فرض ۵)، و در ساخت ایمیج `WITH_EITAA=1` (وابستگی‌های سنگین مثل PyAV فقط وقتی لازم است نصب می‌شوند).

**وضعیت قابلیت‌ها (Eitaa)**

| قابلیت | Implemented | Tested with Fake | Tested Live |
|---|---|---|---|
| send text / reply / to_chat_id | ✔ | ✔ | ✘ |
| send image / file / video / voice | ✔ | ✔ (بایت‌ها و نام‌ها) | ✘ |
| receive / edited / deleted (polling) | ✔ | ✔ | ✘ |
| نگاشت خطا، چرخش token، قطع اتصال، session باطل | ✔ | ✔ | ✘ |
| send to phone / send location | — | **Unsupported** (کتابخانه ندارد) | — |
| `FncEitaaBackend` (تنها کد تماس با کتابخانه) | ✔ | آرگومان‌ها با stub | ✘ |

**Not Verified (مهم):** خودِ fnceitaa روی ایتای واقعی؛ از جمله اینکه جایگزینی `client._store` همه‌جا کار می‌کند (فقط `__init__`/`connect`/`_finish_login`/`_refresh_token` خوانده شد)، `get_dialogs` کش peerها را پر می‌کند، PyAV روی `bytes` متادیتای ویدیو را می‌خواند، `AccountMessage.peer` در پاسخ ارسال رسانه پر است، و اینکه ایتا حساب‌های متصل با این کتابخانه را محدود نکند. **ریسک مسدود شدن حساب واقعی است** (کتابخانه با شناسهٔ برنامهٔ وب ایتا خودش را معرفی می‌کند). فقط با حساب آزمایشی شروع کنید. چک‌لیست: [LIVE-TEST-EITAA.md](LIVE-TEST-EITAA.md).

---

# Bale: پژوهش اولیه (۲۰۲۶-۱۲-۱۰)

منبع: README خود پروژه (نسخهٔ ذخیره‌شده ۲۰۲۶-۱۰-۲۷). **هیچ‌چیز از کد خوانده نشد.**

**`balelink`** (`pedramkhademi619/balelink`): مجوز MIT، Python ≥ 3.9، **۶ کامیت، ۰ ستاره، یک نگه‌دارنده**، نسخهٔ Alpha ۰.۱.۰. Bale API رسمی برای حساب شخصی ندارد؛ این کتابخانه پروتکل داخلی آن را از طریق aiobale می‌زند و خودش هشدار می‌دهد حساب ممکن است محدود یا مسدود شود.

| موضوع | یافته (از README) | اثر |
|---|---|---|
| قابلیت‌ها | متن، عکس، صدا، ویدیو، فایل، **موقعیت مکانی**، reply، edit، delete؛ دریافت جدید/ویرایش/حذف؛ **ارسال با شماره‌ی تلفن** | احتمالاً بیشتر قابلیت‌ها ممکن است (برخلاف ایتا) |
| معماری | `BaleClient` با یک پروتکل `Transport` کار می‌کند؛ **فقط `balelink/_aiobale.py` کتابخانه‌ی aiobale را import می‌کند**؛ `FakeTransport` برای تست؛ «کدهای خطای پایدار» | نقطهٔ تماس کوچک؛ هم‌جهت با معماری adapter ما |
| session | فایل `~/.balelink/<name>.bale`؛ README: «آن فایل همان حساب است» | **باز هم فایل**؛ تزریق درون‌حافظه‌ای هنوز بررسی نشده |
| دریافت | handlerهای فیلتری، `async for`، رویداد new/edited/deleted؛ پیام‌های خودِ حساب پیش‌فرض تحویل داده نمی‌شوند (`deliver_own=False`) | به‌نظر push (نه polling) |
| ارسال | متن بیش از ۴۰۰۰ نویسه **خودکار تکه‌تکه** می‌شود؛ بین ارسال‌ها فاصلهٔ `min_send_interval` | تکه‌شدن با «یک ارسال = یک message_id» نمی‌خواند ⇒ باید رد شود یا محدود شود |
| جستجوی شماره | Bale جستجوی شماره را throttle می‌کند؛ کتابخانه شماره‌های resolve‌شده را به خاطر می‌سپارد | `RATE_LIMITED` محتمل |
| محدودیت‌ها | فقط چت خصوصی و گروه (نه کانال)؛ متن قالب‌دار، دکمه و نظرسنجی ندارد | |
| تست زنده (توسط نگه‌دارنده، یک حساب) | کار می‌کند: ورود با کد و اتصال مجدد، متن/عکس/صدا/موقعیت (ارسال و دریافت)، دانلود فایل، تاریخچه. **امتحان‌نشده:** گروه، مخاطبین، فوروارد/پین، **رویداد edit/delete**، gateway | رویداد edit/delete ⇒ `unverified` |

## ⚠ زنجیرهٔ تأمین: هویت `aiobale` (نتیجهٔ جست‌وجوی دوم، ۲۰۲۶-۱۲-۱۰)
| بسته | شواهد | ارزیابی |
|---|---|---|
| **`aiobale-py`** (import: `aiobale`) | مخزن `aminmadaniofficial/aiobale`؛ نسخه‌های ۰.۳.۵ تا ۰.۳.۱۰ با **attestation امضاشده توسط GitHub Actions** (۰.۳.۱۰: ۲۰۲۶-۱۰-۱۱)؛ WebSocket + Protocol Buffers | کتابخانهٔ نگه‌داری‌شده و به‌احتمال زیاد **درست** |
| `aiobale` (۰.۱.x در PyPI) | نام قدیمی؛ `bale-cli` آن را «placeholder نامرتبط» می‌خواند | **استفاده نشود** |
| **`balelink` ۰.۱.۰** | wheel با **PyPI publish attestation** از `github.com/pedramkhademi619/balelink` (GitHub Actions) | مبدأ خودِ balelink تأیید شد |

**هنوز نامعلوم:** `pyproject.toml` خودِ balelink به کدام نام وابسته است. اگر `aiobale` (نه `aiobale-py`) باشد، pip بستهٔ اشتباه را نصب می‌کند. تا آن را نخوانده‌ایم **`pip install balelink` ممنوع است**. نصب امن: `balelink==0.1.0` با `--no-deps` + `aiobale-py` با نسخهٔ دقیق (و در حد امکان hash).

## قدم بعدی
خواندن سورس (GitHub برای خواندن خودکار از سمت من بسته است؛ با پروب روی سرور شما) با `tools/eitaa_probe.py` (ابزار عمومی است؛ نام تاریخی دارد): ۱) `pyproject.toml` (وابستگی دقیق)، ۲) `balelink/_aiobale.py`، ۳) محل و قالب ذخیرهٔ session و آیا مسیر/ذخیره‌ساز سفارشی می‌پذیرد، ۴) امضای `send_*`، رویدادها و خطاها.

---

# ساخت session از طریق API (v0.5.0)

| پیام‌رسان | `login_code` / `login_password` | وضعیت |
|---|---|---|
| Telegram | `send_code_request` + `sign_in` (Telethon) | Implemented · Tested with Fake · **Not Verified live** |
| Eitaa | `request_code` + `sign_in` + `sign_in_password` (fnceitaa، session درون‌حافظه‌ای) | Implemented · Tested with Fake · **Not Verified live** |
| Bale | پیاده‌سازی نشده | Not Implemented |

نکات: خطای رمز دومرحله‌ای تلگرام (`SessionPasswordNeededError`) از خانوادهٔ ۴۰۱ است و نباید به‌عنوان «session نامعتبر» خوانده شود (تست‌شده). در ایتا کتابخانه عمداً درخواست کد را هرگز تکرار نمی‌کند؛ سرویس هم برای یک شماره فقط یک ورود باز می‌دهد. `tools/make_telegram_session.py` و `tools/make_eitaa_session.py` دیگر لازم نیستند.
