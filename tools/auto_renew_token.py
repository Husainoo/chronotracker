"""تجديد تلقائي لتوكن المزادات لمّا يقرب انتهاؤه — يُستدعى من التحديث اليومي.

- لا يفعل شيئاً إلا إذا بقي أقل من THRESHOLD_DAYS على الانتهاء (افتراضي 12 يوم)،
  فالتجديد يحدث عملياً مرة كل ~3 شهور.
- يقرأ الإيميل وكلمة السر من ملف الأسرار المقفول (bot_data/capture/ct_login.secret،
  chmod 600، خارج git). لو الملف غير موجود، لا يجدّد (يبقى التنبيه الاستباقي شغّالاً).
- بعد التجديد الناجح يُعاد تشغيل البوت المحلي ليقرأ أي شيء يعتمد على التوكن.
- صامت وآمن: أي خطأ لا يكسر التحديث اليومي.
"""
import base64
import json
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
sys.path.insert(0, REPO)

TOKEN_FILE = os.path.join(REPO, "token.txt")
SECRET_FILE = os.path.join(REPO, "bot_data", "capture", "ct_login.secret")
THRESHOLD_DAYS = float(os.environ.get("CT_RENEW_THRESHOLD_DAYS", "12"))


def _days_left():
    try:
        t = open(TOKEN_FILE, encoding="utf-8").read().strip()
        p = t.split(".")[1]
        exp = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("exp")
        return (exp - time.time()) / 86400.0 if exp else None
    except Exception:
        return None


def _telegram(text):
    try:
        import token_alert
        token_alert._send(text)
    except Exception:
        pass


def main():
    left = _days_left()
    if left is None:
        print("auto-renew: تعذّرت قراءة انتهاء التوكن — تخطّي")
        return
    if left > THRESHOLD_DAYS:
        print(f"auto-renew: التوكن سليم ({left:.0f} يوم متبقٍّ) — لا تجديد")
        return
    if not os.path.exists(SECRET_FILE):
        print("auto-renew: لا ملف أسرار — التجديد التلقائي غير مُفعّل")
        return
    try:
        lines = open(SECRET_FILE, encoding="utf-8").read().splitlines()
        email, password = lines[0].strip(), lines[1]
    except Exception:
        print("auto-renew: ملف الأسرار غير صالح")
        return

    print(f"auto-renew: بقي {left:.0f} يوم — يجري التجديد التلقائي")
    try:
        import renew_token_login
    except Exception as e:  # noqa: BLE001
        print("auto-renew: تعذّر تحميل أداة التجديد:", type(e).__name__)
        return
    try:
        renew_token_login.main(email, password)   # يكتب token.txt ويرسل رسالة النجاح
    except SystemExit as e:
        if e.code not in (0, None):
            print("auto-renew: فشل التجديد (رمز %s)" % e.code)
            _telegram("⚠️ ChronoTracker: فشل التجديد التلقائي للتوكن. جدّده يدوياً (tools/renew_token_login.py).")
            return
    except Exception as e:  # noqa: BLE001
        print("auto-renew: خطأ:", type(e).__name__)
        _telegram("⚠️ ChronoTracker: خطأ في التجديد التلقائي للتوكن. جدّده يدوياً.")
        return

    new_left = _days_left()
    print("auto-renew: تم. المتبقّي الآن:", f"{new_left:.0f} يوم" if new_left else "غير معروف")
    # أعد تشغيل البوت المحلي ليقرأ التوكن الجديد (لا شيء يحدث لو غير محمّل)
    os.system('launchctl kickstart -k "gui/$(id -u)/com.husain.chronotracker.bot" >/dev/null 2>&1')


if __name__ == "__main__":
    main()
