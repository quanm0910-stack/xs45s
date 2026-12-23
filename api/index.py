import re
import json
import time
import random
import threading
from collections import Counter
from urllib.parse import quote
from flask import Flask, jsonify, Response

try:
    from curl_cffi import requests as curl_requests
    HAS_CURL_CFFI = True
except ImportError:
    import requests
    HAS_CURL_CFFI = False

import requests

ORIGIN_API = "https://fwa8jwka.dly12314.com/api/front/lottery/lastlottery?gameId=276"

# Danh sách proxy công khai để né 403 từ IP Vercel
PROXIES = [
    None,  # ưu tiên gọi trực tiếp trước
    lambda url: f"https://api.allorigins.win/raw?url={quote(url, safe='')}",
    lambda url: f"https://corsproxy.io/?{quote(url, safe='')}",
    lambda url: f"https://api.codetabs.com/v1/proxy?quest={quote(url, safe='')}",
]

app = Flask(__name__)

STATE = {
    "history": {},
    "dande": None,
    "predictions": [],
    "last_fetch": 0,
    "last_session": None,
    "lock": threading.Lock(),
    "last_error": None,
    "proxy_used": None,
}


def tach_turn(s):
    if not s:
        return "?"
    s = str(s).strip()
    if "-" in s:
        t = s.rsplit("-", 1)[-1].strip()
        if t.isdigit():
            return t
    m = re.search(r"(\d+)$", s)
    return m.group(1) if m else s


def tang_turn(s):
    t = tach_turn(s)
    return f"{int(t)+1:0{len(t)}d}" if t.isdigit() else "?"


def doc_json(raw):
    if isinstance(raw, (list, dict)):
        return raw
    if not isinstance(raw, str):
        return []
    try:
        return json.loads(raw)
    except Exception:
        try:
            return json.loads(raw.encode().decode("unicode_escape"))
        except Exception:
            return []


def parse_session(t):
    if not isinstance(t, dict) or t.get("status") != 2:
        return None
    raw_turn = str(t.get("turnNum", "")).strip()
    turn = tach_turn(raw_turn)
    if not turn or turn == "?":
        return None
    detail = doc_json(t.get("detail", "[]"))
    if not isinstance(detail, list) or not detail:
        return None
    gdb = detail[0]
    if isinstance(gdb, list):
        gdb = gdb[0] if gdb else ""
    gdb_digits = re.sub(r"\D", "", str(gdb))
    if len(gdb_digits) < 2:
        return None
    return {
        "turn_num": turn,
        "gdb": gdb_digits,
        "de": gdb_digits[-2:],
        "open_time": t.get("openTime") or 0,
    }


def fetch_direct():
    """Gọi trực tiếp bằng curl_cffi (giả lập Chrome)."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
        "Referer": "https://fwa8jwka.dly12314.com/",
        "Origin": "https://fwa8jwka.dly12314.com",
    }
    try:
        if HAS_CURL_CFFI:
            r = curl_requests.get(ORIGIN_API, headers=headers,
                                  impersonate="chrome124", timeout=10)
        else:
            r = requests.get(ORIGIN_API, headers=headers, timeout=10)
        if r.status_code == 403:
            return None, "403 direct"
        r.raise_for_status()
        data = r.json()
        if not data.get("success") or data.get("code") != 0:
            return None, f"code={data.get('code')}"
        return parse_session(data.get("t")), None
    except Exception as e:
        return None, f"direct: {e}"


def fetch_via_proxy(builder):
    """Gọi qua proxy công khai."""
    try:
        url = builder(ORIGIN_API)
        r = requests.get(url, timeout=15,
                         headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return None, f"proxy {r.status_code}"
        # Một số proxy bọc JSON trong {"contents": "..."}
        try:
            data = r.json()
        except Exception:
            return None, "proxy non-json"
        if isinstance(data, dict) and "contents" in data:
            try:
                data = json.loads(data["contents"])
            except Exception:
                return None, "proxy bad contents"
        if not isinstance(data, dict) or not data.get("success") or data.get("code") != 0:
            return None, "proxy bad data"
        return parse_session(data.get("t")), None
    except Exception as e:
        return None, f"proxy: {e}"


def goi_api():
    """Thử trực tiếp trước, nếu 403 thì fallback qua proxy."""
    last_err = None

    # 1. Thử trực tiếp
    sess, err = fetch_direct()
    if sess:
        STATE["proxy_used"] = "direct"
        return sess, None
    last_err = err

    # 2. Thử lần lượt các proxy công khai
    for i, builder in enumerate(PROXIES[1:], start=1):
        sess, err = fetch_via_proxy(builder)
        if sess:
            STATE["proxy_used"] = f"proxy_{i}"
            print(f"[API] Dùng proxy #{i} thành công")
            return sess, None
        last_err = err
        time.sleep(random.uniform(0.3, 0.8))

    return None, last_err or "unknown"


def dao_so(n):
    return n[::-1] if len(n) == 2 else n


def bong_duong(n):
    b = {"0": "5", "5": "0", "1": "6", "6": "1", "2": "7", "7": "2",
         "3": "8", "8": "3", "4": "9", "9": "4"}
    return "".join(b.get(c, c) for c in n)


def tinh_score(hlist):
    r30 = hlist[-30:]
    r10 = hlist[-10:]
    last = hlist[-1]["de"]
    f_de = Counter(x["de"] for x in r30)
    f_dau = Counter(x["de"][0] for x in r30)
    f_duoi = Counter(x["de"][1] for x in r30)
    f_tong = Counter((int(x["de"][0]) + int(x["de"][1])) % 10 for x in r30)
    sc = {f"{i:02d}": 0.0 for i in range(100)}
    for s in sc:
        sc[s] += f_de[s] * 2.5
        sc[s] += f_dau[s[0]] * 0.8
        sc[s] += f_duoi[s[1]] * 0.8
        sc[s] += f_tong[(int(s[0]) + int(s[1])) % 10] * 0.5
    if len(hlist) >= 2 and hlist[-2]["de"] == last:
        sc[last] += 3.5
    sc[bong_duong(last)] += 3.0
    sc[dao_so(last)] += 3.0
    d1, d2 = last[0], last[1]
    for s in sc:
        if s[0] == d1 or s[1] == d2:
            sc[s] += 1.5
        if s[0] == d2 or s[1] == d1:
            sc[s] += 1.0
    tl = (int(last[0]) + int(last[1])) % 10
    for s in sc:
        if (int(s[0]) + int(s[1])) % 10 == tl:
            sc[s] += f_tong[tl] * 0.4
    for x in r10:
        sc[x["de"]] += 1.0
        sc[dao_so(x["de"])] += 0.6
        sc[bong_duong(x["de"])] += 0.6
    sc[last] -= 1.0
    return sc


def tao_dan(hlist):
    if len(hlist) < 3:
        return None
    if STATE["dande"] is None:
        sc = tinh_score(hlist)
        ranked = sorted(sc.items(), key=lambda kv: (-kv[1], kv[0]))
        return sorted([n for n, _ in ranked[:59]])
    return sorted(STATE["dande"])


def cap_nhat_dande(sess):
    if STATE["dande"] is None:
        return
    if sess["de"] in STATE["dande"]:
        return
    old = set(STATE["dande"])
    STATE["dande"] = sorted([f"{i:02d}" for i in range(100) if f"{i:02d}" not in old])


def refresh_state():
    now = time.time()
    if now - STATE["last_fetch"] < 2 and STATE["last_session"]:
        return STATE["last_session"]
    sess, err = goi_api()
    STATE["last_fetch"] = now
    STATE["last_error"] = err
    if not sess:
        return STATE["last_session"]
    STATE["last_session"] = sess

    turn = sess["turn_num"]
    if turn not in STATE["history"]:
        STATE["history"][turn] = sess
        for p in STATE["predictions"]:
            if p["turn"] == turn and p["hit"] is None:
                p["de_thuc_te"] = sess["de"]
                p["hit"] = sess["de"] in p["dan_list"]
        cap_nhat_dande(sess)
        hlist = sorted(STATE["history"].values(),
                       key=lambda x: (x.get("open_time") or 0, x["turn_num"]))
        dan = tao_dan(hlist)
        if dan:
            STATE["dande"] = dan
            next_turn = tang_turn(turn)
            if not any(p["turn"] == next_turn for p in STATE["predictions"]):
                STATE["predictions"].append({
                    "turn": next_turn,
                    "dan_list": dan,
                    "de_thuc_te": None,
                    "hit": None,
                })
                STATE["predictions"] = STATE["predictions"][-50:]
    return sess


@app.route("/api/state")
def api_state():
    with STATE["lock"]:
        sess = refresh_state()
    hlist = sorted(STATE["history"].values(),
                   key=lambda x: (x.get("open_time") or 0, x["turn_num"]))
    return jsonify({
        "ok": True,
        "latest": sess,
        "next_turn": tang_turn(sess["turn_num"]) if sess else None,
        "dan": STATE["dande"],
        "dan_size": len(STATE["dande"]) if STATE["dande"] else 0,
        "so_phien": len(hlist),
        "predictions": STATE["predictions"][-20:],
        "error": STATE["last_error"],
        "proxy_used": STATE["proxy_used"],
        "last_results": [
            {"turn": x["turn_num"], "gdb": x["gdb"], "de": x["de"],
             "open_time": x["open_time"]}
            for x in hlist[-15:]
        ],
    })


@app.route("/")
def index():
    return Response(HTML, mimetype="text/html")


HTML = """<!DOCTYPE html>
<html lang="vi"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>JOYBOY36 • Dàn Đề</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,sans-serif;background:linear-gradient(135deg,#0f0c29,#302b63,#24243e);color:#fff;min-height:100vh;padding:16px}
.container{max-width:960px;margin:0 auto}
h1{text-align:center;font-size:24px;margin-bottom:6px;color:#ffd700}
.subtitle{text-align:center;color:#aaa;font-size:12px;margin-bottom:16px}
.card{background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.12);border-radius:16px;padding:20px;margin-bottom:16px}
.card h2{font-size:16px;color:#ffd700;margin-bottom:12px}
.row{display:flex;gap:12px;flex-wrap:wrap}
.stat{flex:1;min-width:130px;background:rgba(0,0,0,.3);border-radius:12px;padding:14px;text-align:center}
.stat .label{font-size:12px;color:#aaa;margin-bottom:6px}
.stat .value{font-size:20px;font-weight:700;color:#4ade80}
.dan-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(46px,1fr));gap:6px;margin-top:12px}
.num-chip{background:rgba(74,222,128,.15);border:1px solid rgba(74,222,128,.4);color:#4ade80;text-align:center;padding:6px 0;border-radius:8px;font-weight:700;font-size:14px;font-family:monospace}
.history-item{padding:10px 12px;border-radius:10px;margin-bottom:8px;background:rgba(0,0,0,.25);display:flex;justify-content:space-between;align-items:center;font-size:13px;flex-wrap:wrap;gap:8px}
.badge{padding:3px 10px;border-radius:20px;font-size:11px;font-weight:700}
.badge.hit{background:#166534;color:#4ade80}
.badge.miss{background:#7f1d1d;color:#fca5a5}
.badge.wait{background:#78350f;color:#fbbf24}
.copy-row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:14px;padding-top:14px;border-top:1px dashed rgba(255,255,255,.15)}
.btn-copy{background:linear-gradient(135deg,#22c55e,#16a34a);color:#fff;padding:10px 18px;border-radius:10px;font-weight:700;font-size:13px;border:none;cursor:pointer}
.btn-copy.copied{background:linear-gradient(135deg,#ffd700,#ff8c00);color:#000}
.toast{font-size:13px;color:#4ade80;font-weight:700;opacity:0;transition:opacity .3s}
.toast.show{opacity:1}
.err-box{background:rgba(239,68,68,.15);border:1px solid rgba(239,68,68,.4);border-radius:10px;padding:10px;font-size:12px;color:#fca5a5;margin-top:10px;display:none}
.proxy-tag{font-size:11px;color:#60a5fa;margin-top:8px;text-align:center}
</style></head><body>
<div class="container">
<h1>💎 JOYBOY36 • DÀN ĐỀ 💎</h1>
<p class="subtitle">XSMB 45s • Cập nhật mỗi 5 giây</p>

<div class="card"><h2>📊 Phiên hiện tại</h2>
<div class="row">
<div class="stat"><div class="label">Phiên</div><div class="value" id="stat-turn">-</div></div>
<div class="stat"><div class="label">Giải ĐB</div><div class="value" id="stat-gdb">-</div></div>
<div class="stat"><div class="label">Đề</div><div class="value" id="stat-de">-</div></div>
<div class="stat"><div class="label">Tổng phiên</div><div class="value" id="stat-total">0</div></div>
</div>
<div class="proxy-tag" id="proxy-tag"></div>
<div class="err-box" id="err-box"></div>
</div>

<div class="card"><h2>🎯 Dàn đề <span id="dan-turn-label"></span></h2>
<div class="stat" style="margin-bottom:12px"><div class="label">Số lượng</div><div class="value" id="dan-size">0</div></div>
<div id="dan-container"><em style="color:#888">Đang tải...</em></div>
<div class="copy-row" id="copy-row" style="display:none">
<button class="btn-copy" onclick="copyDan()">📋 Sao chép dàn đề</button>
<span id="copy-toast" class="toast"></span>
</div></div>

<div class="card"><h2>📜 Lịch sử dự đoán</h2>
<div id="history-container"><em style="color:#888">Chưa có lịch sử</em></div>
</div>

<div class="card"><h2>🕒 Kết quả gần đây</h2>
<div id="results-container"><em style="color:#888">Đang tải...</em></div>
</div>
</div>

<script>
let currentDan=[],lastKey="";
async function fetchState(){
  try{const r=await fetch('/api/state');const d=await r.json();render(d)}catch(e){}
}
function render(d){
  if(!d.ok)return;
  const eb=document.getElementById('err-box');
  const pt=document.getElementById('proxy-tag');
  if(d.latest){
    eb.style.display='none';
    pt.textContent=d.proxy_used?`🔗 Nguồn: ${d.proxy_used}`:'';
  }else if(d.error){
    eb.style.display='block';
    eb.textContent='⚠️ Lỗi: '+d.error;
    pt.textContent='';
  }
  if(d.latest){
    document.getElementById('stat-turn').textContent=d.latest.turn_num;
    document.getElementById('stat-gdb').textContent=d.latest.gdb;
    document.getElementById('stat-de').textContent=d.latest.de;
  }
  document.getElementById('stat-total').textContent=d.so_phien||0;
  document.getElementById('dan-size').textContent=d.dan_size||0;
  document.getElementById('dan-turn-label').textContent=d.next_turn?`(Phiên ${d.next_turn})`:'';
  const cr=document.getElementById('copy-row');
  if(d.dan&&d.dan.length){
    currentDan=d.dan;cr.style.display='flex';
    const k=d.dan.join(',');
    if(k!==lastKey){lastKey=k;
      document.getElementById('dan-container').innerHTML='<div class="dan-grid">'+d.dan.map(n=>`<div class="num-chip">${n}</div>`).join('')+'</div>';
    }
  }else{currentDan=[];cr.style.display='none';
    document.getElementById('dan-container').innerHTML='<em style="color:#888">Chưa đủ dữ liệu (cần ≥ 3 phiên)</em>';
  }
  const hc=document.getElementById('history-container');
  if(d.predictions&&d.predictions.length){
    hc.innerHTML=d.predictions.slice().reverse().map(e=>{
      const b=e.hit===null?'<span class="badge wait">⏳ Chờ</span>':e.hit?'<span class="badge hit">✅ TRÚNG</span>':'<span class="badge miss">❌ TRƯỢT</span>';
      return `<div class="history-item"><div><strong>Phiên ${e.turn}</strong> • Dàn ${e.dan_list.length} số • Đề <strong>${e.de_thuc_te||'?'}</strong></div><div>${b}</div></div>`;
    }).join('');
  }
  const rc=document.getElementById('results-container');
  if(d.last_results&&d.last_results.length){
    rc.innerHTML=d.last_results.slice().reverse().map(x=>
      `<div class="history-item"><div>Phiên ${x.turn} • ĐB <strong style="color:#ffd700">${x.gdb}</strong> • Đề <strong>${x.de}</strong></div></div>`
    ).join('');
  }
}
function setToast(m){const t=document.getElementById('copy-toast');t.textContent=m;t.classList.add('show');clearTimeout(t._timer);t._timer=setTimeout(()=>t.classList.remove('show'),2000)}
async function writeClipboard(text){
  try{if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(text);return true}}catch(e){}
  try{const ta=document.createElement('textarea');ta.value=text;ta.style.position='fixed';ta.style.top='-9999px';document.body.appendChild(ta);ta.focus();ta.select();const ok=document.execCommand('copy');document.body.removeChild(ta);return ok}catch(e){return false}
}
async function copyDan(){
  if(!currentDan.length){setToast('⚠️ Chưa có dàn');return}
  const ok=await writeClipboard(currentDan.join(', '));
  if(ok){setToast(`✅ Đã sao chép ${currentDan.length} số`);const b=document.querySelector('.btn-copy');b.classList.add('copied');b.textContent='✅ Đã sao chép!';setTimeout(()=>{b.classList.remove('copied');b.textContent='📋 Sao chép dàn đề'},1500)}
  else{setToast('❌ Lỗi sao chép')}
}
fetchState();setInterval(fetchState,5000);
</script></body></html>
"""
