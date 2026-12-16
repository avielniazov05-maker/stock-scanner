"""
TASE mini-Finviz: מחיר, שווי שוק, מחזור + גרף נרות יומי לכל מניה.

התקנה:   pip install yfinance
הרצה:    python tase/tase_screener.py
התוצאה:  docs/tase/index.html (מוגש ב-GitHub Pages)
"""
import json
import math
import datetime
import os
import urllib.request
import urllib.parse
import yfinance as yf

# רשימה לדוגמה – להוסיף/להחליף סימולים (סימול Yahoo + ".TA")
TICKERS = [
    "TEVA.TA", "LUMI.TA", "POLI.TA", "DSCT.TA", "MZTF.TA", "FIBI.TA",
    "ICL.TA", "NICE.TA", "ESLT.TA", "BEZQ.TA", "AZRG.TA", "ALHE.TA",
    "MLSR.TA", "DLEKG.TA", "ORL.TA", "SAE.TA", "SPEN.TA", "ENLT.TA",
    "NVMI.TA", "TSEM.TA", "CLIS.TA", "HARL.TA", "PHOE.TA", "MGDL.TA",
    "STRS.TA", "SKBN.TA", "OPCE.TA", "BIG.TA", "AMOT.TA",
]
PERIOD = "1y"  # כמה היסטוריה להציג בגרף: 6mo / 1y / 2y


def fetch(ticker):
    t = yf.Ticker(ticker)
    hist = t.history(period=PERIOD, interval="1d", auto_adjust=False)
    hist = hist.dropna(subset=["Open", "High", "Low", "Close"])
    if hist.empty:
        raise ValueError("no data")

    # Yahoo מצטט מניות ת"א באגורות – מחלקים ב-100 לשקלים
    candles = [
        {
            "time": idx.strftime("%Y-%m-%d"),
            "open": round(r.Open / 100, 2),
            "high": round(r.High / 100, 2),
            "low": round(r.Low / 100, 2),
            "close": round(r.Close / 100, 2),
            "volume": int(r.Volume) if not math.isnan(r.Volume) else 0,
        }
        for idx, r in hist.iterrows()
    ]
    last, prev = candles[-1], candles[-2] if len(candles) > 1 else candles[-1]
    try:
        shares = t.fast_info.get("shares") or 0
    except Exception:
        shares = 0

    row = {
        "ticker": ticker.replace(".TA", ""),
        "price": last["close"],
        "change": round((last["close"] / prev["close"] - 1) * 100, 2) if prev["close"] else 0,
        "market_cap": round(last["close"] * shares / 1e6, 1),  # מיליוני ₪
        "volume": last["volume"],
    }
    return row, candles


# ---------- סריקת תמיכה: קו כחול "בסגנון Finviz" ----------
# מבוסס על מחקר מדידה של 26 גרפי Finviz (דצמבר 2026):
#  * הקו עובר דרך תחתית גוף הנר (min(open, close)), פתילים יכולים לחצות אותו
#  * נקודות העיגון הן שפלים גדולים: גוף הנר הנמוך ביותר ~10 נרות לפני ו-8 אחרי
#  * הקו מחבר את השפל הגדול האחרון לשפל הגדול המוקדם ביותר שהקו ממנו לא נשבר
#    (שני חלונות: 100 נרות אחרונים וכל הטווח), וממשיך ימינה
#  * התאמה מדודה מול Finviz: ~45% קו זהה, ~55% אותה רמה היום. לא זהה ל-Finviz.
#  * רמה אופקית (ניסיונית, דיוק נמוך יותר): מספר עגול שהשפלים נגעו בו 4+ פעמים
# כללי הנגיעה – לפי ההגדרה של הסריקה היומית:
#  low בין 1% מעל ל-3% מתחת לקו; close מעל (בלי תקרה) או עד 2% מתחת;
#  פסילה: 3+ סגירות מתחת לקו ב-15 ימים (אלא אם היום סגר מעל), טווח יומי ממוצע < 0.6%;
#  קו באורך 60 ימי מסחר לפחות.
MIN_LEN = 60
PIV_L, PIV_R = 10, 8


def _major_pivots(v):
    n, out = len(v), []
    for i in range(n):
        l = 0
        while i - l - 1 >= 0 and v[i - l - 1] >= v[i]:
            l += 1
        r = 0
        while i + r + 1 < n and v[i + r + 1] >= v[i]:
            r += 1
        if l >= min(PIV_L, i) and r >= PIV_R:
            out.append(i)
    return out


def _sloped_lines(c):
    n = len(c)
    B = [min(x["open"], x["close"]) for x in c]
    P = _major_pivots(B)
    if len(P) < 2:
        return []
    q, lines = P[-1], []
    for W in (100, None):
        lo = 0 if W is None else n - W
        for p in P:
            if p >= q or p < lo:
                continue
            s = (B[q] - B[p]) / (q - p)
            line = lambda k, p=p, s=s: B[p] + s * (k - p)
            viol = sum(1 for k in range(p, q + 1) if B[k] < line(k) * 0.995)
            if viol <= 2:
                if not any(L["p"] == p for L in lines):
                    total = (line(n - 1) - B[p]) / B[p]
                    kind = "עולה" if total > 0.03 else "יורד" if total < -0.03 else "אופקי"
                    lines.append({"p": p, "q": q, "f": line, "kind": kind})
                break
    return lines


def _round_step(price):
    raw = price * 0.02
    e = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        if m * e >= raw:
            return m * e


def _horizontal_line(c):
    n = len(c)
    L = [x["low"] for x in c]
    B = [min(x["open"], x["close"]) for x in c]
    piv = [i for i in range(n) if L[i] == min(L[max(0, i - 3):i + 4])]
    step = _round_step(sorted(L)[n // 2])
    best = None
    lv = math.floor(min(L) / step) * step
    while lv <= max(L) + step:
        t = [i for i in piv if min(abs(L[i] - lv), abs(B[i] - lv)) / lv <= 0.006]
        # רצפה אמיתית: מהנגיעה הראשונה ועד היום כמעט אין גופי נרות מתחת לרמה
        if len(t) >= 4:
            under = sum(1 for k in range(t[0], n) if B[k] < lv * 0.99)
            if under <= 3 and (best is None or len(t) > best[0]):
                best = (len(t), lv, t[0])
        lv += step
    if not best:
        return []
    lvl, first = best[1], best[2]
    return [{"p": first, "q": first, "f": lambda k, v=lvl: v, "kind": "אופקי (ניסיוני)"}]


def _check_touch(c, L):
    n, last = len(c), len(c) - 1
    if last - L["p"] < MIN_LEN:
        return None
    lv = L["f"](last)
    if lv <= 0:
        return None
    low_d = (c[last]["low"] - lv) / lv
    close_d = (c[last]["close"] - lv) / lv
    if not (-0.03 <= low_d <= 0.01) or close_d < -0.02:
        return None
    below = sum(1 for k in range(last - 14, last + 1) if c[k]["close"] < L["f"](k))
    if below >= 3 and close_d < 0:
        return None
    return {"kind": L["kind"], "touches": 0,
            "low_dist": round(low_d * 100, 2), "close_dist": round(close_d * 100, 2),
            "green": bool(c[last]["close"] >= c[last]["open"]),
            "line": [{"time": c[L["p"]]["time"], "value": round(L["f"](L["p"]), 2)},
                     {"time": c[last]["time"], "value": round(lv, 2)}]}


def find_support(c):
    if len(c) < MIN_LEN + 5:
        return None
    rng = sum((x["high"] - x["low"]) / x["close"] for x in c[-20:]) / 20
    if rng < 0.006:
        return None
    for L in _sloped_lines(c) + _horizontal_line(c):
        hit = _check_touch(c, L)
        if hit:
            B = [min(x["open"], x["close"]) for x in c]
            hit["touches"] = sum(1 for k in range(L["p"], len(c))
                                 if abs(B[k] - L["f"](k)) / L["f"](k) <= 0.003)
            return hit
    return None


def build_html(rows, candles):
    rows.sort(key=lambda r: r["market_cap"], reverse=True)
    updated = datetime.datetime.now().strftime("%d/%m/%Y %H:%M")
    return (TEMPLATE
            .replace("__ROWS__", json.dumps(rows))
            .replace("__CANDLES__", json.dumps(candles, separators=(",", ":")))
            .replace("__UPDATED__", updated))


def main():
    rows, candles = [], {}
    for tk in TICKERS:
        try:
            row, c = fetch(tk)
            rows.append(row)
            candles[row["ticker"]] = c
            print("OK  ", tk)
        except Exception as e:
            print("FAIL", tk, e)

    hits = []
    for r in rows:
        sup = find_support(candles[r["ticker"]])
        r["support"] = sup
        if sup:
            hits.append((r["ticker"], sup))

    print("\n=== מניות על הקו הכחול ===")
    for kind in ["עולה", "אופקי", "יורד", "אופקי (ניסיוני)"]:
        names = [f'{t} {"🟢" if s["green"] else "🔴"}' for t, s in hits if s["kind"] == kind]
        print(f"{kind}: {', '.join(names) if names else '—'}")

    out = os.path.join(os.path.dirname(__file__), "..", "docs", "tase", "index.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(build_html(rows, candles))

    # טלגרם – רק אם הוגדרו ה-Secrets
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if tok and chat:
        lines = ["🇮🇱 ת\"א – על הקו הכחול"]
        for kind in ["עולה", "אופקי", "יורד", "אופקי (ניסיוני)"]:
            names = [f'{t} {"🟢" if s["green"] else "🔴"}' for t, s in hits if s["kind"] == kind]
            lines.append(f"{kind}: {', '.join(names) if names else '—'}")
        lines.append("https://avielniazov05-maker.github.io/stock-scanner/tase/")
        data = urllib.parse.urlencode({"chat_id": chat, "text": "\n".join(lines)}).encode()
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data, timeout=20)
        except Exception as e:
            print("telegram failed:", e)
    print(f"\nנכתב docs/tase/index.html עם {len(rows)} מניות")


TEMPLATE = """<!DOCTYPE html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>סקרינר ת"א</title>
<script src="https://cdn.jsdelivr.net/npm/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"></script>
<style>
 body{font-family:Arial,sans-serif;background:#0f1115;color:#e6e6e6;margin:0;padding:20px}
 h1{font-size:20px;margin:0 0 4px} .sub{color:#888;font-size:12px;margin-bottom:12px}
 .bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
 input{padding:8px;width:200px;background:#1a1d24;border:1px solid #333;color:#eee;border-radius:4px}
 button{padding:8px 14px;background:#1a1d24;border:1px solid #333;color:#ccc;border-radius:4px;cursor:pointer}
 button.on{background:#2b5fa8;color:#fff;border-color:#2b5fa8}
 #tbl{border-collapse:collapse;width:100%;max-width:900px;margin-top:12px;font-size:14px}
 #tbl th,#tbl td{padding:8px 12px;border-bottom:1px solid #222;text-align:right}
 #tbl th{background:#1a1d24;cursor:pointer;user-select:none} th:hover{color:#4ea1ff}
 #tbl tbody tr{cursor:pointer} #tbl tbody tr:hover td{background:#161a20}
 td.n{font-variant-numeric:tabular-nums;direction:ltr;text-align:right}
 .up{color:#26a69a} .dn{color:#ef5350}
 #grid{display:none;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px;margin-top:12px}
 .card{background:#14171d;border:1px solid #222;border-radius:6px;padding:8px;cursor:pointer}
 .card h3{margin:0 0 4px;font-size:14px;display:flex;justify-content:space-between}
 .mini{height:180px;direction:ltr}
 #modal{z-index:1000;display:none;position:fixed;inset:0;background:rgba(0,0,0,.75);align-items:center;justify-content:center}
 #box{background:#14171d;border:1px solid #333;border-radius:8px;width:min(1000px,95vw);padding:14px}
 #box h2{margin:0 0 8px;font-size:18px;display:flex;justify-content:space-between}
 #big{height:520px;direction:ltr} #x{cursor:pointer;color:#888}
</style></head><body>
<h1>סקרינר בורסת תל אביב</h1>
<div class="sub">עודכן: __UPDATED__ · נרות יומיים · לחיצה על מניה פותחת גרף</div>
<div class="bar">
 <input id="q" placeholder="חיפוש סימול...">
 <button id="vT" class="on">טבלה</button><button id="vC">גרפים</button>
 <button id="vS">🔵 על התמיכה (<span id="ns"></span>)</button>
</div>
<table id="tbl"><thead><tr>
 <th data-k="ticker">סימול</th><th data-k="price">מחיר (₪)</th><th data-k="change">שינוי %</th>
 <th data-k="market_cap">שווי שוק (מ' ₪)</th><th data-k="volume">מחזור (מניות)</th><th>תמיכה</th>
</tr></thead><tbody id="b"></tbody></table>
<div id="grid"></div>
<div id="modal"><div id="box"><h2><span id="mt"></span><span id="x">✕</span></h2><div id="big"></div></div></div>
<script>
const rows=__ROWS__, candles=__CANDLES__;
let key="market_cap", asc=false, view="table", onlySup=false, bigChart=null;
document.getElementById("ns").textContent=rows.filter(r=>r.support).length;
const supTxt=s=>s?`${s.green?"🟢":"🔴"} ${s.kind} · ${s.touches} נגיעות`:"";
const fmt=n=>n.toLocaleString("he-IL");
const chg=n=>`<span class="${n>=0?"up":"dn"}">${n>0?"+":""}${n.toFixed(2)}%</span>`;

function makeChart(el, tk, withVol){
 const c=LightweightCharts.createChart(el,{autoSize:true,
  layout:{background:{color:"#14171d"},textColor:"#aaa"},
  grid:{vertLines:{color:"#1e222a"},horzLines:{color:"#1e222a"}},
  timeScale:{borderColor:"#333",rightOffset:4},rightPriceScale:{borderColor:"#333"}});
 const s=c.addCandlestickSeries({upColor:"#26a69a",downColor:"#ef5350",
  borderVisible:false,wickUpColor:"#26a69a",wickDownColor:"#ef5350"});
 const d=candles[tk]||[]; s.setData(d);
 const r=rows.find(x=>x.ticker===tk);
 if(r&&r.support){const l=c.addLineSeries({color:"#2962ff",lineWidth:2,
  priceLineVisible:false,lastValueVisible:false}); l.setData(r.support.line);}
 if(withVol){
  const v=c.addHistogramSeries({priceFormat:{type:"volume"},priceScaleId:""});
  v.priceScale().applyOptions({scaleMargins:{top:0.8,bottom:0}});
  v.setData(d.map(x=>({time:x.time,value:x.volume,
   color:x.close>=x.open?"rgba(38,166,154,.4)":"rgba(239,83,80,.4)"})));
 }
 c.timeScale().fitContent(); setTimeout(()=>c.timeScale().fitContent(),50); return c;
}
function filtered(){
 const q=document.getElementById("q").value.toUpperCase();
 return rows.filter(r=>r.ticker.includes(q)&&(!onlySup||r.support))
  .sort((a,b)=>(a[key]>b[key]?1:-1)*(asc?1:-1));
}
function draw(){
 const list=filtered();
 if(view==="table"){
  document.getElementById("b").innerHTML=list.map(r=>
   `<tr data-t="${r.ticker}"><td>${r.ticker}</td><td class="n">${fmt(r.price)}</td>
    <td class="n">${chg(r.change)}</td><td class="n">${fmt(r.market_cap)}</td>
    <td class="n">${fmt(r.volume)}</td><td>${supTxt(r.support)}</td></tr>`).join("");
 } else {
  const g=document.getElementById("grid"); g.innerHTML="";
  list.forEach(r=>{
   const card=document.createElement("div"); card.className="card"; card.dataset.t=r.ticker;
   card.innerHTML=`<h3><span>${r.ticker}</span><span>${fmt(r.price)} ₪ ${chg(r.change)}</span></h3><div class="mini"></div>`;
   g.appendChild(card); makeChart(card.querySelector(".mini"), r.ticker, false);
  });
 }
}
function openChart(tk){
 const r=rows.find(x=>x.ticker===tk);
 document.getElementById("mt").innerHTML=
  `${tk} · ${fmt(r.price)} ₪ ${chg(r.change)} · שווי שוק ${fmt(r.market_cap)} מ' ₪ · מחזור ${fmt(r.volume)}`;
 document.getElementById("modal").style.display="flex";
 if(bigChart) bigChart.remove();
 bigChart=makeChart(document.getElementById("big"), tk, true);
}
document.querySelectorAll("th[data-k]").forEach(th=>th.onclick=()=>{
 const k=th.dataset.k; asc = key===k ? !asc : false; key=k; draw();});
document.getElementById("q").oninput=draw;
document.getElementById("b").onclick=e=>{const tr=e.target.closest("tr"); if(tr) openChart(tr.dataset.t);};
document.getElementById("grid").onclick=e=>{const c=e.target.closest(".card"); if(c) openChart(c.dataset.t);};
document.getElementById("x").onclick=()=>document.getElementById("modal").style.display="none";
document.getElementById("modal").onclick=e=>{if(e.target.id==="modal") e.target.style.display="none";};
function setView(v){view=v;
 document.getElementById("tbl").style.display=v==="table"?"table":"none";
 document.getElementById("grid").style.display=v==="charts"?"grid":"none";
 document.getElementById("vT").classList.toggle("on",v==="table");
 document.getElementById("vC").classList.toggle("on",v==="charts"); draw();}
document.getElementById("vT").onclick=()=>setView("table");
document.getElementById("vC").onclick=()=>setView("charts");
document.getElementById("vS").onclick=()=>{onlySup=!onlySup;
 document.getElementById("vS").classList.toggle("on",onlySup); draw();};
draw();
</script></body></html>"""

if __name__ == "__main__":
    main()
