"""臨時：比較 Travelpayouts 各種查詢方式的資料量（查完會刪掉）。"""
import json, os, urllib.parse, urllib.request

TOKEN = os.environ["TRAVELPAYOUTS_TOKEN"]

def get(path, **params):
    url = "https://api.travelpayouts.com" + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"X-Access-Token": TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"error": f"HTTP {e.code} {e.read()[:150]}"}

def count(res):
    d = res.get("data")
    if isinstance(d, list): return len(d)
    if isinstance(d, dict): return sum(len(v) if isinstance(v, (list, dict)) else 1 for v in d.values())
    return res.get("error") or res

for dest in ["TYO", "LON", "PAR"]:
    print("=" * 10, dest)
    tests = {
        "v3 prices_for_dates 來回 2027-03": get("/aviasales/v3/prices_for_dates", origin="TPE", destination=dest, departure_at="2027-03", one_way="false", unique="false", limit=1000, currency="twd"),
        "v3 prices_for_dates 單程去 2027-03": get("/aviasales/v3/prices_for_dates", origin="TPE", destination=dest, departure_at="2027-03", one_way="true", unique="false", limit=1000, currency="twd"),
        "v3 prices_for_dates 單程回 2027-03": get("/aviasales/v3/prices_for_dates", origin=dest, destination="TPE", departure_at="2027-03", one_way="true", unique="false", limit=1000, currency="twd"),
        "v3 grouped_prices 依出發日 2027-03": get("/aviasales/v3/grouped_prices", origin="TPE", destination=dest, departure_at="2027-03", group_by="departure_at", currency="twd"),
        "v3 grouped_prices 依月份 整年": get("/aviasales/v3/grouped_prices", origin="TPE", destination=dest, group_by="month", currency="twd"),
        "v1 prices/calendar 2027-03": get("/v1/prices/calendar", origin="TPE", destination=dest, depart_date="2027-03", calendar_type="departure_date", currency="twd"),
        "v2 prices/month-matrix 2027-03": get("/v2/prices/month-matrix", origin="TPE", destination=dest, month="2027-03-01", currency="twd", show_to_affiliates="true"),
        "v3 prices_for_dates 整年不限月 來回": get("/aviasales/v3/prices_for_dates", origin="TPE", destination=dest, one_way="false", unique="false", limit=1000, currency="twd"),
    }
    for name, res in tests.items():
        print(f"{name}: {count(res)}")
        d = res.get("data")
        sample = d[0] if isinstance(d, list) and d else (next(iter(d.items())) if isinstance(d, dict) and d else None)
        if sample: print("   例：", json.dumps(sample, ensure_ascii=False)[:260])
