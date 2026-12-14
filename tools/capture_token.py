"""mitmproxy addon: يلتقط توكن المزادات من تطبيق ChronoTracker على الآيفون ويحدّث token.txt تلقائياً.

التشغيل (من tools/capture_token.sh):
  mitmdump --listen-port 8899 --allow-hosts 'chronotracker\\.com' -s tools/capture_token.py
- يفك تشفير حركة chronotracker.com فقط؛ أي حركة ثانية من التلفون تمر بدون لمس.
- لا يغيّر إعدادات شبكة الماك.
- أول توكن جديد وصالح: يُجرَّب على السيرفر، تُحفظ نسخة من القديم، يُكتب token.txt، تُرسل رسالة تلقرام.
- يسجّل طلبات تسجيل الدخول/التجديد في bot_data/capture/flows.jsonl (chmod 600، خارج git)
  لمعرفة إن كان التجديد التلقائي ممكناً. يُحذف بعد التحليل.
"""
import asyncio
import base64
import json
import os
import re
import sys
import time
import urllib.request

from mitmproxy import ctx, http

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
TOKEN_FILE = os.environ.get("CT_TOKEN_FILE", os.path.join(REPO, "token.txt"))
CAP_DIR = os.environ.get("CT_CAPTURE_DIR", os.path.join(REPO, "bot_data", "capture"))
NOTIFY = os.environ.get("CT_NOTIFY", "1") == "1"
MAX_HOURS = float(os.environ.get("CT_MAX_HOURS", "48"))
LINGER_SECONDS = 120            # نبقى قليلاً بعد الالتقاط لتسجيل بقية طلبات الدخول
CHECK_URL = "https://api.chronotracker.com/api/Auctions/GetAuctions?pageNum=1"
AUTH_PATH = re.compile(r"login|logout|auth|token|refresh|account|otp|sign|verify|register|device|session", re.I)


def _exp(token: str):
    try:
        p = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("exp")
    except Exception:  # noqa: BLE001
        return None


def _works(token: str) -> bool:
    req = urllib.request.Request(CHECK_URL, headers={
        "Accept": "application/json",
        "User-Agent": "ChronoTracker/1 CFNetwork/3860.600.12 Darwin/25.6.0",
        "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def _telegram(text: str) -> None:
    if not NOTIFY:
        return
    try:
        import token_alert
        token_alert._send(text)
    except Exception:  # noqa: BLE001
        pass


class CaptureToken:
    def __init__(self):
        self.started = time.time()
        self.captured = False
        self.told_same = False
        self.told_connected = False
        os.makedirs(CAP_DIR, exist_ok=True)
        self.flows_path = os.path.join(CAP_DIR, "flows.jsonl")

    def _current(self) -> str:
        try:
            return open(TOKEN_FILE, encoding="utf-8").read().strip()
        except OSError:
            return ""

    def _record(self, rec: dict) -> None:
        fd = os.open(self.flows_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def request(self, flow: http.HTTPFlow) -> None:
        if "chronotracker.com" not in flow.request.pretty_host:
            return
        if not self.told_connected:
            self.told_connected = True
            ctx.log.info("CT: التطبيق متصل عبر البروكسي")
        auth = flow.request.headers.get("authorization", "")
        if auth.lower().startswith("bearer ") and not self.captured:
            self._consider(auth[7:].strip())

    def response(self, flow: http.HTTPFlow) -> None:
        if "chronotracker.com" not in flow.request.pretty_host:
            return
        path = flow.request.path
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "method": flow.request.method,
               "host": flow.request.pretty_host, "path": path.split("?")[0],
               "status": flow.response.status_code if flow.response else None}
        if AUTH_PATH.search(path):
            rec["query"] = path.split("?", 1)[1] if "?" in path else ""
            rec["req_headers"] = {k: v for k, v in flow.request.headers.items()}
            rec["req_body"] = flow.request.get_text(strict=False)[:20000]
            if flow.response:
                rec["resp_headers"] = {k: v for k, v in flow.response.headers.items()}
                rec["resp_body"] = flow.response.get_text(strict=False)[:20000]
        self._record(rec)

    def _consider(self, token: str) -> None:
        exp = _exp(token)
        if not exp or token.count(".") != 2:
            return
        if token == self._current():
            if not self.told_same:
                self.told_same = True
                ctx.log.info("CT: التطبيق يستخدم نفس التوكن الحالي")
                _telegram("ℹ️ ChronoTracker: وصلني التطبيق، بس هو يستخدم نفس التوكن القديم.\n"
                          "سجّل خروج من حسابك في التطبيق وادخل مرة ثانية، وأنا ألتقط الجديد بروحي.")
            return
        if exp < time.time() + 86400 and os.environ.get("CT_ALLOW_EXPIRED") != "1":   # الاستثناء للاختبار فقط
            ctx.log.info("CT: توكن مختلف لكن منتهي/قريب الانتهاء — تجاهل")
            return
        if not _works(token):
            ctx.log.info("CT: توكن جديد لكن السيرفر لم يقبله — تجاهل")
            return
        old = self._current()
        if old:
            bak = os.path.join(CAP_DIR, "token.txt.bak-" + time.strftime("%Y%m%d-%H%M%S"))
            fd = os.open(bak, os.O_WRONLY | os.O_CREAT, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(old + "\n")
        tmp = TOKEN_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(token + "\n")
        os.replace(tmp, TOKEN_FILE)
        self.captured = True
        until = time.strftime("%Y-%m-%d", time.localtime(exp))
        ctx.log.info(f"CT: ✓ توكن جديد محفوظ، صالح حتى {until}")
        _telegram(f"✅ ChronoTracker: التقطت التوكن الجديد وحدّثته. صالح لين {until}.\n"
                  "تقدر الحين تشيل البروكسي من واي فاي الآيفون (Configure Proxy → Off).")
        asyncio.get_running_loop().call_later(LINGER_SECONDS, ctx.master.shutdown)

    async def running(self):
        asyncio.get_running_loop().call_later(MAX_HOURS * 3600, ctx.master.shutdown)


addons = [CaptureToken()]
