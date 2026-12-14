#!/usr/bin/env python3
"""
ChronoTracker — التحديث السريع عبر صفحة المزادات (Auctions)
============================================================
بدل المرور على 1,439 موديل، يقرأ صفحة المزادات (آخر الإضافات)،
يلتقط ساعات رولكس الجديدة فقط، ويجيب تفاصيلها الكاملة.

كيف يشتغل:
  1) الاكتشاف السريع: يمر على صفحات GetAuctions (الأحدث أول)
     • مو رولكس → يطوّفها
     • رولكس + auctionWatchId جديد → يضيفه لقائمة الجلب
  2) التوقف الذكي: يوقف بعد صفحات متتالية ما فيها أي رولكس جديد
  3) جلب التفاصيل الكاملة: لكل رولكس جديد، GetWatchByAuction
     يجيب كل الـ 29 عمود (dialColor, metal, fullSet, remarks...)

السلوك البشري: تأخير عشوائي، استراحات — نفس أمان السكربت القديم.
الاستكمال: لو انقطع، يكمل من حيث وقف.

قبل التشغيل:
  • token.txt موجود (سطر واحد، بدون Bearer)
  • شغّل: cd ~/Desktop && python3 weekly_update_auctions.py
  • لو انقطع: شغّل نفس الأمر — يكمل

الوقت المتوقع: دقائق (حسب كم رولكس جديد)، بدل ساعة-ساعتين.
"""

import csv, json, time, os, sys, shutil, random
from datetime import datetime, timedelta
import urllib.request, urllib.error, urllib.parse

# ---------------------------------------------------------------------------
MASTER_CSV    = "chronotracker_complete_v2.csv"
TOKEN_FILE    = "token.txt"
LOG_FILE      = "auctions_update_log.txt"
PROGRESS_FILE = "auctions_progress.json"
NEWROWS_FILE  = "auctions_new_rows.csv"
IMAGES_DIR    = "images"

GET_AUCTIONS = "https://api.chronotracker.com/api/Auctions/GetAuctions"
BY_AUC       = "https://api.chronotracker.com/api/Watch/GetWatchByAuction"
# كتالوج البحث (لإيجاد رابط صورة أي موديل بالـ reference)
FAMILIES_URL = "https://api.chronotracker.com/api/Discover/GetDiscoverBrandFamilies?BrandId=1"
RESULTS_URL  = "https://api.chronotracker.com/api/v2/DiscoverV2/GetResults"

# التوقف: سلسلة من صفحات متتالية بدون رولكس جديد (وصلنا المعروف) — مو أول معروف
STOP_KNOWN_PAGES = 4       # نفس قيمة محدّث غير-روليكس
SAFETY_DAYS      = 120     # حد أمان: لو ما لقينا معروفين، لا نمسح أقدم من هذا
MAX_PAGES        = 400

# السلوك البشري
DELAY_MIN = 2.0
DELAY_MAX = 6.0
LONG_PAUSE_CHANCE = 0.15
LONG_PAUSE_RANGE  = (8, 15)
REST_EVERY = (6, 10)
REST_RANGE = (30, 90)

COLUMNS = ["watchId","brand","model","nickName","referance","size","dialColor",
           "metal","braceletMaterial","retailPrice","soldPrice","requestedPrice",
           "lastBid","priceDate","condition","fullSet","stickers","polished","year",
           "status","bidderNumber","buyer","pageName","country","currency",
           "auctionCurrencyCode","remarks","auctionId","auctionWatchId"]


def human_delay():
    d = random.uniform(DELAY_MIN, DELAY_MAX)
    if random.random() < LONG_PAUSE_CHANCE:
        d += random.uniform(*LONG_PAUSE_RANGE)
    time.sleep(d)

def notify(title, message):
    """إشعار Mac أصلي (يشتغل بصمت لو فشل)."""
    try:
        import subprocess
        safe_t = title.replace('"', "'")
        safe_m = message.replace('"', "'")
        subprocess.run(
            ["osascript", "-e",
             f'display notification "{safe_m}" with title "{safe_t}"'],
            timeout=10, capture_output=True)
    except Exception:
        pass


def alert_token_rejected():
    """تنبيه تلقرام (مرة باليوم) لمّا السيرفر يرفض التوكن — صامت لو فشل."""
    try:
        from token_alert import alert_token_rejected as _alert
        _alert("rolex")
    except Exception:
        pass

def load_token():
    if not os.path.exists(TOKEN_FILE):
        sys.exit(f"⚠️  ما لقيت {TOKEN_FILE}. حط التوكن فيه (سطر واحد، بدون Bearer).")
    tok = open(TOKEN_FILE, encoding="utf-8").read().strip()
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    if not tok:
        sys.exit(f"⚠️  {TOKEN_FILE} فاضي.")
    return tok

def make_headers(token):
    return {
        "Accept": "*/*",
        "User-Agent": "ChronoTracker/1 CFNetwork/3860.600.12 Darwin/25.6.0",
        "Accept-Language": "en-GB,en-US;q=0.9,en;q=0.8",
        "Authorization": f"Bearer {token}",
    }

class TokenExpired(Exception):
    pass

def get_json(url, headers):
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise TokenExpired()
        body = ""
        try: body = e.read().decode("utf-8", "ignore")[:200]
        except Exception: pass
        raise RuntimeError(f"HTTP {e.code} {body}")

def inner(payload):
    return (payload or {}).get("data", {}).get("data", {})

def auctions_page(page, headers):
    """يرجّع قائمة الساعات في صفحة المزادات."""
    d = inner(get_json(f"{GET_AUCTIONS}?pageNum={page}", headers))
    return d if isinstance(d, list) else []

def parse_date(s):
    """يحوّل '2026-06-03T00:00:00' لـ datetime؛ يرجّع None لو فشل."""
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s)[:19])
    except Exception:
        return None

def fetch_full(auction_id, watch_id, awid, headers):
    """يجيب التفاصيل الكاملة (29 عمود) لساعة معينة."""
    rec = inner(get_json(f"{BY_AUC}/{auction_id}/{watch_id}/{awid}", headers))
    if not rec:
        return None
    row = {c: rec.get(c, "") for c in COLUMNS}
    row["auctionId"] = auction_id
    row["auctionWatchId"] = awid
    return row


# ---- تحميل صور الموديلات الجديدة تلقائياً ----
def post_json(url, payload, headers):
    body = json.dumps(payload).encode()
    hh = dict(headers); hh["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=body, headers=hh, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise TokenExpired()
        raise RuntimeError(f"HTTP {e.code}")

def _safe_img_name(ref):
    bad = '/\\:*?"<>|'
    return "".join("_" if c in bad else c for c in str(ref))

def _encode_url(url):
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc,
                                    urllib.parse.quote(parts.path),
                                    parts.query, parts.fragment))

def build_ref_image_map(headers):
    """يبني خريطة {reference: image_url} من الكتالوج (كل العائلات)."""
    ref_img = {}
    try:
        r = get_json(FAMILIES_URL, headers)
        fams = [(f["id"], f.get("title", "")) for f in
                (r.get("data", {}).get("data", []) or []) if f.get("id", 0) != 0]
    except Exception:
        return ref_img
    for fid, _ in fams:
        page = 1
        while True:
            try:
                rr = post_json(RESULTS_URL, {"brandId": 1, "familyId": fid,
                                             "pageNum": page, "pageSize": 50}, headers)
            except Exception:
                break
            d = rr.get("data", {}).get("data", {})
            watches = d.get("watches", []) or []
            total = d.get("totalCount", 0)
            for wt in watches:
                ref = str(wt.get("reference", "")).strip()
                img = str(wt.get("image", "")).strip()
                if ref and img:
                    ref_img[ref] = img
            if len(ref_img) >= total or not watches:
                break
            page += 1
            time.sleep(random.uniform(0.4, 1.0))
        time.sleep(random.uniform(0.4, 1.0))
    return ref_img

def download_new_images(new_refs, headers, log_fn):
    """ينزّل صور الموديلات الجديدة (اللي مو منزّلة) لمجلد images/."""
    if not new_refs:
        return
    os.makedirs(IMAGES_DIR, exist_ok=True)
    have = set(os.listdir(IMAGES_DIR))
    # نشوف أي references جديدة ما لها صورة
    missing = [r for r in new_refs if (_safe_img_name(r) + ".jpg") not in have]
    if not missing:
        log_fn("   كل صور الموديلات الجديدة موجودة.")
        return
    log_fn(f"\n📷 نجيب صور {len(missing)} موديل جديد ...")
    try:
        ref_img = build_ref_image_map(headers)
    except TokenExpired:
        log_fn("   ⚠️ التوكن منتهي — تخطّينا الصور (تقدر تشغّل download_images.py لاحقاً).")
        return
    ok = 0
    for ref in missing:
        url = ref_img.get(ref)
        if not url:
            continue
        try:
            req = urllib.request.Request(_encode_url(url), headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                              "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"})
            with urllib.request.urlopen(req, timeout=40) as resp:
                data = resp.read()
            if len(data) > 100:
                with open(os.path.join(IMAGES_DIR, _safe_img_name(ref) + ".jpg"), "wb") as f:
                    f.write(data)
                ok += 1
                log_fn(f"   ✓ صورة {ref}")
        except Exception:
            pass
        time.sleep(random.uniform(0.3, 0.9))
    log_fn(f"   نزّلنا {ok} صورة جديدة.")

# ---------------------------------------------------------------------------
def save_progress(state):
    tmp = PROGRESS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, PROGRESS_FILE)

def load_progress():
    if os.path.exists(PROGRESS_FILE):
        try:
            return json.load(open(PROGRESS_FILE, encoding="utf-8"))
        except Exception:
            return None
    return None

def append_new_rows(rows):
    exists = os.path.exists(NEWROWS_FILE)
    with open(NEWROWS_FILE, "a", newline="", encoding="utf-8-sig") as f:
        wtr = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        if not exists:
            wtr.writeheader()
        for row in rows:
            wtr.writerow({c: row.get(c, "") for c in COLUMNS})

def count_temp_rows():
    if not os.path.exists(NEWROWS_FILE):
        return 0
    with open(NEWROWS_FILE, encoding="utf-8-sig") as f:
        return max(0, sum(1 for _ in f) - 1)


# ---------------------------------------------------------------------------
def main():
    if not os.path.exists(MASTER_CSV):
        sys.exit(f"⚠️  ما لقيت {MASTER_CSV} بنفس المجلد.")
    headers = make_headers(load_token())

    print("جاري قراءة بياناتك الحالية ...")
    all_rows = []
    have_awid = set()
    with open(MASTER_CSV, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            all_rows.append(row)
            have_awid.add(str(row.get("auctionWatchId", "")).strip())
    print(f"  لديك {len(all_rows):,} صف، {len(have_awid):,} معرّف فريد.")

    # --- المرحلة 1: الاكتشاف من صفحة المزادات ---
    prog = load_progress()
    if prog and prog.get("phase") == "fetch":
        # استكمال مرحلة الجلب
        to_fetch = prog.get("to_fetch", [])
        done_awids = set(prog.get("done_awids", []))
        print(f"↻ استكمال جلب التفاصيل: {len(done_awids)}/{len(to_fetch)} منجز.")
        log_mode = "a"
    else:
        print("\n▶ المرحلة 1: مسح المزادات (الأحدث-أولاً) حتى نوصل رولكس المعروف ...")
        to_fetch = []          # [(auctionId, watchId, awid, title)]
        seen_new = set()
        known_streak = 0
        safety_cut = datetime.now() - timedelta(days=SAFETY_DAYS)   # أرضية أمان
        page = 1
        while page <= MAX_PAGES:
            try:
                items = auctions_page(page, headers)
            except TokenExpired:
                alert_token_rejected()
                notify("ChronoTracker — تنبيه", "التوكن منتهي. جدّده من Proxyman وأعد التشغيل.")
                sys.exit("⛔ التوكن منتهي. جدّده من Proxyman، حدّث token.txt، وأعد التشغيل.")
            if not items:
                break
            page_new, page_max = 0, None
            for it in items:
                dt = parse_date(it.get("date"))
                if dt and (page_max is None or dt > page_max):
                    page_max = dt
                brand = str(it.get("brand", "")).strip()
                awid = str(it.get("auctionWatchId", "")).strip()
                if brand != "Rolex":
                    continue                       # مو رولكس → طوّفها
                if awid in have_awid or awid in seen_new:
                    continue                       # موجود عندنا → معروف
                seen_new.add(awid)
                to_fetch.append((it.get("auctionId"), it.get("id"),
                                 it.get("auctionWatchId"),
                                 str(it.get("title", ""))[:50]))
                page_new += 1
            md = page_max.date() if page_max else "?"
            print(f"  صفحة {page}: {len(items)} ساعة (أحدث {md})، {page_new} رولكس جديد")
            # سلسلة المعروفة: صفحة بلا أي رولكس جديد تزيدها؛ أي جديد يصفّرها (مو أول معروف)
            known_streak = (known_streak + 1) if page_new == 0 else 0
            page += 1
            if known_streak >= STOP_KNOWN_PAGES:
                print(f"  ⏹ توقف: {STOP_KNOWN_PAGES} صفحات متتالية بلا رولكس جديد "
                      f"(وصلنا المعروف).")
                break
            # حد أمان: لو ما لقينا معروفين والصفحة تجاوزت SAFETY_DAYS — لا نشرد للأقدم
            if page_max and page_max < safety_cut:
                print(f"  ⏹ توقف (حد أمان): تجاوزنا {SAFETY_DAYS} يوم بلا سلسلة معروفة.")
                break
            human_delay()

        print(f"\n✓ اكتُشف {len(to_fetch)} ساعة رولكس جديدة.")
        if not to_fetch:
            print("ما فيه رولكس جديد. بياناتك محدّثة.")
            notify("ChronoTracker", "ما فيه رولكس جديد — بياناتك محدّثة.")
            _cleanup()
            return
        done_awids = set()
        if os.path.exists(NEWROWS_FILE):
            os.remove(NEWROWS_FILE)
        save_progress({"phase": "fetch", "to_fetch": to_fetch,
                       "done_awids": [], "started": datetime.now().isoformat()})
        log_mode = "w"

    # --- المرحلة 2: جلب التفاصيل الكاملة لكل رولكس جديد ---
    log = open(LOG_FILE, log_mode, encoding="utf-8")
    def w(msg):
        print(msg); log.write(msg + "\n"); log.flush()

    w(f"\n▶ المرحلة 2: جلب التفاصيل الكاملة — {datetime.now():%Y-%m-%d %H:%M}")
    next_rest = len(done_awids) + random.randint(*REST_EVERY)

    try:
        for i, item in enumerate(to_fetch, 1):
            aid, wid, awid, title = item
            if str(awid) in done_awids:
                continue
            try:
                row = fetch_full(aid, wid, awid, headers)
                if row:
                    append_new_rows([row])
                done_awids.add(str(awid))
                save_progress({"phase": "fetch", "to_fetch": to_fetch,
                               "done_awids": list(done_awids),
                               "updated": datetime.now().isoformat()})
                w(f"[{i:>3}/{len(to_fetch)}] {title} ✓")
            except TokenExpired:
                w("\n⛔ التوكن منتهي. جدّده وأعد التشغيل — يكمل من نفس المكان.")
                alert_token_rejected()
                notify("ChronoTracker — تنبيه", "التوكن منتهي أثناء التحديث. جدّده وأعد التشغيل.")
                log.close(); sys.exit(1)
            except Exception as e:
                w(f"[{i:>3}/{len(to_fetch)}] awid {awid}: خطأ -> {e} (سيُعاد)")

            if len(done_awids) >= next_rest and i < len(to_fetch):
                rest = random.uniform(*REST_RANGE)
                w(f"      ⏸  استراحة {rest:.0f} ثانية ...")
                time.sleep(rest)
                next_rest = len(done_awids) + random.randint(*REST_EVERY)
            else:
                human_delay()
    except KeyboardInterrupt:
        w(f"\n⏹  أوقفت يدوياً. التقدّم محفوظ. شغّله ثاني ليكمل.")
        log.close(); sys.exit(0)

    # تأكد كل شي انجلب
    remaining = [x for x in to_fetch if str(x[2]) not in done_awids]
    if remaining:
        w(f"\n⚠️  بقي {len(remaining)} ساعة. شغّل السكربت ثاني لإكمالها قبل الدمج.")
        log.close(); return

    # --- الدمج النهائي ---
    if count_temp_rows() == 0:
        w("\n✓ اكتمل — ما فيه صفوف جديدة.")
        _cleanup(); log.close(); return

    # حارس الدمج: لا نضيف أي awid موجود أصلاً بالماستر (أو مكرر داخل الملف المؤقت).
    # بدونه: لو انقطع التشغيل بعد الدمج وقبل التنظيف، التشغيل التالي يعيد إضافة
    # نفس الصفوف (حدث فعلياً: 107 ساعة انضافت 3 مرات في مزادات 5258-5261).
    merged_awids = {str(r.get("auctionWatchId", "")).strip() for r in all_rows}
    new_rows, skipped_dup = [], 0
    with open(NEWROWS_FILE, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            awid = str(r.get("auctionWatchId", "")).strip()
            if awid and awid in merged_awids:
                skipped_dup += 1
                continue
            if awid:
                merged_awids.add(awid)
            new_rows.append(r)
    if skipped_dup:
        w(f"   ⚠️ تخطّينا {skipped_dup} صف مكرر (awid موجود أصلاً).")
    if not new_rows:
        w("\n✓ اكتمل — كل الصفوف الجديدة كانت مكررة، ما انضاف شي.")
        _cleanup(); log.close(); return

    backup = MASTER_CSV.replace(".csv", f"_backup_{datetime.now():%Y%m%d}.csv")
    shutil.copy2(MASTER_CSV, backup)

    with open(MASTER_CSV, "w", newline="", encoding="utf-8-sig") as f:
        wtr = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
        wtr.writeheader()
        for row in all_rows:
            wtr.writerow({c: row.get(c, "") for c in COLUMNS})
        for row in new_rows:
            wtr.writerow({c: row.get(c, "") for c in COLUMNS})

    w(f"\n✅ اكتمل — أُضيف {len(new_rows)} مبيع رولكس جديد.")
    w(f"   الإجمالي: {len(all_rows):,} ← {len(all_rows)+len(new_rows):,}")
    w(f"   نسخة احتياطية: {backup}")

    # نجيب صور الموديلات الجديدة تلقائياً
    new_refs = set()
    for r in new_rows:
        ref = str(r.get("referance", "")).strip()
        if ref:
            new_refs.add(ref)
    try:
        download_new_images(new_refs, headers, w)
    except Exception as e:
        w(f"   (تخطّينا الصور: {e})")

    notify("ChronoTracker — اكتمل ✓", f"أُضيف {len(new_rows)} مبيع رولكس جديد.")
    _cleanup()
    log.close()


def _cleanup():
    for fp in (PROGRESS_FILE, NEWROWS_FILE):
        if os.path.exists(fp):
            os.remove(fp)


if __name__ == "__main__":
    main()
