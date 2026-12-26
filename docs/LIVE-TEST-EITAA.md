# تست زنده Eitaa (فقط با تأیید مالک؛ **با حساب آزمایشی**)

> **جایگزین ساده‌تر (v0.5.0):** session را می‌توانید از خود سرویس بگیرید: `POST /v1/sessions/login` با `{"platform": "eitaa", "phone": "09..."}` و بعد `POST /v1/sessions/login/{login_id}/verify` با `{"code": "..."}` (docs/API.md). ابزار زیر دیگر لازم نیست. **این مسیر هم هنوز live-test نشده است.**

`fnceitaa` غیررسمی است و با شناسهٔ برنامهٔ وب ایتا خودش را معرفی می‌کند. ایتا می‌تواند حساب را محدود کند. حساب اصلی کسب‌وکار را برای اولین تست استفاده نکنید. نتیجهٔ این چک‌لیست تا اجرا نشود «Tested Live» ثبت نمی‌شود.

## پیش‌نیاز: Docker (Python 3.12) و میرور
کتابخانه Python ≥ 3.10 می‌خواهد و PyAV سنگین است. از ریشهٔ پروژه:

```bash
M=https://package-mirror.liara.ir/repository/pypi/simple
# 1) گرفتن session (شماره، کد، رمز دومرحله‌ای را در ترمینال بزنید؛ هیچ فایلی نوشته نمی‌شود)
docker run --rm -it -v "$PWD":/app:Z -w /app -e PYTHONPATH=/app python:3.12-slim sh -c \
  "pip install -q --default-timeout=60 -i $M -r requirements-eitaa.txt && python tools/make_eitaa_session.py"
```
خروجی `eitaa1:...` را مثل رمز عبور نگه دارید. اگر `github.com` از سرور شما باز نمی‌شود، نصب `requirements-eitaa.txt` شکست می‌خورد (میرور PyPI آن را پوشش نمی‌دهد).

## بخش A: زیرمجموعهٔ خودکار (فقط «self»)
```bash
export GATEWAY_LIVE_EITAA_SESSION='eitaa1:...'
docker run --rm -it -v "$PWD":/app:Z -w /app -e PYTHONPATH=/app -e GATEWAY_LIVE_EITAA_SESSION python:3.12-slim sh -c \
  "pip install -q --default-timeout=60 -i $M -r requirements-eitaa.txt && python -m unittest tests.live.test_eitaa_live -v"
```

## بخش B: از طریق خود سرویس (کامل‌تر)
1. `.env`: `GATEWAY_ADAPTER_MODULES=gateway.adapters.eitaa`، `GATEWAY_WEBHOOK_URL/SECRET`، `GATEWAY_EITAA_POLL_INTERVAL=5`، `WITH_EITAA=1`؛ سپس `docker compose up -d --build`.
2. `PUT /v1/listeners/eitaa-test` با `{"platform":"eitaa","session":"eitaa1:..."}` ⇒ `status: connected`.
3. از **حساب دوم** ایتا یک پیام متنی بفرستید ⇒ ظرف حدود یک تا دو برابر فاصلهٔ polling باید `message.received` برسد. `chat.id` را بردارید (مثلاً `user:123`).
4. پاسخ: `POST /v1/messages` با همان `chat_id` ⇒ `sent`؛ بعد با `reply_to` برابر `message.id` دریافتی.
5. ارسال تصویر، فایل، ویدیو، صوت (base64) به همان چت. **ثبت کنید** کدام‌ها واقعاً رسیدند و چه خطایی کدام داد (کلاس خطا/کد server را بدون session بفرستید).
6. از حساب دوم پیام را **ویرایش** کنید ⇒ `message.updated`؛ **حذف** کنید ⇒ `message.deleted` (`chat.id` ممکن است `null` باشد).
7. پیام با ارسال از خودِ حساب نباید به‌عنوان `received` برگردد (فیلتر outgoing).
8. `to` (شماره) بدهید ⇒ `501 UNSUPPORTED`؛ `type: location` ⇒ `501`.
9. session را عمداً خراب کنید (چند نویسهٔ توکن را عوض کنید) ⇒ `422 SESSION_INVALID`.
10. چرخش token: سرویس را چند ساعت (≥ عمر token) روشن بگذارید و با listener فعال یک پیام بفرستید؛ اگر `session_updated`/رویداد `session.updated` آمد، رشتهٔ جدید را ذخیره کنید و بررسی کنید با آن هم کار می‌کند.
11. restart سرویس ⇒ رویداد `service.started`؛ listener را دوباره ثبت کنید؛ **پیام‌های زمان خاموشی دریافت نمی‌شوند** (طراحی).

## ثبت نتیجه
| تاریخ | مورد | نتیجه | یادداشت |
|---|---|---|---|
| | | | |
