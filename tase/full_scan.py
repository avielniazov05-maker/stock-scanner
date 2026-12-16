"""
סריקה מלאה של הבורסה בת"א לפי התנאים של הסריקה האמריקאית:
  שווי שוק > 2B$, מחיר > 10$, מחזור ממוצע > 500K מניות (המרה לשקל לפי שער חי)
ואז "הקו הכחול בסגנון Finviz" + כללי הנגיעה מהסריקה היומית.
פלט: tase/full_scan.log + tase/full_scan.json
"""
import json, math, os, sys, datetime
import yfinance as yf
sys.path.insert(0, os.path.dirname(__file__))
import tase_screener as ts

OUT = os.path.dirname(__file__)
log_lines = []
def log(*a):
    s = " ".join(str(x) for x in a); print(s); log_lines.append(s)

# 1) שער דולר-שקל חי
fx = yf.Ticker("ILS=X").history(period="5d")["Close"].dropna().iloc[-1]
log(f"USD/ILS = {fx:.4f}")

# 2) כל המניות בבורסת ת"א
universe = {}
try:
    from yfinance import EquityQuery
    off = 0
    while True:
        r = yf.screen(EquityQuery("eq", ["exchange", "TLV"]), size=250, offset=off,
                      sortField="intradaymarketcap", sortAsc=False)
        q = r.get("quotes", [])
        for x in q:
            if x.get("quoteType") == "EQUITY":
                universe[x["symbol"]] = x
        if len(q) < 250: break
        off += 250
except Exception as e:
    log("screen failed:", repr(e))
log("TASE equities from Yahoo screener:", len(universe))

# 3) סינון לפי התנאים, מחושב מנתוני היסטוריה (מחיר באגורות -> שקלים)
passed, rows = [], []
ordered = sorted(universe.items(), key=lambda kv: -(kv[1].get("marketCap") or 0))[:300]
for sym, meta in ordered:
    try:
        h = yf.Ticker(sym).history(period="1y", interval="1d", auto_adjust=False)
        h = h.dropna(subset=["Open", "High", "Low", "Close"])
        if len(h) < 80: continue
        div = 100.0 if meta.get("currency", "ILA") == "ILA" else 1.0
        price_ils = h["Close"].iloc[-1] / div
        avg_vol = float(h["Volume"].iloc[-63:].mean())
        sh = meta.get("sharesOutstanding")
        if sh:
            mcap_ils = sh * price_ils
        else:
            mcap_ils = meta.get("marketCap") or 0
        price_usd, mcap_usd = price_ils / fx, mcap_ils / fx
        avg_val_usd = float((h["Close"].iloc[-63:] / div * h["Volume"].iloc[-63:]).mean()) / fx
        # תנאים מותאמים לבורסה הישראלית (אושרו ע"י המשתמש 16/12/2026)
        ok = mcap_usd > 5e8 and avg_val_usd > 1e6 and price_ils > 1
        rows.append((sym, round(mcap_usd/1e9, 2), round(price_usd, 2), int(avg_val_usd), ok))
        if ok:
            c = [{"time": i.strftime("%Y-%m-%d"), "open": r.Open/div, "high": r.High/div,
                  "low": r.Low/div, "close": r.Close/div, "volume": int(r.Volume)} for i, r in h.iterrows()]
            passed.append((sym, meta.get("shortName", ""), c))
    except Exception as e:
        log("FAIL", sym, repr(e))
log(f"Passed filters (cap>500M$, avg daily value>1M$, price>1 ILS): {len(passed)}")
for r in sorted(rows, key=lambda r: -r[1]):
    if r[4]: log("  PASS", r[0], f"cap={r[1]}B$ price={r[2]}$ avg_value={r[3]/1e6:.1f}M$")

# 4) הקו הכחול + כללי נגיעה, עם סיבת פסילה לכמעט-מועמדים
def evaluate(c):
    n, last = len(c), len(c) - 1
    rng = sum((x["high"] - x["low"]) / x["close"] for x in c[-20:]) / 20
    lines = ts._sloped_lines(c) + ts._horizontal_line(c)
    best = None
    for L in lines:
        lv = L["f"](last)
        if lv <= 0: continue
        low_d = (c[last]["low"] - lv) / lv; close_d = (c[last]["close"] - lv) / lv
        if abs(low_d) > 0.06: continue                       # רחוק מהקו – לא רלוונטי
        why = None
        if last - L["p"] < ts.MIN_LEN: why = f"קו קצר ({last-L['p']} ימים < 60)"
        elif low_d > 0.01: why = f"השפל {low_d*100:.1f}% מעל הקו (מעל 1%)"
        elif low_d < -0.03: why = f"השפל {low_d*100:.1f}% מתחת לקו (מעבר ל-3%)"
        elif close_d < -0.02: why = f"סגירה {close_d*100:.1f}% מתחת לקו (מעבר ל-2%)"
        else:
            below = sum(1 for k in range(last-14, last+1) if c[k]["close"] < L["f"](k))
            if below >= 3 and close_d < 0: why = f"{below} סגירות מתחת לקו ב-15 ימים"
        if rng < 0.006: why = f"טווח יומי ממוצע {rng*100:.2f}% (< 0.6%)"
        cand = dict(kind=L["kind"], low_d=round(low_d*100, 2), close_d=round(close_d*100, 2),
                    green=bool(c[last]["close"] >= c[last]["open"]), why=why, p=L["p"],
                    line=[{"time": c[L["p"]]["time"], "value": round(L["f"](L["p"]), 3)},
                          {"time": c[last]["time"], "value": round(lv, 3)}])
        if best is None or (best["why"] and not why) or (bool(best["why"]) == bool(why) and abs(low_d*100) < abs(best["low_d"])):
            best = cand
    return best

hits, rejects, out = [], [], {}
for sym, name, c in passed:
    e = evaluate(c)
    if not e: continue
    out[sym] = {"name": name, "eval": e, "candles": c[-250:]}
    (rejects if e["why"] else hits).append((sym, name, e))

now = datetime.datetime.utcnow() + datetime.timedelta(hours=2)
log(f"\n=== על הקו הכחול ({now:%d/%m %H:%M} שעון ישראל, נר אחרון: {passed[0][2][-1]['time'] if passed else '-'}) ===")
for kind in ["עולה", "אופקי", "יורד", "אופקי (ניסיוני)"]:
    k = [f'{s} {"🟢" if e["green"] else "🔴"} (low {e["low_d"]:+.1f}%, close {e["close_d"]:+.1f}%)' for s, n, e in hits if e["kind"] == kind]
    log(f"{kind}: {', '.join(k) if k else '—'}")
log("\n=== נפסלו (קרובים לקו) ===")
for s, n, e in rejects:
    log(f"{s} ({e['kind']}): {e['why']}")
json.dump(out, open(os.path.join(OUT, "full_scan.json"), "w"))
open(os.path.join(OUT, "full_scan.log"), "w").write("\n".join(log_lines))
