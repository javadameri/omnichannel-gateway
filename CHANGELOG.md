# Changelog

## Unreleased
- `recipient`: گیرنده به‌صورت JSON مخاطب با انتخاب خودکار شناسه.
- Inbox: ذخیره‌ی پیام‌های دریافتی و `GET /v1/listeners/{ref}/messages`؛ Webhook اختیاری شد. روی سرویس واقعی تست نشده.

## 0.5.0
- **ساخت session از طریق API:** `POST /v1/sessions/login`، `POST /v1/sessions/login/{id}/verify`، `DELETE /v1/sessions/login/{id}`. سرویس ورود را انجام می‌دهد و session را تحویل می‌دهد؛ هیچ‌چیز نگه نمی‌دارد. ورود نیمه‌کاره فقط در حافظه (TTL ۵ دقیقه، ۲۰ هم‌زمان، ۵ تلاش، یکی در هر شماره).
- قرارداد adapter: `login_start` / `login_verify` + قابلیت‌های `login_code` / `login_password`؛ تست Contract: session ورود باید همان باشد که `open()` می‌پذیرد.
- ورود برای Telegram و Eitaa (با Fake تست شده؛ live نشده).
- `gateway/memfs.py`: دایرکتوری فقط‌حافظه (tmpfs) برای کتابخانه‌هایی که session را فقط از فایل می‌خوانند (برای Bale).
- کدهای خطای جدید: `LOGIN_CODE_INVALID`، `PASSWORD_REQUIRED`، `PASSWORD_INVALID`، `LOGIN_EXPIRED`، `LOGIN_IN_PROGRESS`.
- ۲۹۸ تست: ۲۸۶ اجرایی + ۱۲ زنده (پیش‌فرض skip). ۲۶ جهش عمدی مؤثر روی منطق ورود همگی گرفته شدند (یک جهش بی‌اثر کنار گذاشته شد؛ یک مورد، قفل تأیید هم‌زمان، ابتدا به‌خاطر ضعف تست جا ماند و اصلاح شد).

## 0.4.2
- Bale: روشن شد نام درست بستهٔ زیرین `aiobale-py` است (attestation امضاشده)؛ `aiobale` قدیمی استفاده نشود. وابستگی دقیق balelink هنوز باید از pyproject خوانده شود.

## 0.4.1
- Bale: پژوهش اولیه و هشدار زنجیرهٔ تأمین (هویت `aiobale`) در ADAPTERS.md؛ adapter منتظر خواندن سورس.

## 0.4.0
- adapter **Eitaa** (`fnceitaa` v0.2.1 @ `fe5555b`، غیررسمی): ارسال متن/تصویر/فایل/ویدیو/صوت/reply با `chat_id` (`user:123`، `@username`)، دریافت new/edit/delete با polling، چرخش token به‌صورت `session_updated`. session درون‌حافظه‌ای (`eitaa1:`) با تزریق به `client._store`؛ ارسال به شماره و موقعیت مکانی unsupported.
- قرارداد `Connection.set_listening(on)`: polling فقط وقتی listener هست.
- نصب اختیاری با `WITH_EITAA=1` (pin روی commit کامل)؛ `tools/make_eitaa_session.py`؛ `docs/LIVE-TEST-EITAA.md`؛ تست زنده‌ی opt-in.
- ۲۴۰ تست: ۲۲۸ اجرایی + ۱۲ تست زنده (Telegram و Eitaa؛ پیش‌فرض skip). ۳۴ جهش عمدی روی Eitaa/hub همگی گرفته شدند (دو مورد اول ضعف تست بود و اصلاح شد). Not Verified: خود fnceitaa و ایتای واقعی.

## 0.3.6
- probe: بازهٔ خط‌ها (`path:1-63`).
- ایتا: نتایج probe دوم و طراحی کامل adapter در ADAPTERS.md؛ تزریق session ممکن است؛ منتظر probe سوم (kind رویدادها).

## 0.3.5
- `tools/eitaa_probe.py`: حالت `--show`/`--defs` برای چاپ متن توابع انتخابی (بدون اجرای کد هدف).
- ایتا: نتایج probe اول (`fnceitaa@fe5555b`) در ADAPTERS.md؛ adapter هنوز منتظر probe دوم.

## 0.3.4
- Telegram: نتیجهٔ تست زنده (گزارش مالک، ۲۰۲۶-۱۲-۰۸) ثبت شد؛ همهٔ قابلیت‌ها `supported` به‌جز `receive_deleted`.
- ایتا: پژوهش کتابخانه‌ها و `tools/eitaa_probe.py` (بدون adapter؛ دلیل در ADAPTERS.md).

## 0.3.3
- میرور پیش‌فرض در مستندات: Liara (`https://package-mirror.liara.ir/repository/pypi/simple`)؛ توسط کاربر روی سرور خودش کار کرد. Runflare جایگزین است.

## 0.3.2
- نصب از میرور PyPI: `ARG PIP_INDEX_URL` در Dockerfile/compose و دستورهای میرور در راهنمای تست زنده.
- `requirements-telegram.txt`: Telethon 1.46.0 با hash رسمی PyPI و `--require-hashes`.
- پروکسی به فرم dict (توصیهٔ مستندات Telethon) و وابستگی `python-socks[asyncio]` (نه PySocks).
- `pyaes`/`rsa` به‌عنوان وابستگی صریح.

## 0.3.1
- محافظ نسخهٔ Python (≥ 3.9) با پیام روشن در `gateway/__init__.py` و ابزار session. دلیل: اجرا روی Python 3.6 با `SyntaxError` مبهم شکست می‌خورد.
- راهنمای اجرای ابزار session و تست زنده با Docker.

## 0.3.0
- adapter Telegram (Telethon 1.46.0): ارسال متن/تصویر/فایل/ویدئو/صوت/موقعیت/reply، ارسال با شماره (import مخاطب) و `chat_id`/`@username`، دریافت new/edited/deleted، `FloodWait` به‌صورت `RATE_LIMITED` (بدون خوابیدن)، متن بدون Markdown، پروکسی SOCKS/HTTP، گزارش چرخش session.
- طبقه‌بندی خطای Telegram با فاز ارسال: خطای مبهم پس از ارسال = `OUTCOME_UNKNOWN`.
- `InboundEvent.chat_id` می‌تواند `null` باشد (حذف در چت خصوصی Telegram).
- `tools/make_telegram_session.py` (گرفتن session)، `docs/LIVE-TEST-TELEGRAM.md` و تست زنده‌ی opt-in (`tests/live`).
- ۱۴۸ تست (۶ زنده، پیش‌فرض skip). Not Verified: خودِ Telethon و Telegram واقعی؛ Tested Live = هیچ.

## 0.2.0
- بازطراحی بدون‌حالت: حذف حساب‌ها، ورود، Vault، صف DB، کلیدهای API در DB و مخاطبین. سه وظیفه: دریافت→Webhook، ارسال با session درخواست، نتیجهٔ قطعی.
- نتیجهٔ ارسال سه‌حالته (`sent/failed/unknown`) و idempotency پایدار.
- Hub اتصال‌های درون‌حافظه‌ای، listenerها، ترمیم قطع اتصال، `session.updated`.
- Outbox پایدار Webhook با HMAC، retry، dedup، replay.
- ASGI خام و `urllib`؛ تنها وابستگی زمان اجرا: uvicorn.
- Docker: یک سرویس، یک ایمیج.
- ۸۳ تست؛ ۲۰ جهش عمدی همگی توسط تست‌ها گرفته شدند.
- فقط adapter ساختگی؛ adapterهای واقعی در فازهای بعد.
