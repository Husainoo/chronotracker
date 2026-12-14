"""تجديد توكن المزادات بتسجيل دخول لمرة واحدة. يقرأ الإيميل وكلمة السر من stdin (سطرين)،
فلا يظهران في قائمة العمليات ولا في سجل الأوامر، ولا يُخزَّنان.

الاستخدام (شغّله أنت بنفسك عبر ! حتى يمر إيميلك من يدك لا من يد المساعد):
  ! printf '%s\n%s\n' 'EMAIL' 'PASSWORD' | python3 tools/renew_token_login.py

ماذا يفعل:
- يحمي جلسة الآيفون: لو وصل حد الجهازين، يحرّر جلسة الويب الحالية (نفس توكن token.txt
  الذي سنستبدله) لا الآيفون.
- يتحقق أن التوكن الجديد يقبله السيرفر، يحفظ القديم احتياطاً في bot_data/capture/،
  يكتب token.txt، ويخزّن refreshToken (لو وُجد) مقفولاً للتجديد التلقائي لاحقاً.
- يرسل رسالة تلقرام بالنتيجة.
"""
import base64
import json
import os
import sys
import time
import uuid
import urllib.error
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
API = "https://api.chronotracker.com"
UA = "ChronoTracker/1 CFNetwork/3860.600.12 Darwin/25.6.0"
TOKEN_FILE = os.path.join(REPO, "token.txt")
CAP = os.path.join(REPO, "bot_data", "capture")
DEVICE_FILE = os.path.join(CAP, "mac_device.json")

def _mp(fields):
    b = uuid.uuid4().hex
    body = b"".join(
        ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode()
        for k, v in fields.items() if v is not None) + ("--%s--\r\n" % b).encode()
    return body, "multipart/form-data; boundary=" + b


def call(path, fields=None, token=None, method=None):
    headers = {"Accept": "application/json", "User-Agent": UA}
    data = None
    if fields is not None:
        data, ct = _mp(fields)
        headers["Content-Type"] = ct
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(API + path, data=data, headers=headers,
                                 method=method or ("POST" if fields is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


def exp_of(t):
    try:
        p = t.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("exp")
    except Exception:
        return None


def find_tokens(o):
    acc = {}

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if isinstance(v, str) and v.count(".") == 2 and exp_of(v):
                    acc.setdefault("access", v)
                if isinstance(v, str) and "refresh" in k.lower() and len(v) > 20:
                    acc.setdefault("refresh", v)
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(o)
    return acc


def telegram(text):
    try:
        import token_alert
        token_alert._send(text)
    except Exception:
        pass


def main(email, password):
    os.makedirs(CAP, exist_ok=True)
    try:
        device = json.load(open(DEVICE_FILE))
    except Exception:
        device = {"id": "macmini-" + uuid.uuid4().hex[:16], "name": "ChronoTracker Mac mini"}
    cur = open(TOKEN_FILE).read().strip() if os.path.exists(TOKEN_FILE) else ""

    def do_login():
        return call("/api/Accounts/Login", fields={
            "Email": email, "Password": password,
            "DeviceId": device["id"], "DeviceName": device["name"], "Platform": "web"})

    st, body = do_login()
    err = (body.get("errorMessage") or (body.get("data") or {}).get("message") or "") if isinstance(body, dict) else ""
    if "device_limit" in str(err).lower() or "device_limit" in json.dumps(body).lower():
        # حرّر جلسة الويب الحالية (نفس التوكن الذي نستبدله) لا الآيفون
        if cur:
            sst, sb = call("/api/Accounts/Sessions", token=cur)
            sess = ((sb.get("data") or {}).get("data") or []) if sst == 200 else []
            print("sessions:", [(s.get("platform"), s.get("deviceName"),
                                 s.get("lastSeenAt", "")[:10], s.get("isCurrentDevice")) for s in sess])
            web_cur = [s for s in sess if s.get("platform") == "web" and s.get("isCurrentDevice")]
            target = web_cur or [s for s in sess if s.get("platform") == "web"]
            for s in target:
                dc, _ = call("/api/Accounts/Sessions/%s" % s["id"], method="DELETE", token=cur)
                print("freed web session %s -> %s" % (s["id"], dc))
        st, body = do_login()

    toks = find_tokens(body)
    if st != 200 or "access" not in toks:
        msg = (body.get("errorMessage") or (body.get("data") or {}).get("message") or "")
        print("FAILED: login status", st, "| message:", str(msg)[:200])
        telegram("⚠️ ChronoTracker: فشل تجديد التوكن بتسجيل الدخول (%s). جرّب لاحقاً." % str(msg)[:80])
        sys.exit(2)

    new = toks["access"]
    vs, _ = call("/api/Auctions/GetAuctions?pageNum=1", token=new)
    print("new token validates:", vs)
    if vs != 200:
        print("server rejected new token; keeping old."); sys.exit(3)

    json.dump(device, open(DEVICE_FILE, "w"))
    if cur:
        bak = os.path.join(CAP, "token.txt.bak-" + time.strftime("%Y%m%d-%H%M%S"))
        fd = os.open(bak, os.O_WRONLY | os.O_CREAT, 0o600)
        os.fdopen(fd, "w").write(cur + "\n")
    tmp = TOKEN_FILE + ".tmp"
    open(tmp, "w").write(new + "\n")
    os.replace(tmp, TOKEN_FILE)
    if toks.get("refresh"):
        fd = os.open(os.path.join(CAP, "refresh_token.txt"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fdopen(fd, "w").write(toks["refresh"] + "\n")
    until = time.strftime("%Y-%m-%d %H:%M", time.localtime(exp_of(new)))
    print("SAVED. new token exp:", until, "| refresh captured:", bool(toks.get("refresh")))
    telegram("✅ ChronoTracker: جُدِّد توكن المزادات بنجاح. صالح لين %s." % until)


if __name__ == "__main__":
    _lines = sys.stdin.read().splitlines()
    if len(_lines) < 2:
        sys.exit("أدخل سطرين عبر stdin: الإيميل ثم كلمة السر.")
    main(_lines[0].strip(), _lines[1])
