#!/usr/bin/env python3
"""機票監控：定時查 Google Flights，價格低於「年度平均 − 2 個標準差」就推播通知。

完全不用 AI、不花 Token。由 GitHub Actions 每天自動執行兩次。

用法：
    python monitor.py                # 正常執行（查價、存檔、需要時通知）
    python monitor.py --test-notify  # 只發一則測試通知，確認手機收得到
    python monitor.py --fake         # 用假價格跑一次（不連網，測試用）
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import random
import smtplib
import statistics
import sys
import time
import urllib.request
from email.message import EmailMessage
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
PRICES = DATA / "prices.csv"
STATE = DATA / "state.json"
SUMMARY = DATA / "summary.json"
TZ = dt.timezone(dt.timedelta(hours=8))  # 台灣時間

CSV_FIELDS = [
    "checked_at", "point", "depart", "return", "price", "airlines", "stops",
]


# ---------------------------------------------------------------- 設定與任務

def load_config() -> dict:
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def build_points(cfg: dict) -> list[dict]:
    """每一種「去程機場 × 目的地 × 回程機場」組合就是一個監控點。"""
    points = []
    for d in cfg["destinations"]:
        dest = d["airport"].upper()
        # 每個目的地可以有自己的出發機場、轉機次數、天數；沒寫就用全域設定
        origins = [o.upper() for o in d.get("origins", cfg["origins"])]
        max_stops = d["max_stops"] if "max_stops" in d else cfg.get("max_stops")
        stay_days = d.get("stay_days", cfg["dates"].get("stay_days", [5]))
        for out_from in origins:
            for back_to in origins:
                points.append({
                    "id": f"{out_from}-{dest}-{back_to}",
                    "name": d["name"],
                    "dest": dest,
                    "out_from": out_from,
                    "back_to": back_to,
                    "trip": "round-trip" if out_from == back_to else "multi-city",
                    "target_price": d.get("target_price"),
                    "max_stops": max_stops,
                    "stay_days": stay_days,
                })
    return points


def build_tasks(cfg: dict, points: list[dict], today: dt.date) -> list[tuple]:
    dc = cfg["dates"]
    start = today + dt.timedelta(days=dc.get("min_days_ahead", 14))
    end = today + dt.timedelta(days=round(dc.get("months_ahead", 12) * 30.5))
    step = dt.timedelta(days=dc.get("step_days", 7))
    departs = []
    d = start
    while d <= end:
        departs.append(d)
        d += step
    tasks = []
    for depart in departs:
        for p in points:
            for stay in p["stay_days"]:
                ret = depart + dt.timedelta(days=stay)
                tasks.append((p, depart.isoformat(), ret.isoformat()))
    return tasks


def pick_batch(tasks: list, cursor: int, size: int) -> tuple[list, int]:
    """輪流查：每次接著上一次的位置往下查 size 筆。"""
    if not tasks:
        return [], 0
    size = min(size, len(tasks))
    start = cursor % len(tasks)
    batch = [tasks[(start + i) % len(tasks)] for i in range(size)]
    return batch, (start + size) % len(tasks)


# ---------------------------------------------------------------- 查價

def make_query(cfg: dict, p: dict, depart: str, ret: str):
    from fast_flights import FlightQuery, Passengers, create_query

    legs = [
        FlightQuery(date=depart, from_airport=p["out_from"], to_airport=p["dest"]),
        FlightQuery(date=ret, from_airport=p["dest"], to_airport=p["back_to"]),
    ]
    return create_query(
        flights=legs,
        trip=p["trip"],
        seat=cfg.get("seat", "economy"),
        passengers=Passengers(adults=cfg.get("adults", 1)),
        currency=cfg.get("currency", "TWD"),
        language="zh-TW",
        max_stops=p["max_stops"],
        checked_bags=cfg.get("checked_bags", 0),
        carry_on_bags=cfg.get("carry_on_bags", 0),
    )


def flights_url(cfg: dict, p: dict, depart: str, ret: str) -> str:
    try:
        return make_query(cfg, p, depart, ret).url()
    except Exception:
        return "https://www.google.com/travel/flights"


def fetch_price(cfg: dict, p: dict, depart: str, ret: str) -> dict | None:
    """回傳最低價那一班；查不到航班回傳 None；被擋或格式改變會丟例外。"""
    from fast_flights import FlightsNotFound, get_flights

    try:
        results = get_flights(make_query(cfg, p, depart, ret))
    except FlightsNotFound:
        return None
    priced = [f for f in results if f.price and f.price > 0]
    if not priced:
        return None
    best = min(priced, key=lambda f: f.price)
    return {
        "price": int(best.price),
        "airlines": "、".join(best.airlines or []),
        "stops": max(len(best.flights) - 1, 0),
    }


def fake_price(cfg: dict, p: dict, depart: str, ret: str) -> dict | None:
    """測試用假價格：每條路線有自己的基準價，偶爾出現特價。"""
    base = 6000 + (sum(map(ord, p["id"])) % 50) * 120
    price = random.gauss(base, base * 0.08)
    if random.random() < 0.03:
        price *= 0.6
    return {"price": int(price), "airlines": "測試航空", "stops": random.choice([0, 1])}


# ---------------------------------------------------------------- 資料存取

def read_history() -> list[dict]:
    if not PRICES.exists():
        return []
    with open(PRICES, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["price"] = int(r["price"])
        r["stops"] = int(r["stops"] or 0)
    return rows


def append_history(rows: list[dict]) -> None:
    DATA.mkdir(exist_ok=True)
    new_file = not PRICES.exists()
    with open(PRICES, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        if new_file:
            w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in CSV_FIELDS})


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"cursor": 0, "alerted": {}, "alerts": []}


def save_json(path: Path, obj) -> None:
    DATA.mkdir(exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- 統計

def point_stats(history: list[dict], point_id: str, since: str) -> dict:
    prices = [r["price"] for r in history
              if r["point"] == point_id and r["checked_at"] >= since]
    n = len(prices)
    if n < 2:
        return {"n": n, "mean": prices[0] if prices else None, "sd": None}
    return {"n": n, "mean": statistics.fmean(prices), "sd": statistics.stdev(prices)}


def threshold(stats: dict, k: float) -> float | None:
    if stats["mean"] is None or stats["sd"] is None:
        return None
    return stats["mean"] - k * stats["sd"]


# ---------------------------------------------------------------- 通知

def notify(title: str, body: str, url: str | None = None) -> list[str]:
    """依照有設定的 Secrets 發送。回傳成功的管道。"""
    sent = []
    bark_key = os.environ.get("BARK_KEY", "").strip()
    if bark_key:
        server = os.environ.get("BARK_SERVER", "https://api.day.app").rstrip("/")
        # 也接受整串網址 https://api.day.app/xxxx/
        if bark_key.startswith("http"):
            server, bark_key = bark_key.rstrip("/").rsplit("/", 1)
        payload = {"device_key": bark_key, "title": title, "body": body,
                   "group": "機票監控", "level": "timeSensitive", "sound": "minuet"}
        if url:
            payload["url"] = url
        try:
            req = urllib.request.Request(
                f"{server}/push", data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json; charset=utf-8"})
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
            sent.append("Bark")
        except Exception as e:
            print(f"  ⚠️ Bark 發送失敗：{e}")

    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "").strip()
    if user and password:
        msg = EmailMessage()
        msg["Subject"] = title
        msg["From"] = user
        msg["To"] = os.environ.get("MAIL_TO", "").strip() or user
        msg.set_content(body + (f"\n\n查看航班：{url}" if url else ""))
        try:
            host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
            with smtplib.SMTP_SSL(host, 465, timeout=20) as s:
                s.login(user, password)
                s.send_message(msg)
            sent.append("Email")
        except Exception as e:
            print(f"  ⚠️ Email 發送失敗：{e}")

    if not bark_key and not (user and password):
        print("  （沒有設定 BARK_KEY 或 SMTP，只印在這裡）")
    return sent


def should_alert(state: dict, key: str, price: int, now: dt.datetime, acfg: dict) -> bool:
    prev = state["alerted"].get(key)
    if not prev:
        return True
    if price <= prev["price"] * (1 - acfg.get("renotify_drop_pct", 3) / 100):
        return True
    last = dt.datetime.fromisoformat(prev["at"])
    return now - last >= dt.timedelta(days=acfg.get("renotify_after_days", 7))


def fmt(n: float) -> str:
    return f"{n:,.0f}"


# ---------------------------------------------------------------- 網頁資料

def build_summary(cfg, points, history, state, now) -> dict:
    acfg = cfg["alert"]
    k = acfg.get("sd_multiplier", 2)
    since = (now - dt.timedelta(days=acfg.get("history_days", 365))).isoformat()
    today = now.date().isoformat()
    out = []
    for p in points:
        rows = [r for r in history if r["point"] == p["id"]]
        st = point_stats(history, p["id"], since)
        th = threshold(st, k)
        # 每個出發日最新的一次價格（價格日曆）
        latest = {}
        for r in rows:
            if r["depart"] >= today:
                latest[(r["depart"], r["return"])] = r
        calendar = sorted(latest.values(), key=lambda r: r["depart"])
        # 每天查到的最低價（長期趨勢）
        daily = {}
        for r in rows:
            day = r["checked_at"][:10]
            daily[day] = min(daily.get(day, r["price"]), r["price"])
        best = min(calendar, key=lambda r: r["price"]) if calendar else None
        out.append({
            **{key: p[key] for key in ("id", "name", "dest", "out_from", "back_to", "trip")},
            "target_price": p["target_price"],
            "n": st["n"],
            "mean": round(st["mean"]) if st["mean"] is not None else None,
            "sd": round(st["sd"]) if st["sd"] is not None else None,
            "threshold": round(th) if th is not None else None,
            "ready": st["n"] >= acfg.get("min_samples", 30),
            "best": best and {**best, "url": flights_url(cfg, p, best["depart"], best["return"])},
            "calendar": [{"depart": r["depart"], "return": r["return"], "price": r["price"],
                          "airlines": r["airlines"], "stops": r["stops"],
                          "checked_at": r["checked_at"]} for r in calendar],
            "daily": [{"date": d, "min": v} for d, v in sorted(daily.items())],
        })
    return {
        "generated_at": now.isoformat(timespec="minutes"),
        "currency": cfg.get("currency", "TWD"),
        "sd_multiplier": k,
        "min_samples": acfg.get("min_samples", 30),
        "points": out,
        "alerts": state.get("alerts", [])[-30:][::-1],
    }


# ---------------------------------------------------------------- 主程式

def run(fake: bool = False) -> int:
    cfg = load_config()
    acfg = cfg["alert"]
    k = acfg.get("sd_multiplier", 2)
    now = dt.datetime.now(TZ).replace(microsecond=0)
    points = build_points(cfg)
    tasks = build_tasks(cfg, points, now.date())
    state = load_state()
    history = read_history()

    batch, state["cursor"] = pick_batch(
        tasks, state.get("cursor", 0), cfg.get("max_queries_per_run", 60))
    print(f"共 {len(points)} 個監控點、{len(tasks)} 個日期組合，這次查 {len(batch)} 筆")

    # 用「這次之前」的歷史當基準
    since = (now - dt.timedelta(days=acfg.get("history_days", 365))).isoformat()
    stats = {p["id"]: point_stats(history, p["id"], since) for p in points}
    last_seen = {}
    for r in history:
        last_seen[(r["point"], r["depart"], r["return"])] = r["price"]

    new_rows, alerts, errors, ok = [], [], 0, 0
    getter = fake_price if fake else fetch_price
    delay = 0 if fake else cfg.get("seconds_between_queries", 3)

    for i, (p, depart, ret) in enumerate(batch):
        if i and delay:
            time.sleep(delay + random.uniform(0, 1.5))
        label = f"{p['out_from']}→{p['dest']}→{p['back_to']} {depart}~{ret}"
        try:
            res = getter(cfg, p, depart, ret)
        except Exception as e:
            errors += 1
            print(f"  ✗ {label}：{type(e).__name__}: {str(e)[:120]}")
            if ok == 0 and errors >= 5:
                print("  前 5 筆全部失敗，這次先停止。")
                break
            continue
        ok += 1
        if res is None:
            print(f"  - {label}：查無航班")
            continue

        price = res["price"]
        row = {"checked_at": now.isoformat(), "point": p["id"], "depart": depart,
               "return": ret, **res}
        new_rows.append(row)

        st = stats[p["id"]]
        th = threshold(st, k)
        prev = last_seen.get((p["id"], depart, ret))
        reasons = []
        if th is not None and st["n"] >= acfg.get("min_samples", 30) and price < th:
            reasons.append(f"低於平均 {fmt(st['mean'])} − {k}σ（門檻 {fmt(th)}）")
        if p["target_price"] and price <= p["target_price"]:
            reasons.append(f"低於你設定的目標價 {fmt(p['target_price'])}")
        mark = "🔥" if reasons else "✓"
        print(f"  {mark} {label}：{fmt(price)}")

        key = f"{p['id']}|{depart}|{ret}"
        if reasons and should_alert(state, key, price, now, acfg):
            alerts.append({"p": p, "row": row, "reasons": reasons, "prev": prev,
                           "mean": st["mean"], "key": key})

    append_history(new_rows)
    history.extend(new_rows)

    cur = cfg.get("currency", "TWD")
    for a in alerts:
        p, row = a["p"], a["row"]
        trip = "來回" if p["trip"] == "round-trip" else f"{p['out_from']}去 {p['back_to']}回"
        title = f"✈️ {p['name']} {cur} {fmt(row['price'])} 特價！"
        lines = [
            f"{p['out_from']} → {p['dest']} → {p['back_to']}（{trip}）",
            f"出發 {row['depart']}，回程 {row['return']}",
            f"{row['airlines'] or '航空公司未知'}・{'直飛' if row['stops'] == 0 else str(row['stops']) + ' 次轉機'}",
        ]
        if a["mean"]:
            pct = (1 - row["price"] / a["mean"]) * 100
            lines.append(f"比平均便宜 {pct:.0f}%")
        if a["prev"] is not None and a["prev"] != row["price"]:
            lines.append(f"較上次 {row['price'] - a['prev']:+,}")
        lines += a["reasons"]
        url = flights_url(cfg, p, row["depart"], row["return"])
        sent = notify(title, "\n".join(lines), url)
        print(f"🔔 {title} → {', '.join(sent) or '未發送'}")
        state["alerted"][a["key"]] = {"price": row["price"], "at": now.isoformat()}
        state.setdefault("alerts", []).append({
            "at": now.isoformat(), "point": p["id"], "name": p["name"],
            "depart": row["depart"], "return": row["return"], "price": row["price"],
            "airlines": row["airlines"], "url": url,
        })

    # 清掉已經出發的通知紀錄
    today = now.date().isoformat()
    state["alerted"] = {key: v for key, v in state["alerted"].items()
                        if key.split("|")[1] >= today}
    state["alerts"] = state.get("alerts", [])[-200:]
    state["last_run"] = {"at": now.isoformat(), "queried": len(batch), "ok": ok,
                         "errors": errors, "alerts": len(alerts)}
    save_json(STATE, state)
    save_json(SUMMARY, build_summary(cfg, points, history, state, now))

    print(f"完成：成功 {ok}、失敗 {errors}、通知 {len(alerts)}")
    if batch and ok == 0:
        print("❌ 全部查詢都失敗，可能被 Google 擋了或網頁格式改了。")
        return 1
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--test-notify", action="store_true", help="只發一則測試通知")
    ap.add_argument("--fake", action="store_true", help="用假價格測試（不連網）")
    args = ap.parse_args()
    if args.test_notify:
        sent = notify("✈️ 機票監控測試", "收到這則通知，代表設定成功了！",
                      "https://www.google.com/travel/flights")
        print("已發送：" + (", ".join(sent) or "沒有任何管道"))
        return 0 if sent else 1
    return run(fake=args.fake)


if __name__ == "__main__":
    sys.exit(main())
