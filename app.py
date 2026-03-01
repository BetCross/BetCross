import streamlit as st
import requests
from datetime import datetime

st.set_page_config(
    page_title="Kalshi Temperature Monitor",
    page_icon="⚡",
    layout="wide",
)

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;600&family=Syne:wght@400;700;800&display=swap');
html, body, [class*="css"] { font-family: 'Syne', sans-serif; }
.stApp { background: #07070f; }
.pulse { display:inline-block;width:8px;height:8px;border-radius:50%;background:#00e676;margin-right:8px;vertical-align:middle;animation:pulse 2s infinite; }
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.2}}
div[data-testid="stMetric"] { background:#0f0f1e;border-radius:10px;padding:12px;border:1px solid #1e1e3a; }
div[data-testid="stMetric"] label { color:#444 !important;font-size:11px !important;text-transform:uppercase;letter-spacing:1px; }
div[data-testid="stMetric"] [data-testid="stMetricValue"] { color:#fff !important;font-family:'IBM Plex Mono' !important; }
</style>
""", unsafe_allow_html=True)

# ── City config ───────────────────────────────────────────────────────────────
# NWS coordinates match the exact stations Kalshi uses for settlement:
# NYC  → Central Park (OKX office)
# CHI  → Midway Airport (LOT office)
# MIA  → Miami International Airport (MFL office)
# AUS  → Austin-Bergstrom Airport (EWX office)
CITIES = {
    "NYC": {"name": "New York City", "emoji": "🗽", "series": "KXHIGHNY",
            "nws_lat": 40.7789, "nws_lon": -73.9692},
    "CHI": {"name": "Chicago",       "emoji": "🌬️", "series": "KXHIGHCHI",
            "nws_lat": 41.9742, "nws_lon": -87.9073},
    "MIA": {"name": "Miami",         "emoji": "🌴", "series": "KXHIGHMI",
            "nws_lat": 25.7959, "nws_lon": -80.2870},
    "AUS": {"name": "Austin",        "emoji": "🤠", "series": "KXHIGHAUS",
            "nws_lat": 30.1945, "nws_lon": -97.6699},
}

KALSHI_API     = "https://api.elections.kalshi.com/trade-api/v2"
NWS_HEADERS    = {"User-Agent": "KalshiMonitor/3.0 (streamlit-app)"}
EDGE_THRESHOLD = 1.5
REFRESH_SECS   = 300  # 5 min — NWS updates every few hours so no need to hammer it

# ── NWS: two-step fetch (points → forecast URL → highs) ──────────────────────
# We cache the forecast URL per city for the session so we only call /points once

@st.cache_data(ttl=3600)  # forecast URL rarely changes — cache for 1 hour
def get_nws_forecast_url(lat, lon):
    r = requests.get(
        f"https://api.weather.gov/points/{lat},{lon}",
        headers=NWS_HEADERS, timeout=10
    )
    r.raise_for_status()
    return r.json()["properties"]["forecast"]

@st.cache_data(ttl=REFRESH_SECS)
def fetch_nws_highs(lat, lon):
    """
    Returns dict of {date_str: {"high": float, "shortForecast": str}}
    and the NWS generation timestamp.
    """
    forecast_url = get_nws_forecast_url(lat, lon)
    r = requests.get(forecast_url, headers=NWS_HEADERS, timeout=10)
    r.raise_for_status()
    data     = r.json()["properties"]
    gen_time = data["generatedAt"][:16].replace("T", " ") + " UTC"
    highs    = {}
    for p in data["periods"]:
        if p["isDaytime"] and p["temperatureUnit"] == "F":
            highs[p["startTime"][:10]] = {
                "high":          p["temperature"],
                "shortForecast": p["shortForecast"],
            }
    return highs, gen_time

# ── Kalshi markets ────────────────────────────────────────────────────────────
@st.cache_data(ttl=60)  # Kalshi prices change quickly — refresh every minute
def fetch_markets(series):
    r = requests.get(f"{KALSHI_API}/markets", timeout=8,
                     params={"series_ticker": series, "status": "open", "limit": 100})
    r.raise_for_status()
    out = []
    for m in r.json().get("markets", []):
        st_type = m.get("strike_type", "")
        try:
            date_str = datetime.strptime(m["event_ticker"][-7:], "%y%b%d").strftime("%Y-%m-%d")
        except:
            continue
        e = {
            "ticker":      m["ticker"], "date": date_str, "strike_type": st_type,
            "floor":       m.get("floor_strike"), "cap": m.get("cap_strike"),
            "yes_bid":     m.get("yes_bid", 0),   "yes_ask": m.get("yes_ask", 0),
            "subtitle":    m.get("subtitle", ""),
        }
        if   st_type == "between" and e["floor"] and e["cap"]: e.update({"blo": e["floor"], "bhi": e["cap"]})
        elif st_type == "greater" and e["floor"]:              e.update({"blo": e["floor"]+1, "bhi": 999})
        elif st_type == "less"    and e["cap"]:                e.update({"blo": -999, "bhi": e["cap"]-1})
        else: continue
        out.append(e)
    return out

# ── Edge scoring ──────────────────────────────────────────────────────────────
def score(m, high):
    if high is None: return "SKIP"
    st_type  = m["strike_type"]
    nws      = float(high)
    yes_mid  = (m["yes_bid"] + m["yes_ask"]) / 2 / 100
    blo, bhi = m["blo"], m["bhi"]
    if st_type == "between":
        if nws < blo and (blo-nws) >= EDGE_THRESHOLD and yes_mid > 0.12: return "BET NO"
        if nws > bhi and (nws-bhi) >= EDGE_THRESHOLD and yes_mid > 0.12: return "BET NO"
        if blo <= nws <= bhi and yes_mid < 0.40:                          return "BET YES"
    elif st_type == "greater":
        if (nws - m["floor"]) >= EDGE_THRESHOLD and yes_mid < 0.75:  return "BET YES"
        if (m["floor"] - nws) >= EDGE_THRESHOLD and yes_mid > 0.25:  return "BET NO"
    elif st_type == "less":
        if (m["cap"] - nws)   >= EDGE_THRESHOLD and yes_mid < 0.75:  return "BET YES"
        if (nws - m["cap"])   >= EDGE_THRESHOLD and yes_mid > 0.25:  return "BET NO"
    return "SKIP"

# ── Header ────────────────────────────────────────────────────────────────────
st.markdown(f"""
<div style="display:flex;align-items:center;margin-bottom:4px">
  <span class="pulse"></span>
  <span style="font-size:28px;font-weight:800;color:#fff">Kalshi Temperature Monitor</span>
</div>
<div style="color:#444;font-size:12px;font-family:'IBM Plex Mono';margin-bottom:24px">
  NYC · Chicago · Miami · Austin &nbsp;·&nbsp; Kalshi × NWS Official Forecast &nbsp;·&nbsp;
  auto-refreshes every {REFRESH_SECS//60} min &nbsp;·&nbsp; checked {datetime.now().strftime('%I:%M:%S %p')}
</div>
""", unsafe_allow_html=True)

# ── Fetch all cities ──────────────────────────────────────────────────────────
all_signals = []
city_data   = {}

for key, cfg in CITIES.items():
    highs = markets = gen_time = None
    err   = None
    try:
        highs, gen_time = fetch_nws_highs(cfg["nws_lat"], cfg["nws_lon"])
        markets         = fetch_markets(cfg["series"])
        for m in markets:
            nws_info      = highs.get(m["date"])
            high          = nws_info["high"]          if nws_info else None
            short_fcst    = nws_info["shortForecast"] if nws_info else ""
            m["signal"]   = score(m, high)
            m["forecast"] = high
            m["conditions"] = short_fcst
            m["yes_mid"]  = round((m["yes_bid"] + m["yes_ask"]) / 2, 1)
            if m["signal"] != "SKIP":
                all_signals.append({**m, "city": cfg["name"], "emoji": cfg["emoji"]})
    except Exception as e:
        err = str(e)
    city_data[key] = {
        "cfg": cfg, "highs": highs, "markets": markets or [],
        "gen_time": gen_time, "err": err,
    }

# ── Summary metrics ───────────────────────────────────────────────────────────
total_contracts = sum(len(d["markets"]) for d in city_data.values())
yes_count = sum(1 for s in all_signals if s["signal"] == "BET YES")
no_count  = sum(1 for s in all_signals if s["signal"] == "BET NO")

c1, c2, c3, c4 = st.columns(4)
c1.metric("Total Open Contracts", total_contracts)
c2.metric("🟢 BET YES Signals",  yes_count)
c3.metric("🔴 BET NO Signals",   no_count)
c4.metric("Cities Monitored",    len(CITIES))

# ── Active signals banner ─────────────────────────────────────────────────────
if all_signals:
    st.markdown("<div style='margin:24px 0 10px;color:#333;font-size:10px;text-transform:uppercase;letter-spacing:2px'>🚨 Active Signals</div>", unsafe_allow_html=True)
    sig_cols = st.columns(min(len(all_signals), 3))
    for i, s in enumerate(all_signals[:6]):
        col   = sig_cols[i % 3]
        color = "#00e676" if s["signal"] == "BET YES" else "#ff5252"
        icon  = "🟢" if s["signal"] == "BET YES" else "🔴"
        col.markdown(f"""
        <div style="background:#0f0f1e;border:1px solid {color}44;border-left:3px solid {color};
                    border-radius:8px;padding:12px 14px;margin-bottom:8px">
          <div style="color:{color};font-size:13px;font-weight:700">{icon} {s['signal']}</div>
          <div style="color:#fff;font-size:12px;margin:3px 0">{s['emoji']} {s['city']} — {s['subtitle']}</div>
          <div style="color:#666;font-size:11px;font-family:'IBM Plex Mono'">
            {s['date']} · NWS: {s['forecast']}°F · YES: {s['yes_mid']}¢
          </div>
          <div style="color:#555;font-size:10px;font-family:'IBM Plex Mono';margin-top:2px">{s.get('conditions','')}</div>
          <a href="https://kalshi.com/markets/{s['ticker'].split('-')[0].lower()}" target="_blank"
             style="color:{color};font-size:11px;font-family:'IBM Plex Mono';text-decoration:none">Open on Kalshi →</a>
        </div>
        """, unsafe_allow_html=True)
else:
    st.markdown("""
    <div style="background:#0f0f1e;border:1px solid #1e1e3a;border-radius:8px;
                padding:14px 18px;margin:16px 0;color:#444;font-size:13px;text-align:center">
      ⚪ No edge signals right now — monitoring...
    </div>
    """, unsafe_allow_html=True)

# ── City tabs ─────────────────────────────────────────────────────────────────
st.markdown("<div style='margin:28px 0 12px;color:#333;font-size:10px;text-transform:uppercase;letter-spacing:2px'>All Contracts by City</div>", unsafe_allow_html=True)

tabs = st.tabs([f"{d['cfg']['emoji']} {d['cfg']['name']}" for d in city_data.values()])

for tab, (key, data) in zip(tabs, city_data.items()):
    with tab:
        cfg      = data["cfg"]
        markets  = data["markets"]
        err      = data["err"]
        gen_time = data["gen_time"]

        if err:
            st.error(f"Error loading {cfg['name']}: {err}")
            continue

        if gen_time:
            st.markdown(f"<div style='color:#333;font-size:11px;font-family:IBM Plex Mono;margin-bottom:10px'>NWS forecast generated: {gen_time}</div>", unsafe_allow_html=True)

        if not markets:
            st.info(f"No open contracts for {cfg['name']} right now.")
            continue

        h = st.columns([2, 3, 2, 3, 2, 2])
        for col, label in zip(h, ["Date", "Bracket", "NWS High", "Conditions", "YES Price", "Signal"]):
            col.markdown(f"<div style='color:#444;font-size:10px;text-transform:uppercase;letter-spacing:1px;padding:4px 0'>{label}</div>", unsafe_allow_html=True)
        st.markdown("<hr style='border:none;border-top:1px solid #1a1a2e;margin:2px 0 6px'>", unsafe_allow_html=True)

        for m in sorted(markets, key=lambda x: (x["date"], x.get("blo", 0))):
            sig        = m["signal"]
            high       = m["forecast"]
            yp         = m["yes_mid"]
            conditions = m.get("conditions", "")

            if   sig == "BET YES": bg, sc, icon = "#0a1f12", "#00e676", "🟢"
            elif sig == "BET NO":  bg, sc, icon = "#1f0a0a", "#ff5252", "🔴"
            else:                  bg, sc, icon = "#0c0c18", "#444",    "⚪"

            row = st.columns([2, 3, 2, 3, 2, 2])
            s = f"background:{bg};border-radius:5px;padding:6px 10px;margin-bottom:2px"
            with row[0]: st.markdown(f"<div style='{s}'><span style='font-family:IBM Plex Mono;font-size:12px;color:#777'>{m['date']}</span></div>", unsafe_allow_html=True)
            with row[1]: st.markdown(f"<div style='{s}'><span style='color:#ddd;font-size:13px'>{m['subtitle']}</span></div>", unsafe_allow_html=True)
            with row[2]: st.markdown(f"<div style='{s}'><span style='color:#fff;font-weight:700;font-family:IBM Plex Mono'>{f'{high}°F' if high else '—'}</span></div>", unsafe_allow_html=True)
            with row[3]: st.markdown(f"<div style='{s}'><span style='color:#666;font-size:11px'>{conditions[:30]}</span></div>", unsafe_allow_html=True)
            with row[4]: st.markdown(f"<div style='{s}'><span style='color:#888;font-family:IBM Plex Mono'>{yp}¢</span></div>", unsafe_allow_html=True)
            with row[5]: st.markdown(f"<div style='{s}'><span style='color:{sc};font-weight:700;font-family:IBM Plex Mono'>{icon} {sig}</span></div>", unsafe_allow_html=True)

# ── Footer + auto-refresh ─────────────────────────────────────────────────────
st.markdown(f"""
<div style="margin-top:40px;color:#1e1e2e;font-size:11px;font-family:'IBM Plex Mono';text-align:center">
  Data: NWS api.weather.gov · Kalshi KXHIGHNY/CHI/MI/AUS · ±{EDGE_THRESHOLD}°F threshold · refreshes every {REFRESH_SECS//60}min
</div>
""", unsafe_allow_html=True)

import time
time.sleep(REFRESH_SECS)
st.rerun()
