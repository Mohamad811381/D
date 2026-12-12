import os, re, json, time, random, html
import requests

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = str(os.environ["CHAT_ID"])
PROXY = os.environ.get("PROXY")
PROXIES = {"http": PROXY, "https": PROXY} if PROXY else None

DEFAULT_CITY_ID = os.environ.get("CITY_ID", "1785481625")   # ← همان CITY_ID قبلی
RUN_SECONDS = int(os.environ.get("RUN_SECONDS", "270"))
SCAN_GAP = 240
MAX_PER_RUN = 15
DROP_RATIO = 0.97
STATE_FILE = "state.json"
OLD_SEEN = "seen.json"
DEFAULT_EXCLUDE = ["قاب", "کاور", "گلس", "محافظ", "شارژر", "اجاره",
                   "خراب", "سوخته", "کپی", "فیک", "کلون"]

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


# ---------------- state ----------------
def load_state():
    if os.path.exists(STATE_FILE):
        s = json.load(open(STATE_FILE, encoding="utf-8"))
    else:
        s = {
            "offset": 0, "paused": False, "wait": None, "next_id": 2,
            "last_scan": 0, "fails": 0, "warned": False, "seen": {},
            "filters": [{
                "id": 1, "name": "آیفون 15/16 پرو",
                "queries": ["آیفون 15 پرو", "آیفون 16 پرو"],
                "city": DEFAULT_CITY_ID, "cat": "mobile-phones",
                "min": 180_000_000, "max": 290_000_000,
                "exclude": list(DEFAULT_EXCLUDE),
                "must": [r"(15|16)\s*(pro|پرو)"], "on": True,
            }],
        }
        if os.path.exists(OLD_SEEN):
            now = int(time.time())
            for t in json.load(open(OLD_SEEN)):
                s["seen"][t] = {"p": None, "t": now}
    return s


def save_state(s):
    cut = time.time() - 60 * 86400
    s["seen"] = {k: v for k, v in s["seen"].items() if v.get("t", 0) > cut}
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, separators=(",", ":"))


def getf(s, fid):
    for f in s["filters"]:
        if str(f["id"]) == str(fid):
            return f
    return None


# ---------------- telegram ----------------
def tg(method, **params):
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
            if r.status_code == 400:
                print("tg 400", method, r.text[:150])
                return None
            print("tg", method, r.status_code, r.text[:150])
        except requests.RequestException as e:
            print("tg error", method, e)
        time.sleep(2 * (attempt + 1))
    return None


def send(text, kb=None):
    p = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
         "disable_web_page_preview": True}
    if kb:
        p["reply_markup"] = {"inline_keyboard": kb}
    return tg("sendMessage", **p)


def edit(msg, text, kb=None):
    p = {"chat_id": CHAT_ID, "message_id": msg["message_id"], "text": text,
         "parse_mode": "HTML", "disable_web_page_preview": True}
    if kb:
        p["reply_markup"] = {"inline_keyboard": kb}
    return tg("editMessageText", **p)


def alert(p, f, drop_from=None, head=None):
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
        kb.append([btn("⏸ توقف این فیلتر", f"fo:{f['id']}")])
    if p.get("img"):
        r = tg("sendPhoto", chat_id=CHAT_ID, photo=p["img"], caption=text,
               parse_mode="HTML", reply_markup={"inline_keyboard": kb})
        if r:
            return True
    return bool(send(text, kb))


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
        "city_ids": [f.get("city") or DEFAULT_CITY_ID],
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


def fetch(f):
    out, errs, seen_tok = [], 0, set()
    for i, q in enumerate(f["queries"]):
        if i:
            time.sleep(random.uniform(2, 4))
        data = divar_search(f, q)
        if data is None:
            errs += 1
            if BLOCKED:
                break
            continue
        for p in parse(data):
            if p["token"] in seen_tok:
                continue
            seen_tok.add(p["token"])
            if matches(f, p):
                out.append(p)
    return out, errs


def scan(s, manual=False):
    global BLOCKED
    BLOCKED = False
    s["last_scan"] = time.time()
    queue, queued, errs, total_q = [], set(), 0, 0
    for f in s["filters"]:
        if not f.get("on"):
            continue
        items, e = fetch(f)
        errs += e
        total_q += len(f["queries"])
        for p in items:
            if p["token"] in queued:
                continue
            old = s["seen"].get(p["token"])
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
        time.sleep(random.uniform(2, 4))

    sent = 0
    for f, p, o in queue[:MAX_PER_RUN]:
        if alert(p, f, o):
            s["seen"][p["token"]] = {"p": p["price"], "t": int(time.time())}
            sent += 1
        time.sleep(random.uniform(4, 7) if len(queue) > 5 else random.uniform(2, 3))

    if total_q and errs >= total_q:
        s["fails"] = s.get("fails", 0) + 1
        if s["fails"] >= 3 and not s.get("warned"):
            send("⚠️ دیوار چند بار پشت سر هم جواب نداد (شاید IP بسته شده).")
            s["warned"] = True
    elif total_q:
        s["fails"] = 0
        s["warned"] = False
    return sent


def preview(f, n=8):
    global BLOCKED
    BLOCKED = False
    items, errs = fetch(f)
    if not items:
        send("نتیجه‌ای پیدا نشد." + (" (دیوار جواب نداد)" if errs else ""))
        return 0
    for p in items[:n]:
        alert(p, f, head="🔎 <b>نتیجه</b>")
        time.sleep(random.uniform(1.5, 2.5))
    if len(items) > n:
        send(f"… و {len(items) - n} آگهی دیگر")
    return len(items)


def init_filter(s, f, show=5):
    global BLOCKED
    BLOCKED = False
    items, errs = fetch(f)
    now = int(time.time())
    for i, p in enumerate(items):
        if i < show:
            alert(p, f, head="🔎 <b>نتیجه</b>")
            time.sleep(random.uniform(1.5, 2.5))
        s["seen"][p["token"]] = {"p": p["price"], "t": now}
    if items:
        send(f"✅ ذخیره شد. {len(items)} آگهی فعلی پیدا شد؛ از این به بعد فقط آگهی‌های جدید و کاهش قیمت می‌آید.")
    else:
        send("✅ ذخیره شد. فعلاً آگهی‌ای پیدا نشد" + (" (دیوار جواب نداد)." if errs else "."))


# ---------------- views ----------------
def menu_view(s):
    n_on = sum(1 for f in s["filters"] if f.get("on"))
    st = "⏸ متوقف" if s.get("paused") else "✅ فعال"
    text = (f"🤖 <b>ربات دیوار</b>\nوضعیت: {st}\n"
            f"فیلترها: {n_on} فعال از {len(s['filters'])}")
    kb = [[btn("📋 فیلترها", "fl"), btn("➕ جستجوی جدید", "fn")],
          [btn("🔎 بررسی فوری همه", "sa"),
           btn("▶️ ادامه" if s.get("paused") else "⏸ توقف کل ربات", "pa")]]
    return text, kb


def list_view(s):
    kb = [[btn(("✅ " if f["on"] else "⏸ ") + f["name"], f"f:{f['id']}")]
          for f in s["filters"]]
    kb.append([btn("➕ جستجوی جدید", "fn"), btn("🔙 منو", "m")])
    text = "📋 <b>فیلترها</b>\nروی هرکدام بزن تا تنظیمش کنی" if s["filters"] else "هیچ فیلتری نیست."
    return text, kb


def detail_view(f):
    lo = fm(f["min"]) if f.get("min") else "—"
    hi = fm(f["max"]) if f.get("max") else "—"
    ex = "، ".join(f.get("exclude") or []) or "ندارد"
    q = " | ".join(f["queries"])
    text = (f"📌 <b>{esc(f['name'])}</b>\n"
            f"وضعیت: {'✅ فعال' if f.get('on') else '⏸ غیرفعال'}\n"
            f"🔎 {esc(q)}\n💰 {lo} تا {hi} میلیون تومان\n"
            f"📂 {'موبایل' if f.get('cat') else 'همه دسته‌ها'}\n🚫 {esc(ex)}")
    if f.get("must"):
        text += f"\n🎯 الگوی عنوان: <code>{esc(' | '.join(f['must']))}</code>"
    i = f["id"]
    kb = [
        [btn("⏸ غیرفعال کن" if f.get("on") else "▶️ فعال کن", f"ft:{i}"),
         btn("🔎 نتایج الان", f"fs:{i}")],
        [btn("✏️ حداقل", f"fe:{i}:min"), btn("✏️ حداکثر", f"fe:{i}:max")],
        [btn("✏️ عبارت‌ها", f"fe:{i}:q"), btn("✏️ کلمات حذفی", f"fe:{i}:x")],
        [btn("🗑 حذف", f"fd:{i}"), btn("🔙 فیلترها", "fl")],
    ]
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


def mkfilter(d, fid):
    return {"id": fid, "name": d["queries"][0][:30], "queries": d["queries"],
            "city": DEFAULT_CITY_ID, "cat": d.get("cat"), "min": d.get("min"),
            "max": d.get("max"), "exclude": d.get("exclude", []), "must": [],
            "on": True}


# ---------------- wizard ----------------
def wiz_start(s):
    s["wait"] = {"act": "w_q", "d": {}}
    send("🔎 چی دنبالش بگردم؟\nهر عبارت را در یک خط بنویس (مثلا: <code>پلی استیشن 5</code>)\n/cancel برای لغو")


def wiz_confirm(s, d):
    s["wait"] = {"act": "w_done", "d": d}
    text = detail_view(mkfilter(d, 0))[0]
    send(text, [[btn("✅ ذخیره و پایش دائم", "ws")],
                [btn("🔎 فقط یک‌بار نشان بده", "wo")],
                [btn("❌ لغو", "wcancel")]])


def on_wizard_cb(s, msg, data):
    w = s.get("wait") or {}
    d = w.get("d", {})
    if data == "wcancel":
        s["wait"] = None
        return edit(msg, *menu_view(s))
    if data.startswith("wc:") and w.get("act") == "w_cat":
        d["cat"] = "mobile-phones" if data == "wc:m" else None
        s["wait"] = {"act": "w_min", "d": d}
        return send("💰 حداقل قیمت (میلیون تومان، 0 = بدون محدودیت):")
    if data.startswith("wx:") and w.get("act") == "w_x":
        d["exclude"] = list(DEFAULT_EXCLUDE) if data == "wx:d" else []
        return wiz_confirm(s, d)
    if data == "ws" and w.get("act") == "w_done":
        f = mkfilter(d, s["next_id"])
        s["next_id"] += 1
        s["filters"].append(f)
        s["wait"] = None
        send("⏳ در حال اولین جستجو…")
        init_filter(s, f)
        return send(*detail_view(f))
    if data == "wo" and w.get("act") == "w_done":
        s["wait"] = None
        send("⏳ در حال جستجو…")
        preview(mkfilter(d, 0))
        return send(*menu_view(s))


def handle_wait(s, w, text):
    act, d = w["act"], w.get("d", {})
    if act == "w_q":
        qs = [x.strip() for x in text.split("\n") if x.strip()][:4]
        if not qs:
            return send("یک عبارت بفرست.")
        d["queries"] = qs
        s["wait"] = {"act": "w_cat", "d": d}
        return send("📂 دسته؟", [[btn("📱 موبایل", "wc:m"), btn("🌐 همه دسته‌ها", "wc:a")]])
    if act == "w_min":
        v = parse_million(text)
        if v is False:
            return send("یک عدد بفرست (میلیون تومان). برای بدون محدودیت 0.")
        d["min"] = v
        s["wait"] = {"act": "w_max", "d": d}
        return send("💰 حداکثر قیمت (میلیون تومان، 0 = بدون محدودیت):")
    if act == "w_max":
        v = parse_million(text)
        if v is False:
            return send("یک عدد بفرست (میلیون تومان). برای بدون محدودیت 0.")
        if v and d.get("min") and v < d["min"]:
            return send("حداکثر نباید کمتر از حداقل باشد.")
        d["max"] = v
        s["wait"] = {"act": "w_x", "d": d}
        return send("🚫 کلمات حذفی را با ویرگول جدا کن، یا یکی از دکمه‌ها:",
                    [[btn("پیش‌فرض", "wx:d"), btn("بدون حذف", "wx:n")]])
    if act == "w_x":
        d["exclude"] = split_words(text)
        return wiz_confirm(s, d)
    if act.startswith("e_"):
        f = getf(s, w.get("fid"))
        if not f:
            s["wait"] = None
            return send("فیلتر پیدا نشد.")
        fld = act[2:]
        if fld in ("min", "max"):
            v = parse_million(text)
            if v is False:
                return send("یک عدد بفرست (میلیون تومان).")
            if fld == "max" and v and f.get("min") and v < f["min"]:
                return send("حداکثر نباید کمتر از حداقل باشد.")
            if fld == "min" and v and f.get("max") and v > f["max"]:
                return send("حداقل نباید بیشتر از حداکثر باشد.")
            f[fld] = v
        elif fld == "q":
            qs = [x.strip() for x in text.split("\n") if x.strip()][:4]
            if not qs:
                return send("یک عبارت بفرست.")
            f["queries"], f["name"], f["must"] = qs, qs[0][:30], []
        elif fld == "x":
            f["exclude"] = split_words(text)
        s["wait"] = None
        return send(*detail_view(f))


# ---------------- handlers ----------------
def on_cb(s, msg, data):
    k, _, rest = data.partition(":")
    if data == "m":
        return edit(msg, *menu_view(s))
    if data == "fl":
        return edit(msg, *list_view(s))
    if data == "pa":
        s["paused"] = not s.get("paused")
        return edit(msg, *menu_view(s))
    if data == "sa":
        send("🔎 در حال بررسی…")
        n = scan(s, manual=True)
        return send(f"✅ بررسی تمام شد. آگهی جدید: {n}", [[btn("🔙 منو", "m")]])
    if data == "fn":
        return wiz_start(s)
    if k in ("wc", "wx", "ws", "wo", "wcancel"):
        return on_wizard_cb(s, msg, data)

    parts = rest.split(":")
    f = getf(s, parts[0]) if parts[0] else None
    if not f:
        return edit(msg, *list_view(s))
    if k == "f":
        return edit(msg, *detail_view(f))
    if k == "ft":
        f["on"] = not f.get("on")
        return edit(msg, *detail_view(f))
    if k == "fd":
        return edit(msg, f"🗑 فیلتر «{esc(f['name'])}» حذف شود؟",
                    [[btn("بله، حذف", f"fdy:{f['id']}"), btn("نه", f"f:{f['id']}")]])
    if k == "fdy":
        s["filters"].remove(f)
        return edit(msg, *list_view(s))
    if k == "fs":
        send(f"🔎 جستجوی «{esc(f['name'])}»…")
        preview(f)
        return send(*detail_view(f))
    if k == "fe" and len(parts) > 1:
        prompts = {
            "min": "✏️ حداقل قیمت (میلیون تومان، 0 = بدون محدودیت):",
            "max": "✏️ حداکثر قیمت (میلیون تومان، 0 = بدون محدودیت):",
            "q": "✏️ عبارت‌های جستجو (هر خط یکی):",
            "x": "✏️ کلمات حذفی (با ویرگول جدا کن، «-» = هیچ):",
        }
        if parts[1] in prompts:
            s["wait"] = {"act": "e_" + parts[1], "fid": f["id"]}
            return send(prompts[parts[1]])


def on_msg(s, m):
    text = (m.get("text") or "").strip()
    if not text:
        return
    if text.startswith("/"):
        cmd = text.split()[0].split("@")[0].lower()
        s["wait"] = None
        if cmd == "/list":
            return send(*list_view(s))
        if cmd == "/new":
            return wiz_start(s)
        if cmd == "/cancel":
            send("لغو شد.")
        return send(*menu_view(s))
    w = s.get("wait")
    if not w:
        return send(*menu_view(s))
    return handle_wait(s, w, text)


def handle(s, u):
    if "callback_query" in u:
        cq = u["callback_query"]
        if str(cq["from"]["id"]) != CHAT_ID:
            return
        data = cq.get("data", "")
        if data.startswith("fo:"):
            f = getf(s, data[3:])
            if f:
                f["on"] = False
            tg("answerCallbackQuery", callback_query_id=cq["id"], text="⏸ فیلتر متوقف شد")
            return
        tg("answerCallbackQuery", callback_query_id=cq["id"])
        on_cb(s, cq["message"], data)
    elif "message" in u:
        m = u["message"]
        if str(m["chat"]["id"]) != CHAT_ID:
            return
        on_msg(s, m)


def main():
    t0 = time.time()
    s = load_state()
    try:
        if not s.get("paused") and time.time() - s.get("last_scan", 0) > SCAN_GAP:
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
            for u in r:
                s["offset"] = u["update_id"] + 1
                try:
                    handle(s, u)
                except Exception as e:
                    print("handler error", repr(e))
    finally:
        save_state(s)


if __name__ == "__main__":
    main()