"""SNAC ANIME website: hacker-style landing page + password protected control panel."""
import hashlib
import hmac
import html
import json
import re
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def h(s):
    return html.escape("" if s is None else str(s), quote=True)


FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
         '<link href="https://fonts.googleapis.com/css2?family=Orbitron:wght@600;800;900&family=Rajdhani:wght@500;600;700&display=swap" rel="stylesheet">')

RAIN_JS = """
var c=document.getElementById('c'),x=c.getContext('2d'),w,hh,cols,drops;
function size(){w=c.width=innerWidth;hh=c.height=innerHeight;cols=Math.floor(w/16);drops=[];for(var i=0;i<cols;i++)drops.push(Math.random()*-60)}
size();addEventListener('resize',size);
var ch='アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモ0123456789SNACANIME<>/{}';
setInterval(function(){
 x.fillStyle='rgba(0,0,0,.09)';x.fillRect(0,0,w,hh);x.font='16px monospace';
 for(var i=0;i<cols;i++){
  var t=ch.charAt(Math.floor(Math.random()*ch.length));
  x.fillStyle=Math.random()>.97?'#fff':(Math.random()>.5?'#0f0':'#0a8');
  x.fillText(t,i*16,drops[i]*16);
  if(drops[i]*16>hh&&Math.random()>.975)drops[i]=0;
  drops[i]+=1.6;
 }
},30);
"""

COMMON_CSS = """
*{margin:0;padding:0;box-sizing:border-box}
html,body{min-height:100%;background:#000;font-family:"Courier New",monospace}
canvas{position:fixed;inset:0;width:100%;height:100%}
.scan{position:fixed;inset:0;pointer-events:none;z-index:5;background:repeating-linear-gradient(0deg,rgba(0,0,0,.28) 0 1px,transparent 1px 3px);animation:flick .15s infinite}
.vig{position:fixed;inset:0;pointer-events:none;z-index:4;background:radial-gradient(circle,transparent 40%,rgba(0,0,0,.85) 100%)}
@keyframes flick{50%{opacity:.8}}
@keyframes spin{to{transform:rotate(360deg)}}
@keyframes blink{50%{opacity:0}}
.glitch{position:relative;white-space:nowrap;color:#0f0;font-weight:900;letter-spacing:.05em;text-shadow:0 0 14px #0f0,0 0 40px #0a0;animation:jit 2.2s infinite}
.glitch::before,.glitch::after{content:attr(data-t);position:absolute;left:0;top:0}
.glitch::before{color:#f0f;transform:translate(-3px,0);animation:g1 1.2s infinite linear alternate-reverse}
.glitch::after{color:#0ff;transform:translate(3px,0);animation:g2 .9s infinite linear alternate-reverse}
@keyframes g1{0%{clip-path:inset(5% 0 80% 0)}20%{clip-path:inset(40% 0 30% 0)}40%{clip-path:inset(70% 0 5% 0)}60%{clip-path:inset(20% 0 55% 0)}80%{clip-path:inset(50% 0 20% 0)}100%{clip-path:inset(10% 0 75% 0)}}
@keyframes g2{0%{clip-path:inset(65% 0 10% 0)}25%{clip-path:inset(10% 0 70% 0)}50%{clip-path:inset(45% 0 35% 0)}75%{clip-path:inset(80% 0 2% 0)}100%{clip-path:inset(25% 0 50% 0)}}
@keyframes jit{0%,92%,100%{transform:none}93%{transform:translate(2px,-1px) skewX(6deg)}95%{transform:translate(-3px,1px)}97%{transform:translate(1px,2px) skewX(-6deg)}}
"""

LOGIN_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SNAC ANIME</title>__FONTS__
<style>
__COMMON__
html,body{height:100%;overflow:hidden}
.stage{position:fixed;inset:0;display:grid;place-items:center;padding-bottom:16vh}
.wrap{position:relative;width:min(86vw,44vh,520px);aspect-ratio:1;display:grid;place-items:center}
.ring{position:absolute;border-radius:50%}
.r1{inset:0;border:3px solid transparent;border-top-color:#0f0;border-bottom-color:#0f0;box-shadow:0 0 28px #0f0;animation:spin 1.4s linear infinite}
.r2{inset:7%;border:2px dashed #00ffa2;animation:spin 3s linear infinite reverse}
.r3{inset:14%;border:3px solid transparent;border-left-color:#0ff;border-right-color:#0ff;box-shadow:0 0 22px #0ff;animation:spin .8s linear infinite}
.r4{inset:21%;border:3px dotted #0f0;animation:spin 5s linear infinite reverse}
.r5{inset:-5%;border:1px solid rgba(0,255,70,.35);animation:pulse 1.2s ease-in-out infinite}
.orb{position:absolute;inset:0;animation:spin 1.1s linear infinite}
.orb i{position:absolute;top:-7px;left:50%;width:14px;height:14px;margin-left:-7px;border-radius:50%;background:#0f0;box-shadow:0 0 16px 6px #0f0}
.orb.b{inset:14%;animation-duration:.7s;animation-direction:reverse}
.orb.b i{background:#0ff;box-shadow:0 0 16px 6px #0ff}
.orb.c{inset:-5%;animation-duration:2.4s}
.orb.c i{background:#f0f;box-shadow:0 0 16px 6px #f0f}
@keyframes pulse{50%{transform:scale(1.05);opacity:.4}}
.glitch{font-size:clamp(22px,7.4vw,58px)}
.tag{position:fixed;top:4vh;left:0;right:0;text-align:center;color:#0c0;font-size:clamp(10px,2.8vw,13px);letter-spacing:.3em;opacity:.8;z-index:6}
.gate{position:fixed;left:50%;bottom:11vh;transform:translateX(-50%);width:min(90vw,360px);z-index:7;display:flex;gap:8px}
.gate input{flex:1;min-width:0;padding:13px 14px;background:rgba(0,16,6,.82);border:1px solid #0f0;border-radius:10px;color:#0f0;font:700 15px "Courier New",monospace;letter-spacing:.25em;outline:none;box-shadow:0 0 16px rgba(0,255,70,.35);text-align:center}
.gate input::placeholder{color:#0a6;letter-spacing:.2em}
.gate button{padding:0 18px;border:0;border-radius:10px;background:linear-gradient(135deg,#00ff66,#00c8ff);color:#001a0a;font:900 14px "Courier New",monospace;letter-spacing:.15em;cursor:pointer;box-shadow:0 0 18px rgba(0,255,100,.6)}
.err{position:fixed;left:0;right:0;bottom:7.5vh;text-align:center;color:#ff3b6b;font-size:13px;letter-spacing:.2em;z-index:7;text-shadow:0 0 8px #f03}
.term{position:fixed;left:0;right:0;bottom:4vh;text-align:center;color:#0f0;font-size:clamp(11px,3.2vw,15px);letter-spacing:.12em;text-shadow:0 0 8px #0f0;z-index:6}
.term b{animation:blink .7s steps(1) infinite}
</style></head>
<body>
<canvas id="c"></canvas>
<div class="stage"><div class="wrap">
<div class="ring r5"></div><div class="ring r1"></div><div class="ring r2"></div>
<div class="ring r3"></div><div class="ring r4"></div>
<div class="orb"><i></i></div><div class="orb b"><i></i></div><div class="orb c"><i></i></div>
<div class="glitch" data-t="SNAC ANIME">SNAC ANIME</div>
</div></div>
<div class="tag">// HINDI DUBBED ANIME NETWORK //</div>
<form class="gate" method="post" action="/login" autocomplete="off">
<input type="password" name="pw" placeholder="ACCESS KEY" required>
<button type="submit">ENTER</button>
</form>
__ERR__
<div class="term">&gt; <span id="m">INITIALIZING</span><b>_</b></div>
<div class="scan"></div><div class="vig"></div>
<script>
__RAIN__
var msgs=['INITIALIZING','BREACHING FIREWALL','DECRYPTING ANIME DATABASE','AWAITING ACCESS KEY','SNAC SYSTEM: ONLINE'],k=0,m=document.getElementById('m');
setInterval(function(){k=(k+1)%msgs.length;m.textContent=msgs[k]},1600);
</script>
</body></html>
"""

DASH_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SNAC ANIME // CONTROL</title>__FONTS__
<style>
__COMMON__
:root{--g:#00ff66;--c:#00e5ff;--m:#ff2bd6;--r:#ff3b6b;--bg:rgba(2,14,8,.80)}
body{color:#d6ffe6;font-family:"Rajdhani","Segoe UI",system-ui,sans-serif;font-size:16px;font-weight:500;overflow-x:hidden}
.app{position:relative;z-index:3;max-width:980px;margin:0 auto;padding:16px 14px 70px}
.top{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:10px 4px 6px}
.glitch{font-family:Orbitron,"Courier New",monospace;font-size:clamp(22px,6vw,34px)}
.sub{font-size:11px;letter-spacing:.35em;color:#0c0;margin-top:4px;opacity:.85}
.pill{display:inline-flex;align-items:center;gap:8px;padding:7px 14px;border-radius:999px;font:700 12px Orbitron,monospace;letter-spacing:.18em;border:1px solid}
.pill i{width:9px;height:9px;border-radius:50%;background:currentColor;box-shadow:0 0 10px currentColor;animation:pl 1.1s ease-in-out infinite}
.pill.on{color:var(--g);border-color:rgba(0,255,102,.5);background:rgba(0,255,102,.08)}
.pill.off{color:var(--r);border-color:rgba(255,59,107,.5);background:rgba(255,59,107,.08)}
@keyframes pl{50%{opacity:.25;transform:scale(.7)}}
.card{background:var(--bg);-webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);border:1px solid rgba(0,255,102,.28);border-radius:16px;padding:16px;margin:14px 0;box-shadow:0 0 26px rgba(0,255,102,.12),inset 0 0 34px rgba(0,255,102,.04)}
.card h2{font:700 13px Orbitron,monospace;letter-spacing:.2em;color:var(--g);margin-bottom:14px;text-shadow:0 0 10px var(--g)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:10px}
.stat{padding:14px 8px;border-radius:12px;background:rgba(0,255,102,.06);border:1px solid rgba(0,255,102,.22);text-align:center}
.stat b{display:block;font:900 28px Orbitron,monospace;color:#fff;text-shadow:0 0 14px var(--g)}
.stat span{font-size:11px;letter-spacing:.2em;color:#7dffb0}
.row{display:flex;gap:10px;align-items:center;justify-content:space-between;padding:9px 12px;border-radius:10px;background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.05);margin:7px 0}
.row code{font:600 14px "Courier New",monospace;color:#c9ffe0;word-break:break-all}
.row .t{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tagx{font:700 10px Orbitron,monospace;letter-spacing:.12em;color:var(--c);border:1px solid rgba(0,229,255,.4);border-radius:6px;padding:3px 7px;white-space:nowrap}
.lock{font:700 10px Orbitron,monospace;letter-spacing:.12em;color:#ffd24a;border:1px solid rgba(255,210,74,.4);border-radius:6px;padding:3px 7px}
form{margin:0}
form.add{display:flex;gap:8px;margin-top:10px}
input[type=text],input[type=search]{flex:1;min-width:0;padding:11px 13px;background:rgba(0,0,0,.55);border:1px solid rgba(0,255,102,.35);border-radius:10px;color:#eafff2;font:600 15px "Courier New",monospace;outline:none}
input[type=text]:focus,input[type=search]:focus{border-color:var(--g);box-shadow:0 0 14px rgba(0,255,102,.4)}
.btn{display:inline-block;padding:10px 16px;border:0;border-radius:10px;background:linear-gradient(135deg,#00ff66,#00c8ff);color:#02150a;font:800 12px Orbitron,monospace;letter-spacing:.14em;cursor:pointer;text-decoration:none;white-space:nowrap;box-shadow:0 0 16px rgba(0,255,100,.35)}
.btn:active{transform:scale(.97)}
.btn.red{background:linear-gradient(135deg,#ff3b6b,#ff8a3b);box-shadow:0 0 16px rgba(255,59,107,.4);color:#fff}
.btn.ghost{background:transparent;border:1px solid rgba(0,255,102,.5);color:var(--g);box-shadow:none}
.btn.sm{padding:6px 11px;font-size:10px}
.big{width:100%;padding:18px;font-size:15px}
.msg{margin:12px 0;padding:12px 14px;border-radius:12px;background:rgba(0,229,255,.1);border:1px solid rgba(0,229,255,.45);color:#aef6ff;font-weight:700;letter-spacing:.05em}
.muted{color:#6fcf97;font-size:13px;margin-top:8px}
.hr{height:1px;background:linear-gradient(90deg,transparent,rgba(0,255,102,.4),transparent);margin:14px 0}
.two{display:grid;grid-template-columns:1fr 1fr;gap:10px}
@media(max-width:560px){.two{grid-template-columns:1fr}}
input[type=file]{display:none}
textarea,select{width:100%;padding:11px 13px;background:rgba(0,0,0,.55);border:1px solid rgba(0,255,102,.35);border-radius:10px;color:#eafff2;font:600 15px "Courier New",monospace;outline:none;margin-bottom:10px}
textarea{min-height:110px;resize:vertical}
select option{background:#001a0a}
.drop{display:block;padding:18px;border:2px dashed rgba(0,255,102,.45);border-radius:12px;text-align:center;color:#7dffb0;cursor:pointer;font:700 12px Orbitron,monospace;letter-spacing:.12em;margin-bottom:10px;word-break:break-all}
.drop.on{background:rgba(0,255,102,.1);border-color:#0f0}
#pv img,#pv video{max-width:100%;max-height:220px;border-radius:10px;margin-bottom:10px;border:1px solid rgba(0,255,102,.3)}
.chk{display:flex;align-items:center;gap:8px;margin-bottom:10px;color:#9affc4}
.bar{height:5px;border-radius:3px;background:rgba(255,255,255,.08);margin-bottom:10px;overflow:hidden}
.bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,#00ff66,#00e5ff);transition:width .15s}
.views{display:flex;gap:8px;flex-wrap:wrap}
.views a{flex:1;min-width:130px;text-align:center}
.arow{padding:10px 12px;border-radius:10px;background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.05);margin:8px 0}
.arow.dupe{border-color:rgba(255,59,107,.55);background:rgba(255,59,107,.06)}
.arow .top2{display:flex;gap:10px;align-items:flex-start;justify-content:space-between}
.arow .nm{flex:1;min-width:0;font-weight:700;font-size:17px;color:#fff;word-break:break-word;line-height:1.25}
.meta{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px;align-items:center}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.chip{font:600 11px "Courier New",monospace;padding:3px 8px;border-radius:999px;background:rgba(0,255,102,.1);border:1px solid rgba(0,255,102,.3);color:#9affc4}
.lock.dp{color:#ff3b6b;border-color:rgba(255,59,107,.5)}
</style></head>
<body>
<canvas id="c"></canvas>
<div class="app">
<div class="top">
 <div><div class="glitch" data-t="SNAC ANIME">SNAC ANIME</div><div class="sub">CONTROL CENTER</div></div>
 <div style="display:flex;gap:10px;align-items:center">
  __PILL__
  <form method="post" action="/logout"><button class="btn ghost sm">LOGOUT</button></form>
 </div>
</div>
__MSG__
<div class="card"><h2>// OVERVIEW</h2><div class="grid">__STATS__</div></div>
<div class="card"><h2>// BOT POWER</h2>__POWER__</div>
__POSTCARD__
<div class="card" id="channels"><h2>// CHANNELS</h2>__CHANNELS__
 <form class="add" method="post" action="/act"><input type="hidden" name="op" value="add_channel"><input type="text" name="val" placeholder="-100xxxxxxxxxx" required><button class="btn">ADD</button></form></div>
<div class="card" id="groups"><h2>// ALLOWED GROUPS</h2>__GROUPS__
 <form class="add" method="post" action="/act"><input type="hidden" name="op" value="add_group"><input type="text" name="val" placeholder="-100xxxxxxxxxx" required><button class="btn">ALLOW</button></form></div>
<div class="card" id="backup"><h2>// BACKUP</h2>__BACKUP__</div>
<div class="card" id="admins"><h2>// ADMINS</h2>__ADMINS__
 <form class="add" method="post" action="/act"><input type="hidden" name="op" value="add_admin"><input type="text" name="val" placeholder="Telegram user id" required><button class="btn">ADD</button></form></div>
<div class="card" id="anime"><h2>// ANIME LIBRARY</h2>
 __VIEWS__
 <form class="add" method="get" action="/" style="margin-top:12px"><input type="hidden" name="view" value="__VIEW__"><input type="search" name="q" value="__Q__" placeholder="Search title or filter..."><button class="btn">SEARCH</button></form>
 <div style="margin-top:10px">__ANIME__</div></div>
</div>
<div class="scan"></div><div class="vig"></div>
<script>
__RAIN__
var G=function(i){return document.getElementById(i)};
function ps(t,bad){var e=G('ps');e.textContent=t;e.style.color=bad?'#ff3b6b':'#6fcf97'}
function pick(){var f=G('fl').files[0],dn=G('dn'),pv=G('pv');pv.innerHTML='';
 if(!f){dn.textContent='TAP TO ATTACH PHOTO / VIDEO / FILE';return}
 dn.textContent=f.name+' ('+(f.size/1048576).toFixed(1)+' MB)';
 var u=URL.createObjectURL(f);
 if(f.type.indexOf('image/')==0){var im=document.createElement('img');im.src=u;pv.appendChild(im)}
 else if(f.type.indexOf('video/')==0){var v=document.createElement('video');v.src=u;v.controls=true;v.muted=true;pv.appendChild(v)}}
(function(){var fl=G('fl'),dr=G('drop');if(!fl)return;fl.onchange=pick;
 ['dragover','dragenter'].forEach(function(e){dr.addEventListener(e,function(ev){ev.preventDefault();dr.classList.add('on')})});
 ['dragleave','drop'].forEach(function(e){dr.addEventListener(e,function(ev){ev.preventDefault();dr.classList.remove('on')})});
 dr.addEventListener('drop',function(ev){if(ev.dataTransfer.files.length){fl.files=ev.dataTransfer.files;pick()}})})();
function sendPost(e){e.preventDefault();var f=G('fl').files[0],t=G('tx').value;
 if(!t.trim()&&!f){ps('Write something or attach a file',1);return false}
 if(f&&f.size>48*1048576){ps('File too large (max 48 MB)',1);return false}
 var fd=new FormData();fd.append('target',G('tg').value);fd.append('text',t);fd.append('bold',G('bd').checked?'1':'0');
 if(f)fd.append('file',f,f.name);
 var x=new XMLHttpRequest();x.open('POST','/post');
 x.upload.onprogress=function(p){if(p.lengthComputable)G('pb').style.width=(p.loaded/p.total*100)+'%'};
 x.onload=function(){G('sb').disabled=false;G('pb').style.width='0';
  try{var j=JSON.parse(x.responseText);ps(j.msg,!j.ok);if(j.ok){G('tx').value='';G('fl').value='';pick()}}catch(_){ps('Session expired or server error',1)}};
 x.onerror=function(){G('sb').disabled=false;ps('Network error',1)};
 G('sb').disabled=true;ps('Uploading...');x.send(fd);return false}
function restore(inp){var f=inp.files[0];if(!f)return;var r=new FileReader();
r.onload=function(){fetch('/restore',{method:'POST',body:r.result,headers:{'Content-Type':'text/plain'}}).then(function(x){return x.json()}).then(function(j){location.href='/?m='+encodeURIComponent(j.msg)+'#backup'}).catch(function(){alert('Restore failed')})};
r.readAsText(f)}
</script>
</body></html>
"""


def _act_form(op, val, label, cls="btn red sm", confirm=True):
    c = ' onsubmit="return confirm(\'Are you sure?\')"' if confirm else ""
    return ('<form method="post" action="/act"%s><input type="hidden" name="op" value="%s">'
            '<input type="hidden" name="val" value="%s"><button class="%s">%s</button></form>'
            % (c, h(op), h(val), cls, label))


def _fmt_time(ts):
    try:
        t = datetime.fromtimestamp(float(ts), timezone(timedelta(hours=6)))
        return t.strftime("%d %b %Y, %H:%M (UTC+6)")
    except Exception:
        return "never"


def render_login(err=""):
    e = '<div class="err">%s</div>' % h(err) if err else ""
    return (LOGIN_PAGE.replace("__FONTS__", FONTS).replace("__COMMON__", COMMON_CSS)
            .replace("__RAIN__", RAIN_JS).replace("__ERR__", e))


def render_dash(ctrl, msg="", q="", view="all"):
    o = ctrl.overview()
    on = ctrl.enabled()
    pill = ('<span class="pill on"><i></i>ONLINE</span>' if on
            else '<span class="pill off"><i></i>STOPPED</span>')
    stats = "".join('<div class="stat"><b>%s</b><span>%s</span></div>' % (v, k) for k, v in (
        ("ANIME", o["total"]), ("MOVIES", o["movies"]), ("SEASONS", o["seasons"]),
        ("CHANNELS", len(o["channels"])), ("GROUPS", len(o["groups"])),
        ("ADMINS", len(o["owners"]) + len(o["admins"]))))
    if on:
        power = ('<form method="post" action="/act" onsubmit="return confirm(\'Stop the bot?\')">'
                 '<input type="hidden" name="op" value="toggle"><input type="hidden" name="val" value="stop">'
                 '<button class="btn red big">STOP BOT</button></form>'
                 '<p class="muted">Bot is running. Stopping makes it ignore every Telegram message until started again.</p>')
    else:
        power = ('<form method="post" action="/act"><input type="hidden" name="op" value="toggle">'
                 '<input type="hidden" name="val" value="start"><button class="btn big">START BOT</button></form>'
                 '<p class="muted">Bot is stopped. It will not reply to anyone.</p>')

    def idrows(ids, perm, rm_op):
        if not ids:
            return '<p class="muted">None yet.</p>'
        out = ""
        for i in ids:
            right = ('<span class="lock">PERMANENT</span>' if i in perm
                     else _act_form(rm_op, i, "REMOVE"))
            out += '<div class="row"><code>%s</code>%s</div>' % (h(i), right)
        return out

    channels = idrows(o["channels"], o["perm_channels"], "rm_channel")
    groups = idrows(o["groups"], o["perm_groups"], "rm_group")
    bd = o["backup_group"]
    backup = (
        '<div class="row"><span>Backup group</span><code>%s</code></div>' % (h(bd) if bd else "not set")
        + '<form class="add" method="post" action="/act"><input type="hidden" name="op" value="set_bd">'
          '<input type="text" name="val" placeholder="-100xxxxxxxxxx" required><button class="btn">SET</button></form>'
        + '<p class="muted">Last auto backup: %s &nbsp;|&nbsp; runs every 24h and is pinned in the group.</p>' % h(_fmt_time(o["last_backup"]))
        + '<div class="hr"></div><div class="two">'
          '<a class="btn big" style="text-align:center" href="/backup.json">DOWNLOAD BACKUP</a>'
          '<label class="btn ghost big" style="text-align:center">RESTORE FROM FILE'
          '<input type="file" accept=".json,application/json" onchange="restore(this)"></label></div>')
    admins = "".join('<div class="row"><code>%s</code><span class="lock">OWNER</span></div>' % h(i) for i in o["owners"])
    admins += "".join('<div class="row"><code>%s</code>%s</div>' % (h(i), _act_form("rm_admin", i, "REMOVE")) for i in o["admins"])
    view = "dup" if view == "dup" else "all"
    rows, dup_n, total_n = ctrl.library(view, q)
    anime = ""
    for a in rows:
        tag = "MOVIE" if a["type"] == "movie" else ("S%s" % a["season"] if a.get("season") else "")
        status = ""
        if a["dup"]:
            status = ('<span class="lock">ORIGINAL</span>' if a["original"]
                      else '<span class="lock dp">DUPLICATE</span>')
        chips = "".join('<span class="chip">%s</span>' % h(k) for k in a["filters"])
        anime += ('<div class="arow%s"><div class="top2"><div class="nm">%s</div>%s</div>'
                  '<div class="meta">%s%s<code>#%s</code></div><div class="chips">%s</div></div>' % (
                      " dupe" if a["dup"] else "", h(a["title"]), _act_form("del_anime", a["id"], "DELETE"),
                      '<span class="tagx">%s</span>' % h(tag) if tag else "", status, a["id"], chips))
    if not anime:
        anime = '<p class="muted">%s</p>' % ("No duplicates found. Everything is unique." if view == "dup" else "No anime found.")
    qs = "&q=" + urllib.parse.quote(q) if q else ""
    views = ('<div class="views"><a class="btn%s" href="/?view=dup%s#anime">DUPLICATES (%d)</a>'
             '<a class="btn%s" href="/?view=all%s#anime">ALL (%d)</a></div>' % (
                 "" if view == "dup" else " ghost", qs, dup_n, "" if view == "all" else " ghost", qs, total_n))
    if view == "dup" and dup_n:
        views += '<div style="margin-top:10px">%s</div>' % _act_form(
            "dedupe", "1", "DELETE ALL DUPLICATES (KEEP OLDEST)", "btn red big")
    postcard = render_post_card(ctrl)
    m = '<div class="msg">%s</div>' % h(msg) if msg else ""
    return (DASH_PAGE.replace("__FONTS__", FONTS).replace("__COMMON__", COMMON_CSS)
            .replace("__RAIN__", RAIN_JS).replace("__PILL__", pill).replace("__MSG__", m)
            .replace("__STATS__", stats).replace("__POWER__", power).replace("__CHANNELS__", channels)
            .replace("__GROUPS__", groups).replace("__BACKUP__", backup).replace("__ADMINS__", admins)
            .replace("__POSTCARD__", postcard).replace("__VIEWS__", views).replace("__VIEW__", h(view))
            .replace("__Q__", h(q)).replace("__ANIME__", anime))


def parse_multipart(ctype, body):
    """multipart/form-data কে {name: (filename, content_type, bytes)} এ ভাঙে (cgi ছাড়া)।"""
    m = re.search(r'boundary="?([^";]+)"?', ctype or "")
    if not m:
        return {}
    delim = b"--" + m.group(1).encode()
    out = {}
    for chunk in body.split(delim)[1:]:
        if chunk.startswith(b"--"):
            break
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        if chunk.endswith(b"\r\n"):
            chunk = chunk[:-2]
        head, sep, data = chunk.partition(b"\r\n\r\n")
        if not sep:
            continue
        hd = head.decode("utf-8", "replace")
        nm = re.search(r'name="([^"]*)"', hd)
        if not nm:
            continue
        fn = re.search(r'filename="([^"]*)"', hd)
        ct = re.search(r"content-type:\s*([^\r\n]+)", hd, re.I)
        out[nm.group(1)] = (fn.group(1) if fn else None, ct.group(1).strip() if ct else None, data)
    return out


def render_post_card(ctrl):
    o = ctrl.overview()
    opts = ""
    seen = set()
    for label, ids in (("Group", o["groups"]), ("Channel", o["channels"]),
                       ("Backup group", [o["backup_group"]] if o["backup_group"] else [])):
        for i in ids:
            if str(i) in seen:
                continue
            seen.add(str(i))
            opts += '<option value="%s">%s  %s</option>' % (h(i), label, h(i))
    if not opts:
        return '<div class="card"><h2>// POST TO GROUP</h2><p class="muted">Add a group first.</p></div>'
    return (
        '<div class="card" id="post"><h2>// POST TO GROUP</h2>'
        '<form onsubmit="return sendPost(event)">'
        '<select id="tg">%s</select>'
        '<textarea id="tx" placeholder="Write your message..."></textarea>'
        '<label class="drop" id="drop"><input type="file" id="fl"><span id="dn">TAP TO ATTACH PHOTO / VIDEO / FILE</span></label>'
        '<div id="pv"></div>'
        '<label class="chk"><input type="checkbox" id="bd" checked> Bold text</label>'
        '<div class="bar"><i id="pb"></i></div>'
        '<button class="btn big" id="sb">POST NOW</button></form>'
        '<p class="muted" id="ps">Sent by the bot. Max file size 48 MB.</p></div>' % opts)


def start_server(port, ctrl):
    tok = hmac.new((ctrl.secret or "snac").encode(), b"snac-web:" + ctrl.password.encode(),
                   hashlib.sha256).hexdigest()
    fails = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def ip(self):
            return (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()

        def authed(self):
            try:
                c = SimpleCookie(self.headers.get("Cookie", ""))
                return "snac" in c and hmac.compare_digest(c["snac"].value, tok)
            except Exception:
                return False

        def send(self, body, code=200, ctype="text/html; charset=utf-8", extra=()):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def redirect(self, to, extra=()):
            self.send_response(303)
            self.send_header("Location", to)
            self.send_header("Content-Length", "0")
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()

        def body(self, limit):
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(min(n, limit)) if n <= limit else None

        def form(self):
            raw = self.body(4096) or b""
            return {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode("utf-8", "ignore")).items()}

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            qs = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            if u.path == "/health":
                return self.send("ok", ctype="text/plain")
            if u.path == "/backup.json":
                if not self.authed():
                    return self.redirect("/")
                name = "snac_backup_" + datetime.now(timezone(timedelta(hours=6))).strftime("%Y%m%d_%H%M") + ".json"
                return self.send(ctrl.export_bytes(), ctype="application/json",
                                 extra=[("Content-Disposition", 'attachment; filename="%s"' % name)])
            if u.path == "/":
                if self.authed():
                    return self.send(render_dash(ctrl, qs.get("m", ""), qs.get("q", ""), qs.get("view", "all")))
                return self.send(render_login())
            self.send("not found", 404, "text/plain")

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/login":
                ip, now = self.ip(), time.time()
                cnt, first = fails.get(ip, (0, now))
                if cnt >= 5 and now - first < 300:
                    return self.send(render_login("TOO MANY ATTEMPTS - WAIT 5 MIN"), 429)
                if now - first >= 300:
                    cnt, first = 0, now
                pw = self.form().get("pw", "")
                if hmac.compare_digest(pw.encode(), ctrl.password.encode()):
                    fails.pop(ip, None)
                    cookie = "snac=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800" % tok
                    if self.headers.get("X-Forwarded-Proto") == "https":
                        cookie += "; Secure"
                    return self.redirect("/", [("Set-Cookie", cookie)])
                fails[ip] = (cnt + 1, first)
                return self.send(render_login("ACCESS DENIED"), 401)
            if path == "/logout":
                return self.redirect("/", [("Set-Cookie", "snac=; Path=/; Max-Age=0")])
            if path == "/post":
                if not self.authed():
                    return self.send(json.dumps({"ok": False, "msg": "Session expired - login again"}), 401, "application/json")
                n = int(self.headers.get("Content-Length") or 0)
                if n > 52 * 1024 * 1024:
                    return self.send(json.dumps({"ok": False, "msg": "File too large (max 48 MB)"}), 413, "application/json")
                parts = parse_multipart(self.headers.get("Content-Type", ""), self.rfile.read(n))
                text = parts.get("text", (None, None, b""))[2].decode("utf-8", "ignore")
                target = parts.get("target", (None, None, b""))[2].decode("utf-8", "ignore")
                bold = parts.get("bold", (None, None, b"1"))[2] == b"1"
                f = parts.get("file")
                file = (f[0] or "file", f[1], f[2]) if f and f[0] and f[2] else None
                ok, msg = ctrl.post(target, text, bold, file)
                return self.send(json.dumps({"ok": ok, "msg": msg}), ctype="application/json")
            if not self.authed():
                return self.redirect("/")
            if path == "/act":
                f = self.form()
                msg = ctrl.act(f.get("op", ""), f.get("val", ""))
                anchor = {"add_channel": "channels", "rm_channel": "channels", "add_group": "groups",
                          "rm_group": "groups", "set_bd": "backup", "add_admin": "admins",
                          "rm_admin": "admins", "del_anime": "anime", "dedupe": "anime"}.get(f.get("op", ""), "")
                return self.redirect("/?m=" + urllib.parse.quote(msg) + ("#" + anchor if anchor else ""))
            if path == "/restore":
                raw = self.body(30 * 1024 * 1024)
                msg = "File too large" if raw is None else ctrl.import_bytes(raw)
                return self.send(json.dumps({"msg": msg}), ctype="application/json")
            self.send("not found", 404, "text/plain")

    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
