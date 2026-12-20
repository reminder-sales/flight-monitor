"""臨時診斷：印出 Google Flights 回應的結構（查完會刪掉）。"""
import json, re, time
from fast_flights import FlightQuery, Passengers, create_query, fetch_flights_html
from fast_flights.parser import parse_js
from selectolax.lexbor import LexborHTMLParser

def q(trip, legs, bags):
    return create_query(flights=[FlightQuery(date=d, from_airport=a, to_airport=b) for d, a, b in legs],
                        trip=trip, passengers=Passengers(adults=1), currency="TWD", language="zh-TW",
                        checked_bags=bags, carry_on_bags=bags)

cases = [
    ("one-way 無行李", q("one-way", [("2027-03-01", "TPE", "NRT")], 0)),
    ("one-way 含行李", q("one-way", [("2027-03-01", "TPE", "NRT")], 1)),
    ("round-trip 無行李", q("round-trip", [("2027-03-01", "TPE", "NRT"), ("2027-03-06", "NRT", "TPE")], 0)),
    ("round-trip 含行李", q("round-trip", [("2027-03-01", "TPE", "NRT"), ("2027-03-06", "NRT", "TPE")], 1)),
    ("multi-city 無行李", q("multi-city", [("2027-03-01", "TPE", "HND"), ("2027-03-06", "HND", "TSA")], 0)),
]
def shape(x, depth=0):
    if depth > 2: return "…"
    if isinstance(x, list): return "[" + ", ".join(shape(i, depth + 1) for i in x[:12]) + (", …" if len(x) > 12 else "") + f"]#{len(x)}"
    if isinstance(x, str): return "s"
    if x is None: return "N"
    return type(x).__name__[0]

for name, query in cases:
    print("=" * 20, name)
    try:
        html = fetch_flights_html(query)
    except Exception as e:
        print("fetch error", e); continue
    p = LexborHTMLParser(html)
    t = p.css_first("title")
    print("len", len(html), "title", t.text() if t else None)
    print("consent" in html.lower(), "ds:1" in html, "sorry" in html.lower())
    ids = sorted(set(re.findall(r"class=\"ds:(\d+)\"", html)))
    print("ds scripts", ids)
    s = p.css_first(r"script.ds\:1")
    if not s:
        print(html[:600].replace("\n", " ")); continue
    js = s.text()
    data = js.split("data:", 1)[1].rsplit(",", 1)[0]
    print("tail", data[-80:])
    try:
        payload = json.loads(data)
        print("payload", shape(payload))
        if len(payload) > 3 and payload[3]: print("p3", shape(payload[3]))
        if len(payload) > 2 and payload[2]: print("p2", shape(payload[2]))
    except Exception as e:
        print("json error", e, data[:300])
    try:
        r = parse_js(js); print("parsed OK", len(r), [f.price for f in r[:5]])
    except Exception as e:
        print("parse error", type(e).__name__, e)
    time.sleep(3)
