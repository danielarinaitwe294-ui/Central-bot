#!/usr/bin/env python3
"""
The Central Scalping Bot — Dashboard (web only)
Deploy to Render. Does NOT run the trading bot.
Start command: gunicorn dashboard:app --bind 0.0.0.0:$PORT
"""
import os, hmac, hashlib, sqlite3, subprocess, json, uuid
from pathlib import Path
from datetime import datetime
from flask import Flask, request, jsonify, render_template_string, make_response

BASE = Path(os.environ.get("BOT_HOME", "/tmp/central-scalping-bot"))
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
    app.run(host="0.0.0.0", port=DASHBOARD_PORT, threaded=True)
