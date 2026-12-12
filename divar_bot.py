import os, re, json, time, random, html
import requests

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = str(os.environ["CHAT_ID"])
STATE_KEY = os.environ.get("STATE_KEY") or ""
PROXY = os.environ.get("PROXY")
PROXIES = {"http": PROXY, "https": PROXY} if PROXY else None

DEFAULT_CITY_ID = os.environ.get("CITY_ID") or "6"   # ← آیدی شیراز (همان مقدار قبلی)
RUN_SECONDS = int(os.environ.get("RUN_SECONDS", "270"))
SCAN_GAP = 240
MAX_USERS = 30
MAX_FILTERS = 3
MAX_QUERIES = 2
MAX_PER_USER = 8
MAX_TOTAL = 30
DROP_RATIO = 0.97
STATE_FILE = "state.json"
ENC_FILE = "state.enc"
OLD_SEEN = "seen.json"
DEFAULT_EXCLUDE = ["قاب", "کاور", "گلس", "محافظ", "شارژر", "اجاره",
                   "خراب", "سوخته", "کپی", "فیک", "کلون"]

# (برچسب، slug دیوار). slug را از آدرس divar.ir/s/shiraz/<slug> چک کن و اصلاح کن
CATEGORIES = [
    ("📱 موبایل", "mobile-phones"),
    ("💻 لوازم الکترونیکی", "electronic-devices"),
    ("🚗 وسایل نقلیه", "vehicles"),
    ("🏠 املاک", "real-estate"),
    ("🛋 خانه و آشپزخانه", "home-kitchen"),
    ("👕 وسایل شخصی", "personal-goods"),
    ("🎮 سرگرمی", "entertainment"),
    ("🛠 خدمات", "services"),
    ("🌐 همه دسته‌ها", None),
]

API = "https://api.divar.ir/v8/postlist/w/search"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json",
    "Content-Type": "application/json",
    "Origin": "https://divar.ir",
    "Referer": "https://divar.ir/",
}

FA = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
esc = html.escape
BLOCKED = False
FORBIDDEN = False


def norm(s):
    return (s or "").translate(FA)


def price_from_text(t):
    d = re.sub(r"\D", "", norm(t))
    if not d:
        return None
    v = int(d)
    return v if v >= 1_000_000 else None


def fm(v):
    return f"{v / 1e6:g}"


def btn(text, data):
    return {"text": text, "callback_data": data}


def cat_label(slug):
    for l, c in CATEGORIES:
        if c == slug:
            return l.split(" ", 1)[1] if " " in l else l
    return slug or "همه دسته‌ها"


# ---------------- state ----------------
def seed_filter():
    return {"id": 1, "name": "آیفون 15/16 پرو",
            "queries": ["آیفون 15 پرو", "آیفون 16 پرو"],
            "cat": "mobile-phones", "min": 180_000_000, "max": 290_000_000,
            "exclude": list(DEFAULT_EXCLUDE),
            "must": [r"(15|16)\s*(pro|پرو)"], "on": True}


def new_user(cid, name=""):
    return {"id": cid, "name": name, "filters": [], "next_id": 1,
            "paused": False, "wait": None, "seen": {}, "banned": False}


def _fernet():
    from cryptography.fernet import Fernet
    return Fernet(STATE_KEY.encode())


def migrate(s):
    if "users" not in s:
        a = new_user(ADMIN_ID, "admin")
        for k in ("filters", "seen", "next_id", "paused", "wait"):
            if k in s:
                a[k] = s.pop(k)
        s["users"] = {ADMIN_ID: a}
    s.setdefault("offset", 0)
    s.setdefault("last_scan", 0)
    s.setdefault("fails", 0)
    s.setdefault("warned", False)
    if ADMIN_ID not in s["users"]:
        s["users"][ADMIN_ID] = new_user(ADMIN_ID, "admin")


def load_state():
    s = None
    if STATE_KEY and os.path.exists(ENC_FILE):
        s = json.loads(_fernet().decrypt(open(ENC_FILE, "rb").read()))
    elif os.path.exists(STATE_FILE):
        s = json.load(open(STATE_FILE, encoding="utf-8"))
    if s is None:
        a = new_user(ADMIN_ID, "admin")
        a["filters"] = [seed_filter()]
        a["next_id"] = 2
        if os.path.exists(OLD_SEEN):
            now = int(time.time())
            for t in json.load(open(OLD_SEEN)):
                a["seen"][t] = {"p": None, "t": now}
        s = {"users": {ADMIN_ID: a}}
    migrate(s)
    return s


def save_state(s):
    cut = time.time() - 60 * 86400
    for u in s["users"].values():
        u["seen"] = {k: v for k, v in u["seen"].items() if v.get("t", 0) > cut}
    raw = json.dumps(s, ensure_ascii=False, separators=(",", ":")).encode()
    if STATE_KEY:
        open(ENC_FILE, "wb").write(_fernet().encrypt(raw))
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)
    else:
        open(STATE_FILE, "wb").write(raw)


def getf(u, fid):
    for f in u["filters"]:
        if str(f["id"]) == str(fid):
            return f
    return None


# ---------------- telegram ----------------
def tg(method, **params):
    global FORBIDDEN
    rt = 35 if method == "getUpdates" else 20
    for attempt in range(4):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
                json=params, timeout=rt, proxies=PROXIES)
            if r.status_code == 200:
                return r.json().get("result")
            if r.status_code == 429:
                time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
                continue
            if r.status_code == 403:
                FORBIDDEN = True
                return None
            if r.status_code == 400:
                print("tg 400", method, r.text[:150])
                return None
            print("tg", method, r.status_code, r.text[:150])
        except requests.RequestException as e:
            print("tg error", method, e)
        time.sleep(2 * (attempt + 1))
    return None


def send(cid, text, kb=None):
    p = {"chat_id": cid, "text": text, "parse_mode": "HTML",
         "disable_web_page_preview": True}
    if kb:
        p["reply_markup"] = {"inline_keyboard": kb}
    return tg("sendMessage", **p)


def edit(cid, msg, text, kb=None):
    p = {"chat_id": cid, "message_id": msg["message_id"], "text": text,
         "parse_mode": "HTML", "disable_web_page_preview": True}
    if kb:
        p["reply_markup"] = {"inline_keyboard": kb}
    return tg("editMessageText", **p)


def alert(cid, p, f, drop_from=None, head=None):
    if not head:
        head = "📉 <b>کاهش قیمت</b>" if drop_from else "🆕 <b>آگهی جدید</b>"
    lines = [f"{head} · {esc(f['name'])}", f"📱 {esc(p['title'])}"]
    if drop_from and p["price"]:
        lines.append(f"💰 {fm(drop_from)} ← <b>{fm(p['price'])}</b> میلیون")
    else:
        lines.append(f"💰 {esc(p['price_txt'])}")
    if p["place"]:
        lines.append(f"📍 {esc(p['place'])}")
    text = "\n".join(lines)
    kb = [[{"text": "🔗 باز کردن آگهی", "url": f"https://divar.ir/v/{p['token']}"}]]
    if f.get("id"):
        kb.append([btn("⏸ توقف این جستجو", f"fo:{f['id']}")])
    if p.get("img"):
        r = tg("sendPhoto", chat_id=cid, photo=p["img"], caption=text,
               parse_mode="HTML", reply_markup={"inline_keyboard": kb})
        if r:
            return True
    return bool(send(cid, text, kb))


# ---------------- divar ----------------
def divar_search(f, query, use_sort=True):
    global BLOCKED
    form = {}
    if f.get("cat"):
        form["category"] = {"str": {"value": f["cat"]}}
    rng = {}
    if f.get("min"):
        rng["minimum"] = str(int(f["min"]))
    if f.get("max"):
        rng["maximum"] = str(int(f["max"]))
    if rng:
        form["price"] = {"number_range": rng}
    if use_sort:
        form["sort"] = {"str": {"value": "sort_date"}}
    body = {
        "city_ids": [DEFAULT_CITY_ID],
        "pagination_data": {
            "@type": "type.googleapis.com/post_list.PaginationData",
            "page": 1, "layer_page": 1},
        "search_data": {"query": query, "form_data": {"data": form}},
    }
    try:
        r = requests.post(API, json=body, headers=HEADERS, timeout=20)
    except requests.RequestException as e:
        print("divar error", e)
        return None
    if r.status_code in (403, 429):
        BLOCKED = True
    if r.status_code != 200:
        print("divar status", r.status_code, r.text[:150])
        if use_sort and r.status_code in (400, 422):
            return divar_search(f, query, False)
        return None
    try:
        return r.json()
    except ValueError:
        return None


def parse(data):
    out = []
    for w in data.get("list_widgets", []):
        d = w.get("data", {})
        token = d.get("token") or d.get("action", {}).get("payload", {}).get("token")
        title = d.get("title", "")
        if not token or not title:
            continue
        img = d.get("image_url") or d.get("thumbnail") or ""
        if isinstance(img, list):
            img = img[0] if img else ""
        if not (isinstance(img, str) and img.startswith("http")):
            img = ""
        pt = d.get("middle_description_text", "")
        out.append({"token": token, "title": title, "price_txt": pt,
                    "price": price_from_text(pt),
                    "place": d.get("bottom_description_text", ""), "img": img})
    return out


def matches(f, p):
    t = norm(p["title"]).lower()
    if f.get("must") and not any(re.search(m, t) for m in f["must"]):
        return False
    if any(norm(x).lower() in t for x in f.get("exclude") or []):
        return False
    pr = p["price"]
    if pr:
        if f.get("min") and pr < f["min"]:
            return False
        if f.get("max") and pr > f["max"]:
            return False
    return True


def fetch(f, cache):
    out, errs, seen_tok = [], 0, set()
    for q in f["queries"]:
        key = (f.get("cat"), q, f.get("min"), f.get("max"))
        if key in cache:
            items = cache[key]
        else:
            if cache.get("_calls"):
                time.sleep(random.uniform(2, 4))
            cache["_calls"] = cache.get("_calls", 0) + 1
            data = divar_search(f, q)
            items = parse(data) if data is not None else None
            cache[key] = items
        if items is None:
            errs += 1
            if BLOCKED:
                break
            continue
        for p in items:
            if p["token"] in seen_tok:
                continue
            seen_tok.add(p["token"])
            if matches(f, p):
                out.append(p)
    return out, errs


def scan(s, only=None):
    global BLOCKED, FORBIDDEN
    BLOCKED = False
    s["last_scan"] = time.time()
    cache, errs, total_q, total_sent, plan = {}, 0, 0, 0, []
    users = [only] if only else list(s["users"].values())
    for u in users:
        if u.get("banned") or u.get("inactive") or (u.get("paused") and not only):
            continue
        queue, queued = [], set()
        for f in u["filters"]:
            if not f.get("on"):
                continue
            items, e = fetch(f, cache)
            errs += e
            total_q += len(f["queries"])
            for p in items:
                if p["token"] in queued:
                    continue
                old = u["seen"].get(p["token"])
                if old is None:
                    queue.append((f, p, None))
                    queued.add(p["token"])
                else:
                    o = old.get("p")
                    if o and p["price"] and p["price"] <= o * DROP_RATIO:
                        queue.append((f, p, o))
                        queued.add(p["token"])
                    elif p["price"] and not o:
                        old["p"] = p["price"]
            if BLOCKED:
                break
        plan.append((u, queue))
        if BLOCKED:
            break

    for u, queue in plan:
        cap = 15 if u["id"] == ADMIN_ID else MAX_PER_USER
        for f, p, o in queue[:cap]:
            if total_sent >= MAX_TOTAL:
                break
            FORBIDDEN = False
            if alert(u["id"], p, f, o):
                u["seen"][p["token"]] = {"p": p["price"], "t": int(time.time())}
                total_sent += 1
            elif FORBIDDEN:
                u["inactive"] = True
                break
            time.sleep(random.uniform(1.5, 3))

    if total_q and errs >= total_q:
        s["fails"] = s.get("fails", 0) + 1
        if s["fails"] >= 3 and not s.get("warned"):
            send(ADMIN_ID, "⚠️ دیوار چند بار پشت سر هم جواب نداد (شاید IP بسته شده).")
            s["warned"] = True
    elif total_q:
        s["fails"] = 0
        s["warned"] = False
    return total_sent


def preview(u, f, n=8):
    global BLOCKED
    BLOCKED = False
    cid = u["id"]
    items, errs = fetch(f, {})
    if not items:
        send(cid, "نتیجه‌ای پیدا نشد." + (" (دیوار جواب نداد)" if errs else ""))
        return 0
    for p in items[:n]:
        alert(cid, p, f, head="🔎 <b>نتیجه</b>")
        time.sleep(random.uniform(1.5, 2.5))
    if len(items) > n:
        send(cid, f"… و {len(items) - n} آگهی دیگر")
    return len(items)


def init_filter(u, f, show=5):
    global BLOCKED
    BLOCKED = False
    cid = u["id"]
    items, errs = fetch(f, {})
    now = int(time.time())
    for i, p in enumerate(items):
        if i < show:
            alert(cid, p, f, head="🔎 <b>نتیجه</b>")
            time.sleep(random.uniform(1.5, 2.5))
        u["seen"][p["token"]] = {"p": p["price"], "t": now}
    if items:
        send(cid, f"✅ ذخیره شد. {len(items)} آگهی فعلی پیدا شد؛ از این به بعد فقط آگهی‌های جدید و کاهش قیمت می‌آید.")
    else:
        send(cid, "✅ ذخیره شد. فعلاً آگهی‌ای پیدا نشد" + (" (دیوار جواب نداد)." if errs else "."))


# ---------------- views ----------------
def menu_view(u):
    n_on = sum(1 for f in u["filters"] if f.get("on"))
    st = "⏸ متوقف" if u.get("paused") else "✅ فعال"
    text = (f"🤖 <b>ربات دیوار شیراز</b>\nوضعیت: {st}\n"
            f"جستجوهای فعال: {n_on} از {len(u['filters'])}\n\n"
            "با «جستجوی جدید» دسته، محصول و قیمت را انتخاب کن؛ آگهی‌های تازه خودکار برایت می‌آید.")
    kb = [[btn("📋 جستجوهای من", "fl"), btn("➕ جستجوی جدید", "fn")],
          [btn("🔎 بررسی فوری", "sa"),
           btn("▶️ ادامه" if u.get("paused") else "⏸ توقف اعلان‌ها", "pa")]]
    if u["id"] == ADMIN_ID:
        kb.append([btn("👥 کاربران", "ul")])
    return text, kb


def list_view(u):
    kb = [[btn(("✅ " if f["on"] else "⏸ ") + f["name"], f"f:{f['id']}")]
          for f in u["filters"]]
    kb.append([btn("➕ جستجوی جدید", "fn"), btn("🔙 منو", "m")])
    text = "📋 <b>جستجوهای من</b>\nروی هرکدام بزن تا تنظیمش کنی" if u["filters"] else "هنوز جستجویی نداری."
    return text, kb


def detail_view(f):
    lo = fm(f["min"]) if f.get("min") else "—"
    hi = fm(f["max"]) if f.get("max") else "—"
    ex = "، ".join(f.get("exclude") or []) or "ندارد"
    q = " | ".join(x or "همه آگهی‌ها" for x in f["queries"])
    text = (f"📌 <b>{esc(f['name'])}</b>\n"
            f"وضعیت: {'✅ فعال' if f.get('on') else '⏸ غیرفعال'}\n"
            f"🔎 {esc(q)}\n💰 {lo} تا {hi} میلیون تومان\n"
            f"📂 {esc(cat_label(f.get('cat')))}\n🚫 {esc(ex)}")
    if f.get("must"):
        text += f"\n🎯 الگوی عنوان: <code>{esc(' | '.join(f['must']))}</code>"
    i = f["id"]
    kb = [
        [btn("⏸ غیرفعال کن" if f.get("on") else "▶️ فعال کن", f"ft:{i}"),
         btn("🔎 نتایج الان", f"fs:{i}")],
        [btn("✏️ حداقل", f"fe:{i}:min"), btn("✏️ حداکثر", f"fe:{i}:max")],
        [btn("✏️ عبارت‌ها", f"fe:{i}:q"), btn("✏️ کلمات حذفی", f"fe:{i}:x")],
        [btn("🗑 حذف", f"fd:{i}"), btn("🔙 جستجوها", "fl")],
    ]
    return text, kb


def users_view(s):
    kb = []
    for cid, x in s["users"].items():
        if cid == ADMIN_ID:
            continue
        tag = "🚫 " if x.get("banned") else ("💤 " if x.get("inactive") else "")
        kb.append([btn(f"{tag}{x.get('name') or cid} ({len(x['filters'])})", f"u:{cid}")])
    n = len(kb)
    kb.append([btn("🔙 منو", "m")])
    return f"👥 <b>کاربران</b> ({n})", kb


def user_view(x):
    fl = "\n".join("• " + esc(f["name"]) for f in x["filters"]) or "—"
    text = (f"👤 <b>{esc(x.get('name') or x['id'])}</b>\n"
            f"آیدی: <code>{x['id']}</code>\nجستجوها:\n{fl}")
    kb = [[btn("✅ رفع مسدودی" if x.get("banned") else "🚫 مسدود", f"ub:{x['id']}"),
           btn("🗑 حذف", f"ud:{x['id']}")],
          [btn("🔙 کاربران", "ul")]]
    return text, kb


# ---------------- input parsing ----------------
def parse_million(t):
    t = norm(t).strip()
    if t == "-":
        return None
    try:
        v = float(t.replace("،", ".").replace(",", "."))
    except ValueError:
        return False
    if v < 0:
        return False
    return int(v * 1_000_000) or None


def split_words(t):
    if t.strip() in ("-", ""):
        return []
    return [x.strip() for x in re.split(r"[,\n،]+", t) if x.strip()]


def parse_queries(u, text, cat):
    limit = 4 if u["id"] == ADMIN_ID else MAX_QUERIES
    if text.strip() == "-":
        if not cat:
            return None, "برای «همه دسته‌ها» باید عبارت بنویسی."
        return [""], None
    qs = [x.strip() for x in text.split("\n") if x.strip()][:limit]
    if not qs:
        return None, "یک عبارت بفرست."
    return qs, None


def mkfilter(d, fid):
    name = (d["queries"][0] or cat_label(d.get("cat")))[:30]
    return {"id": fid, "name": name, "queries": d["queries"],
            "cat": d.get("cat"), "min": d.get("min"), "max": d.get("max"),
            "exclude": d.get("exclude", []), "must": [], "on": True}


# ---------------- wizard ----------------
def wiz_start(u):
    cid = u["id"]
    if u["id"] != ADMIN_ID and len(u["filters"]) >= MAX_FILTERS:
        return send(cid, f"حداکثر {MAX_FILTERS} جستجو می‌توانی داشته باشی. یکی را حذف کن.",
                    [[btn("📋 جستجوهای من", "fl")]])
    u["wait"] = {"act": "w_cat", "d": {}}
    rows, row = [], []
    for i, (label, _) in enumerate(CATEGORIES):
        row.append(btn(label, f"wc:{i}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([btn("❌ لغو", "wcancel")])
    send(cid, "📂 دسته را انتخاب کن:", rows)


def wiz_confirm(u, d):
    u["wait"] = {"act": "w_done", "d": d}
    text = detail_view(mkfilter(d, 0))[0]
    send(u["id"], text, [[btn("✅ ذخیره و پایش دائم", "ws")],
                         [btn("🔎 فقط یک‌بار نشان بده", "wo")],
                         [btn("❌ لغو", "wcancel")]])


def on_wizard_cb(u, msg, data):
    cid = u["id"]
    w = u.get("wait") or {}
    d = w.get("d", {})
    if data == "wcancel":
        u["wait"] = None
        return edit(cid, msg, *menu_view(u))
    if data.startswith("wc:") and w.get("act") == "w_cat":
        try:
            d["cat"] = CATEGORIES[int(data[3:])][1]
        except (ValueError, IndexError):
            return
        u["wait"] = {"act": "w_q", "d": d}
        return send(cid, "🔎 چی دنبالش بگردم؟ (مثلا: <code>آیفون 15 پرو</code>)\n"
                         "هر عبارت در یک خط. «-» یعنی همه آگهی‌های این دسته.")
    if data.startswith("wx:") and w.get("act") == "w_x":
        d["exclude"] = list(DEFAULT_EXCLUDE) if data == "wx:d" else []
        return wiz_confirm(u, d)
    if data == "ws" and w.get("act") == "w_done":
        f = mkfilter(d, u["next_id"])
        u["next_id"] += 1
        u["filters"].append(f)
        u["wait"] = None
        send(cid, "⏳ در حال اولین جستجو…")
        init_filter(u, f)
        return send(cid, *detail_view(f))
    if data == "wo" and w.get("act") == "w_done":
        u["wait"] = None
        send(cid, "⏳ در حال جستجو…")
        preview(u, mkfilter(d, 0))
        return send(cid, *menu_view(u))


def handle_wait(u, w, text):
    cid = u["id"]
    act, d = w["act"], w.get("d", {})
    if act == "w_q":
        qs, err = parse_queries(u, text, d.get("cat"))
        if err:
            return send(cid, err)
        d["queries"] = qs
        u["wait"] = {"act": "w_min", "d": d}
        return send(cid, "💰 حداقل قیمت (میلیون تومان، 0 = بدون محدودیت):")
    if act == "w_min":
        v = parse_million(text)
        if v is False:
            return send(cid, "یک عدد بفرست (میلیون تومان). برای بدون محدودیت 0.")
        d["min"] = v
        u["wait"] = {"act": "w_max", "d": d}
        return send(cid, "💰 حداکثر قیمت (میلیون تومان، 0 = بدون محدودیت):")
    if act == "w_max":
        v = parse_million(text)
        if v is False:
            return send(cid, "یک عدد بفرست (میلیون تومان). برای بدون محدودیت 0.")
        if v and d.get("min") and v < d["min"]:
            return send(cid, "حداکثر نباید کمتر از حداقل باشد.")
        d["max"] = v
        u["wait"] = {"act": "w_x", "d": d}
        return send(cid, "🚫 کلمات حذفی را با ویرگول جدا کن، یا یکی از دکمه‌ها:",
                    [[btn("پیش‌فرض", "wx:d"), btn("بدون حذف", "wx:n")]])
    if act == "w_x":
        d["exclude"] = split_words(text)
        return wiz_confirm(u, d)
    if act.startswith("e_"):
        f = getf(u, w.get("fid"))
        if not f:
            u["wait"] = None
            return send(cid, "جستجو پیدا نشد.")
        fld = act[2:]
        if fld in ("min", "max"):
            v = parse_million(text)
            if v is False:
                return send(cid, "یک عدد بفرست (میلیون تومان).")
            if fld == "max" and v and f.get("min") and v < f["min"]:
                return send(cid, "حداکثر نباید کمتر از حداقل باشد.")
            if fld == "min" and v and f.get("max") and v > f["max"]:
                return send(cid, "حداقل نباید بیشتر از حداکثر باشد.")
            f[fld] = v
        elif fld == "q":
            qs, err = parse_queries(u, text, f.get("cat"))
            if err:
                return send(cid, err)
            f["queries"], f["must"] = qs, []
            f["name"] = (qs[0] or cat_label(f.get("cat")))[:30]
        elif fld == "x":
            f["exclude"] = split_words(text)
        u["wait"] = None
        return send(cid, *detail_view(f))


# ---------------- handlers ----------------
def on_cb(s, u, msg, data):
    cid = u["id"]
    k, _, rest = data.partition(":")
    if data == "m":
        return edit(cid, msg, *menu_view(u))
    if data == "fl":
        return edit(cid, msg, *list_view(u))
    if data == "pa":
        u["paused"] = not u.get("paused")
        return edit(cid, msg, *menu_view(u))
    if data == "sa":
        send(cid, "🔎 در حال بررسی…")
        n = scan(s, only=u)
        return send(cid, f"✅ بررسی تمام شد. آگهی جدید: {n}", [[btn("🔙 منو", "m")]])
    if data == "fn":
        return wiz_start(u)
    if k in ("wc", "wx", "ws", "wo", "wcancel"):
        return on_wizard_cb(u, msg, data)

    if cid == ADMIN_ID:
        if data == "ul":
            return edit(cid, msg, *users_view(s))
        if k in ("u", "ub", "ud"):
            x = s["users"].get(rest)
            if not x or rest == ADMIN_ID:
                return edit(cid, msg, *users_view(s))
            if k == "u":
                return edit(cid, msg, *user_view(x))
            if k == "ub":
                x["banned"] = not x.get("banned")
                return edit(cid, msg, *user_view(x))
            del s["users"][rest]
            return edit(cid, msg, *users_view(s))

    parts = rest.split(":")
    f = getf(u, parts[0]) if parts[0] else None
    if not f:
        return edit(cid, msg, *list_view(u))
    if k == "f":
        return edit(cid, msg, *detail_view(f))
    if k == "ft":
        f["on"] = not f.get("on")
        return edit(cid, msg, *detail_view(f))
    if k == "fd":
        return edit(cid, msg, f"🗑 «{esc(f['name'])}» حذف شود؟",
                    [[btn("بله، حذف", f"fdy:{f['id']}"), btn("نه", f"f:{f['id']}")]])
    if k == "fdy":
        u["filters"].remove(f)
        return edit(cid, msg, *list_view(u))
    if k == "fs":
        send(cid, f"🔎 جستجوی «{esc(f['name'])}»…")
        preview(u, f)
        return send(cid, *detail_view(f))
    if k == "fe" and len(parts) > 1:
        prompts = {
            "min": "✏️ حداقل قیمت (میلیون تومان، 0 = بدون محدودیت):",
            "max": "✏️ حداکثر قیمت (میلیون تومان، 0 = بدون محدودیت):",
            "q": "✏️ عبارت‌های جستجو (هر خط یکی، «-» = همه آگهی‌های دسته):",
            "x": "✏️ کلمات حذفی (با ویرگول جدا کن، «-» = هیچ):",
        }
        if parts[1] in prompts:
            u["wait"] = {"act": "e_" + parts[1], "fid": f["id"]}
            return send(cid, prompts[parts[1]])


def on_msg(u, m):
    cid = u["id"]
    text = (m.get("text") or "").strip()
    if not text:
        return
    if text.startswith("/"):
        cmd = text.split()[0].split("@")[0].lower()
        u["wait"] = None
        if cmd == "/list":
            return send(cid, *list_view(u))
        if cmd == "/new":
            return wiz_start(u)
        if cmd == "/cancel":
            send(cid, "لغو شد.")
        return send(cid, *menu_view(u))
    w = u.get("wait")
    if not w:
        return send(cid, *menu_view(u))
    return handle_wait(u, w, text)


def get_user(s, cid, frm):
    u = s["users"].get(cid)
    name = " ".join(x for x in [frm.get("first_name"),
                                ("@" + frm["username"]) if frm.get("username") else None] if x)
    if u is None:
        if cid != ADMIN_ID and sum(1 for k in s["users"] if k != ADMIN_ID) >= MAX_USERS:
            send(cid, "⚠️ ظرفیت ربات تکمیل است.")
            return None
        u = new_user(cid, name)
        s["users"][cid] = u
        if cid != ADMIN_ID:
            send(ADMIN_ID, f"👥 کاربر جدید: {esc(name or cid)} (<code>{cid}</code>)")
    if u.get("banned"):
        return None
    u["inactive"] = False
    if name:
        u["name"] = name
    return u


def handle(s, upd):
    if "callback_query" in upd:
        cq = upd["callback_query"]
        msg = cq.get("message") or {}
        if msg.get("chat", {}).get("type") != "private":
            return
        cid, frm = str(cq["from"]["id"]), cq["from"]
        u = get_user(s, cid, frm)
        if not u:
            return
        data = cq.get("data", "")
        if data.startswith("fo:"):
            f = getf(u, data[3:])
            if f:
                f["on"] = False
            tg("answerCallbackQuery", callback_query_id=cq["id"], text="⏸ جستجو متوقف شد")
            return
        tg("answerCallbackQuery", callback_query_id=cq["id"])
        on_cb(s, u, msg, data)
    elif "message" in upd:
        m = upd["message"]
        if m["chat"].get("type") != "private":
            return
        cid = str(m["chat"]["id"])
        u = get_user(s, cid, m.get("from", {}))
        if not u:
            return
        on_msg(u, m)


def main():
    t0 = time.time()
    s = load_state()
    try:
        if time.time() - s.get("last_scan", 0) > SCAN_GAP:
            time.sleep(random.uniform(1, 5))
            try:
                print("sent:", scan(s))
            except Exception as e:
                print("scan error", repr(e))
        while time.time() - t0 < RUN_SECONDS:
            left = RUN_SECONDS - (time.time() - t0)
            r = tg("getUpdates", offset=s["offset"],
                   timeout=int(max(1, min(20, left))),
                   allowed_updates=["message", "callback_query"])
            if r is None:
                time.sleep(3)
                continue
            for upd in r:
                s["offset"] = upd["update_id"] + 1
                try:
                    handle(s, upd)
                except Exception as e:
                    print("handler error", repr(e))
    finally:
        save_state(s)


if __name__ == "__main__":
    main()