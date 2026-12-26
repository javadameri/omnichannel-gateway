# API

همهٔ مسیرها (به‌جز `/healthz`) کلید API می‌خواهند: هدر `X-API-Key: <key>` یا `Authorization: Bearer <key>`.
بدنه‌ها JSON UTF-8 هستند. پاسخ‌های خطا همیشه این شکل را دارند:
`{"success": false, "status": "failed"|"unknown", "error": {"code", "message", "retry_after"?}}`

```bash
export GW=http://127.0.0.1:8080
export KEY=gw_...
```

نمونه‌های پاسخ زیر خروجی واقعی همین کد با adapter ساختگی (`mock`) هستند.

## GET /healthz (بدون احراز هویت)
```bash
curl -s $GW/healthz
```

## GET /v1/platforms
قابلیت‌های هر پیام‌رسان: `supported` / `unsupported` / `unverified`.
```bash
curl -s -H "X-API-Key: $KEY" $GW/v1/platforms
```

## POST /v1/messages: ارسال
فیلدها: `platform`، `session`، یکی از `to` (شماره) یا `chat_id`، `type` (`text` پیش‌فرض، `image`, `file`, `video`, `voice`, `location`)، `text` (متن یا کپشن)، `media` (`{"base64"|"url"(https), "filename", "mime"}`)، `location` (`{"latitude","longitude"}`)، `reply_to`، `idempotency_key` (اختیاری، ۱ تا ۱۲۸ نویسه).
شمارهٔ `to` به E.164 نرمال می‌شود (`09352222222` → `+989352222222`).

```bash
curl -s -X POST $GW/v1/messages -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{
  "platform": "mock",
  "session": "mock:+989121111111:tok1",
  "to": "09352222222",
  "type": "text",
  "text": "سلام، سفارش شما ثبت شد.",
  "idempotency_key": "order-1001"
}'
```
**200** (`sent`):
```json
{"success": true, "status": "sent", "platform": "mock", "recipient": "+989352222222",
 "message_id": "1000", "chat_id": "chat-+989352222222", "attempts": 1}
```
اگر پیام‌رسان credential را عوض کرده باشد، فیلد `"session_updated": "..."` هم می‌آید؛ ذخیره‌اش کنید.

**422** session نامعتبر:
```json
{"success": false, "status": "failed", "platform": "mock", "recipient": "+989352222222", "attempts": 1,
 "error": {"code": "SESSION_INVALID", "message": "session is not valid"}}
```
**404** گیرنده نیست: `RECIPIENT_NOT_FOUND` · **501** `UNSUPPORTED` (مثلاً `send_location` که پلتفرم ندارد) · **429** `RATE_LIMITED` با `retry_after`.

**504** مبهم:
```json
{"success": false, "status": "unknown", "platform": "mock", "recipient": "+989352222222", "attempts": 1,
 "error": {"code": "OUTCOME_UNKNOWN", "message": "no acknowledgement from the messenger before the deadline"}}
```

## GET /v1/messages/{idempotency_key}
نتیجهٔ ثبت‌شدهٔ یک ارسال (۷ روز نگهداری می‌شود). بعد از restart در میانهٔ ارسال، نتیجه `unknown` است.
```bash
curl -s -H "X-API-Key: $KEY" $GW/v1/messages/order-1001
```

## ساخت session: ورود

سرویس session نگه نمی‌دارد؛ این Endpointها فقط ورود را انجام می‌دهند و session را **یک‌بار تحویل می‌دهند**. پاسخ `verify` یک credential با کنترل کامل حساب است: فقط روی HTTPS، و در لاگ‌های خودتان ثبت نشود (`Cache-Control: no-store` می‌گیرد). نمونه‌ها خروجی واقعی همین کد با adapter ساختگی‌اند (`mock`: کد `12345`، شمارهٔ `09120000000` رمز دومرحله‌ای `pw` دارد).

### POST /v1/sessions/login: درخواست کد
```bash
curl -s -X POST $GW/v1/sessions/login -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"platform": "telegram", "phone": "09121111111"}'
```
شماره به E.164 نرمال می‌شود. پاسخ **200**:
```json
{"success": true, "login_id": "xwvfdLzxt2_U6qO4OC5PVXTXuwWWZpU2", "platform": "mock", "phone": "+989121111111",
 "state": "awaiting_code", "hint": {"delivery": "mock", "length": 5}, "expires_in": 300}
```
`hint` می‌گوید کد چطور می‌رسد (`app`، `sms`، ...؛ بسته به پیام‌رسان). برای یک شمارهٔ دارای ورود باز: **409** `LOGIN_IN_PROGRESS` با همان `login_id` (کد دوم **نمی‌فرستد**):
```json
{"success": false, "status": "failed", "login_id": "xwvf...", "state": "awaiting_code", "expires_in": 300,
 "error": {"code": "LOGIN_IN_PROGRESS", "message": "a login for this number is already pending; verify or cancel it"}}
```
خطاها: `INVALID_REQUEST` (شماره نامعتبر)، `RATE_LIMITED` (+ `retry_after`؛ پیام‌رسان یا سقف ۲۰ ورود هم‌زمان)، `UNSUPPORTED` (پیام‌رسان ساخت session ندارد)، `TRANSIENT`، `UPSTREAM_REJECTED` (مثلاً شمارهٔ مسدود).

### POST /v1/sessions/login/{login_id}/verify: تأیید کد
```bash
curl -s -X POST $GW/v1/sessions/login/$LOGIN_ID/verify -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"code": "12345"}'
```
**200**: session را بگیرید و ذخیره کنید:
```json
{"success": true, "status": "ok", "platform": "mock", "session": "mock:+989121111111:tok-login",
 "account": {"user_id": "u-+989121111111", "phone": "+989121111111"}}
```
**کد اشتباه (422، ورود باز می‌ماند)**:
```json
{"success": false, "status": "failed", "login_id": "xwvf...", "state": "awaiting_code", "attempts_left": 4, "expires_in": 300,
 "error": {"code": "LOGIN_CODE_INVALID", "message": "wrong code"}}
```
**حساب رمز دومرحله‌ای دارد (422)**: دوباره `verify` بزنید، این بار فقط با `password` (کد دیگر لازم نیست؛ یا از اول `code` و `password` را با هم بفرستید):
```json
{"success": false, "status": "failed", "login_id": "2abW...", "state": "awaiting_password", "attempts_left": 5, "expires_in": 300,
 "error": {"code": "PASSWORD_REQUIRED", "message": "two-step password required"}}
```
```bash
curl -s -X POST $GW/v1/sessions/login/$LOGIN_ID/verify -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{"password": "..."}'
```
بقیهٔ خطاها: `PASSWORD_INVALID` (422، باز می‌ماند)، `LOGIN_EXPIRED` (**410**: شناسه ناشناخته/منقضی/تمام‌شده یا کد منقضی شده؛ از اول شروع کنید)، `RATE_LIMITED`، `TRANSIENT` (ورود باز می‌ماند). پس از ۵ تلاش اشتباه یا هر خطای قطعی، ورود نابود می‌شود (`"state": "ended"`).

### DELETE /v1/sessions/login/{login_id}: لغو
```bash
curl -s -X DELETE $GW/v1/sessions/login/$LOGIN_ID -H "X-API-Key: $KEY"     # {"success": true, "cancelled": true}
```

## PUT /v1/listeners/{ref}: شروع دریافت
```bash
curl -s -X PUT $GW/v1/listeners/shop-bale -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"platform": "mock", "session": "mock:+989121111111:tok1"}'
```
```json
{"success": true, "ref": "shop-bale", "platform": "mock", "status": "connected",
 "account": {"user_id": "u-+989121111111", "phone": "+989121111111"}}
```
session نامعتبر فوراً `422 SESSION_INVALID` می‌دهد و چیزی ثبت نمی‌شود. اگر شبکه موقتاً در دسترس نباشد، `status: "connecting"` برمی‌گردد و سرویس در پس‌زمینه تلاش می‌کند. بدون `GATEWAY_WEBHOOK_URL` پاسخ `409 WEBHOOK_NOT_CONFIGURED` است. ثبت دوباره با همان `ref` جایگزین می‌شود. `ref` فقط `[A-Za-z0-9_.:-]` تا ۶۴ نویسه.

## GET /v1/listeners · DELETE /v1/listeners/{ref}
```bash
curl -s -H "X-API-Key: $KEY" $GW/v1/listeners
curl -s -X DELETE -H "X-API-Key: $KEY" $GW/v1/listeners/shop-bale
```
session هرگز در پاسخ نمی‌آید.

## GET /v1/webhook/deliveries · POST /v1/webhook/replay
```bash
curl -s -H "X-API-Key: $KEY" "$GW/v1/webhook/deliveries?status=failed&limit=50"
curl -s -X POST -H "X-API-Key: $KEY" $GW/v1/webhook/replay      # failed -> دوباره در صف
```
`status`: `pending` | `sending` | `delivered` | `failed`.

## رویدادهای Webhook

هدرها: `X-Gateway-Event`، `X-Gateway-Event-Id` (برای حذف تکراری)، `X-Gateway-Delivery-Id`، `X-Gateway-Timestamp`، `X-Gateway-Signature`.
امضا: `"sha256=" + hex(HMAC_SHA256(secret, timestamp + "." + rawBody))`. گیرنده باید امضا و تازگی timestamp (مثلاً ±۵ دقیقه) را بررسی کند و `2xx` برگرداند. `408/425/429/5xx` و خطای شبکه دوباره تلاش می‌شوند؛ سایر کدها شکست قطعی‌اند.

`message.received` (و `message.updated` با همین شکل؛ `message.deleted` بدون متن):
```json
{"event": "message.received", "event_id": "6f4b63092a4341a7a064e161c980289e", "ref": "shop-bale",
 "platform": "mock", "account": {"user_id": "u-+989121111111", "phone": "+989121111111"},
 "sender": {"phone": "+989352222222", "user_id": "12345", "name": "Customer"},
 "chat": {"id": "12345", "type": "private"},
 "message": {"id": "98765", "type": "text", "text": "سلام، وضعیت سفارش من چیست؟", "timestamp": "2026-12-07T07:40:00Z"}}
```
`listener.status`: `{"event","event_id","ref","platform","status":"connected|disconnected|session_invalid","detail","timestamp"}`. فقط برای *تغییر* وضعیت می‌آید؛ وضعیت اولیه در پاسخ `PUT` است.
`session.updated`: `{"event","event_id","ref","platform","session","timestamp"}`. `service.started`: `{"event","event_id","boot_id","timestamp"}`.
