# Omnichannel Messaging Gateway

یک سرویس کوچک که هیچ session ذخیره نمی‌کند، با **چهار وظیفه** و هیچ کار اضافه:

1. **دریافت** پیام مشتری، ذخیره در Inbox و در صورت تنظیم **انتقال به Webhook**.
2. **ارسال** پیام به یک پیام‌رسان و شمارهٔ مشخص، با sessionی که درخواست‌دهنده می‌دهد.
3. **تضمین نتیجهٔ قطعی**: هر ارسال یا `sent` است، یا `failed` با دلیل، یا `unknown` (حالت مبهم). هیچ پیامی بی‌صدا گم نمی‌شود.
4. **ساخت session**: درخواست‌دهنده می‌گوید «برای این شماره session بگیر»؛ سرویس ورود را انجام می‌دهد و session را **تحویل می‌دهد**.

**مدیریت session کاملاً با درخواست‌دهنده است.** سرویس هیچ session را ذخیره نمی‌کند: بعد از تحویل، چیزی نزد سرویس نمی‌ماند، و درخواست‌دهنده با هر درخواست همان session را برمی‌گرداند. فقط خودِ ورودِ نیمه‌کاره چند دقیقه در حافظه می‌ماند (و با restart از بین می‌رود).

> **وضعیت فعلی (v0.5.0):** هسته، لایهٔ HTTP، Webhook و Docker تست شده‌اند. adapter **Telegram** با Telethon جعلی تست شده و **مالک حساب تست زنده را انجام داد و گزارش کرد که همه‌چیز کار می‌کند** (خروجی دیده نشده؛ فقط «حذف پیام» عمداً unverified). **ایتا (غیررسمی، پرریسک):** adapter نوشته و با Eitaa جعلی تست شده؛ **هرگز روی ایتای واقعی اجرا نشده**. ارسال به شماره و موقعیت مکانی ندارد، دریافت polling است. با حساب آزمایشی و [docs/LIVE-TEST-EITAA.md](docs/LIVE-TEST-EITAA.md) شروع کنید. بقیهٔ پیام‌رسان‌ها هنوز نیستند.

## تضمین تحویل (دقیقاً چه چیزی تضمین می‌شود)

| `status` | معنی | کد HTTP | اقدام درخواست‌دهنده |
|---|---|---|---|
| `sent` | سرورِ پیام‌رسان پیام را پذیرفت (`message_id` دارد) | 200 | هیچ |
| `failed` | **قطعاً ارسال نشد**؛ `error.code` دلیل است | 4xx/5xx | رفع علت یا تلاش دوباره |
| `unknown` | روی شبکه رفت ولی تأییدی نیامد (`OUTCOME_UNKNOWN`) | 504 | **بدون بررسی دوباره‌ارسال نکنید** |

- `sent` یعنی «پیام‌رسان پذیرفت»، نه «مشتری خواند». رسید خوانده‌شدن به پلتفرم بستگی دارد و تضمین نمی‌شود.
- سرویس فقط خطاهایی را دوباره تلاش می‌کند که مطمئن است چیزی ارسال نشده (`TRANSIENT`، حداکثر ۳ بار داخل مهلت). حالت مبهم هرگز خودکار تکرار نمی‌شود، چون ممکن است پیام دو بار برسد.
- با `idempotency_key` می‌توانید همان درخواست را بدون خطر دوباره بفرستید: نتیجهٔ ثبت‌شده برمی‌گردد و پیام دوباره ارسال نمی‌شود. نتیجه با `GET /v1/messages/{key}` قابل پیگیری است.

## گیرنده به‌صورت JSON مخاطب

به‌جای `to` یا `chat_id` می‌توانید همه‌ی اطلاعات مخاطب را در `recipient` بفرستید:

```json
{"platform": "telegram", "session": "...", "text": "سلام",
 "recipient": {"name": "علی", "phone": "09120000000",
               "telegram": {"user_id": 123456, "username": "ali"},
               "eitaa": {"username": "ali_e"}}}
```

- ترتیب امتحان: `chat_id` ← `user_id` ← `username` ← `phone`. شناسه‌ای که پیام‌رسان پشتیبانی نمی‌کند (شماره در ایتا) کنار گذاشته می‌شود.
- فقط بعد از `RECIPIENT_NOT_FOUND` شناسه‌ی بعدی امتحان می‌شود. حالت `unknown` هرگز تکرار نمی‌شود.
- `user_id`، `username` و `chat_id` باید زیر نام پیام‌رسان باشند؛ همان مقدار در پیام‌رسان دیگر ممکن است متعلق به فرد دیگری باشد. نام کاربریِ قدیمی هم ممکن است به فرد دیگری رسیده باشد؛ داده‌ها را به‌روز نگه دارید.
- پاسخ شامل `recipient_type` (شناسه‌ی استفاده‌شده) و `tried` است.

## صندوق پیام (Inbox)

پیام‌های دریافتیِ هر listener ذخیره می‌شوند و Webhook اختیاری است:

`GET /v1/listeners/{ref}/messages?after=0&limit=100`

- پاسخ: `messages` (هر کدام با `seq`)، `next_after` و `has_more`. درخواست بعدی را با `after=next_after` بفرستید.
- ویرایش و حذف پیام هم به‌صورت رویداد جدا ثبت می‌شوند.
- اگر پاسخ `session_updated` داشت، session جدید را ذخیره کنید.
- مدت نگهداری: `GATEWAY_INBOX_RETENTION_DAYS` (پیش‌فرض ۳۰ روز؛ صفر = بدون ذخیره).
- `ref` را برای حساب دیگری دوباره استفاده نکنید، چون پیام‌های قبلی زیر همان `ref` می‌مانند.
- بدون Webhook، بعد از restart (تغییر `boot_id` در `/healthz`) listenerها را دوباره ثبت کنید. پیام‌های زمان خاموشی بازیابی نمی‌شوند.

## کدهای خطا

`SESSION_INVALID` (session نامعتبر/منقضی/باطل)، `RECIPIENT_NOT_FOUND`، `RATE_LIMITED` (با `retry_after`)، `UNSUPPORTED` (پیام‌رسان آن قابلیت را ندارد)، `UPSTREAM_REJECTED`، `TRANSIENT`، `OUTCOME_UNKNOWN`، `INVALID_REQUEST`، `UNAUTHORIZED`، `NOT_FOUND`، `DUPLICATE`، `WEBHOOK_NOT_CONFIGURED`، `INTERNAL`.

## Session

**گرفتن session** (مثال کامل در [docs/API.md](docs/API.md)):
1. `POST /v1/sessions/login` با `platform` و `phone` ⇒ پیام‌رسان یک کد یک‌بارمصرف می‌فرستد؛ پاسخ `login_id` دارد.
2. `POST /v1/sessions/login/{login_id}/verify` با `code` (و در صورت نیاز `password` دومرحله‌ای) ⇒ پاسخ **`session`** را دارد. آن را ذخیره کنید.
3. ورود نیمه‌کاره ۵ دقیقه عمر دارد، حداکثر ۵ تلاش اشتباه، و برای هر شماره فقط یک ورود هم‌زمان. با `DELETE` لغو می‌شود. **برای یک شماره کد تازه نخواهید مگر لازم باشد**: پیام‌رسان‌ها درخواست مکرر کد را محدود می‌کنند (`RATE_LIMITED` با `retry_after`).

**استفاده از session**
- هر درخواست ارسال، `session` خودش را دارد. اگر معتبر نباشد: `422` با `SESSION_INVALID`.
- اتصال‌ها برای کارایی در حافظه نگه داشته می‌شوند (کلید: هش session) و بعد از ۵ دقیقه بیکاری بسته می‌شوند. session هرگز در دیسک یا دیتابیس نوشته نمی‌شود (با تست اسکن بایت‌های فایل دیتابیس بررسی شده) و عمداً لاگ هم نمی‌شود. متن خطای کتابخانه‌های واقعی پیام‌رسان‌ها هنوز بررسی نشده است (Not Verified)؛ جزئیات در [SECURITY.md](SECURITY.md).
- بعضی پیام‌رسان‌ها (مثل WhatsApp، ایتا) credential را حین کار عوض می‌کنند. در این حالت پاسخ ارسال فیلد `session_updated` و برای listenerها رویداد `session.updated` دارد. **سیستم شما باید session جدید را ذخیره کند.** این رویداد فقط در حافظه تلاش مجدد می‌شود (برای اینکه credential روی دیسک نرود).
- ابزارهای `tools/make_*_session.py` دیگر لازم نیستند (جایگزین مستقل برای وقتی که نمی‌خواهید از API استفاده کنید).

## دریافت پیام

برای دریافت، یک **listener** ثبت کنید: `PUT /v1/listeners/{ref}` با `platform` و `session`. `ref` برچسب شماست و در هر رویداد برمی‌گردد.

- Listenerها فقط در حافظه‌اند. بعد از restart سرویس رویداد `service.started` (با `boot_id`) به webhook می‌رود تا ثبت‌ها را دوباره انجام دهید. `GET /healthz` هم `boot_id` را دارد.
- اگر session حین کار باطل شود، رویداد `listener.status` با `session_invalid` می‌آید و سرویس بی‌نهایت تلاش نمی‌کند. قطع شبکه خودکار و با backoff ترمیم می‌شود.
- رویدادهای Webhook: `message.received`، `message.updated`، `message.deleted`، `listener.status`، `session.updated`، `service.started`.
- رویدادها اول در یک Outbox پایدار (SQLite) ذخیره می‌شوند، با HMAC-SHA256 امضا می‌شوند، تا ۱۲ بار با backoff تلاش می‌شوند و تکراری‌ها حذف می‌شوند (حتی بعد از reconnect یا restart). رویدادهای شکست‌خورده در `GET /v1/webhook/deliveries?status=failed` دیده می‌شوند و با `POST /v1/webhook/replay` دوباره صف می‌شوند.
- تحویل **at-least-once** است: گیرنده باید با `X-Gateway-Event-Id` تکراری‌ها را نادیده بگیرد.

## پیش‌نیاز

**Python ≥ 3.9** (روی 3.12 تست شده؛ روی نسخه‌های قدیمی‌تر پروژه با پیام روشن متوقف می‌شود). سرویس با Docker اجرا می‌شود و ایمیج Python 3.12 دارد، پس نیازی به نصب Python روی میزبان نیست.

## راه‌اندازی

```bash
cp .env.example .env
python -m gateway.cli gen-key        # کلید API و secret وبهوک تولید می‌کند؛ در .env بگذارید
# GATEWAY_WEBHOOK_URL و GATEWAY_ADAPTER_MODULES را تنظیم کنید
docker compose up -d --build
curl -s http://127.0.0.1:8080/healthz
```

سرویس فقط روی `127.0.0.1:8080` گوش می‌دهد؛ HTTPS را با reverse proxy (nginx/Caddy) جلوی آن بگذارید. **باید فقط یک پروسه (worker) اجرا شود**، چون اتصال‌ها در حافظه‌اند.

مستندات بیشتر: [docs/API.md](docs/API.md) (cURL همهٔ Endpointها) · [docs/INTEGRATION-YII2.md](docs/INTEGRATION-YII2.md) · [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (شامل ADRها) · [docs/ADAPTERS.md](docs/ADAPTERS.md) · [docs/LIVE-TEST-TELEGRAM.md](docs/LIVE-TEST-TELEGRAM.md) · [SECURITY.md](SECURITY.md)

## تست

```bash
python -m unittest discover -s tests -t .
```

۱۴۳ تست (فقط کتابخانهٔ استاندارد؛ برای Telegram از Telethonِ جعلی استفاده می‌شود). دربرگیرندهٔ تست Contract برای adapterها، تست سرتاسری با گیرندهٔ HTTP واقعی روی localhost، و بررسی اینکه session به دیسک نمی‌رسد.
