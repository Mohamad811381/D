import os, re, json, time, random, sys
import requests

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]
PROXY = os.environ.get("PROXY")  # مثلا http://127.0.0.1:10809
PROXIES = {"http": PROXY, "https": PROXY} if PROXY else None

CITY_ID = "6"            # ← آیدی شهر شیراز (پایین توضیح دادم)
MIN_PRICE = 180_000_000   # تومان
MAX_PRICE = 290_000_000
QUERIES = ["آیفون 15 پرو", "آیفون 16 پرو"]
SEEN_FILE = "seen.json"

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
MODEL_RE = re.compile(r"(15|16)\s*(pro|پرو)", re.I)


def norm(s):
    return (s or "").translate(FA)


def price_from_text(text):
    t = norm(text).replace("٫", "").replace(",", "")
    m = re.search(r"\d{6,}", t)
    return int(m.group()) if m else None


def search(query):
    body = {
        "city_ids": [CITY_ID],
        "pagination_data": {
            "@type": "type.googleapis.com/post_list.PaginationData",
            "page": 1, "layer_page": 1,
        },
        "search_data": {
            "query": query,
            "form_data": {"data": {
                "category": {"str": {"value": "mobile-phones"}},
                "price": {"number_range": {
                    "minimum": str(MIN_PRICE), "maximum": str(MAX_PRICE)}},
            }},
        },
    }
    r = requests.post(API, json=body, headers=HEADERS, timeout=20)
    if r.status_code != 200:
        print("divar status", r.status_code, r.text[:200])
        sys.exit(0)
    return r.json()


def parse(data):
    out = []
    for w in data.get("list_widgets", []):
        d = w.get("data", {})
        token = d.get("token") or d.get("action", {}).get("payload", {}).get("token")
        title = d.get("title", "")
        if not token or not title:
            continue
        price_txt = d.get("middle_description_text", "")
        out.append({
            "token": token,
            "title": title,
            "price_txt": price_txt,
            "price": price_from_text(price_txt),
            "place": d.get("bottom_description_text", ""),
        })
    return out


def tg(text):
    for attempt in range(4):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                json={"chat_id": CHAT_ID, "text": text},
                timeout=20,
                proxies=PROXIES,
            )
            if r.status_code == 200:
                return True
            if r.status_code == 429:
                time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
                continue
            print("tg status", r.status_code, r.text[:200])
        except requests.RequestException as e:
            print("tg error", e)
        time.sleep(3 * (attempt + 1))
    return False


def main():
    time.sleep(random.uniform(1, 5))
    seen = set(json.load(open(SEEN_FILE))) if os.path.exists(SEEN_FILE) else set()
    new = {}

    for q in QUERIES:
        for p in parse(search(q)):
            if p["token"] in seen or p["token"] in new:
                continue
            if not MODEL_RE.search(norm(p["title"])):
                continue
            if p["price"] and not (MIN_PRICE <= p["price"] <= MAX_PRICE):
                continue
            new[p["token"]] = p
        time.sleep(random.uniform(2, 4))

    sent = 0
    MAX_PER_RUN = 15
    for t, p in list(new.items())[:MAX_PER_RUN]:
        ok = tg(f"📱 {p['title']}\n💰 {p['price_txt']}\n📍 {p['place']}\n"
                f"https://divar.ir/v/{t}")
        if ok:
            seen.add(t)
            sent += 1
            json.dump(sorted(seen), open(SEEN_FILE, "w"))
        time.sleep(random.uniform(4, 7) if len(new) > 5 else random.uniform(2, 3))

    print("new:", len(new), "sent:", sent)


if __name__ == "__main__":
    main()