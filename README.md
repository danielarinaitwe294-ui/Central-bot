# Central-bot
AI-powered scalping bot with 5 voting agents, daily target, WhatsApp alerts, and a web dashboard. Built for MT4/MT5, Deriv, Exness, and crypto exchanges. $60 one-time license.
#!/usr/bin/env python3
"""
The Central Scalping Bot — trading bot
Runs on your VPS / home computer / old Android phone (NOT on Render).
"""
import os, sys, time, json, hmac, hashlib, uuid, logging, threading, shutil
import subprocess
from pathlib import Path
from datetime import datetime, timezone
from collections import deque

BASE = Path(os.environ.get("BOT_HOME", "/opt/central-scalping-bot"))
DATA_DIR = BASE / "data"; DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR  = BASE / "logs"; LOG_DIR.mkdir(parents=True, exist_ok=True)

def _load_dotenv():
    p = BASE / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
_load_dotenv()

def E(k, d=""):     return os.environ.get(k, d)
def Eb(k, d=False): return E(k, "true" if d else "false").lower() == "true"
def Ef(k, d=0.0):
    try: return float(E(k, str(d)))
    except: return d
def Ei(k, d=0):
    try: return int(E(k, str(d)))
    except: return d

LICENSE_KEY           = E("LICENSE_KEY")
LICENSE_URL           = E("LICENSE_URL", "https://central-bot.onrender.com/api/verify-license")
EXCHANGE_NAME         = E("EXCHANGE_NAME", "binance")
EXCHANGE_API_KEY      = E("EXCHANGE_API_KEY")
EXCHANGE_SECRET       = E("EXCHANGE_SECRET")
SYMBOL                = E("SYMBOL", "BTC/USDT")
TIMEFRAME             = E("TIMEFRAME", "1m")
RISK_PCT              = Ef("RISK_PCT", 0.5)
DAILY_TARGET_USD      = Ef("DAILY_TARGET_USD", 0)
DAILY_TARGET_ACTION   = E("DAILY_TARGET_ACTION", "pause").lower()
DAILY_LOSS_LIMIT_USD  = Ef("DAILY_LOSS_LIMIT_USD", 0)
WHATSAPP_TOKEN        = E("WHATSAPP_TOKEN")
PHONE_NUMBER_ID       = E("PHONE_NUMBER_ID")
WHATSAPP_OWNER_NUMBER = E("WHATSAPP_OWNER_NUMBER", "256789873308")
USE_GEMINI            = Eb("USE_GEMINI", False)
GEMINI_KEY            = E("GEMINI_KEY")
COUNCIL_MIN_YES       = Ei("COUNCIL_MIN_YES", 3)
VOICE_ENABLED         = Eb("VOICE_ENABLED", False)
VOICE_RATE            = E("VOICE_RATE", "150")

AGENTS_ENABLED = {
    "TrendAgent":     E("AGENT_TREND", "enabled") == "enabled",
    "RiskAgent":      E("AGENT_RISK", "enabled") == "enabled",
    "SentimentAgent": E("AGENT_SENTIMENT", "enabled") == "enabled",
    "ExecutionAgent": E("AGENT_EXECUTION", "enabled") == "enabled",
    "GuardianAgent":  E("AGENT_GUARDIAN", "enabled") == "enabled",
}

logging.basicConfig(level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[logging.FileHandler(LOG_DIR / "bot.log"), logging.StreamHandler()])
log = logging.getLogger("central")

# ---------- VOICE ----------
_TTS = None
for _c in ("espeak-ng", "espeak", "spd-say", "say"):
    if shutil.which(_c): _TTS = _c; break
_voice_last = 0.0
_voice_lock = threading.Lock()

def _say(text):
    global _voice_last
    if not _TTS: log.info("[voice] %s", text); return
    with _voice_lock:
        now = time.time()
        if now - _voice_last < 3.0: return
        _voice_last = now
        try:
            if _TTS in ("espeak-ng", "espeak"):
                subprocess.run([_TTS, "-v", "en-us", "-s", VOICE_RATE, text],
                               timeout=10, check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif _TTS == "spd-say":
                subprocess.run([_TTS, "-w", text], timeout=10, check=False)
            else:
                subprocess.run([_TTS, text], timeout=10, check=False)
        except Exception as e: log.warning("voice: %s", e)

def speak(text, async_=True):
    if not VOICE_ENABLED: log.info("[voice off] %s", text); return
    if async_: threading.Thread(target=_say, args=(text,), daemon=True).start()
    else: _say(text)

def voice_connected():    speak("The Central Scalping Bot is connected")
def voice_disconnected(): speak("Warning. The Central Scalping Bot is disconnected")
def voice_reconnected():  speak("The Central Scalping Bot is back online")
def voice_target_hit():   speak("Daily target reached")
def voice_kill():         speak("Emergency stop triggered")

# ---------- WHATSAPP ----------
def _wa_target(to):
    if to and len(to) >= 12 and to.startswith("256"): return to
    return WHATSAPP_OWNER_NUMBER

def wa_send(to, message):
    if not WHATSAPP_TOKEN or not PHONE_NUMBER_ID:
        log.warning("WhatsApp not configured"); return False
    try:
        import requests
        r = requests.post(
            f"https://graph.facebook.com/v21.0/{PHONE_NUMBER_ID}/messages",
            json={"messaging_product": "whatsapp", "to": _wa_target(to),
                  "type": "text", "text": {"body": message}},
            headers={"Authorization": f"Bearer {WHATSAPP_TOKEN}"}, timeout=10)
        if r.status_code != 200:
            log.error("WA %s: %s", r.status_code, r.text[:200]); return False
        return True
    except Exception as e: log.error("WA: %s", e); return False

def _wa_async(to, msg):
    threading.Thread(target=wa_send, args=(to, msg), daemon=True).start()

def wa_connected(to):    _wa_async(to, "✅ The Central Scalping Bot is connected.")
def wa_disconnected(to): _wa_async(to, "⚠️ The Central Scalping Bot is DISCONNECTED.")
def wa_reconnected(to):  _wa_async(to, "✅ The Central Scalping Bot is back online.")
def wa_target_hit(to, pnl, target):
    _wa_async(to, f"🎯 Daily target reached: ${pnl:.2f} / ${target:.2f}")
def wa_kill(to, reason): _wa_async(to, f"🚨 Emergency stop: {reason}")
def wa_trade_opened(to, side, price, size):
    _wa_async(to, f"📈 {side.upper()} @ ${price:.2f} · size {size}")
def wa_trade_closed(to, side, pnl):
    _wa_async(to, f"💰 {side.upper()} closed · PnL ${pnl:+.2f}")

# ---------- DAILY TARGET ----------
TARGET_FILE = DATA_DIR / "daily_target.json"
def _today(): return datetime.now(timezone.utc).strftime("%Y-%m-%d")
def _dt_load():
    try: return json.loads(TARGET_FILE.read_text())
    except Exception: return {"date": _today(), "pnl": 0.0, "trades": 0, "hit": False}
def _dt_save(s): TARGET_FILE.write_text(json.dumps(s, indent=2))
def _dt_roll(s):
    if s.get("date") != _today():
        s = {"date": _today(), "pnl": 0.0, "trades": 0, "hit": False}
        _dt_save(s)
    return s
def record_trade(pnl):
    s = _dt_roll(_dt_load()); s["pnl"] = round(s["pnl"] + pnl, 4); s["trades"] += 1
    if DAILY_TARGET_USD > 0 and s["pnl"] >= DAILY_TARGET_USD: s["hit"] = True
    _dt_save(s); return s
def dt_state(balance=None):
    s = _dt_roll(_dt_load())
    t = DAILY_TARGET_USD if DAILY_TARGET_USD > 0 else (balance * 0.02 if balance else 0)
    ll = DAILY_LOSS_LIMIT_USD if DAILY_LOSS_LIMIT_USD > 0 else (balance * 0.03 if balance else 0)
    return {**s, "target": round(t, 2), "loss_limit": round(ll, 2),
            "progress_pct": round(min(100, s["pnl"]/t*100), 1) if t > 0 else 0,
            "remaining": round(max(0, t - s["pnl"]), 2) if t > 0 else 0}
def is_target_hit(balance=None):
    t = DAILY_TARGET_USD if DAILY_TARGET_USD > 0 else (balance * 0.02 if balance else 0)
    return t > 0 and _dt_roll(_dt_load())["pnl"] >= t
def is_loss_limit_hit(balance=None):
    l = DAILY_LOSS_LIMIT_USD if DAILY_LOSS_LIMIT_USD > 0 else (balance * 0.03 if balance else 0)
    return l > 0 and _dt_roll(_dt_load())["pnl"] <= -l

# ---------- INDICATORS ----------
def ema(s, p): return s.ewm(span=p, adjust=False).mean()
def rsi(close, p=14):
    d = close.diff()
    g = d.clip(lower=0).ewm(alpha=1/p, adjust=False).mean()
    l = (-d.clip(upper=0)).ewm(alpha=1/p, adjust=False).mean()
    return 100 - 100 / (1 + g / l.replace(0, float("nan")))
def atr(df, p=14):
    import pandas as pd
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([h-l, (h-c.shift()).abs(), (l-c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1/p, adjust=False).mean()
def _adx(df, p=14):
    import numpy as np, pandas as pd
    h, l, c = df["high"], df["low"], df["close"]
    up, dn = h.diff(), -l.diff()
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = pd.concat([h-l, (h-c.shift()).abs(), (l-c.shift()).abs()], axis=1).max(axis=1)
    a = tr.ewm(alpha=1/p, adjust=False).mean()
    pdi = 100 * pd.Series(pdm, index=df.index).ewm(alpha=1/p, adjust=False).mean() / a
    mdi = 100 * pd.Series(mdm, index=df.index).ewm(alpha=1/p, adjust=False).mean() / a
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, float("nan"))
    return dx.ewm(alpha=1/p, adjust=False).mean().iloc[-1]

# ---------- AGENTS ----------
_HEALTH = {n: {"status": "idle", "latency_ms": 0, "last_ok": None, "error": None}
           for n in ("TrendAgent","RiskAgent","SentimentAgent","ExecutionAgent","GuardianAgent")}
def agent_health(): return {k: dict(v) for k, v in _HEALTH.items()}

def _timed(name, fn, *args, timeout=6, **kw):
    box = {}
    def run():
        try: box["result"] = fn(*args, **kw)
        except Exception as e: box["error"] = e
    t0 = time.time()
    th = threading.Thread(target=run, daemon=True)
    th.start(); th.join(timeout=timeout)
    ms = int((time.time() - t0) * 1000)
    if th.is_alive():
        _HEALTH[name] = {"status":"error","latency_ms":ms,
                         "last_ok":_HEALTH[name].get("last_ok"),
                         "error":f"timeout {timeout}s"}
        return {"agent":name,"vote":"abstain","score":0.0,"reason":"timeout"}
    if "error" in box:
        e = box["error"]
        _HEALTH[name] = {"status":"error","latency_ms":ms,
                         "last_ok":_HEALTH[name].get("last_ok"),
                         "error":f"{type(e).__name__}: {str(e)[:120]}"}
        log.error("agent %s: %s", name, e)
        return {"agent":name,"vote":"abstain","score":0.0,"reason":f"error {type(e).__name__}"}
    st = "healthy" if ms < 2000 else ("slow" if ms < 8000 else "error")
    _HEALTH[name] = {"status":st,"latency_ms":ms,
                     "last_ok":datetime.utcnow().isoformat(),"error":None}
    r = box.get("result")
    return r if r is not None else {"agent":name,"vote":"abstain","score":0.0,"reason":"no result"}

def _gemini(prompt, timeout=8):
    if not USE_GEMINI or not GEMINI_KEY: return None
    try:
        import requests
        r = requests.post(
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"gemini-2.0-flash:generateContent?key={GEMINI_KEY}",
            json={"contents":[{"parts":[{"text":prompt}]}]}, timeout=timeout)
        r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
    except Exception: return None

def trend_agent(df_1m, df_5m, df_15m, side):
    if side not in ("buy","sell"):
        return {"agent":"TrendAgent","vote":"abstain","score":0.0,"reason":"no side"}
    def align(df):
        if len(df) < 50: return 0
        ef = df["close"].ewm(span=9, adjust=False).mean().iloc[-1]
        es = df["close"].ewm(span=21, adjust=False).mean().iloc[-1]
        return 1 if ((side=="buy" and ef>es) or (side=="sell" and ef<es)) else -1
    a5, a15 = align(df_5m), align(df_15m)
    adx = _adx(df_1m)
    return {"agent":"TrendAgent",
            "vote":"yes" if (a5==1 and a15==1 and adx>20) else "no",
            "score":round(max(0,(a5+a15+(1 if adx>20 else 0))/3),2),
            "reason":f"5m={'↑' if a5==1 else '↓'} 15m={'↑' if a15==1 else '↓'} ADX={adx:.1f}"}

def risk_agent(acct, price, sl_dist):
    bal = acct["balance"]; p = []
    if acct.get("drawdown_pct",0) >= 3.0: p.append("DD≥3%")
    if acct.get("daily_pnl_pct",0) <= -3.0: p.append("PnL≤-3%")
    if acct.get("open_positions",0) >= 3: p.append("3+ pos")
    proposed = (sl_dist * acct.get("size",0) / bal * 100) if bal > 0 else 999
    if proposed > acct.get("risk_pct",0.5): p.append(f"risk {proposed:.2f}%")
    return {"agent":"RiskAgent","vote":"yes" if not p else "no",
            "score":1.0 if not p else max(0,1-len(p)/4),
            "reason":"; ".join(p) or "all clear"}

_SENT_CACHE = {"value": None, "ts": 0}
_SENT_TTL = 60

def sentiment_agent(symbol, df_1m):
    reasons, score = [], 0.5
    try:
        import requests
        r = requests.get(
            f"https://fapi.binance.com/fapi/v1/premiumIndex?symbol={symbol.replace('/','')}",
            timeout=5).json()
        fr = float(r["lastFundingRate"])
        if abs(fr) > 0.0005: reasons.append(f"funding {fr:+.4%}"); score -= 0.2
        else: score += 0.1
    except Exception: reasons.append("funding n/a")
    rsi_v = df_1m["rsi"].iloc[-1] if "rsi" in df_1m else 50
    if rsi_v > 78: reasons.append(f"RSI {rsi_v:.0f} OB"); score -= 0.2
    elif rsi_v < 22: reasons.append(f"RSI {rsi_v:.0f} OS"); score += 0.2
    if USE_GEMINI and GEMINI_KEY:
        g = _gemini(f"One word (bullish/bearish/neutral) for {symbol}?")
        if g:
            g = g.strip().lower(); reasons.append(f"AI:{g}")
            if "bullish" in g: score += 0.15
            elif "bearish" in g: score -= 0.15
    score = min(max(score,0),1)
    return {"agent":"SentimentAgent","vote":"yes" if score>=0.4 else "no",
            "score":round(score,2),"reason":"; ".join(reasons) or "neutral"}

def sentiment_agent_cached(symbol, df_1m):
    if time.time() - _SENT_CACHE["ts"] < _SENT_TTL and _SENT_CACHE["value"]:
        return _SENT_CACHE["value"]
    def refresh():
        try:
            _SENT_CACHE["value"] = sentiment_agent(symbol, df_1m)
            _SENT_CACHE["ts"] = time.time()
        except Exception: pass
    threading.Thread(target=refresh, daemon=True).start()
    return _SENT_CACHE["value"] or {"agent":"SentimentAgent","vote":"abstain",
                                     "score":0.5,"reason":"warming up"}

def execution_agent(order_result, expected_price):
    if not order_result:
        return {"agent":"ExecutionAgent","vote":"abstain","score":0.0,"reason":"no fill yet"}
    fill = order_result.get("avg_price", expected_price)
    slip = abs(fill - expected_price) / expected_price * 100
    lat = order_result.get("latency_ms", 0)
    p = []
    if slip > 0.1: p.append(f"slip {slip:.3f}%")
    if lat > 500: p.append(f"lat {lat}ms")
    return {"agent":"ExecutionAgent","vote":"yes" if not p else "no",
            "score":1.0 if not p else max(0,1-len(p)/3),
            "reason":"; ".join(p) or "clean fill"}

class GuardianAgent:
    def __init__(self):
        self.equity_hist, self.loss_streak, self.api_errors = [], 0, []
    def tick(self, acct, spread, api_ok=True):
        now = time.time()
        self.equity_hist.append((now, acct["balance"]))
        self.equity_hist = [(t,b) for t,b in self.equity_hist if now-t < 300]
        if not api_ok: self.api_errors.append(now)
        self.api_errors = [t for t in self.api_errors if now-t < 60]
        alerts = []
        if len(self.equity_hist) > 1:
            drop = (self.equity_hist[0][1]-acct["balance"])/self.equity_hist[0][1]*100
            if drop > 2.0: alerts.append(f"equity -{drop:.1f}%")
        if self.loss_streak >= 5: alerts.append(f"{self.loss_streak} losses")
        if spread > acct.get("avg_spread",0.0002)*5: alerts.append("spread spike")
        if len(self.api_errors) >= 10: alerts.append("API errors")
        return {"agent":"GuardianAgent","vote":"yes" if not alerts else "no",
                "score":1.0 if not alerts else 0.0,
                "reason":"; ".join(alerts) or "all clear",
                "trigger_kill": len(alerts) >= 2}
    def record_trade(self, pnl):
        self.loss_streak = self.loss_streak + 1 if pnl < 0 else 0

guardian = GuardianAgent()

def council(side, df_1m, df_5m, df_15m, acct, price, sl_dist,
            expected_price=None, order_result=None, spread=0.0002):
    if side not in ("buy","sell"):
        return {"approved":False,"yes":0,"no":0,"abstain":0,"active_agents":0,
                "min_yes":0,"kill_triggered":False,"votes":[],"health":agent_health(),
                "reason":"no side","timestamp":datetime.utcnow().isoformat()}
    results = []
    if AGENTS_ENABLED["TrendAgent"]:
        results.append(_timed("TrendAgent", trend_agent, df_1m, df_5m, df_15m, side, timeout=2))
    if AGENTS_ENABLED["RiskAgent"]:
        results.append(_timed("RiskAgent", risk_agent, acct, price, sl_dist, timeout=2))
    if AGENTS_ENABLED["SentimentAgent"]:
        results.append(_timed("SentimentAgent", sentiment_agent_cached, acct.get("symbol",SYMBOL), df_1m, timeout=1))
    if AGENTS_ENABLED["ExecutionAgent"]:
        results.append(_timed("ExecutionAgent", execution_agent, order_result, expected_price or price, timeout=2))
    if AGENTS_ENABLED["GuardianAgent"]:
        results.append(_timed("GuardianAgent", guardian.tick, acct, spread, timeout=2))
    active = len(results)
    if active == 0:
        return {"approved":True,"yes":0,"no":0,"abstain":0,"active_agents":0,
                "min_yes":0,"kill_triggered":False,"votes":[],"health":agent_health(),
                "timestamp":datetime.utcnow().isoformat()}
    min_yes = COUNCIL_MIN_YES if active >= 5 else (2 if active >= 3 else 1)
    yes = sum(1 for r in results if r["vote"] == "yes")
    no = sum(1 for r in results if r["vote"] == "no")
    abstain = sum(1 for r in results if r["vote"] == "abstain")
    return {"approved": yes >= min_yes and no <= 1, "yes": yes, "no": no,
            "abstain": abstain, "active_agents": active, "min_yes": min_yes,
            "kill_triggered": any(r.get("trigger_kill") for r in results),
            "votes": results, "health": agent_health(),
            "timestamp": datetime.utcnow().isoformat()}

# ---------- BOT ----------
def verify_license(key):
    try:
        import requests
        return requests.post(LICENSE_URL, json={"key": key}, timeout=30).json()
    except Exception as e:
        log.error("license: %s", e); return {"valid": False}

def run_bot():
    info = verify_license(LICENSE_KEY)
    if not info.get("valid"):
        log.error("Invalid license: %s", info.get("reason")); sys.exit(1)
    customer_wa = info.get("whatsapp")
    log.info("License OK — role=%s wa=%s", info.get("role"), customer_wa)

    import ccxt, pandas as pd, numpy as np
    ex = getattr(ccxt, EXCHANGE_NAME)({
        "apiKey": EXCHANGE_API_KEY, "secret": EXCHANGE_SECRET,
        "enableRateLimit": True, "options": {"defaultType": "future"}})

    try:
        ex.fetch_balance(); voice_connected(); wa_connected(customer_wa)
    except Exception as e:
        voice_disconnected(); wa_disconnected(customer_wa)
        log.error("connect: %s", e); sys.exit(1)

    def fetch(tf=TIMEFRAME, limit=300):
        o = ex.fetch_ohlcv(SYMBOL, tf, limit=limit)
        df = pd.DataFrame(o, columns=["time","open","high","low","close","volume"])
        df["time"] = pd.to_datetime(df["time"], unit="ms")
        df["ef"] = ema(df["close"], 9); df["es"] = ema(df["close"], 21)
        df["et"] = ema(df["close"], 100)
        df["rsi"] = rsi(df["close"], 14); df["atr"] = atr(df, 14)
        return df

    def signal(df):
        if len(df) < 105: return None, None
        c, p = df.iloc[-2], df.iloc[-3]; a = c["atr"]
        if pd.isna(a) or a <= 0: return None, None
        up = c["close"] > c["et"] and c["ef"] > c["es"]
        dn = c["close"] < c["et"] and c["ef"] < c["es"]
        cu = p["ef"] <= p["es"] and c["ef"] > c["es"]
        cd = p["ef"] >= p["es"] and c["ef"] < c["es"]
        if up and cu and 50 < c["rsi"] < 78: return "buy", a
        if dn and cd and 22 < c["rsi"] < 50: return "sell", a
        return None, a

    _mtf = {"5m": None, "15m": None}
    def mtf_loop():
        while True:
            try: _mtf["5m"] = fetch("5m"); _mtf["15m"] = fetch("15m")
            except Exception as e: log.error("mtf: %s", e)
            time.sleep(60)
    threading.Thread(target=mtf_loop, daemon=True).start()

    def guardian_loop():
        while True:
            try:
                bal = ex.fetch_balance()["USDT"]["free"]
                r = guardian.tick({"balance": bal, "avg_spread": 0.0002}, 0.0002)
                if r.get("trigger_kill"):
                    wa_kill(customer_wa, r["reason"]); voice_kill(); os._exit(1)
            except Exception as e: log.error("guardian: %s", e)
            time.sleep(10)
    threading.Thread(target=guardian_loop, daemon=True).start()

    trade_times = deque(maxlen=100)
    def rate_ok():
        now = time.time()
        while trade_times and now - trade_times[0] > 3600: trade_times.popleft()
        return len(trade_times) < 10

    def place_idem(side, size, sl, tp):
        cid = f"TCSB-{uuid.uuid4().hex[:16]}"
        try:
            return ex.create_order(SYMBOL, "market", side, size,
                params={"stopLoss": sl, "takeProfit": tp, "newClientOrderId": cid})
        except Exception as e:
            time.sleep(1)
            try:
                o = ex.fetch_order(None, SYMBOL, params={"clientOrderId": cid})
                if o and o["status"] in ("closed","open"): return o
            except Exception: pass
            raise e

    last_candle = None; was_connected = True
    while True:
        try:
            try:
                import sdnotify
                sdnotify.SystemdNotifier().notify("WATCHDOG=1")
            except Exception: pass

            ex.fetch_ohlcv(SYMBOL, TIMEFRAME, limit=5)
            if not was_connected:
                voice_reconnected(); wa_reconnected(customer_wa); was_connected = True

            bal = ex.fetch_balance()["USDT"]["free"]

            if is_loss_limit_hit(bal):
                voice_kill(); wa_kill(customer_wa, "daily loss limit")
                raise SystemExit("loss limit")
            if is_target_hit(bal):
                st = dt_state(bal); spoke = DATA_DIR / "target_spoken.json"
                try: sd = json.loads(spoke.read_text())
                except Exception: sd = {}
                if sd.get("date") != st["date"]:
                    voice_target_hit(); wa_target_hit(customer_wa, st["pnl"], st["target"])
                    spoke.write_text(json.dumps({"date": st["date"]}))
                if DAILY_TARGET_ACTION == "stop": raise SystemExit("target stop")
                elif DAILY_TARGET_ACTION == "pause": time.sleep(30); continue

            df = fetch(); c = df.iloc[-1]
            if last_candle is not None and c["time"] == last_candle:
                time.sleep(1); continue
            last_candle = c["time"]

            ticker = ex.fetch_ticker(SYMBOL)
            spread = (ticker["ask"] - ticker["bid"]) / ticker["bid"]
            if spread > 0.0006: time.sleep(5); continue
            atr_val = df["atr"].iloc[-1]; atr_avg = df["atr"].rolling(100).mean().iloc[-1]
            ratio = atr_val / atr_avg if atr_avg else 1
            if ratio < 0.5 or ratio > 3.0: time.sleep(5); continue
            if not rate_ok(): time.sleep(5); continue

            sig, a = signal(df)
            if not sig or not a: time.sleep(5); continue

            price = c["close"]; sl_dist = 1.2 * a
            size = min(max(bal * RISK_PCT / 100 / sl_dist, 0.001), bal * 0.02 / price)
            acct = {"balance": bal, "daily_pnl_pct": 0.0, "drawdown_pct": 0.0,
                    "open_positions": 0, "size": size, "risk_pct": RISK_PCT,
                    "symbol": SYMBOL, "avg_spread": 0.0002}
            df5 = _mtf["5m"] if _mtf["5m"] is not None else fetch("5m")
            df15 = _mtf["15m"] if _mtf["15m"] is not None else fetch("15m")

            decision = council(sig, df, df5, df15, acct, price, sl_dist, spread=spread)
            (DATA_DIR / "agents.json").write_text(json.dumps(decision))

            if decision["kill_triggered"]:
                voice_kill(); wa_kill(customer_wa, decision["votes"][-1]["reason"])
                raise SystemExit("guardian kill")
            if not decision["approved"]:
                log.info("council rejected %d/%d", decision["yes"], decision["active_agents"])
                time.sleep(5); continue

            sl = price - sl_dist if sig == "buy" else price + sl_dist
            tp = price + sl_dist*1.5 if sig == "buy" else price - sl_dist*1.5
            place_idem(sig, size, sl, tp)
            trade_times.append(time.time())
            wa_trade_opened(customer_wa, sig, price, size)
            log.info("opened %s @ %.2f size %.4f", sig, price, size)

        except SystemExit: raise
        except Exception as e:
            if was_connected:
                voice_disconnected(); wa_disconnected(customer_wa); was_connected = False
            log.error("loop: %s", e); time.sleep(30)

if __name__ == "__main__":
    run_bot()   #!/usr/bin/env python3
"""
The Central Scalping Bot — Dashboard (web only)
Deploy to Render. Does NOT run the trading bot.
Start command: gunicorn dashboard:app --bind 0.0.0.0:$PORT
"""
import os, hmac, hashlib, sqlite3, subprocess, json, uuid
from pathlib import Path
from datetime import datetime
from flask import Flask, request, jsonify, render_template_string, make_response

BASE = Path(os.environ.get("BOT_HOME", "/opt/central-scalping-bot"))
DATA_DIR = BASE / "data"; DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH  = BASE / "orders.db"

def _load_dotenv():
    p = BASE / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
_load_dotenv()

def E(k, d=""): return os.environ.get(k, d)
def Ef(k, d=0.0):
    try: return float(E(k, str(d)))
    except: return d

LICENSE_SECRET      = E("LICENSE_SECRET")
ADMIN_PASSWORD      = E("ADMIN_PASSWORD", "change-me-now")
ADMIN_LICENSE_KEY   = E("ADMIN_LICENSE_KEY")
PRICE_USD           = Ef("PRICE_USD", 60)
USD_TO_UGX          = Ef("USD_TO_UGX", 3700)
PRICE_UGX           = int(PRICE_USD * USD_TO_UGX)
MTN_DISPLAY_NUMBER  = E("MTN_DISPLAY_NUMBER", "0789873308")
MTN_INTL_NUMBER     = E("MTN_INTL_NUMBER", "256789873308")
DASHBOARD_PORT      = int(E("DASHBOARD_PORT", "8080") or 8080)
SERVICE_NAME        = "central-scalping-bot"
WHATSAPP_OWNER_NUMBER = E("WHATSAPP_OWNER_NUMBER", MTN_INTL_NUMBER)

def db():
    c = sqlite3.connect(str(DB_PATH))
    c.row_factory = sqlite3.Row
    return c

def init_db():
    c = db()
    c.execute("""CREATE TABLE IF NOT EXISTS orders (
        id TEXT PRIMARY KEY, reference TEXT UNIQUE,
        msisdn TEXT, email TEXT, whatsapp_number TEXT,
        amount_ugx INTEGER, status TEXT DEFAULT 'pending',
        license_key TEXT, created TEXT, paid_at TEXT)""")
    c.commit(); c.close()
init_db()

def normalize_msisdn(raw):
    d = "".join(ch for ch in (raw or "") if ch.isdigit())
    if d.startswith("0"): d = "256" + d[1:]
    elif d.startswith("7") and len(d) == 9: d = "256" + d
    return d

def make_license(order_id):
    sig = hmac.new(LICENSE_SECRET.encode(), order_id.encode(),
                   hashlib.sha256).hexdigest()[:32]
    return f"TCSB-{order_id[:8]}-{sig}"

def authed():
    token = request.cookies.get("admin_token", "")
    expected = hmac.new(ADMIN_PASSWORD.encode(), b"admin",
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(token, expected)

app = Flask(__name__)

@app.route("/api/verify-license", methods=["POST"])
def api_verify():
    d = request.get_json(silent=True) or {}
    key = (d.get("key") or "").strip()
    if ADMIN_LICENSE_KEY and hmac.compare_digest(key, ADMIN_LICENSE_KEY):
        return jsonify({"valid": True, "role": "admin",
                        "whatsapp": WHATSAPP_OWNER_NUMBER})
    if not key.startswith("TCSB-"):
        return jsonify({"valid": False, "reason": "malformed"})
    parts = key.split("-")
    if len(parts) != 3:
        return jsonify({"valid": False, "reason": "malformed"})
    c = db()
    row = c.execute(
        "SELECT id, status, license_key, whatsapp_number FROM orders "
        "WHERE substr(id,1,8)=? AND status='paid'", (parts[1],)).fetchone()
    c.close()
    if not row:
        return jsonify({"valid": False, "reason": "not_found"})
    if not hmac.compare_digest(make_license(row["id"]), key):
        return jsonify({"valid": False, "reason": "mismatch"})
    return jsonify({"valid": True, "role": "customer",
                    "order_id": row["id"],
                    "whatsapp": row["whatsapp_number"]})

@app.route("/api/save-whatsapp", methods=["POST"])
def api_save_wa():
    d = request.get_json(silent=True) or {}
    wa = normalize_msisdn(d.get("whatsapp", ""))
    if len(wa) != 12 or not wa.startswith("256"):
        return jsonify({"error": "invalid number"}), 400
    oid = uuid.uuid4().hex
    c = db()
    c.execute(
        "INSERT INTO orders (id, reference, msisdn, whatsapp_number, "
        "amount_ugx, status, created) VALUES (?,?,?,?,?,'pending',?)",
        (oid, str(uuid.uuid4()), wa, wa, PRICE_UGX,
         datetime.now().isoformat()))
    c.commit(); c.close()
    return jsonify({"ok": True, "whatsapp": wa, "order_id": oid})

@app.route("/api/owner/orders")
def api_orders():
    if not authed(): return jsonify({"error": "unauthorized"}), 403
    c = db()
    rows = c.execute(
        "SELECT id, msisdn, email, whatsapp_number, status, license_key, "
        "created, paid_at FROM orders ORDER BY created DESC LIMIT 500"
    ).fetchall()
    c.close()
    return jsonify({"orders": [dict(r) for r in rows]})

@app.route("/api/owner/mark-paid", methods=["POST"])
def api_mark_paid():
    if not authed(): return jsonify({"error": "unauthorized"}), 403
    oid = (request.get_json(silent=True) or {}).get("order_id", "").strip()
    if not oid: return jsonify({"error": "missing order_id"}), 400
    c = db()
    row = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    if not row: c.close(); return jsonify({"error": "not found"}), 404
    if row["status"] == "paid":
        c.close()
        return jsonify({"license_key": row["license_key"], "already_paid": True})
    lic = make_license(oid)
    c.execute("UPDATE orders SET status='paid', license_key=?, paid_at=? "
              "WHERE id=?", (lic, datetime.now().isoformat(), oid))
    c.commit(); c.close()
    return jsonify({"license_key": lic, "order_id": oid})

@app.route("/api/owner/revoke", methods=["POST"])
def api_revoke():
    if not authed(): return jsonify({"error": "unauthorized"}), 403
    oid = (request.get_json(silent=True) or {}).get("order_id", "").strip()
    if not oid: return jsonify({"error": "missing"}), 400
    c = db()
    c.execute("UPDATE orders SET status='revoked' WHERE id=?", (oid,))
    c.commit(); n = c.total_changes; c.close()
    return jsonify({"revoked": n})

@app.route("/api/bot/<action>", methods=["POST"])
def api_bot(action):
    if not authed(): return jsonify({"error": "unauthorized"}), 403
    if action not in ("start", "stop", "restart"):
        return jsonify({"error": "bad action"}), 400
    try:
        r = subprocess.run(["sudo", "/bin/systemctl", action, SERVICE_NAME],
                           capture_output=True, text=True, timeout=15)
        ok, err = (r.returncode == 0), r.stderr.strip()
    except Exception as e:
        ok, err = False, str(e)
    return jsonify({"ok": ok, "error": err}), (200 if ok else 500)

@app.route("/api/bot/status")
def api_status():
    if not authed(): return jsonify({"error": "unauthorized"}), 403
    try:
        out = subprocess.check_output(
            ["systemctl", "is-active", SERVICE_NAME],
            stderr=subprocess.DEVNULL, text=True).strip()
    except Exception:
        out = "unknown"
    return jsonify({"active": out == "active", "state": out})

@app.route("/api/agents")
def api_agents():
    if not authed(): return jsonify({"error": "unauthorized"}), 403
    try: return jsonify(json.loads((DATA_DIR / "agents.json").read_text()))
    except Exception:
        return jsonify({"approved": False, "votes": [], "yes": 0, "no": 0,
                        "abstain": 0, "kill_triggered": False, "health": {}})

@app.route("/admin/login", methods=["POST"])
def admin_login():
    pw = request.form.get("password", "")
    if not hmac.compare_digest(pw, ADMIN_PASSWORD):
        return render_template_string(ADMIN_LOGIN, error="Wrong password"), 401
    token = hmac.new(ADMIN_PASSWORD.encode(), b"admin",
                     hashlib.sha256).hexdigest()
    r = make_response("", 302); r.headers["Location"] = "/admin"
    r.set_cookie("admin_token", token, httponly=True, secure=True,
                 max_age=86400, samesite="Lax")
    return r

@app.route("/admin/logout")
def admin_logout():
    r = make_response("", 302); r.headers["Location"] = "/admin"
    r.delete_cookie("admin_token"); return r

@app.route("/admin")
def admin():
    if not authed(): return render_template_string(ADMIN_LOGIN, error="")
    c = db()
    rows = c.execute(
        "SELECT id, msisdn, whatsapp_number, amount_ugx, status, "
        "license_key, created FROM orders ORDER BY created DESC LIMIT 200"
    ).fetchall()
    c.close()
    orders = [dict(r) for r in rows]
    paid = [o for o in orders if o["status"] == "paid"]
    total = sum(o["amount_ugx"] for o in paid)
    return render_template_string(
        ADMIN_DASH, orders=orders, paid_count=len(paid),
        total_ugx=total, total_usd=round(total / USD_TO_UGX, 2))

@app.route("/")
def index():
    return render_template_string(
        LANDING_HTML, price_usd=int(PRICE_USD), price_ugx=PRICE_UGX,
        mtn_display=MTN_DISPLAY_NUMBER)

ADMIN_LOGIN = """<!doctype html><html><head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Admin</title>
<style>body{font-family:system-ui;background:#0a0e14;color:#e6e6e6;
max-width:380px;margin:80px auto;padding:20px}.card{background:#151a22;
border-radius:12px;padding:24px}input{width:100%;padding:12px;border-radius:8px;
border:0;background:#0a0e14;color:#e6e6e6;font-size:16px;box-sizing:border-box}
button{width:100%;padding:13px;border-radius:8px;border:0;background:#f59e0b;
color:#000;font-weight:700;font-size:16px;cursor:pointer;margin-top:12px}
.err{color:#f87171;margin-top:10px;font-size:14px}</style></head><body>
<div class="card"><h2>Admin</h2>
<form method="POST" action="/admin/login">
<input type="password" name="password" placeholder="Password" autofocus>
<button type="submit">Log in</button>
{% if error %}<div class="err">{{ error }}</div>{% endif %}
</form></div></body></html>"""

ADMIN_DASH = """<!doctype html><html><head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>The Central Scalping Bot — Admin</title>
<style>body{font-family:system-ui;background:#0a0e14;color:#e6e6e6;padding:20px}
h2{margin:0 0 14px}.stats{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:20px}
.stat{background:#151a22;border-radius:10px;padding:14px 18px;min-width:120px}
.stat .n{font-size:22px;font-weight:800;color:#f59e0b}
.stat .l{font-size:12px;color:#888}
table{width:100%;border-collapse:collapse;background:#151a22;border-radius:10px;
overflow:hidden;font-size:13px}th,td{padding:10px;text-align:left;
border-bottom:1px solid #222}th{background:#0a0e14;color:#888;font-size:12px}
.paid{color:#4ade80;font-weight:700}.pending{color:#fbbf24}
a{color:#f59e0b;text-decoration:none}</style></head><body>
<div style="display:flex;justify-content:space-between;margin-bottom:16px">
<h2>The Central Scalping Bot — Orders</h2>
<div><a href="/admin/logout">Logout</a></div></div>
<div class="stats">
<div class="stat"><div class="n">{{ paid_count }}</div><div class="l">Paid orders</div></div>
<div class="stat"><div class="n">{{ total_usd }}</div><div class="l">Total USD</div></div>
<div class="stat"><div class="n">{{ total_ugx }}</div><div class="l">Total UGX</div></div>
</div>
<table><tr><th>When</th><th>MSISDN</th><th>WhatsApp</th><th>UGX</th><th>Status</th><th>License</th></tr>
{% for o in orders %}<tr>
<td>{{ o.created[:16].replace('T',' ') }}</td>
<td>{{ o.msisdn }}</td>
<td>{{ o.whatsapp_number or '—' }}</td>
<td>{{ o.amount_ugx }}</td>
<td class="{{ 'paid' if o.status=='paid' else 'pending' }}">{{ o.status }}</td>
<td style="font-family:monospace;font-size:11px">{{ o.license_key or '—' }}</td>
</tr>{% endfor %}</table></body></html>"""

LANDING_HTML = """<!doctype html><html><head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>The Central Scalping Bot — $60</title>
<style>*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
background:#0a0e14;color:#e6e6e6;line-height:1.6}
.wrap{max-width:900px;margin:0 auto;padding:40px 20px}
header{text-align:center;margin-bottom:40px}
h1{font-size:42px;font-weight:800;background:linear-gradient(135deg,#f59e0b,#fbbf24);
-webkit-background-clip:text;-webkit-text-fill-color:transparent;background-clip:text;
margin-bottom:12px}.tagline{font-size:18px;color:#888}
.price-badge{display:inline-block;margin-top:20px;background:#f59e0b;color:#000;
padding:10px 24px;border-radius:30px;font-weight:800;font-size:22px}
h2{font-size:26px;margin:40px 0 16px;color:#f59e0b}
.card{background:#151a22;border-radius:16px;padding:24px;margin-bottom:16px;
border:1px solid #1f2937}.grid{display:grid;
grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px}
.feature-icon{font-size:32px;margin-bottom:8px}
.feature-title{font-weight:700;font-size:16px;margin-bottom:6px;color:#f59e0b}
.feature-desc{font-size:14px;color:#888}ol.steps{padding-left:24px;
font-size:15px;color:#ccc}ol.steps li{margin-bottom:12px}
label{display:block;font-size:13px;color:#888;margin-bottom:6px}
input{width:100%;padding:12px 14px;border-radius:10px;border:1px solid #1f2937;
background:#0a0e14;color:#e6e6e6;font-size:16px}input:focus{outline:none;
border-color:#f59e0b}button{width:100%;padding:16px;border-radius:10px;border:0;
background:#25D366;color:#fff;font-weight:700;font-size:16px;cursor:pointer}
button:disabled{opacity:.4;cursor:not-allowed}
.highlight{background:linear-gradient(90deg,#f59e0b,#fbbf24);color:#000;
padding:12px 16px;border-radius:10px;font-weight:700;text-align:center;margin:16px 0}
.ok{color:#4ade80}.err{color:#f87171}.status{margin-top:12px;font-size:14px;min-height:20px}
.muted{color:#555;font-size:12px;text-align:center;margin-top:40px}
.muted a{color:#555}.ticker{display:flex;align-items:center;justify-content:center;
gap:10px;background:#151a22;border-radius:12px;padding:14px 20px;margin-bottom:30px;
border:1px solid #1f2937}.ticker-price{font-size:24px;font-weight:800;color:#f59e0b;
font-variant-numeric:tabular-nums}.ticker-change{font-size:14px;font-weight:600;
padding:3px 10px;border-radius:20px}.up{color:#4ade80;background:rgba(74,222,128,.1)}
.down{color:#f87171;background:rgba(248,113,113,.1)}
.ticker-live{width:8px;height:8px;border-radius:50%;background:#4ade80;
animation:pulse 1.5s infinite}@keyframes pulse{0%,100%{opacity:1}50%{opacity:.3}}
@media(max-width:640px){h1{font-size:30px}.wrap{padding:24px 16px}}</style></head><body>
<div class="wrap"><header><h1>The Central Scalping Bot</h1>
<p class="tagline">AI-powered scalping with 5 voting agents</p>
<div class="price-badge">${{ price_usd }} · one-time license</div></header>
<div class="ticker"><div class="ticker-live"></div>
<span style="color:#888;font-size:13px;font-weight:600">BTC/USDT</span>
<span class="ticker-price" id="btcPrice">—</span>
<span class="ticker-change" id="btcChange">—</span></div>
<h2>What's inside</h2><div class="grid">
<div class="card"><div class="feature-icon">📈</div>
<div class="feature-title">TrendAgent</div>
<div class="feature-desc">Multi-timeframe EMA + ADX confirmation before every entry.</div></div>
<div class="card"><div class="feature-icon">🛡</div>
<div class="feature-title">RiskAgent</div>
<div class="feature-desc">Caps position size, blocks &gt;3 open trades, enforces daily loss limit.</div></div>
<div class="card"><div class="feature-icon">🧠</div>
<div class="feature-title">SentimentAgent</div>
<div class="feature-desc">Reads funding rate, RSI extremes, and optional Gemini news signal.</div></div>
<div class="card"><div class="feature-icon">⚡</div>
<div class="feature-title">ExecutionAgent</div>
<div class="feature-desc">Monitors slippage, latency, and fill quality — rejects bad fills.</div></div>
<div class="card"><div class="feature-icon">👁</div>
<div class="feature-title">GuardianAgent</div>
<div class="feature-desc">Continuous equity / spread / API-error monitoring with emergency stop.</div></div>
<div class="card"><div class="feature-icon">🎯</div>
<div class="feature-title">Daily target</div>
<div class="feature-desc">Stops for the day when you hit your profit or loss target.</div></div>
<div class="card"><div class="feature-icon">💬</div>
<div class="feature-title">WhatsApp alerts</div>
<div class="feature-desc">Every trade, connection, and target hit sent to your WhatsApp.</div></div>
<div class="card"><div class="feature-icon">🔊</div>
<div class="feature-title">Voice notifications</div>
<div class="feature-desc">Spoken alerts when the bot connects, disconnects, or hits target.</div></div>
</div>
<h2>How it works</h2><div class="card"><ol class="steps">
<li><strong>Enter your WhatsApp number</strong> below — the bot sends trade alerts there.</li>
<li><strong>Pay {{ price_ugx }} UGX</strong> (≈${{ price_usd }}) to MTN MoMo <strong style="color:#f59e0b">{{ mtn_display }}</strong>.</li>
<li><strong>Send your payment screenshot</strong> on WhatsApp — you'll get your license key within 10 minutes.</li>
<li><strong>Paste the key into your bot</strong> (in <code>.env</code> as <code>LICENSE_KEY=TCSB-...</code>) and restart.</li>
<li>The bot runs 24/7, votes with 5 agents on every signal, and messages you on WhatsApp.</li>
</ol></div>
<h2>Get your license</h2><div class="card">
<label for="phone">Your WhatsApp number</label>
<input id="phone" type="tel" placeholder="{{ mtn_display }}" inputmode="numeric" autocomplete="tel">
<div class="highlight" style="margin-top:14px">Send {{ price_ugx }} UGX to {{ mtn_display }}</div>
<button id="payBtn" onclick="startPayment()">💬 Continue on WhatsApp</button>
<div id="status" class="status"></div></div>
<p class="muted">⚠️ Trading involves risk. This tool does not guarantee profits.
Run on demo/testnet before risking real money.<br><br>
<a href="/admin">Admin</a></p></div>
<script>
const WA_NUMBER="256789873308";
function normalizePhone(raw){const d=raw.replace(/\\D/g,"");
if(d.startsWith("0"))return "256"+d.slice(1);
if(d.startsWith("256"))return d;if(d.length===9)return "256"+d;return null;}
async function startPayment(){const btn=document.getElementById("payBtn");
const st=document.getElementById("status");
const phone=document.getElementById("phone").value.trim();
const intl=normalizePhone(phone);
if(!intl){st.textContent="❌ Enter a valid Ugandan number";st.className="status err";return;}
btn.disabled=true;st.textContent="Saving your number…";st.className="status";
try{const r=await fetch("/api/save-whatsapp",{method:"POST",
headers:{"Content-Type":"application/json"},
body:JSON.stringify({whatsapp:intl})}).then(x=>x.json());
if(r.error){st.textContent="❌ "+r.error;st.className="status err";btn.disabled=false;return;}
st.innerHTML=`✅ Number saved: <strong>${intl}</strong><br>Opening WhatsApp…`;
st.className="status ok";
const text=encodeURIComponent(`Hi, I want to buy The Central Scalping Bot. My WhatsApp number is ${intl}. Sending the MTN MoMo payment screenshot now.`);
window.open(`https://wa.me/${WA_NUMBER}?text=${text}`,"_blank");
}catch(e){st.textContent="❌ "+e.message;st.className="status err";btn.disabled=false;}}
async function updateTicker(){try{
const r=await fetch("https://api.binance.com/api/v3/ticker/24hr?symbol=BTCUSDT").then(x=>x.json());
const p=parseFloat(r.lastPrice),c=parseFloat(r.priceChangePercent);
document.getElementById("btcPrice").textContent="$"+p.toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
const el=document.getElementById("btcChange");
el.textContent=(c>=0?"▲ ":"▼ ")+Math.abs(c).toFixed(2)+"%";
el.className="ticker-change "+(c>=0?"up":"down");
}catch(e){document.getElementById("btcPrice").textContent="—";}}
updateTicker();setInterval(updateTicker,5000);
</script></body></html>"""

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=DASHBOARD_PORT, threaded=True) LICENSE_SECRET=REPLACE_WITH_openssl_rand_hex_32
ADMIN_PASSWORD=REPLACE_WITH_STRONG_PASSWORD
ADMIN_LICENSE_KEY=TCSB-ADMIN-REPLACE_WITH_hex_16
LICENSE_KEY=TCSB-ADMIN-REPLACE_WITH_hex_16
LICENSE_URL=https://central-bot.onrender.com/api/verify-license

EXCHANGE_NAME=binance
EXCHANGE_API_KEY=
EXCHANGE_SECRET=
SYMBOL=BTC/USDT
TIMEFRAME=1m
LEVERAGE=3
RISK_PCT=0.5

DAILY_TARGET_USD=0
DAILY_TARGET_ACTION=pause
DAILY_LOSS_LIMIT_USD=0

PRICE_USD=60
USD_TO_UGX=3700
MTN_DISPLAY_NUMBER=0789873308
MTN_INTL_NUMBER=256789873308

WHATSAPP_TOKEN=
PHONE_NUMBER_ID=
WHATSAPP_OWNER_NUMBER=256789873308

USE_GEMINI=false
GEMINI_KEY=
AGENT_TREND=enabled
AGENT_RISK=enabled
AGENT_SENTIMENT=enabled
AGENT_EXECUTION=enabled
AGENT_GUARDIAN=enabled
COUNCIL_MIN_YES=3

VOICE_ENABLED=false
VOICE_RATE=150
DASHBOARD_PORT=8080  
