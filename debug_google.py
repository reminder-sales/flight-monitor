"""臨時診斷：找出 Google Flights 頁面裡航班價格的位置（查完會刪掉）。"""
import json, re, time
from fast_flights import FlightQuery, Passengers, create_query, fetch_flights_html
from selectolax.lexbor import LexborHTMLParser

def shape(x, depth=0, maxd=3):
    if depth > maxd: return "…"
    if isinstance(x, list): return "[" + ", ".join(shape(i, depth + 1, maxd) for i in x[:10]) + (", …" if len(x) > 10 else "") + f"]#{len(x)}"
    if isinstance(x, str): return repr(x[:12])
    if x is None: return "N"
    return str(x)[:8]

def find_paths(x, pred, path=(), out=None, limit=8):
    if out is None: out = []
    if len(out) >= limit: return out
    if pred(x): out.append(path)
    if isinstance(x, list):
        for i, v in enumerate(x): find_paths(v, pred, path + (i,), out, limit)
    return out

def get(x, path):
    for i in path: x = x[i]
    return x

for trip, legs in [("round-trip", [("2027-03-01", "TPE", "NRT"), ("2027-03-06", "NRT", "TPE")]),
                   ("one-way", [("2027-03-01", "TPE", "NRT")])]:
    query = create_query(flights=[FlightQuery(date=d, from_airport=a, to_airport=b) for d, a, b in legs],
                         trip=trip, passengers=Passengers(adults=1), currency="TWD", language="zh-TW",
                         checked_bags=1, carry_on_bags=1)
    for attempt in range(3):
        html = fetch_flights_html(query)
        if "Verifying" not in html[:400]: break
        print("verifying page, retry"); time.sleep(10)
    print("=" * 30, trip, len(html))
    p = LexborHTMLParser(html)
    for s in p.css("script"):
        cls = s.attributes.get("class") or ""
        txt = s.text() or ""
        if "AF_initDataCallback" not in txt: continue
        key = re.search(r"key:\s*'([^']+)'", txt)
        print(f"--- script class={cls} key={key.group(1) if key else None} len={len(txt)}")
        try:
            data = txt.split("data:", 1)[1].rsplit(", sideChannel", 1)[0]
            payload = json.loads(data)
        except Exception as e:
            try:
                data = txt.split("data:", 1)[1].rsplit(",", 1)[0]; payload = json.loads(data)
            except Exception as e2:
                print("  json fail", e2, txt[:200]); continue
        print("  shape", shape(payload, maxd=2)[:600])
        dates = find_paths(payload, lambda v: v == [2027, 3, 1])
        tpe = find_paths(payload, lambda v: v == "TPE")
        print("  [2027,3,1] at", dates[:5])
        print("  'TPE' at", tpe[:5])
        if dates:
            d = dates[0]
            for cut in range(len(d) - 1, max(len(d) - 6, 0), -1):
                print(f"  ancestor depth {cut}:", shape(get(payload, d[:cut]), maxd=2)[:500])
    # 也印出 HTML 中看得到的價格文字
    prices = re.findall(r"\$[\d,]{4,8}|NT\$\s?[\d,]{3,8}|TWD\s?[\d,]{3,8}", html)
    print("price-like text:", prices[:15])
    time.sleep(4)
