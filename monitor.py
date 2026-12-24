#!/usr/bin/env python3
"""機票監控：定時查 Travelpayouts（Aviasales）票價，價格低於「年度平均 − 2 個標準差」就推播通知。

完全不用 AI、不花 Token。由 GitHub Actions 每天自動執行兩次。

用法：
    python monitor.py                # 正常執行（查價、存檔、需要時通知）
    python monitor.py --test-notify  # 只發一則測試通知，確認手機收得到
    python monitor.py --probe        # 查一個月份，印出 API 回傳的樣子（檢查用，不存檔）
    python monitor.py --fake         # 用假價格跑一次（不連網，測試用）

需要環境變數 TRAVELPAYOUTS_TOKEN（存在 GitHub Secrets）。
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import random
import re
import smtplib
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
PRICES = DATA / "prices.csv"
STATE = DATA / "state.json"
OUTBOX = ROOT / "outbox.json"  # 等網頁更新後才發的通知（不存進 repo）
SUMMARY = DATA / "summary.json"
TZ = dt.timezone(dt.timedelta(hours=8))  # 台灣時間
API = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"

CSV_FIELDS = [
    "checked_at", "point", "depart", "return", "price", "airlines", "stops", "airports", "link",
]

AIRLINES = {
    # 台灣
    "BR": "長榮航空", "CI": "中華航空", "JX": "星宇航空", "IT": "台灣虎航", "AE": "華信航空", "B7": "立榮航空",
    # 日本
    "JL": "日本航空", "NH": "全日空", "MM": "樂桃航空", "GK": "捷星日本", "IJ": "春秋航空日本",
    "BC": "天馬航空", "HD": "AIRDO", "6J": "Solaseed", "NU": "日本越洋航空", "ZG": "ZIPAIR",
    # 韓國
    "KE": "大韓航空", "OZ": "韓亞航空", "7C": "濟州航空", "TW": "德威航空", "LJ": "真航空",
    "ZE": "易斯達航空", "BX": "釜山航空", "RS": "首爾航空",
    # 港澳、中國
    "CX": "國泰航空", "UO": "香港快運", "HX": "香港航空", "HB": "大灣區航空", "NX": "澳門航空",
    "CA": "中國國際航空", "MU": "東方航空", "CZ": "南方航空", "FM": "上海航空", "ZH": "深圳航空",
    "HU": "海南航空", "MF": "廈門航空", "3U": "四川航空", "9C": "春秋航空", "SC": "山東航空",
    "HO": "吉祥航空", "GS": "天津航空", "KN": "中國聯合航空",
    # 東南亞
    "SQ": "新加坡航空", "TR": "酷航", "3K": "捷星亞洲", "TG": "泰國航空", "FD": "泰國亞航",
    "SL": "泰獅航", "VZ": "泰越捷", "WE": "泰國微笑航空", "VN": "越南航空", "VJ": "越捷航空",
    "QH": "越竹航空", "MH": "馬來西亞航空", "AK": "亞洲航空", "D7": "亞航長途", "OD": "峇迪航空",
    "PR": "菲律賓航空", "5J": "宿霧太平洋", "Z2": "菲律賓亞航", "GA": "印尼鷹航", "QZ": "印尼亞航",
    "BI": "汶萊航空",
    # 中東、南亞
    "EK": "阿聯酋航空", "QR": "卡達航空", "EY": "阿提哈德航空", "TK": "土耳其航空", "PC": "飛馬航空",
    "AI": "印度航空", "6E": "IndiGo", "UL": "斯里蘭卡航空", "SV": "沙烏地航空", "GF": "海灣航空",
    "WY": "阿曼航空", "FZ": "杜拜航空", "KU": "科威特航空",
    # 歐洲
    "KL": "荷蘭皇家航空", "AF": "法國航空", "BA": "英國航空", "LH": "漢莎航空", "LX": "瑞士航空",
    "OS": "奧地利航空", "SN": "布魯塞爾航空", "AY": "芬蘭航空", "SK": "北歐航空", "TP": "葡萄牙航空",
    "IB": "西班牙國家航空", "AZ": "義大利航空 ITA", "LO": "波蘭航空", "EI": "愛爾蘭航空",
    "VS": "維珍航空", "U2": "易捷航空", "FR": "瑞安航空", "W6": "威茲航空", "VY": "伏林航空",
    "EW": "歐洲之翼", "DY": "挪威航空", "A3": "愛琴海航空", "OK": "捷克航空", "LG": "盧森堡航空",
    "SU": "俄羅斯航空",
    # 美洲、大洋洲
    "AA": "美國航空", "DL": "達美航空", "UA": "聯合航空", "AC": "加拿大航空", "AS": "阿拉斯加航空",
    "QF": "澳洲航空", "JQ": "捷星航空", "NZ": "紐西蘭航空", "VA": "維珍澳洲",
}


def airline_name(code: str) -> str:
    """航空公司代碼 → 「名稱（代碼）」，查不到就只顯示代碼。"""
    code = (code or "").strip()
    if not code:
        return ""
    return f"{AIRLINES[code]}（{code}）" if code in AIRLINES else code


# ---------------------------------------------------------------- 設定與任務

def load_config() -> dict:
    global MARKER
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    MARKER = str(cfg.get("aviasales_marker") or "").strip()
    aff = cfg.get("affiliates") or {}
    tc = aff.get("trip_com") or {}
    AFFILIATES["trs"] = str(aff.get("travelpayouts_trs") or "").strip()
    AFFILIATES["enable_trip_com"] = bool(aff.get("enable_trip_com"))
    AFFILIATES["trip_aid"] = str(tc.get("alliance_id") or "").strip()
    AFFILIATES["trip_sid"] = str(tc.get("sid") or "").strip()
    n = cfg.get("ntfy") or {}
    NTFY["server"] = str(n.get("server") or "https://ntfy.sh").rstrip("/")
    NTFY["topic"] = str(n.get("topic") or "").strip()
    SITE["url"] = site_url(cfg)
    return cfg


def site_url(cfg: dict) -> str:
    """網頁網址：config.yaml 的 site_url；沒填的話用 GitHub Pages 預設網址。"""
    if cfg.get("site_url"):
        return str(cfg["site_url"]).rstrip("/") + "/"
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return f"https://{owner.lower()}.github.io/{name}/"
    return ""


def build_points(cfg: dict) -> list[dict]:
    """每一種「出發城市 × 目的地」就是一個監控點（來回票）。"""
    points = []
    for d in cfg["destinations"]:
        dest = d["airport"].upper()
        max_stops = d["max_stops"] if "max_stops" in d else cfg.get("max_stops")
        stay = d.get("stay_days", cfg["dates"].get("stay_days", [3, 7]))
        for origin in [o.upper() for o in d.get("origins", cfg["origins"])]:
            points.append({
                "id": f"{origin}-{dest}",
                "name": d["name"],
                "dest": dest,
                "origin": origin,
                "max_stops": max_stops,
                "stay_min": min(stay),
                "stay_max": max(stay),
                "target_price": d.get("target_price"),
                "region": d.get("region", ""),
            })
    return points


def build_tasks(cfg: dict, points: list[dict], today: dt.date) -> list[tuple]:
    """每個監控點 × 每個月份 = 一次查詢（一次就拿到整個月每天的最低價）。"""
    months = []
    y, m = today.year, today.month
    for _ in range(cfg["dates"].get("months_ahead", 12) + 1):
        months.append(f"{y}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return [(p, month) for month in months for p in points]


def pick_batch(tasks: list, cursor: int, size: int) -> tuple[list, int]:
    """輪流查：每次接著上一次的位置往下查 size 筆。"""
    if not tasks:
        return [], 0
    size = min(size, len(tasks))
    start = cursor % len(tasks)
    batch = [tasks[(start + i) % len(tasks)] for i in range(size)]
    return batch, (start + size) % len(tasks)


# ---------------------------------------------------------------- 查價

def api_get(params: dict, path: str = API) -> dict:
    token = os.environ.get("TRAVELPAYOUTS_TOKEN", "").strip()
    if not token:
        raise RuntimeError("沒有設定 TRAVELPAYOUTS_TOKEN")
    url = path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"X-Access-Token": token, "Accept-Encoding": "identity"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:  # 查太快，等一下再試
                time.sleep(10 * (attempt + 1))
                continue
            body = e.read().decode("utf-8", "replace")[:200]
            raise RuntimeError(f"HTTP {e.code}: {body}") from None
    raise RuntimeError("重試後仍失敗")


TP = "https://api.travelpayouts.com"
# 同一份「其他人搜過的票價快取」的不同查法，各自撈到的日期不太一樣，合併起來資料比較多。
EXTRA_SOURCES = {
    "calendar": TP + "/v1/prices/calendar",      # 每個出發日的最低價日曆
    "cheap": TP + "/v1/prices/cheap",            # 最便宜的票（含轉機）
    "matrix": TP + "/v2/prices/month-matrix",    # 整個月的價格表
    "latest": TP + "/v2/prices/latest",          # 最近被搜尋到的價格
    "grouped": TP + "/aviasales/v3/grouped_prices",  # 依出發日分組的最低價
}


def _norm(t: dict) -> dict | None:
    """把各種查法的欄位統一成 v3 的格式。"""
    if not isinstance(t, dict):
        return None
    depart = t.get("departure_at") or t.get("depart_date") or ""
    ret = t.get("return_at") or t.get("return_date") or ""
    price = t.get("price") or t.get("value")
    if not depart or not ret or not price:
        return None
    stops = t.get("transfers")
    if stops is None:
        stops = t.get("number_of_changes")
    if stops is None:  # 不知道轉幾次就不收，免得誤標成直飛
        return None
    return {**t, "departure_at": str(depart), "return_at": str(ret), "price": price,
            "transfers": stops, "return_transfers": t.get("return_transfers") or 0}


def _items(data):
    """把巢狀的 dict / list 攤平成一筆一筆的票。"""
    if isinstance(data, list):
        for x in data:
            yield from _items(x)
    elif isinstance(data, dict):
        if "price" in data or "value" in data:
            yield data
        else:
            for v in data.values():
                yield from _items(v)


def fetch_extra(name: str, p: dict, month: str, cur: str) -> list[dict]:
    o, d = p["origin"], p["dest"]
    params = {
        "calendar": {"origin": o, "destination": d, "depart_date": month,
                     "calendar_type": "departure_date", "currency": cur},
        "cheap": {"origin": o, "destination": d, "depart_date": month, "currency": cur},
        "matrix": {"origin": o, "destination": d, "month": month + "-01", "currency": cur,
                   "show_to_affiliates": "false"},
        "latest": {"origin": o, "destination": d, "period_type": "month",
                   "beginning_of_period": month + "-01", "one_way": "false", "currency": cur,
                   "show_to_affiliates": "false", "limit": 1000},
        "grouped": {"origin": o, "destination": d, "departure_at": month, "group_by": "departure_at",
                    "currency": cur,
                    "direct": "true" if p["max_stops"] == 0 else "false"},
    }[name]
    res = api_get(params, EXTRA_SOURCES[name])
    data = res.get("data") or []
    if name == "cheap" and isinstance(data, dict):
        # 格式：{目的地: {"轉機次數": 票}}，轉機次數放在 key 裡
        data = [{**t, "transfers": int(k)} for per in data.values() if isinstance(per, dict)
                for k, t in per.items() if str(k).isdigit() and isinstance(t, dict)]
    out = []
    for t in _items(data):
        n = _norm(t)
        if n and n["departure_at"].startswith(month):
            out.append(n)
    return out


SOURCE_STATS: dict[str, int] = {}  # 每種查法貢獻了幾個出發日（印在紀錄裡）


def fetch_month(cfg: dict, p: dict, month: str, today: str) -> list[dict]:
    """查一個月份：回傳每個出發日最便宜、且符合天數和轉機條件的來回票。

    主要用 v3 prices_for_dates（有機場、連結），再合併其他幾種查法補空檔。
    """
    cur = cfg.get("currency", "TWD").lower()
    res = api_get({
        "origin": p["origin"], "destination": p["dest"],
        "departure_at": month, "one_way": "false", "unique": "false",
        "sorting": "price", "direct": "true" if p["max_stops"] == 0 else "false",
        "currency": cur, "limit": 1000, "page": 1,
    })
    if not res.get("success", True):
        raise RuntimeError(str(res.get("error") or res)[:200])
    candidates = [(t, "v3") for t in (res.get("data") or [])]
    for name in EXTRA_SOURCES:
        try:
            candidates += [(t, name) for t in fetch_extra(name, p, month, cur)]
        except Exception as e:  # 輔助查法失敗不影響主要結果
            print(f"    （{name} 查詢失敗：{str(e)[:80]}）")

    best: dict[str, dict] = {}
    src_of: dict[str, set] = {}
    for t, src in candidates:
        depart = (t.get("departure_at") or "")[:10]
        ret = (t.get("return_at") or "")[:10]
        if not depart or not ret or depart < today or not t.get("price"):
            continue
        stay = (dt.date.fromisoformat(ret) - dt.date.fromisoformat(depart)).days
        if not p["stay_min"] <= stay <= p["stay_max"]:
            continue
        stops = max(t.get("transfers") or 0, t.get("return_transfers") or 0)
        if p["max_stops"] is not None and stops > p["max_stops"]:
            continue
        src_of.setdefault(depart, set()).add(src)
        if depart in best and best[depart]["price"] <= t["price"]:
            continue
        code = t.get("airline") or ""
        best[depart] = {
            "depart": depart, "return": ret, "price": int(round(t["price"])),
            "airlines": airline_name(code), "stops": stops,
            "airports": f"{t.get('origin_airport') or t.get('origin', '')}-{t.get('destination_airport') or t.get('destination', '')}",
            "link": "https://www.aviasales.com" + t["link"] if t.get("link") else "",
        }
    for srcs in src_of.values():
        for src in srcs:
            SOURCE_STATS[src] = SOURCE_STATS.get(src, 0) + 1
        if len(srcs) == 1:
            only = next(iter(srcs))
            SOURCE_STATS["只有" + only] = SOURCE_STATS.get("只有" + only, 0) + 1
    return sorted(best.values(), key=lambda r: r["depart"])


def fake_month(cfg: dict, p: dict, month: str, today: str) -> list[dict]:
    """測試用假價格：每條路線有自己的基準價，偶爾出現特價。"""
    y, m = map(int, month.split("-"))
    base = 9000 + (sum(map(ord, p["id"])) % 50) * 300
    rows = []
    for day in range(1, 29, 3):
        depart = dt.date(y, m, day)
        if depart.isoformat() < today:
            continue
        price = random.gauss(base, base * 0.08) * (0.6 if random.random() < 0.03 else 1)
        rows.append({"depart": depart.isoformat(),
                     "return": (depart + dt.timedelta(days=p["stay_min"] + 1)).isoformat(),
                     "price": int(price), "airlines": "測試航空", "stops": random.choice([0, 1]),
                     "airports": f"TPE-{p['dest']}", "link": ""})
    return rows


MARKER = ""  # Travelpayouts 推薦碼，由 config.yaml 的 aviasales_marker 設定
AFFILIATES = {"trs": "", "enable_trip_com": False, "trip_aid": "", "trip_sid": ""}
_TP_LINK_CACHE: dict[str, str] = {}
NTFY = {"server": "https://ntfy.sh", "topic": ""}  # 公開訂閱頻道，由 config.yaml 的 ntfy 設定
SITE = {"url": ""}  # 網頁網址，通知點開會到這裡


def aviasales_url(p: dict, depart: str, ret: str, link: str = "") -> str:
    """Aviasales 連結。有 API 給的連結就用（會帶到找到這個價格的那筆搜尋）。
    有設定推薦碼的話會加在連結後面。"""
    if not link:
        d, r = dt.date.fromisoformat(depart), dt.date.fromisoformat(ret)
        link = f"https://www.aviasales.com/search/{p['origin']}{d:%d%m}{p['dest']}{r:%d%m}1"
    if MARKER and "marker=" not in link:
        link += ("&" if "?" in link else "?") + "marker=" + urllib.parse.quote(MARKER)
    return link


def tp_partner_link(raw_url: str, sub_id: str = "") -> str:
    """透過 Travelpayouts Partner Links API 將一般旅遊網站連結轉成聯盟分潤連結。"""
    if raw_url in _TP_LINK_CACHE:
        return _TP_LINK_CACHE[raw_url]
    token = os.environ.get("TRAVELPAYOUTS_TOKEN", "").strip()
    trs = AFFILIATES["trs"]
    if not (token and MARKER and trs and MARKER.isdigit() and trs.isdigit()):
        return ""
    body = {
        "trs": int(trs),
        "marker": int(MARKER),
        "shorten": False,
        "links": [{"url": raw_url, **({"sub_id": sub_id} if sub_id else {})}],
    }
    try:
        req = urllib.request.Request(
            "https://api.travelpayouts.com/links/v1/create",
            data=json.dumps(body).encode("utf-8"),
            headers={"X-Access-Token": token, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            res = json.loads(r.read())
        item = ((res.get("result") or {}).get("links") or [{}])[0]
        out = item.get("partner_url", "") if item.get("code") == "success" else ""
    except Exception as e:
        print(f"  ⚠️ Travelpayouts 聯盟連結轉換失敗：{e}")
        out = ""
    _TP_LINK_CACHE[raw_url] = out
    return out


def trip_com_url(p: dict, depart: str, ret: str, currency: str = "TWD") -> str:
    """Trip.com 繁體中文機票連結（僅在有設定分潤帳號時產生）。"""
    aid, sid = AFFILIATES["trip_aid"], AFFILIATES["trip_sid"]
    use_tp = AFFILIATES["enable_trip_com"] and bool(AFFILIATES["trs"])
    if not ((aid and sid) or use_tp):
        return ""
    params = {
        "dcity": p["origin"].lower(),
        "acity": p["dest"].lower(),
        "ddate": depart,
        "rdate": ret,
        "triptype": "rt",
        "class": "y",
        "quantity": "1",
        "curr": currency,
        "locale": "zh-TW",
        "nonstoponly": "on" if p.get("max_stops") == 0 else "off",
        "searchboxarg": "t",
        "lowpricesource": "searchform",
    }
    if aid and sid:
        params["Allianceid"] = aid
        params["SID"] = sid
        return "https://tw.trip.com/flights/showfarefirst?" + urllib.parse.urlencode(params)
    raw = "https://tw.trip.com/flights/showfarefirst?" + urllib.parse.urlencode(params)
    return tp_partner_link(raw, sub_id=p.get("id", ""))


def google_flights_url(p: dict, depart: str, ret: str) -> str:
    """Google Flights 連結：可以在那裡加行李、確認實際價格。"""
    q = f"Flights from {p['origin']} to {p['dest']} on {depart} through {ret}"
    return "https://www.google.com/travel/flights?hl=zh-TW&curr=TWD&q=" + urllib.parse.quote(q)


# ---------------------------------------------------------------- 資料存取

def csv_needs_upgrade() -> bool:
    if not PRICES.exists():
        return False
    with open(PRICES, encoding="utf-8", newline="") as f:
        header = next(csv.reader(f), [])
    return header != CSV_FIELDS


def read_history() -> list[dict]:
    if not PRICES.exists():
        return []
    with open(PRICES, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["price"] = int(r["price"])
        r["stops"] = int(r["stops"] or 0)
        r["airports"] = r.get("airports") or ""
        r["link"] = r.get("link") or ""
    return rows


def save_history(rows: list[dict]) -> None:
    DATA.mkdir(exist_ok=True)
    with open(PRICES, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in CSV_FIELDS})


def append_history(rows: list[dict]) -> None:
    if not rows:
        return
    DATA.mkdir(exist_ok=True)
    new_file = not PRICES.exists()
    with open(PRICES, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if new_file:
            w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in CSV_FIELDS})


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"cursor": 0, "alerted": {}, "alerts": []}


def save_json(path: Path, obj) -> None:
    DATA.mkdir(exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- 統計

def point_stats(history: list[dict], point_id: str, since: str) -> dict:
    """同一天查到同一個出發日＋回程日的票只算一次（取最低價），
    並自動排除過年／連假等極端高價，避免把平均與標準差拉歪。"""
    uniq: dict[tuple, int] = {}
    for r in history:
        if r["point"] == point_id and r["checked_at"] >= since:
            key = (r["checked_at"][:10], r["depart"], r["return"])
            uniq[key] = min(uniq.get(key, r["price"]), r["price"])
    prices = list(uniq.values())
    n = len(prices)
    hist_min = min(prices) if prices else None
    if n < 2:
        return {"n": n, "mean": prices[0] if prices else None, "sd": None, "hist_min": hist_min}
    stat_prices = prices
    if n >= 20:
        s = sorted(prices)
        q1 = s[n // 4]
        q3 = s[(n * 3) // 4]
        cap = q3 + 1.5 * (q3 - q1)
        trimmed = [x for x in s if x <= cap]
        if len(trimmed) >= 10:
            stat_prices = trimmed
    return {
        "n": n,
        "mean": statistics.fmean(stat_prices),
        "sd": statistics.stdev(stat_prices),
        "hist_min": hist_min,
    }


def threshold(stats: dict, k: float) -> float | None:
    if stats["mean"] is None or stats["sd"] is None:
        return None
    return stats["mean"] - k * stats["sd"]


# ---------------------------------------------------------------- 通知

def parse_bark(raw: str) -> tuple[str, str]:
    """從 BARK_KEY 取出伺服器和 Key。可以貼：
    - 只有 Key：AbCdEf123
    - 網址：https://api.day.app/AbCdEf123/這裡改成你自己的推送內容
    - Bark App「Copy」複製的整行指令：curl -X GET 'https://api.day.app/AbCdEf123/title/body?...'
    """
    raw = (raw or "").strip().strip("'\"")
    default = os.environ.get("BARK_SERVER", "https://api.day.app").rstrip("/")
    m = re.search(r"(https?://[^/\s'\"]+)/([A-Za-z0-9]+)", raw)
    if m:
        return m.group(1), m.group(2)
    m = re.search(r"[A-Za-z0-9]{8,}", raw)
    return default, (m.group(0) if m else "")


def notify(title: str, body: str, url: str | None = None, copy: str | None = None,
           gflights: str | None = None, trip: str | None = None) -> list[str]:
    """依照有設定的 Secrets 發送。回傳成功的管道。
    url：點通知開啟的網址（網頁）；trip：Trip.com 聯盟連結；copy：Aviasales 聯盟連結；gflights：Google Flights 連結。"""
    sent = []
    primary_book = trip or copy
    server, bark_key = parse_bark(os.environ.get("BARK_KEY", ""))
    if bark_key:
        bark_body = body + ("\n※ 點開看網頁；長按可複製訂票連結" if primary_book else "")
        payload = {"device_key": bark_key, "title": title, "body": bark_body,
                   "group": "機票監控", "level": "timeSensitive", "sound": "minuet"}
        if url:
            payload["url"] = url
        if primary_book:
            payload["copy"] = primary_book  # 長按通知 → 複製
        try:
            req = urllib.request.Request(
                f"{server}/push", data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json; charset=utf-8"})
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
            sent.append("Bark")
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:200]
            print(f"  ⚠️ Bark 發送失敗：HTTP {e.code} {detail}")
        except Exception as e:
            print(f"  ⚠️ Bark 發送失敗：{e}")

    if NTFY["topic"]:
        msg = {"topic": NTFY["topic"], "title": title, "message": body,
               "priority": 4}
        actions = []
        if url:
            msg["click"] = url
        if trip:
            actions.append({"action": "view", "label": "Trip.com 訂票", "url": trip, "clear": False})
        if copy:
            actions.append({"action": "view", "label": "Aviasales 比價" if trip else "立即比價訂票", "url": copy, "clear": False})
        if gflights:
            actions.append({"action": "view", "label": "Google Flights 參考", "url": gflights, "clear": False})
        if actions:
            msg["actions"] = actions
        try:
            req = urllib.request.Request(
                NTFY["server"] + "/", data=json.dumps(msg, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json; charset=utf-8"})
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
            sent.append("ntfy")
        except urllib.error.HTTPError as e:
            print(f"  ⚠️ ntfy 發送失敗：HTTP {e.code} {e.read().decode('utf-8', 'replace')[:200]}")
        except Exception as e:
            print(f"  ⚠️ ntfy 發送失敗：{e}")

    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "").strip()
    if user and password:
        msg = EmailMessage()
        msg["Subject"] = title
        msg["From"] = user
        msg["To"] = os.environ.get("MAIL_TO", "").strip() or user
        msg.set_content(body + (f"\n\n網頁：{url}" if url else "")
                        + (f"\n\nTrip.com 訂票（繁體中文）：{trip}" if trip else "")
                        + (f"\n\n立即比價訂票（Aviasales）：{copy}" if copy else "")
                        + (f"\n\nGoogle Flights 參考：{gflights}" if gflights else ""))
        try:
            host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
            with smtplib.SMTP_SSL(host, 465, timeout=20) as s:
                s.login(user, password)
                s.send_message(msg)
            sent.append("Email")
        except Exception as e:
            print(f"  ⚠️ Email 發送失敗：{e}")

    if not bark_key and not NTFY["topic"] and not (user and password):
        print("  （沒有設定任何通知管道，只印在這裡）")
    return sent


def sd_multipliers(acfg: dict) -> tuple[float, float | None]:
    k = float(acfg.get("sd_multiplier", 2))
    raw_soft = acfg.get("sd_soft_multiplier")
    k_soft = float(raw_soft) if raw_soft not in (None, "") else None
    if k_soft is not None and k_soft >= k:
        k_soft = None
    return k, k_soft


def should_alert(state: dict, key: str, price: int, now: dt.datetime, acfg: dict, tier: str = "strong") -> bool:
    prev = state["alerted"].get(key)
    if not prev:
        return True
    if prev.get("tier") == "soft" and tier == "strong":
        return True
    if price <= prev["price"] * (1 - acfg.get("renotify_drop_pct", 3) / 100):
        return True
    last = dt.datetime.fromisoformat(prev["at"])
    return now - last >= dt.timedelta(days=acfg.get("renotify_after_days", 7))


def fmt(n: float) -> str:
    return f"{n:,.0f}"


# ---------------------------------------------------------------- 網頁資料

def fresh_cutoff(cfg: dict, now: dt.datetime) -> tuple[str, str]:
    """回傳目前有效票價的 (最早出發日, 最舊查價時間)，用來濾掉快出發或過期的舊價格。"""
    min_days = int((cfg.get("dates") or {}).get("min_days_ahead", 7))
    min_depart = (now.date() + dt.timedelta(days=min_days)).isoformat()
    max_age = (cfg.get("alert") or {}).get("max_price_age_days", 3)
    fresh_since = (now - dt.timedelta(days=float(max_age))).isoformat() if max_age else ""
    return min_depart, fresh_since


def build_summary(cfg, points, history, state, now) -> dict:
    acfg = cfg["alert"]
    cur = cfg.get("currency", "TWD")
    k, k_soft = sd_multipliers(acfg)
    since = (now - dt.timedelta(days=acfg.get("history_days", 365))).isoformat()
    min_depart, fresh_since = fresh_cutoff(cfg, now)
    out = []
    for p in points:
        rows = [r for r in history if r["point"] == p["id"]]
        st = point_stats(history, p["id"], since)
        th = threshold(st, k)
        th_soft = threshold(st, k_soft) if k_soft is not None else None
        # 每個出發日最新的一次有效價格（濾掉 7 天內出發與過久未更新的舊價，仍保留全部歷史算統計）
        latest = {}
        for r in rows:
            if r["depart"] >= min_depart and (not fresh_since or r["checked_at"] >= fresh_since):
                latest[r["depart"]] = r
        calendar = sorted(latest.values(), key=lambda r: r["depart"])
        # 每天查到的最低價（長期趨勢）
        daily = {}
        for r in rows:
            day = r["checked_at"][:10]
            daily[day] = min(daily.get(day, r["price"]), r["price"])
        best = min(calendar, key=lambda r: r["price"]) if calendar else None
        best_trip = trip_com_url(p, best["depart"], best["return"], cur) if best else ""
        out.append({
            "id": p["id"], "name": p["name"], "dest": p["dest"], "out_from": p["origin"],
            "back_to": p["origin"], "trip": "round-trip",
            "region": p.get("region", ""),
            "target_price": p["target_price"],
            "n": st["n"],
            "mean": round(st["mean"]) if st["mean"] is not None else None,
            "sd": round(st["sd"]) if st["sd"] is not None else None,
            "hist_min": st["hist_min"],
            "threshold": round(th) if th is not None else None,
            "soft_threshold": round(th_soft) if th_soft is not None else None,
            "ready": st["n"] >= acfg.get("min_samples", 30),
            "best": best and {**best, "url": google_flights_url(p, best["depart"], best["return"]),
                              "aviasales": aviasales_url(p, best["depart"], best["return"], best.get("link", "")),
                              **({"trip": best_trip} if best_trip else {})},
            "calendar": [{"depart": r["depart"], "return": r["return"], "price": r["price"],
                          "airlines": r["airlines"], "stops": r["stops"],
                          "checked_at": r["checked_at"]} for r in calendar],
            "daily": [{"date": d, "min": v} for d, v in sorted(daily.items())],
            "google": (state.get("google") or {}).get(p["id"]),
        })
    active_alerts = [
        a for a in state.get("alerts", [])
        if (a.get("depart") or "") >= min_depart and (not fresh_since or (a.get("at") or "") >= fresh_since)
    ]
    return {
        "generated_at": now.isoformat(timespec="minutes"),
        "currency": cfg.get("currency", "TWD"),
        "sd_multiplier": k,
        "sd_soft_multiplier": k_soft,
        "min_samples": acfg.get("min_samples", 30),
        "points": out,
        "alerts": active_alerts[-30:][::-1],
        "ntfy": NTFY if NTFY["topic"] else None,
    }


# ---------------------------------------------------------------- Google Flights 即時價（SerpApi，選用）

SERPAPI = "https://serpapi.com/search.json"
GOOGLE_CSV = DATA / "google.csv"
# Google Flights 要機場代碼，城市代碼換成該城市的主要機場
CITY_AIRPORTS = {
    "TPE": "TPE,TSA", "TYO": "HND,NRT", "OSA": "KIX,ITM", "NGO": "NGO", "OKA": "OKA",
    "BKK": "BKK,DMK", "KUL": "KUL", "SYD": "SYD", "MEL": "MEL", "AKL": "AKL",
    "LON": "LHR,LGW,STN,LTN,LCY", "PAR": "CDG,ORY", "SPK": "CTS", "FUK": "FUK",
    "ROM": "FCO,CIA", "MIL": "MXP,LIN,BGY",
}
LEVEL_ZH = {"low": "偏低", "typical": "正常", "high": "偏高"}


def serp_budget(cfg: dict, state: dict, now: dt.datetime) -> dict:
    """每月用量紀錄；換月自動歸零。"""
    b = state.setdefault("serpapi", {})
    month = now.strftime("%Y-%m")
    if b.get("month") != month:
        b.update({"month": month, "used": 0})
    b.setdefault("cursor", 0)
    return b


def serp_check(cfg: dict, p: dict, depart: str, ret: str) -> dict | None:
    """查 Google Flights 某個出發＋回程日期的即時最低價。沒設定 SERPAPI_KEY 就回傳 None。"""
    key = os.environ.get("SERPAPI_KEY", "").strip()
    if not key:
        return None
    stops = p["max_stops"]
    params = {
        "engine": "google_flights", "type": 1,
        "departure_id": CITY_AIRPORTS.get(p["origin"], p["origin"]),
        "arrival_id": CITY_AIRPORTS.get(p["dest"], p["dest"]),
        "outbound_date": depart, "return_date": ret,
        "currency": cfg.get("currency", "TWD"), "hl": "zh-TW", "gl": "tw",
        "stops": {None: 0, 0: 1, 1: 2}.get(stops, 3), "api_key": key,
    }
    url = SERPAPI + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            res = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(f"    （Google 即時價查詢失敗：HTTP {e.code} {e.read().decode('utf-8', 'replace')[:120]}）")
        return None
    except Exception as e:
        print(f"    （Google 即時價查詢失敗：{str(e)[:120]}）")
        return None
    if res.get("error"):
        print(f"    （Google 即時價：{str(res['error'])[:120]}）")
        return {"price": None, "error": str(res["error"])[:120]}
    flights = [f for f in (res.get("best_flights") or []) + (res.get("other_flights") or [])
               if f.get("price")]
    ins = res.get("price_insights") or {}
    out = {"price": None, "airlines": "", "stops": None,
           "level": LEVEL_ZH.get(ins.get("price_level"), ins.get("price_level") or ""),
           "typical": ins.get("typical_price_range")}
    if flights:
        f = min(flights, key=lambda f: f["price"])
        names = []
        for leg in f.get("flights") or []:
            n = leg.get("airline")
            if n and n not in names:
                names.append(n)
        out.update({"price": int(f["price"]), "airlines": "、".join(names),
                    "stops": len(f.get("layovers") or [])})
    elif ins.get("lowest_price"):
        out["price"] = int(ins["lowest_price"])
    return out


def google_line(g: dict | None) -> str | None:
    if not g or not g.get("price"):
        return None
    s = f"Google Flights 即時價：{fmt(g['price'])}"
    if g.get("airlines"):
        s += f"（{g['airlines']}）"
    if g.get("level"):
        s += f"・Google 判斷{g['level']}"
        if g.get("typical") and len(g["typical"]) == 2:
            s += f"（一般 {fmt(g['typical'][0])}–{fmt(g['typical'][1])}）"
    return s


def save_google(row: dict) -> None:
    DATA.mkdir(exist_ok=True)
    fields = ["checked_at", "point", "depart", "return", "price", "airlines", "stops", "level"]
    new_file = not GOOGLE_CSV.exists()
    with open(GOOGLE_CSV, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new_file:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in fields})


# ---------------------------------------------------------------- 官方額外查價來源（Trip.com / Kiwi.com MCP）

TRIP_MCP_URL = "https://ext-agent-api.trip.com/mcp"
KIWI_MCP_URL = "https://mcp.kiwi.com"


def _parse_mcp_body(txt: str) -> dict:
    txt = txt.strip()
    if txt.startswith("{"):
        return json.loads(txt)
    for line in txt.splitlines():
        if line.startswith("data:"):
            data = line[5:].strip()
            if data.startswith("{"):
                return json.loads(data)
    raise ValueError(f"無法解析 MCP 回應：{txt[:160]}")


class McpClient:
    """輕量級 MCP Streamable HTTP 客戶端（只用 Python 內建套件）。"""

    def __init__(self, url: str, timeout: int = 30):
        self.url = url
        self.timeout = timeout
        self.sid: str | None = None
        self.req_id = 0
        self.initialized = False

    def _post(self, method: str, params: dict | None = None) -> dict:
        self.req_id += 1
        body: dict = {"jsonrpc": "2.0", "id": self.req_id, "method": method}
        if params is not None:
            body["params"] = params
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.sid:
            headers["Mcp-Session-Id"] = self.sid
        for attempt in range(2):
            req = urllib.request.Request(self.url, data=json.dumps(body).encode("utf-8"), headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    new_sid = r.headers.get("mcp-session-id") or r.headers.get("Mcp-Session-Id")
                    if new_sid:
                        self.sid = new_sid
                    return _parse_mcp_body(r.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt == 0:
                    time.sleep(4)
                    continue
                raise

    def call_tool(self, name: str, arguments: dict) -> dict:
        if not self.initialized:
            self._post("initialize", {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "flight-monitor", "version": "1.0"},
            })
            self.initialized = True
        return self._post("tools/call", {"name": name, "arguments": arguments})


def _month_bounds(month: str) -> tuple[dt.date, dt.date]:
    y, m = map(int, month.split("-"))
    start = dt.date(y, m, 1)
    nxt = dt.date(y + (m == 12), 1 if m == 12 else m + 1, 1)
    return start, nxt - dt.timedelta(days=1)


def _format_airline(code: str, name: str = "") -> str:
    code = (code or "").strip().upper()
    name = (name or "").strip()
    if code in AIRLINES:
        return airline_name(code)
    if name and code:
        return f"{name}（{code}）"
    return name or code


def fetch_trip_mcp(client: McpClient, cfg: dict, p: dict, month: str,
                   min_depart_date: dt.date, week_idx: int = 0) -> list[dict]:
    """用 Trip.com 官方 MCP 補查指定月份的一段區間來回機票（台幣）。"""
    m_start, m_end = _month_bounds(month)
    start_day = max(min_depart_date, m_start)
    if start_day > m_end:
        return []
    mid_stay = max(2, (p["stay_min"] + p["stay_max"]) // 2)
    span = min(6, mid_stay - 1)  # 確保去程結束日一定早於回程開始日
    windows = []
    d = start_day
    while d <= m_end:
        windows.append((d, min(d + dt.timedelta(days=span), m_end)))
        d += dt.timedelta(days=span + 1)
    dep_start, dep_end = windows[week_idx % len(windows)]
    ret_start = max(dep_end + dt.timedelta(days=1), dep_start + dt.timedelta(days=mid_stay))
    ret_end = ret_start + dt.timedelta(days=6)
    cur = cfg.get("currency", "TWD").upper()

    res = client.call_tool("search_flights", {
        "head": {"locale": "zh-TW", "language": "zh-TW", "currency": cur},
        "route": {"departureCity": p["origin"], "arrivalCity": p["dest"]},
        "dates": {
            "departureStart": dep_start.isoformat(),
            "departureEnd": dep_end.isoformat(),
            "returnStart": ret_start.isoformat(),
            "returnEnd": ret_end.isoformat(),
        },
        "tripType": "RT",
        "cabin": "Y",
        "passengers": {"adults": 1, "children": 0, "infants": 0},
        "limit": 20,
    })
    sc = (res.get("result") or {}).get("structuredContent") or {}
    deals = ((sc.get("data") or {}).get("deals")) or []
    best: dict[str, dict] = {}
    min_iso = min_depart_date.isoformat()
    for deal in deals:
        if (deal.get("currency") or "").upper() != cur:
            continue
        depart = (deal.get("departureDate") or "")[:10]
        ret = (deal.get("returnDate") or "")[:10]
        raw_price = deal.get("currentPrice")
        if not depart or not ret or depart < min_iso or not raw_price:
            continue
        try:
            stay = (dt.date.fromisoformat(ret) - dt.date.fromisoformat(depart)).days
            price = round(float(raw_price))
        except Exception:
            continue
        if price <= 0 or not (p["stay_min"] <= stay <= p["stay_max"]):
            continue
        journeys = deal.get("journeys") or []
        stops = max((int(j.get("connectionCount") or 0) for j in journeys), default=0)
        if p["max_stops"] is not None and stops > p["max_stops"]:
            continue
        raw_name = (deal.get("airlineName") or "").strip()
        fnums = deal.get("flightNumbers") or []
        codes = {m.group(1) for fn in fnums if (m := re.match(r"([A-Z0-9]{2})", str(fn)))}
        airlines = raw_name if ("/" in raw_name or len(codes) > 1) else _format_airline(next(iter(codes), ""), raw_name)
        out_j = journeys[0] if journeys else {}
        orig_ap = ((out_j.get("departure") or {}).get("airportCode")) or p["origin"]
        dest_ap = ((out_j.get("arrival") or {}).get("airportCode")) or p["dest"]
        cand = {
            "depart": depart, "return": ret, "price": price,
            "airlines": airlines, "stops": stops,
            "airports": f"{orig_ap}-{dest_ap}", "link": "",
        }
        if depart not in best or price < best[depart]["price"]:
            best[depart] = cand
    return sorted(best.values(), key=lambda r: r["depart"])


def fetch_kiwi_mcp(client: McpClient, cfg: dict, p: dict, month: str,
                   min_depart_date: dt.date) -> list[dict]:
    """用 Kiwi.com 官方 MCP 補查整個月的來回機票（台幣）。"""
    m_start, m_end = _month_bounds(month)
    dep_start = max(min_depart_date, m_start)
    if dep_start > m_end:
        return []
    cur = cfg.get("currency", "TWD").upper()
    args: dict = {
        "flyFrom": p["origin"],
        "flyTo": p["dest"],
        "departureDate": dep_start.strftime("%d/%m/%Y"),
        "departureDateTo": m_end.strftime("%d/%m/%Y"),
        "nights_in_dst_from": p["stay_min"],
        "nights_in_dst_to": p["stay_max"],
        "currency": cur,
        "sort": "price",
    }
    if p["max_stops"] is not None:
        args["max_sector_stopovers"] = p["max_stops"]

    res = client.call_tool("search-flight", args)
    sc = (res.get("result") or {}).get("structuredContent") or {}
    if (sc.get("currency") or "").upper() != cur:
        return []
    best: dict[str, dict] = {}
    min_iso = min_depart_date.isoformat()
    for it in sc.get("itineraries") or []:
        ob = it.get("outbound") or {}
        ib = it.get("inbound") or {}
        depart = (ob.get("departureTime") or "")[:10]
        ret = (ib.get("departureTime") or "")[:10]
        raw_price = it.get("price")
        if not depart or not ret or depart < min_iso or not raw_price:
            continue
        try:
            stay = (dt.date.fromisoformat(ret) - dt.date.fromisoformat(depart)).days
            price = round(float(raw_price))
        except Exception:
            continue
        if price <= 0 or not (p["stay_min"] <= stay <= p["stay_max"]):
            continue
        stops = max(int(ob.get("stops") or 0), int(ib.get("stops") or 0))
        if p["max_stops"] is not None and stops > p["max_stops"]:
            continue
        segs = ob.get("segments") or []
        seg0 = segs[0] if segs else {}
        airlines = _format_airline(seg0.get("carrier") or "", seg0.get("carrierName") or "")
        route = ob.get("route") or []
        airports = f"{route[0]}-{route[-1]}" if len(route) >= 2 else f"{p['origin']}-{p['dest']}"
        cand = {
            "depart": depart, "return": ret, "price": price,
            "airlines": airlines, "stops": stops,
            "airports": airports, "link": "",
        }
        if depart not in best or price < best[depart]["price"]:
            best[depart] = cand
    return sorted(best.values(), key=lambda r: r["depart"])


def build_extra_queue(tasks: list[tuple[dict, str]], stats: dict) -> list[tuple[dict, str]]:
    """把各航線依「歷史筆數由少到多」交錯排進每個月份，讓冷門缺資料的航線優先補齊。"""
    months = list(dict.fromkeys(m for _, m in tasks))
    pts_by_id = {p["id"]: p for p, _ in tasks}
    ordered_pts = sorted(pts_by_id.values(), key=lambda p: (stats[p["id"]]["n"], p["id"]))
    task_set = {(p["id"], m) for p, m in tasks}
    return [(p, m) for m in months for p in ordered_pts if (p["id"], m) in task_set]


# ---------------------------------------------------------------- 主程式

def run(fake: bool = False) -> int:
    cfg = load_config()
    acfg = cfg["alert"]
    k, k_soft = sd_multipliers(acfg)
    now = dt.datetime.now(TZ).replace(microsecond=0)
    today = now.date().isoformat()
    min_depart_date = now.date() + dt.timedelta(days=cfg["dates"].get("min_days_ahead", 7))
    min_depart = min_depart_date.isoformat()
    points = build_points(cfg)
    pts_by_id = {p["id"]: p for p in points}
    tasks = build_tasks(cfg, points, now.date())
    state = load_state()
    history = read_history()

    batch, state["cursor"] = pick_batch(
        tasks, state.get("cursor", 0), cfg.get("max_queries_per_run", 100))
    print(f"共 {len(points)} 個監控點、{len(tasks)} 個月份查詢，這次查 {len(batch)} 筆")

    # 用「這次之前」的歷史當基準
    since = (now - dt.timedelta(days=acfg.get("history_days", 365))).isoformat()
    stats = {p["id"]: point_stats(history, p["id"], since) for p in points}
    last_seen = {(r["point"], r["depart"]): r["price"] for r in history}

    # run_best[(point_id, depart)] 記錄這次各來源合併後最便宜的票價
    run_best: dict[tuple[str, str], dict] = {}

    def merge_trip(pid: str, t: dict) -> None:
        key = (pid, t["depart"])
        prev = run_best.get(key)
        if prev is None or t["price"] < prev["price"]:
            merged = dict(t)
            if not merged.get("link") and prev and prev.get("link"):
                merged["link"] = prev["link"]
            run_best[key] = merged
        elif not prev.get("link") and t.get("link"):
            prev["link"] = t["link"]

    errors, ok = 0, 0
    getter = fake_month if fake else fetch_month
    delay = 0 if fake else cfg.get("seconds_between_queries", 1)

    for i, (p, month) in enumerate(batch):
        if i and delay:
            time.sleep(delay)
        label = f"{p['origin']}⇄{p['dest']} {month}"
        try:
            trips = getter(cfg, p, month, today)
        except Exception as e:
            errors += 1
            print(f"  ✗ {label}：{type(e).__name__}: {str(e)[:160]}")
            if ok == 0 and errors >= 5:
                print("  前 5 筆全部失敗，這次先停止。")
                break
            continue
        ok += 1
        trips = [t for t in trips if t["depart"] >= min_depart]
        if not trips:
            print(f"  - {label}：沒有符合條件的票價")
            continue
        for t in trips:
            merge_trip(p["id"], t)
        print(f"  ✓ {label}：{len(trips)} 天有票價，最低 {fmt(min(t['price'] for t in trips))}")

    # 額外官方查價來源：Trip.com MCP & Kiwi.com MCP（溫和輪流補查）
    extra_cfg = cfg.get("extra_sources") or {}
    extra_queue = build_extra_queue(tasks, stats) if (not fake and tasks) else []
    extra_ok = 0

    for src_key, src_label, url in [
        ("trip_mcp", "Trip.com", TRIP_MCP_URL),
        ("kiwi_mcp", "Kiwi.com", KIWI_MCP_URL),
    ]:
        sc = extra_cfg.get(src_key) or {}
        q_limit = int(sc.get("queries_per_run") or 0)
        if not (sc.get("enabled") and q_limit > 0 and extra_queue):
            continue
        cur_key = f"{src_key}_cursor"
        cur_pos = int(state.get(cur_key, 0))
        sub_batch, next_pos = pick_batch(extra_queue, cur_pos, q_limit)
        state[cur_key] = next_pos
        s_delay = float(sc.get("delay_seconds", 1.5))
        client = McpClient(url)
        consec_err = 0
        src_days = 0
        print(f"🔍 額外來源 {src_label}：本次補查 {len(sub_batch)} 筆")
        for i, (p, month) in enumerate(sub_batch):
            if i and s_delay:
                time.sleep(s_delay)
            try:
                if src_key == "trip_mcp":
                    week_idx = (cur_pos + i) // max(len(extra_queue), 1)
                    trips = fetch_trip_mcp(client, cfg, p, month, min_depart_date, week_idx)
                else:
                    trips = fetch_kiwi_mcp(client, cfg, p, month, min_depart_date)
            except Exception as e:
                consec_err += 1
                print(f"  ⚠️ {src_label} {p['origin']}⇄{p['dest']} {month}：{type(e).__name__}: {str(e)[:120]}")
                if consec_err >= 3:
                    print(f"  ⏭️ {src_label} 連續失敗 3 次，這次先暫停這個來源")
                    break
                continue
            consec_err = 0
            extra_ok += 1
            for t in trips:
                merge_trip(p["id"], t)
            src_days += len(trips)
            if trips:
                SOURCE_STATS[src_label] = SOURCE_STATS.get(src_label, 0) + len(trips)
                print(f"  ✓ {src_label} {p['origin']}⇄{p['dest']} {month}：{len(trips)} 天，最低 {fmt(min(t['price'] for t in trips))}")
        print(f"  {src_label} 本次共補入 {src_days} 個出發日")

    # 先將這次所有來源的新票價寫入歷史紀錄，再用最新統計判斷通知（與網頁門檻完全同步）
    new_rows = [
        {"checked_at": now.isoformat(), "point": pid, **t}
        for (pid, _depart), t in sorted(run_best.items())
    ]

    history.extend(new_rows)
    kept_history = [r for r in history if r["checked_at"] >= since]
    pruned = len(history) - len(kept_history)
    if pruned > 0 or csv_needs_upgrade():
        save_history(kept_history)
        if pruned > 0:
            print(f"  🧹 已自動清理 {pruned} 筆超過 {acfg.get('history_days', 365)} 天的舊紀錄")
    else:
        append_history(new_rows)
    history = kept_history

    stats_after = {p["id"]: point_stats(history, p["id"], since) for p in points}
    # 候選名單：這次新查到的票價 + 各航線仍在有效期內的最新價格（與網頁顯示完全同步，不對過期舊價發通知）
    _, fresh_since = fresh_cutoff(cfg, now)
    candidates: dict[tuple[str, str], dict] = {}
    for r in history:
        if r["depart"] >= min_depart and (not fresh_since or r["checked_at"] >= fresh_since) and r["point"] in pts_by_id:
            candidates[(r["point"], r["depart"])] = r
    for r in new_rows:
        if r["depart"] >= min_depart:
            candidates[(r["point"], r["depart"])] = r

    alerts = []
    min_samples = acfg.get("min_samples", 30)
    for (pid, depart), row in sorted(candidates.items()):
        p = pts_by_id[pid]
        st = stats_after[pid]
        th = threshold(st, k)
        th_soft = threshold(st, k_soft) if k_soft is not None else None
        price = row["price"]
        reasons = []
        tier = None
        ready = st["n"] >= min_samples
        if ready and th is not None and price < th:
            reasons.append(f"超特價：低於平均 {fmt(st['mean'])} − {k:g} 倍標準差（門檻 {fmt(th)}）")
            tier = "strong"
        elif ready and th_soft is not None and price < th_soft:
            reasons.append(f"偏便宜：低於平均 {fmt(st['mean'])} − {k_soft:g} 倍標準差（門檻 {fmt(th_soft)}）")
            tier = "soft"
        if p["target_price"] and price <= p["target_price"]:
            reasons.append(f"低於你設定的目標價 {fmt(p['target_price'])}")
            tier = "strong"
        key = f"{pid}|{depart}"
        if reasons and should_alert(state, key, price, now, acfg, tier or "strong"):
            alerts.append({"p": p, "row": row, "reasons": reasons, "key": key,
                           "tier": tier or "strong",
                           "prev": last_seen.get((pid, depart)),
                           "mean": st["mean"]})

    # 同一條路線一次最多通知 3 筆最便宜的，避免手機被洗版
    alerts.sort(key=lambda a: a["row"]["price"])
    per_point: dict[str, int] = {}
    chosen = []
    for a in alerts:
        n = per_point.get(a["p"]["id"], 0)
        if n < 3:
            chosen.append(a)
            per_point[a["p"]["id"]] = n + 1

    cur = cfg.get("currency", "TWD")
    scfg = cfg.get("serpapi") or {}
    budget = serp_budget(cfg, state, now)
    limit = scfg.get("monthly_budget", 220)
    skip_sold_out = scfg.get("skip_sold_out", True)
    sold_out_pct = scfg.get("sold_out_threshold_pct", 15)
    outbox = []
    for a in chosen:
        p, row = a["p"], a["row"]
        g = None
        if not fake and budget["used"] < limit:
            g = serp_check(cfg, p, row["depart"], row["return"])
            if g is not None:
                budget["used"] += 1
                if g.get("price"):
                    state.setdefault("google", {})[p["id"]] = {
                        **g, "depart": row["depart"], "return": row["return"],
                        "cache_price": row["price"], "checked_at": now.isoformat(timespec="minutes"),
                    }
                    save_google({"checked_at": now.isoformat(), "point": p["id"], **row, **g})
        sold_out = bool(g and g.get("price") and g["price"] > row["price"] * (1 + sold_out_pct / 100))
        if sold_out and skip_sold_out:
            print(f"  ⏭️ 略過 {p['name']} {row['depart']}（快取價 {fmt(row['price'])}，Google 即時價 {fmt(g['price'])}，疑似已賣完）")
            continue
        tag = "超特價！" if a.get("tier") == "strong" else "便宜通知！"
        title = f"✈️ {p['name']} {cur} {fmt(row['price'])} {tag}"
        lines = [
            f"台北 ⇄ {p['name']}（{row['airports'] or p['origin'] + '-' + p['dest']}，來回）",
            f"出發 {row['depart']}，回程 {row['return']}",
            f"航空：{row['airlines'] or '未提供'}"
            + ("・直飛" if row["stops"] == 0 else f"・最多 {row['stops']} 次轉機（轉機段可能是其他航空）"),
        ]
        if a["mean"]:
            lines.append(f"比平均便宜 {(1 - row['price'] / a['mean']) * 100:.0f}%")
        if a["prev"] is not None and a["prev"] != row["price"]:
            lines.append(f"較上次 {row['price'] - a['prev']:+,}")
        lines += a["reasons"]
        gl = google_line(g)
        if gl:
            lines.append(gl)
            if sold_out:
                lines.append("⚠️ Google 即時價比較高，這個特價可能已經賣完")
        lines.append("※ 票價不含托運行李，實際價格以訂票網站為準")
        url = google_flights_url(p, row["depart"], row["return"])
        avia = aviasales_url(p, row["depart"], row["return"], row.get("link", ""))
        trip = trip_com_url(p, row["depart"], row["return"], cur)
        page = (SITE["url"] + "#" + p["id"]) if SITE["url"] else (trip or avia or url)
        outbox.append({"title": title, "body": "\n".join(lines), "url": page,
                       "copy": avia, "gflights": url, **({"trip": trip} if trip else {})})
        state["alerted"][a["key"]] = {"price": row["price"], "at": now.isoformat(), "tier": a.get("tier", "strong")}
        state.setdefault("alerts", []).append({
            "at": now.isoformat(), "point": p["id"], "name": p["name"],
            "depart": row["depart"], "return": row["return"], "price": row["price"],
            "airlines": row["airlines"], "tier": a.get("tier", "strong"),
            "url": url, "aviasales": avia,
            **({"trip": trip} if trip else {}),
        })

    # 抽查：每次輪流挑幾條路線，用 Google Flights 即時價確認目前最低價那天
    reserve = scfg.get("reserve_for_alerts", 30)
    if not fake and os.environ.get("SERPAPI_KEY") and scfg.get("checks_per_run", 3):
        summary_now = build_summary(cfg, points, history, state, now)
        cands = [sp for sp in summary_now["points"] if sp["best"]]
        for _ in range(min(scfg.get("checks_per_run", 3), len(cands))):
            if budget["used"] >= limit - reserve:
                print("  Google 即時價：本月額度已用到保留量，先暫停抽查")
                break
            sp = cands[budget["cursor"] % len(cands)]
            budget["cursor"] += 1
            p = next(x for x in points if x["id"] == sp["id"])
            b = sp["best"]
            g = serp_check(cfg, p, b["depart"], b["return"])
            if g is None:
                break
            budget["used"] += 1
            if g.get("price"):
                state.setdefault("google", {})[p["id"]] = {
                    **g, "depart": b["depart"], "return": b["return"],
                    "cache_price": b["price"], "checked_at": now.isoformat(timespec="minutes")}
                save_google({"checked_at": now.isoformat(), "point": p["id"],
                             "depart": b["depart"], "return": b["return"], **g})
            print(f"  🔎 Google {p['name']} {b['depart']}~{b['return']}："
                  f"{fmt(g['price']) if g.get('price') else '查無'}（快取價 {fmt(b['price'])}）"
                  f"{'・' + g['level'] if g.get('level') else ''}")
        print(f"  Google 即時價本月已用 {budget['used']}/{limit} 次")

    # 清掉已經出發的通知紀錄
    state["alerted"] = {key: v for key, v in state["alerted"].items()
                        if key.split("|")[1] >= today}
    state["alerts"] = state.get("alerts", [])[-200:]
    state["last_run"] = {"at": now.isoformat(), "queried": len(batch), "ok": ok,
                         "errors": errors, "alerts": len(chosen)}
    save_json(STATE, state)
    save_json(SUMMARY, build_summary(cfg, points, history, state, now))

    if os.environ.get("DEFER_NOTIFY"):
        # 先讓資料存回 repo、網頁更新好，再由 --send-outbox 發通知
        OUTBOX.write_text(json.dumps(outbox, ensure_ascii=False), encoding="utf-8")
        print(f"已排入 {len(outbox)} 則通知，等網頁更新後發送")
    else:
        send_messages(outbox)

    print(f"完成：成功 {ok}、失敗 {errors}、新價格 {len(new_rows)} 筆、通知 {len(chosen)}")
    if SOURCE_STATS:
        print("各查法找到的出發日數：" + "、".join(f"{k} {v}" for k, v in sorted(SOURCE_STATS.items())))
    if batch and ok == 0:
        print("❌ 全部查詢都失敗，請檢查 TRAVELPAYOUTS_TOKEN 是否正確。")
        return 1
    return 0


def send_messages(messages: list[dict]) -> None:
    for m in messages:
        sent = notify(m["title"], m["body"], m.get("url"), m.get("copy"), m.get("gflights"), m.get("trip"))
        print(f"🔔 {m['title']} → {', '.join(sent) or '未發送'}")


def send_outbox() -> int:
    load_config()
    if not OUTBOX.exists():
        print("沒有待發送的通知")
        return 0
    messages = json.loads(OUTBOX.read_text(encoding="utf-8"))
    send_messages(messages)
    OUTBOX.unlink()
    return 0


def test_notify() -> int:
    """發一則測試通知：用目前資料裡最便宜的一筆，格式和真的特價通知一樣。"""
    cfg = load_config()
    cur = cfg.get("currency", "TWD")
    summary = json.loads(SUMMARY.read_text(encoding="utf-8")) if SUMMARY.exists() else {}
    pts = [p for p in summary.get("points", []) if p.get("best")]
    if not pts:
        sent = notify("✈️ 機票監控測試", "收到這則通知，代表設定成功了！點開會打開機票監控網頁。",
                      SITE["url"] or "https://www.google.com/travel/flights")
    else:
        p = min(pts, key=lambda x: x["best"]["price"] / (x["mean"] or x["best"]["price"]))
        b = p["best"]
        lines = [
            "（這是測試通知，不是真的特價）",
            f"台北 ⇄ {p['name']}（{p['out_from']}-{p['dest']}，來回）",
            f"出發 {b['depart']}，回程 {b['return']}",
            f"航空：{b.get('airlines') or '未提供'}"
            + ("・直飛" if b.get("stops") == 0 else f"・最多 {b.get('stops')} 次轉機（轉機段可能是其他航空）"),
        ]
        if p.get("mean"):
            lines.append(f"目前平均 {fmt(p['mean'])}，這筆便宜 {(1 - b['price'] / p['mean']) * 100:.0f}%")
        lines.append("※ 票價不含托運行李，實際價格以訂票網站為準")
        page = (SITE["url"] + "#" + p["id"]) if SITE["url"] else b["url"]
        sent = notify(f"✈️ [測試] {p['name']} {cur} {fmt(b['price'])}", "\n".join(lines),
                      page, b.get("aviasales"), b.get("url"), b.get("trip"))
    print("已發送：" + (", ".join(sent) or "沒有任何管道"))
    return 0 if sent else 1


def probe() -> int:
    """印出一個月份的原始回應（前幾筆），確認 API 和 Token 正常。"""
    cfg = load_config()
    p = build_points(cfg)[0]
    month = (dt.date.today() + dt.timedelta(days=40)).strftime("%Y-%m")
    res = api_get({"origin": p["origin"], "destination": p["dest"], "departure_at": month,
                   "one_way": "false", "unique": "false", "sorting": "price",
                   "currency": cfg.get("currency", "TWD").lower(), "limit": 1000})
    data = res.get("data") or []
    print("success:", res.get("success"), "currency:", res.get("currency"), "筆數:", len(data))
    for t in data[:5]:
        print(json.dumps(t, ensure_ascii=False))
    trips = fetch_month(cfg, p, month, dt.date.today().isoformat())
    print(f"符合條件（{p['stay_min']}~{p['stay_max']} 天、轉機 ≤ {p['max_stops']}）的出發日：{len(trips)}")
    for t in trips[:5]:
        print(" ", t)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--test-notify", action="store_true", help="只發一則測試通知")
    ap.add_argument("--probe", action="store_true", help="印出 API 回傳的樣子")
    ap.add_argument("--fake", action="store_true", help="用假價格測試（不連網）")
    ap.add_argument("--send-outbox", action="store_true", help="發送排入的通知")
    args = ap.parse_args()
    if args.test_notify:
        return test_notify()
    if args.probe:
        return probe()
    if args.send_outbox:
        return send_outbox()
    return run(fake=args.fake)


if __name__ == "__main__":
    sys.exit(main())
