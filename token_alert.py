"""تنبيه تلقرام لمّا سيرفر المزادات يرفض التوكن (401/403) — حتى لا يتوقف التحديث اليومي بصمت.

يُستدعى من weekly_update_auctions.py و update_nonrolex_3m.py عند TokenExpired.
- يرسل عبر بوت تلقرام نفسه (إرسال فقط، بدون polling — لا يتعارض مع البوت الشغّال).
- الأسرار من bot.env (TELEGRAM_BOT_TOKEN, ALLOWED_USER_IDS).
- رسالة واحدة في اليوم كحد أقصى (التحديث يعمل مرتين يومياً بسكربتين).
- لا يرمي أي خطأ: فشل التنبيه لا يغيّر سلوك التحديث.
"""
import json
import os
import shlex
import sys
import urllib.request
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.path.join(BASE_DIR, "bot.env")
STATE_FILE = os.path.join(BASE_DIR, "bot_data", "token_alert_state.json")

MESSAGE = ("⚠️ ChronoTracker: سيرفر المزادات رفض التوكن، والتحديث اليومي واقف.\n"
           "جدّد التوكن من Proxyman وحطه في token.txt — التحديث يكمل بروحه من نفس المكان.")


def _load_env() -> dict:
    env = {}
    with open(ENV_FILE, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            parts = shlex.split(v)
            env[k.strip()] = parts[0] if parts else ""
    return env


def _send(text: str) -> bool:
    env = _load_env()
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    chat_ids = [x.strip() for x in env.get("ALLOWED_USER_IDS", "").split(",") if x.strip()]
    if not token or not chat_ids:
        return False
    ok = True
    for chat_id in chat_ids:
        body = json.dumps({"chat_id": int(chat_id), "text": text}).encode("utf-8")
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=15) as r:
            ok = bool(json.load(r).get("ok")) and ok
    return ok


def _token_exp():
    import base64
    try:
        t = open(os.path.join(BASE_DIR, "token.txt"), encoding="utf-8").read().strip()
        p = t.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("exp")
    except Exception:
        return None


def warn_if_token_near_expiry(days: int = 10) -> bool:
    """تنبيه استباقي لمّا يقرب انتهاء التوكن (مرة في اليوم). يُستدعى من التحديث اليومي.
    لا علاقة له بالرفض الفعلي — هذا تذكير مبكّر حتى يُجدَّد قبل أن يتعطّل شيء."""
    import time
    try:
        exp = _token_exp()
        if not exp:
            return False
        left = (exp - time.time()) / 86400.0
        if left > days:
            return False
        today = datetime.now().strftime("%Y-%m-%d")
        warn_state = os.path.join(BASE_DIR, "bot_data", "token_warn_state.json")
        try:
            with open(warn_state, encoding="utf-8") as f:
                st = json.load(f)
                if st.get("last") == today and st.get("exp") == exp:
                    return False
        except (OSError, ValueError):
            pass
        until = time.strftime("%Y-%m-%d", time.localtime(exp))
        d = max(0, int(left))
        msg = (f"⏳ ChronoTracker: توكن المزادات ينتهي خلال {d} يوم تقريباً (حتى {until}).\n"
               "لتجديده: شغّل tools/renew_token_login.py أو خلّني أجدّده. "
               "لو انتهى والسيرفر رفضه، بيوصلك تنبيه ثاني والتحديث يكمل أول ما يتجدد.")
        if not _send(msg):
            return False
        os.makedirs(os.path.dirname(warn_state), exist_ok=True)
        with open(warn_state, "w", encoding="utf-8") as f:
            json.dump({"last": today, "exp": exp}, f, ensure_ascii=False)
        return True
    except Exception:  # noqa: BLE001
        return False


def alert_token_rejected(source: str = "") -> bool:
    """يرسل التنبيه مرة واحدة في اليوم. يرجّع True لو أُرسل الآن."""
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                if json.load(f).get("last_alert") == today:
                    return False
        except (OSError, ValueError):
            pass
        if not _send(MESSAGE):
            return False
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"last_alert": today, "source": source}, f, ensure_ascii=False)
        return True
    except Exception:  # noqa: BLE001 - التنبيه لا يكسر التحديث أبداً
        return False


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        try:
            sent = _send("🧪 تجربة: هذا شكل التنبيه اللي بيوصلك لو السيرفر رفض توكن المزادات.\n\n" + MESSAGE)
        except Exception as e:  # noqa: BLE001
            sent = False
            print("error:", type(e).__name__)
        print("test sent:", sent)
    else:
        print("usage: python token_alert.py test")
