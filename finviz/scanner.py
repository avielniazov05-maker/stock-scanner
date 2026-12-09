#!/usr/bin/env python3
"""סורק תמיכות יומי - הקו הכחול של Finviz.

מושך את רשימת המניות לפי הפילטר הבסיסי, ולכל מניה בודק אם הנר האחרון
נוגע בקו התמיכה ש-Finviz מצייר בגרף היומי. שולח לטלגרם טיקרים בלבד.

פרמטרים (שלי, לא שלך - אפשר לשנות במשתני סביבה):
  MIN_LINE_DAYS  אורך מינימלי של הקו בימי מסחר (ברירת מחדל 60)
  TOUCH_ABOVE    כמה מעל הקו ה-Low של הנר עדיין נחשב נגיעה (1.01 = 1%)
  TOUCH_BELOW    כמה מתחת לקו (0.97 = 3%)
  סגירה: מעל הקו בלי תקרה, או עד 2% מתחתיו.
  MODE           daily (ברירת מחדל) או prejump (ניסוי: נר ירוק/פטיש, סטופ עד 2%)
"""
import os
import re
import sys
import time
import json
import concurrent.futures as cf

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
BASE = "https://finviz.com"
MIN_LINE_DAYS = float(os.getenv("MIN_LINE_DAYS", "60"))
TOUCH_ABOVE = float(os.getenv("TOUCH_ABOVE", "1.01"))
TOUCH_BELOW = float(os.getenv("TOUCH_BELOW", "0.97"))
MODE = os.getenv("MODE", "daily")
X_NOW = 597          # מיקום הנר הנוכחי בציר ה-x של הקווים
PX_PER_DAY = 3
H = 300              # גובה ציר ה-y של הקווים

# הפילטר הבסיסי שלך: שווי מעל 2B, מחיר מעל 10, מחזור ממוצע מעל 500K, מניות בלבד.
SEGMENTS = [
    f"cap_{cap},sh_avgvol_{vol},sh_price_o10,ind_stocksonly"
    for cap in ("mid", "large", "mega")
    for vol in ("500to1000", "o1000")
]

session = requests.Session()
session.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})


def get(url, retries=3, as_json=False):
    last = None
    for i in range(retries):
        try:
            r = session.get(url, timeout=30)
            if r.status_code == 200:
                return r.json() if as_json else r.text
            last = f"HTTP {r.status_code}"
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"{url} -> {last}")


# ---------- רשימת המניות ----------

def segment_tickers(filters, order=""):
    base = f"{BASE}/screener.ashx?v=111&f={filters}{order}"
    html = get(base)
    m = re.search(r"#1 / (\d+) Total", html)
    total = int(m.group(1)) if m else 0
    found = set(re.findall(r"[?&]t=([A-Z][A-Z\.\-]*)", html))
    pages = min(total, 400)
    for start in range(21, pages + 1, 20):
        found |= set(re.findall(r"[?&]t=([A-Z][A-Z\.\-]*)",
                                get(f"{base}&r={start}")))
        time.sleep(0.2)
    return total, found


def all_tickers():
    out = set()
    for seg in SEGMENTS:
        total, got = segment_tickers(seg)
        if total > 400:  # תקרת 400 שורות: משלימים מהצד ההפוך
            _, more = segment_tickers(seg, "&o=-ticker")
            got |= more
            _, more = segment_tickers(seg, "&o=ticker")
            got |= more
        out |= got
        print(f"segment {seg}: total={total} got={len(got)}", flush=True)
    return sorted(out)


# ---------- ניתוח הקווים ----------

def line_value(y_px, vmin, vmax):
    return vmax - y_px * (vmax - vmin) / H


def y_at(x1, y1, x2, y2, x):
    if x2 == x1:
        return y2
    return y1 + (y2 - y1) * (x - x1) / (x2 - x1)


def candidate_lines(patterns):
    """מחזיר קווי תמיכה: kind 3 = קו תמיכה, kind>=4 = הקו התחתון של תעלה/תבנית."""
    lines = []
    for p in patterns:
        k = p.get("kind")
        if k == 3:
            lines.append(("support", p["x1"], p["y1"], p["x2"], p["y2"]))
        elif k is not None and k >= 4 and p.get("x3"):
            lines.append(("channel_lower", p["x3"], p["y3"], p["x4"], p["y4"]))
    return lines


def classify(kind, y1, y2):
    if kind == "channel_lower":
        return "channel_lower"
    if y2 < y1 - 3:
        return "ascending"
    if y2 > y1 + 3:
        return "descending"
    return "horizontal"


def is_preopen_bar(ts):
    """True אם הנר האחרון הוא של היום (שעון ניו יורק) והמסחר עוד לא נפתח."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    ny = datetime.now(ZoneInfo("America/New_York"))
    bar_day = datetime.fromtimestamp(ts, timezone.utc).date()
    return bar_day == ny.date() and (ny.hour * 60 + ny.minute) < 570


def analyze(j):
    """מקבל את תשובת ה-API ומחזיר רשימת התאמות (בדרך כלל אחת או ריקה)."""
    pats = j.get("patterns") or []
    vmin, vmax = j.get("patternsMinRange"), j.get("patternsMaxRange")
    if not pats or vmin is None or vmax is None or not j.get("close"):
        return []
    n = len(j["close"]) - 1
    x_now = X_NOW
    # לפני פתיחת המסחר Finviz כבר פותח נר של היום מהפרה-מרקט: מתעלמים ממנו
    if is_preopen_bar(j["date"][n]):
        n -= 1
        x_now -= PX_PER_DAY
    O, L, C = j["open"][n], j["low"][n], j["close"][n]
    hits = []
    for kind, x1, y1, x2, y2 in candidate_lines(pats):
        days = (x_now - x1) / PX_PER_DAY
        if days < MIN_LINE_DAYS:
            continue
        lv = line_value(y_at(x1, y1, x2, y2, x_now), vmin, vmax)
        if not (lv * TOUCH_BELOW <= L <= lv * TOUCH_ABOVE):
            continue
        if MODE == "prejump":
            body = abs(C - O)
            lower_wick = min(O, C) - L
            green = C > O
            hammer = lower_wick >= 2 * body and lower_wick > 0
            stop = min(L, lv) * 0.995
            if not (lv <= C <= lv * 1.01 and C <= L * 1.015
                    and (green or hammer) and (C - stop) / C <= 0.02):
                continue
        else:
            # נגיעה בקו + סגירה מעליו (בלי תקרה) או מעט מתחתיו (עד 2%)
            if C < lv * 0.98:
                continue
        hits.append({"group": classify(kind, y1, y2), "line": round(lv, 2),
                     "low": L, "close": C, "days": round(days)})
    return hits


def scan_one(t):
    j = get(f"{BASE}/api/quote.ashx?aftermarket=false&instrument=stock"
            f"&patterns=true&premarket=false&rev=1&ticker={t}&timeframe=d",
            as_json=True)
    time.sleep(0.25)
    return t, analyze(j)


# ---------- פלט ----------

GROUP_TITLES = {
    "ascending": "בתעלה/קו עולה",
    "horizontal": "אופקית",
    "channel_lower": "גבול תחתון של תעלה",
    "descending": "קו יורד (לבדוק בעין)",
}


def chart_links(tickers):
    return [f"{BASE}/screener.ashx?v=210&t={','.join(tickers[i:i+20])}"
            for i in range(0, len(tickers), 20)]


def telegram(text):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        print("[no telegram creds]\n" + text)
        return
    for i in range(0, len(text), 3800):
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat, "text": text[i:i + 3800],
                            "disable_web_page_preview": "true"}, timeout=30)


def main():
    # בדיקת נגישות ראשונה: אם Finviz חוסם את השרת, אומרים את זה במפורש.
    try:
        get(f"{BASE}/api/quote.ashx?aftermarket=false&instrument=stock"
            "&patterns=true&premarket=false&rev=1&ticker=AAPL&timeframe=d",
            retries=2, as_json=True)
    except Exception as e:  # noqa: BLE001
        telegram(f"הסריקה לא רצה: Finviz לא נגיש מהשרת.\n{e}")
        sys.exit(1)

    tickers = all_tickers()
    print(f"{len(tickers)} tickers", flush=True)
    if len(tickers) < 1000:
        telegram(f"אזהרה: נמצאו רק {len(tickers)} מניות ברשימה (צפוי ~1,575). "
                 "הסריקה חלקית.")

    results, failed = {}, []
    with cf.ThreadPoolExecutor(max_workers=2) as ex:
        futs = {ex.submit(scan_one, t): t for t in tickers}
        for f in cf.as_completed(futs):
            try:
                t, hits = f.result()
                if hits:
                    results[t] = hits
            except Exception:  # noqa: BLE001
                failed.append(futs[f])
    for t in list(failed):  # ניסיון חוזר איטי לנכשלות
        try:
            _, hits = scan_one(t)
            failed.remove(t)
            if hits:
                results[t] = hits
        except Exception:  # noqa: BLE001
            pass

    groups = {}
    for t, hits in results.items():
        groups.setdefault(hits[0]["group"], []).append(t)

    title = "סריקת תמיכות (קו כחול של Finviz)"
    if MODE == "prejump":
        title += " - ניסוי לפני קפיצה"
    lines = [title, f"נסרקו {len(tickers) - len(failed)} מתוך {len(tickers)}"]
    for g in ("ascending", "horizontal", "channel_lower", "descending"):
        if groups.get(g):
            lines.append(f"\n{GROUP_TITLES[g]} ({len(groups[g])}):")
            lines.append(", ".join(sorted(groups[g])))
    if not results:
        lines.append("\nלא נמצאו מניות.")
    allt = sorted(results)
    if allt:
        lines.append("\nגרפים:")
        lines += chart_links(allt)
    lines.append("\nאלה מועמדות לפי הקו. הבדיקה בעין עדיין שלך.")
    if failed:
        lines.append(f"לא נסרקו ({len(failed)}): " + ", ".join(failed[:30]))
    telegram("\n".join(lines))
    print(json.dumps(results, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
