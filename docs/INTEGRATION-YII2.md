# اتصال Yii2

> کد PHP زیر روی این سیستم اجرا نشد (PHP نصب نیست) و **Not Verified** است. الگوریتم امضا با یک گیرندهٔ مستقل در تست‌های پایتون راستی‌آزمایی شده؛ خود PHP را روی سرور خودتان امتحان کنید.

## ارسال

```php
function gatewaySend(string $platform, string $session, string $to, string $text, string $idem): array
{
    $ch = curl_init('https://gateway.example.com/v1/messages');
    curl_setopt_array($ch, [
        CURLOPT_POST => true,
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_TIMEOUT => 40, // بیشتر از GATEWAY_SEND_TIMEOUT
        CURLOPT_HTTPHEADER => ['Content-Type: application/json', 'X-API-Key: ' . getenv('GATEWAY_KEY')],
        CURLOPT_POSTFIELDS => json_encode([
            'platform' => $platform, 'session' => $session, 'to' => $to,
            'type' => 'text', 'text' => $text, 'idempotency_key' => $idem,
        ], JSON_UNESCAPED_UNICODE),
    ]);
    $body = curl_exec($ch);
    $http = curl_getinfo($ch, CURLINFO_HTTP_CODE);
    curl_close($ch);
    $r = json_decode((string)$body, true) ?? ['status' => 'unknown'];
    if (!empty($r['session_updated'])) { /* session جدید را ذخیره کنید */ }
    return $r + ['http' => $http];
}
```
منطق مصرف نتیجه: `status === 'sent'` موفق؛ `failed` ناموفق (اگر `SESSION_INVALID` بود session را بازسازی کنید)؛ `unknown` یا خطای شبکه/timeout در curl را **مبهم** بدانید و با **همان `idempotency_key`** دوباره بپرسید (`GET /v1/messages/{key}`) به‌جای ارسال مجدد.

## دریافت (Webhook)

```php
public function actionIncoming()
{
    $secret = getenv('GATEWAY_WEBHOOK_SECRET');
    $body = Yii::$app->request->getRawBody();            // بدنهٔ خام، نه JSON دوباره‌سازی‌شده
    $ts   = (int)($_SERVER['HTTP_X_GATEWAY_TIMESTAMP'] ?? 0);
    $sig  = $_SERVER['HTTP_X_GATEWAY_SIGNATURE'] ?? '';
    $expected = 'sha256=' . hash_hmac('sha256', $ts . '.' . $body, $secret);
    if (!hash_equals($expected, $sig) || abs(time() - $ts) > 300) {
        throw new \yii\web\UnauthorizedHttpException();
    }
    $event = json_decode($body, true);
    // at-least-once: با event_id تکراری‌ها را نادیده بگیرید (جدول یا کش با unique)
    // رویداد 'service.started' => همهٔ listenerها را دوباره PUT کنید
    // رویداد 'session.updated' => session جدید را ذخیره کنید
    return $this->asJson(['ok' => true]);                 // هر 2xx
}
```

## گرفتن session

> این کد PHP اجرا نشده (PHP نصب نیست) و **Not Verified** است؛ شکل درخواست/پاسخ با تست‌های پایتون راستی‌آزمایی شده.

```php
function gatewayPost(string $path, array $body): array
{
    $ch = curl_init('https://gateway.example.com' . $path);
    curl_setopt_array($ch, [
        CURLOPT_POST => true, CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 40,
        CURLOPT_HTTPHEADER => ['Content-Type: application/json', 'X-API-Key: ' . getenv('GATEWAY_KEY')],
        CURLOPT_POSTFIELDS => json_encode($body, JSON_UNESCAPED_UNICODE),
    ]);
    $raw = curl_exec($ch);
    $http = curl_getinfo($ch, CURLINFO_HTTP_CODE);
    curl_close($ch);
    return (json_decode((string)$raw, true) ?? ['success' => false]) + ['http' => $http];
}

// 1) درخواست کد
$r = gatewayPost('/v1/sessions/login', ['platform' => 'telegram', 'phone' => '09121111111']);
//    409 LOGIN_IN_PROGRESS یعنی ورود باز است: همان $r['login_id'] را ادامه دهید

// 2) کاربر کد را وارد کرد
$r = gatewayPost("/v1/sessions/login/{$loginId}/verify", ['code' => $code]);
if (($r['error']['code'] ?? '') === 'PASSWORD_REQUIRED') {
    $r = gatewayPost("/v1/sessions/login/{$loginId}/verify", ['password' => $password]);
}
if ($r['success'] ?? false) {
    // $r['session'] را رمزنگاری‌شده در پایگاه‌دادهٔ خودتان ذخیره کنید؛ سرویس دیگر آن را ندارد
}
```
