#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Premium Reaction Bot — Python standard library only (Termux friendly)."""
import base64
import hashlib
import hmac
import json
import logging
import os
import queue
import random
import re
import secrets
import shutil
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE, "config.json")
DATA_FILE = os.path.join(BASE, "data.json")
LOG_FILE = os.path.join(BASE, "bot.log")

DEFAULT_EMOJIS = "🔥 🫡 😁 🎉 💯 😎 ⚡ 🤯 🥲 🫣 😉 🥴 💙 🥰 👍 👀 🌚 🤩 🙂 ❤ 🤭 🌝".split()
MINUTES = [10, 15, 20, 25, 30, 40, 50, 60]
HOURS = ["1.0", "1.5", "2.0", "2.5", "3.0", "4.0", "5.0", "6.0", "12.0", "24.0"]
PROMO_EVERY = 40 * 60
PROMO_TEXT = ("✨ <b>Add Reaction Bot to your Group!</b>\n"
              "Tap the button below.\n\n"
              "✨ <b>রিঅ্যাকশন বট আপনার গ্রুপে যোগ করতে নিচের বাটনে চাপুন।</b>")

log = logging.getLogger("bot")
lock = threading.RLock()
stop = threading.Event()
react_queue = queue.Queue(maxsize=500)
sessions = {}
stats = {"ok": 0, "fail": 0, "online": False}
CFG = {}
DB = {}
ME = {}
tl = threading.local()  # lets the web console capture what send() would say
START_TIME = time.time()
LOG_RING = deque(maxlen=400)
log_seq = [0]
bcast = {"running": False, "ok": 0, "fail": 0, "total": 0}
PANEL = {"url": ""}
DEFAULT_WEB_PASSWORD = "medusa"


class RingHandler(logging.Handler):
    """Keeps the latest log lines in memory for the web panel."""

    def emit(self, record):
        try:
            log_seq[0] += 1
            LOG_RING.append((log_seq[0], int(record.created), record.levelname, record.getMessage()))
        except Exception:
            pass


# ───────────────────────── storage ─────────────────────────
def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def save():
    with lock:
        write_json(DATA_FILE, DB)


def load_db():
    DB.clear()
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, encoding="utf-8") as f:
            DB.update(json.load(f))
    DB.setdefault("chats", {})
    if DB.get("emoji_version") != 2:  # reset once to the owner's list
        DB["emojis"] = list(DEFAULT_EMOJIS)
        DB["emoji_version"] = 2
    DB.setdefault("keywords", {})
    DB.setdefault("autos", [])
    DB.setdefault("next_id", 1)
    DB.setdefault("promo", True)
    DB.setdefault("paused", False)
    DB.setdefault("warns", {})
    DB.setdefault("admins", [])
    DB.setdefault("sent", [])  # [chat, message_id, time] to delete after 24h
    DB.setdefault("gap", 10)  # minutes between two scheduled messages in a chat


def load_config():
    token = os.environ.get("BOT_TOKEN", "").strip()
    admins = [int(x) for x in re.findall(r"\d+", os.environ.get("ADMIN_ID", ""))]
    if token and admins:
        CFG.update(token=token, admins=admins)
        return
    if os.environ.get("RENDER"):
        sys.exit("Render > Environment-এ BOT_TOKEN ও ADMIN_ID দিন।")
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, encoding="utf-8") as f:
            CFG.update(json.load(f))
    if not CFG.get("token") or not CFG.get("admins"):
        print("\n  REACTION BOT — প্রথমবারের সেটআপ\n")
        token = input("  BOT TOKEN (@BotFather): ").strip()
        admin = input("  আপনার Telegram User ID (@userinfobot): ").strip()
        if ":" not in token or not admin.isdigit():
            sys.exit("  ভুল টোকেন বা ID। আবার চালান।")
        CFG.update(token=token, admins=[int(admin)])
        write_json(CONFIG_FILE, CFG)
        os.chmod(CONFIG_FILE, 0o600)


def is_admin(uid):
    return uid in CFG.get("admins", []) or uid in DB.get("admins", [])


# ───────────────────────── Telegram API ─────────────────────────
def api(method, _timeout=20, _retry=True, **params):
    url = "https://api.telegram.org/bot%s/%s" % (CFG["token"], method)
    body = json.dumps({k: v for k, v in params.items() if v is not None}).encode()
    req = urllib.request.Request(url, body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=_timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            res = json.load(e)
        except ValueError:
            res = {"ok": False, "error_code": e.code, "description": str(e)}
    except Exception as e:  # network problems
        return {"ok": False, "error_code": 0, "description": type(e).__name__}
    wait = res.get("parameters", {}).get("retry_after")
    if wait and _retry:
        stop.wait(min(wait, 60) + 1)
        return api(method, _timeout, False, **params)
    return res


def send(chat_id, text, kb=None):
    cap = getattr(tl, "cap", None)
    if cap is not None:  # web console: collect the answer instead of messaging Telegram
        cap.append(text)
        return {"ok": True, "result": {"message_id": 0}}
    return api("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
               reply_markup={"inline_keyboard": kb} if kb else None)


def btn(text, data=None, url=None, style=None):
    b = {"text": text}
    if url:
        b["url"] = url
    else:
        b["callback_data"] = data
    if style:
        b["style"] = style
    return b


def copy_to(chat_id, source, kb=None):
    return api("copyMessage", chat_id=chat_id, from_chat_id=source["chat"],
               message_id=source["msg"],
               reply_markup={"inline_keyboard": kb} if kb else None)


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ───────────────────────── helpers ─────────────────────────
def norm_emoji(s):
    s = s.strip().replace("\ufe0f", "")
    return s if s and not any(c.isascii() or c.isalpha() for c in s) else None


def parse_interval(s):
    """'15' = 15 minutes, '1.5' = 1 hour 30 minutes. Returns seconds."""
    s = s.strip()
    if re.fullmatch(r"\d{1,4}", s):
        minutes = int(s)
    elif re.fullmatch(r"\d{1,3}\.\d{1,2}", s):
        minutes = round(float(s) * 60)
    else:
        return None
    return minutes * 60 if 1 <= minutes <= 7 * 24 * 60 else None


def human(sec):
    h, m = divmod(sec // 60, 60)
    return " ".join(x for x in ("%dh" % h if h else "", "%dm" % m if m else "") if x)


def parse_buttons(text):
    """Each line is a row: 'Name - https://link && Name2 - https://link'."""
    rows = []
    for line in text.strip().splitlines():
        row = []
        for part in line.split("&&"):
            m = re.fullmatch(r"\s*(.+?)\s+-\s+((?:https?|tg)://\S+|t\.me/\S+)\s*", part)
            if not m:
                return None
            link = m.group(2)
            if link.startswith("t.me/"):
                link = "https://" + link
            row.append(btn(m.group(1), url=link))
        rows.append(row)
    return rows or None


def remember_chat(chat):
    if chat.get("type") not in ("group", "supergroup", "channel"):
        return
    key = str(chat["id"])
    with lock:
        old = DB["chats"].get(key)
        title = chat.get("title", key)
        if old and old["title"] == title and old["type"] == chat["type"]:
            return
        entry = old or {"allowed": False, "last_promo": time.time()}
        entry.update(title=title, type=chat["type"])
        DB["chats"][key] = entry
        save()


def forget_chat(key):
    with lock:
        if DB["chats"].pop(str(key), None) is not None:
            save()


def set_allowed(key, value):
    with lock:
        chat = DB["chats"].get(str(key))
        if not chat:
            return
        chat["allowed"] = value
        chat["last_promo"] = time.time()
        for auto in DB["autos"]:
            auto["last"].pop(str(key), None)
            if value:
                auto["last"][str(key)] = time.time()
        save()


def gone(res):
    d = res.get("description", "").lower()
    return any(x in d for x in ("chat not found", "bot was kicked", "bot is not a member",
                                "group chat was deleted"))


# ───────────────────────── reactions ─────────────────────────
def pick_emoji(text):
    low = (text or "").casefold()
    with lock:
        for word in sorted(DB["keywords"], key=len, reverse=True):
            if word in low:
                return DB["keywords"][word]
        return DB["emojis"][random.randint(0, len(DB["emojis"]) - 1)] if DB["emojis"] else None


def react_worker():
    while not stop.is_set():
        try:
            chat_id, msg_id, emoji = react_queue.get(timeout=1)
        except queue.Empty:
            continue
        try:
            res = api("setMessageReaction", chat_id=chat_id, message_id=msg_id,
                      reaction=[{"type": "emoji", "emoji": emoji}])
            if res.get("ok"):
                stats["ok"] += 1
            else:
                stats["fail"] += 1
                log.warning("reaction %s: %s", chat_id, res.get("description"))
            stop.wait(0.05)
        except Exception:
            log.exception("reaction worker")


# ───────────────────────── scheduler ─────────────────────────
def promo_keyboard():
    url = "https://t.me/%s?startgroup=true" % ME.get("username", "")
    return [[btn("➕ Add Reaction Bot", url=url, style="success")]]


DELETE_AFTER = 24 * 60 * 60


def track(chat_key, res, now=None):
    if res.get("ok"):
        with lock:
            DB["sent"].append([str(chat_key), res["result"]["message_id"], int(now or time.time())])
            save()


def cleanup(now=None, limit=20):
    """Delete the bot's scheduled and broadcast messages older than 24 hours."""
    now = now or time.time()
    with lock:
        old = [x for x in DB["sent"] if now - x[2] >= DELETE_AFTER][:limit]
    for item in old:
        res = api("deleteMessage", chat_id=int(item[0]), message_id=item[1])
        if not res.get("ok") and res.get("error_code") in (0, 429):
            continue  # network or rate limit: try again later
        with lock:
            if item in DB["sent"]:
                DB["sent"].remove(item)
                save()


def add_auto(source, title, every, kb):
    with lock:
        now = time.time()
        DB["autos"].append({
            "id": DB["next_id"], "source": source, "title": title,
            "every": every, "buttons": kb,
            "last": {k: now for k, c in DB["chats"].items() if c["allowed"]}})
        DB["next_id"] += 1
        save()


def scheduler_tick(now=None):
    now = now or time.time()
    with lock:
        if DB["paused"]:
            return
        jobs = []
        for key, chat in DB["chats"].items():
            if chat.get("muted"):  # /broadcast_all_off
                continue
            due = []  # (how late, auto or None for promo)
            if chat["allowed"]:
                for auto in DB["autos"]:
                    late = now - auto["last"].setdefault(key, now) - auto["every"]
                    if late >= 0:
                        due.append((late, auto))
            if DB["promo"] and chat["type"] != "channel":  # promo: every group
                late = now - chat.get("last_promo", 0) - PROMO_EVERY
                if late >= 0:
                    due.append((late, None))
            # only ONE message per chat per gap; the rest wait for their turn
            if not due or now - chat.get("last_sent", 0) < DB["gap"] * 60:
                continue
            auto = max(due, key=lambda x: x[0])[1]
            if auto:
                auto["last"][key] = now
            else:
                chat["last_promo"] = now
            chat["last_sent"] = now
            jobs.append((key, auto))
        if jobs:
            save()
    for key, auto in jobs:
        if auto:
            res = copy_to(int(key), auto["source"], auto["buttons"])
        else:
            res = send(int(key), PROMO_TEXT, promo_keyboard())
            if res.get("ok"):
                with lock:
                    chat = DB["chats"].get(key)
                    old = chat.get("promo_msg") if chat else None
                    if chat:
                        chat["promo_msg"] = res["result"]["message_id"]
                        save()
                if old:  # keep the group clean: remove the previous promo
                    api("deleteMessage", chat_id=int(key), message_id=old)
        track(key, res, now)
        if not res.get("ok"):
            log.warning("schedule %s: %s", key, res.get("description"))
            if gone(res):
                forget_chat(key)


def hold_after_start():
    """After a restart, wait one gap before sending anything that is overdue."""
    with lock:
        for chat in DB["chats"].values():
            chat["last_sent"] = time.time()
        save()


def scheduler():
    while not stop.wait(5):
        try:
            cleanup()
            scheduler_tick()
        except Exception:
            log.exception("scheduler")


# ───────────────────────── admin flows ─────────────────────────
HELP = """💎 <b>REACTION BOT — ব্যবহার বিধি</b>

<b>🎭 রিঅ্যাকশন</b>
/reaction লেখা ইমোজি — ওই লেখা থাকলে ওই রিঅ্যাকশন
<code>/reaction hello 🔥</code>
/del_reaction লেখা — নিয়ম মুছুন
/reactions — সব নিয়ম ও ইমোজি
/add_reaction ইমোজি — র‍্যান্ডম লিস্টে যোগ
/del_emoji ইমোজি — লিস্ট থেকে বাদ

<b>⏰ অটো মেসেজ</b> (বটের ইনবক্সে)
/reaction_auto_message — মেসেজ → সময় → বাটন
/auto_list — তালিকা ও ডিলিট
/gap 10 — দুই মেসেজের মাঝে কমপক্ষে বিরতি (মিনিট)
/reaction_auto_message_allow — <b>গ্রুপে</b> লিখলে অনুমতি
/reaction_auto_message_disallow — <b>গ্রুপে</b> বন্ধ
/promo on | off — ৪০ মিনিটের প্রোমো (সব গ্রুপে)

<b>🔕 গ্রুপে বন্ধ/চালু</b> (গ্রুপ Admin)
/broadcast_all_off — অটো, প্রোমো, ব্রডকাস্ট সব বন্ধ
/broadcast_all_on — আবার চালু
🧹 বটের অটো, প্রোমো ও ব্রডকাস্ট মেসেজ ২৪ ঘন্টা পরে ডিলিট হয়

<b>📣 ব্রডকাস্ট</b> (বটের ইনবক্সে)
/broadcast — যেকোনো মেসেজ/ভিডিও সব গ্রুপে

<b>🛡 মডারেশন</b> (গ্রুপে, রিপ্লাই দিয়ে বা USER_ID দিয়ে)
/ban /unban /kick
/mute [15 বা 1.5] — সময় না দিলে স্থায়ী
/unmute
/warn — ৩ বার হলে ব্যান | /warns /unwarn
/pin /unpin /del
মালিক ও গ্রুপ Admin ব্যবহার করতে পারবে

<b>👑 বট এডমিন</b>
/add_admin USER_ID — এডমিন যোগ (শুধু মালিক)
/del_admin USER_ID — এডমিন বাদ (শুধু মালিক)
/admins — এডমিন তালিকা

<b>🌐 ওয়েব প্যানেল (MEDUSA)</b>
/webpass নতুন_পাসওয়ার্ড — প্যানেলের পাসওয়ার্ড বদল (শুধু মালিক)
বটের সব কিছু ওয়েব প্যানেল থেকেও চালানো যায়

<b>📊 অন্যান্য</b>
/groups — গ্রুপ/চ্যানেল তালিকা (চ্যানেলও এখান থেকে allow)
/stats — পরিসংখ্যান
/pause /resume — অটো মেসেজ থামান/চালু
/cancel — চলমান কাজ বাতিল
/backup — ডেটা ব্যাকআপ (মালিক)
data.json ফাইলে ক্যাপশন /restore — ডেটা ফেরত (মালিক)

<b>বাটন লেখার নিয়ম</b>
<code>Join - https://t.me/example
Site - https://example.com && Help - t.me/example</code>
প্রতি লাইন = এক সারি, <code>&amp;&amp;</code> = পাশাপাশি

<b>সময়</b>: <code>15</code> = ১৫ মিনিট, <code>1.5</code> = ১ ঘন্টা ৩০ মিনিট"""


def time_keyboard():
    rows = [[btn("%d min" % m, "t:%d" % m) for m in MINUTES[i:i + 4]] for i in (0, 4)]
    rows += [[btn("%s h" % h, "t:%s" % h) for h in HOURS[i:i + 5]] for i in (0, 5)]
    rows.append([btn("❌ Cancel", "cancel", style="danger")])
    return rows


def ask_buttons(chat_id):
    send(chat_id, "🔘 বাটন দিতে চাইলে এভাবে লিখুন:\n<code>Name - https://link</code>\n"
                  "পাশাপাশি দুইটা: <code>A - https://a.com &amp;&amp; B - https://b.com</code>",
         [[btn("⏭ বাটন ছাড়া", "nobtn"), btn("❌ Cancel", "cancel", style="danger")]])


def finish_buttons(uid, kb):
    s = sessions[uid]
    s["buttons"] = kb
    res = copy_to(uid, s["source"], kb)  # preview
    if not res.get("ok"):
        send(uid, "⚠️ প্রিভিউ হয়নি: %s\nবাটন আবার দিন বা /cancel" % esc(res.get("description")))
        return
    if s["flow"] == "auto":
        s["step"] = "confirm"
        send(uid, "👆 প্রিভিউ\n⏱ প্রতি <b>%s</b> পরপর যাবে। সেভ করব?" % human(s["every"]),
             [[btn("✅ Save", "save", style="success"), btn("❌ Cancel", "cancel", style="danger")]])
    else:
        s["step"] = "confirm"
        send(uid, "👆 প্রিভিউ\n📣 <b>%d</b> টি গ্রুপ/চ্যানেলে যাবে।" % sum(not c.get("muted") for c in DB["chats"].values()),
             [[btn("🚀 Send", "bsend", style="success"), btn("❌ Cancel", "cancel", style="danger")]])


def do_broadcast(uid, source, kb):
    with lock:
        targets = [k for k, c in DB["chats"].items() if not c.get("muted")]
    ok = fail = 0
    bcast.update(running=True, ok=0, fail=0, total=len(targets))
    for key in targets:
        if stop.is_set():
            break
        res = copy_to(int(key), source, kb)
        track(key, res)
        if res.get("ok"):
            ok += 1
        else:
            fail += 1
            log.warning("broadcast %s: %s", key, res.get("description"))
            if gone(res):
                forget_chat(key)
        bcast.update(ok=ok, fail=fail)
        stop.wait(0.1)
    bcast["running"] = False
    send(uid, "📣 <b>ব্রডকাস্ট শেষ</b>\n✅ সফল: %d\n🚫 ব্যর্থ: %d" % (ok, fail))


def groups_view(page=0):
    with lock:
        items = sorted(DB["chats"].items(), key=lambda x: x[1]["title"].casefold())
    if not items:
        return "এখনো কোনো গ্রুপ নেই। বট যোগ করে গ্রুপে একটা মেসেজ দিন।", None
    pages = (len(items) - 1) // 8 + 1
    page = max(0, min(page, pages - 1))
    text = "📊 <b>মোট: %d</b>  (পেজ %d/%d)\n✅ = অটো মেসেজ চালু, চাপলে বদলাবে" % (
        len(items), page + 1, pages)
    kb = [[btn("%s %s %s" % ("✅" if c["allowed"] else "⬜",
                             "📢" if c["type"] == "channel" else "👥", c["title"][:30]),
               "g:%s:%d" % (k, page))] for k, c in items[page * 8:page * 8 + 8]]
    nav = []
    if page > 0:
        nav.append(btn("◀️", "p:%d" % (page - 1)))
    if page < pages - 1:
        nav.append(btn("▶️", "p:%d" % (page + 1)))
    if nav:
        kb.append(nav)
    return text, kb


def auto_view():
    with lock:
        autos = list(DB["autos"])
    if not autos:
        return "কোনো অটো মেসেজ নেই। /reaction_auto_message দিন।", None
    text = "⏰ <b>অটো মেসেজ</b>\n" + "\n".join(
        "#%d • %s • %s" % (a["id"], human(a["every"]), esc(a["title"])) for a in autos)
    kb = [[btn("👁 #%d" % a["id"], "view:%d" % a["id"]),
           btn("🗑 #%d" % a["id"], "del:%d" % a["id"], style="danger")] for a in autos]
    return text, kb


def parse_command(text):
    m = re.match(r"^/([A-Za-z0-9_]+)(?:@(\w+))?(?:\s+([\s\S]*))?$", text or "")
    if not m:
        return None, ""
    if m.group(2) and m.group(2).casefold() != ME.get("username", "").casefold():
        return None, ""
    return m.group(1).lower(), (m.group(3) or "").strip()


def admin_command(chat_id, uid, cmd, arg, msg):
    private = msg["chat"]["type"] == "private"
    if cmd in ("start", "help"):
        send(chat_id, HELP)
    elif cmd in ("add_admin", "del_admin"):
        if uid not in CFG["admins"]:
            return send(chat_id, "⛔ শুধু বটের মালিক এডমিন যোগ বা বাদ দিতে পারবে।")
        reply = msg.get("reply_to_message") or {}
        target = int(arg) if arg.isdecimal() else None
        if not arg and "sender_chat" not in reply:
            user = reply.get("from", {})
            target = None if user.get("is_bot") else user.get("id")
        if not target:
            return send(chat_id, "ব্যবহার: <code>/%s USER_ID</code> অথবা কারো মেসেজে রিপ্লাই দিন।" % cmd)
        if target in CFG["admins"]:
            return send(chat_id, "👑 ইনি বটের মালিক।")
        with lock:
            had = target in DB["admins"]
            if cmd == "add_admin" and not had:
                DB["admins"].append(target)
            elif cmd == "del_admin" and had:
                DB["admins"].remove(target)
                sessions.pop(target, None)
            save()
        if cmd == "add_admin":
            send(chat_id, "✅ এডমিন যোগ হলো: <code>%d</code>" % target)
        else:
            send(chat_id, "🗑 এডমিন বাদ হলো।" if had else "এই ID এডমিন লিস্টে নেই।")
    elif cmd == "admins":
        with lock:
            lines = ["👑 <code>%d</code>" % a for a in CFG["admins"]]
            lines += ["🛡 <code>%d</code>" % a for a in DB["admins"]]
        send(chat_id, "<b>বট এডমিন</b>\n" + "\n".join(lines))
    elif cmd == "cancel":
        sessions.pop(uid, None)
        send(chat_id, "❌ বাতিল হয়েছে।")
    elif cmd == "reaction":
        parts = arg.rsplit(None, 1)
        emoji = norm_emoji(parts[1]) if len(parts) == 2 else None
        if len(parts) != 2:
            send(chat_id, "ব্যবহার: <code>/reaction hello 🔥</code>")
        elif not emoji:
            send(chat_id, "⚠️ শেষে একটি ইমোজি দিন।")
        else:
            with lock:
                DB["keywords"][parts[0].casefold()] = emoji
                save()
            send(chat_id, "✅ <code>%s</code> → %s" % (esc(parts[0]), emoji))
    elif cmd == "del_reaction":
        with lock:
            found = DB["keywords"].pop(arg.casefold(), None)
            save()
        send(chat_id, "🗑 মুছে ফেলা হয়েছে।" if found else "এমন কোনো নিয়ম নেই।")
    elif cmd == "reactions":
        with lock:
            rules = "\n".join("• %s → %s" % (esc(k), v) for k, v in DB["keywords"].items())
            text = "🎭 <b>র‍্যান্ডম লিস্ট</b>\n%s\n\n🔑 <b>লেখা অনুযায়ী</b>\n%s" % (
                " ".join(DB["emojis"]) or "খালি", rules or "কিছু নেই")
        send(chat_id, text[:4000])
    elif cmd in ("add_reaction", "del_emoji"):
        done, bad = [], []
        with lock:
            for token in arg.split():
                e = norm_emoji(token)
                if not e:
                    bad.append(token)
                    continue
                if cmd == "add_reaction" and e not in DB["emojis"]:
                    DB["emojis"].append(e)
                elif cmd == "del_emoji" and e in DB["emojis"]:
                    DB["emojis"].remove(e)
                done.append(e)
            save()
        text = ""
        if done:
            text += "✅ %s: %s\n" % ("যোগ হয়েছে" if cmd == "add_reaction" else "বাদ হয়েছে", " ".join(done))
        if bad:
            text += "⚠️ ইমোজি নয়: %s" % esc(" ".join(bad))
        send(chat_id, text or "ব্যবহার: <code>/%s 🔥 😎</code> (স্পেস দিয়ে)" % cmd)
    elif cmd in ("reaction_auto_message_allow", "reaction_auto_message_disallow"):
        if private:
            send(chat_id, "এই কমান্ডটি গ্রুপের ভিতরে দিন। চ্যানেলের জন্য /groups")
        else:
            on = cmd.endswith("_allow") and not cmd.endswith("_disallow")
            set_allowed(chat_id, on)
            send(chat_id, "✅ এই গ্রুপে অটো মেসেজ চালু।" if on else "🛑 এই গ্রুপে অটো মেসেজ বন্ধ।")
    elif not private:
        return
    elif cmd == "reaction_auto_message":
        sessions[uid] = {"flow": "auto", "step": "content"}
        if arg:
            res = send(uid, esc(arg))
            if res.get("ok"):
                set_content(uid, uid, res["result"]["message_id"], arg)
        else:
            send(uid, "✍️ যে মেসেজ (লেখা/ছবি/ভিডিও) বারবার দিতে চান সেটা পাঠান।")
    elif cmd == "broadcast":
        sessions[uid] = {"flow": "broadcast", "step": "content"}
        send(uid, "📣 যা ব্রডকাস্ট করবেন (লেখা/ছবি/ভিডিও/ফাইল) পাঠান।")
    elif cmd == "webpass" and uid in CFG["admins"]:
        if len(arg) < 6:
            send(chat_id, "ব্যবহার: <code>/webpass নতুন_পাসওয়ার্ড</code> (কমপক্ষে ৬ অক্ষর)")
        else:
            set_web_password(arg)
            api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])  # hide it
            send(chat_id, "🔑 ওয়েব প্যানেলের পাসওয়ার্ড বদলানো হয়েছে। আপনার মেসেজটি ডিলিট করা হলো।")
    elif cmd == "backup" and uid in CFG["admins"]:
        send(chat_id, "✅ ব্যাকআপ আপনার ইনবক্সে পিন করা আছে।" if backup(True) else "⚠️ ব্যাকআপ হয়নি।")
    elif cmd == "gap":
        if arg.isdecimal() and 1 <= int(arg) <= 180:
            with lock:
                DB["gap"] = int(arg)
                save()
        send(chat_id, "↔️ দুই মেসেজের মাঝে বিরতি: <b>%d মিনিট</b>\nবদলাতে: <code>/gap 15</code>" % DB["gap"])
    elif cmd == "auto_list":
        send(chat_id, *auto_view())
    elif cmd == "groups":
        send(chat_id, *groups_view())
    elif cmd == "stats":
        with lock:
            chats = list(DB["chats"].values())
            ch = sum(c["type"] == "channel" for c in chats)
            send(chat_id, "📊 <b>Stats</b>\n👥 গ্রুপ: %d\n📢 চ্যানেল: %d\n✅ Allow: %d\n⏰ অটো মেসেজ: %d\n"
                          "🔥 রিঅ্যাকশন: %d\n🚫 ব্যর্থ: %d" % (
                              len(chats) - ch, ch, sum(c["allowed"] for c in chats),
                              len(DB["autos"]), stats["ok"], stats["fail"]))
    elif cmd == "promo" and arg.lower() in ("on", "off"):
        with lock:
            DB["promo"] = arg.lower() == "on"
            save()
        send(chat_id, "প্রোমো: <b>%s</b>" % arg.upper())
    elif cmd in ("pause", "resume"):
        with lock:
            DB["paused"] = cmd == "pause"
            save()
        send(chat_id, "⏸ অটো মেসেজ থামানো হলো।" if cmd == "pause" else "▶️ চালু হলো।")
    else:
        send(chat_id, "অজানা কমান্ড। /help")


def set_content(uid, chat_id, msg_id, title):
    s = sessions[uid]
    s["source"] = {"chat": chat_id, "msg": msg_id}
    s["title"] = (title or "media")[:30]
    if s["flow"] == "auto":
        s["step"] = "time"
        send(uid, "⏱ কতক্ষণ পরপর যাবে? বাটন চাপুন, অথবা লিখুন (<code>35</code> বা <code>1.5</code>)",
             time_keyboard())
    else:
        s["step"] = "buttons"
        ask_buttons(uid)


def session_input(uid, msg):
    s = sessions[uid]
    text = msg.get("text", "")
    if s["step"] == "content":
        set_content(uid, msg["chat"]["id"], msg["message_id"], text or msg.get("caption"))
    elif s["step"] == "time":
        sec = parse_interval(text)
        if sec:
            s["every"], s["step"] = sec, "buttons"
            ask_buttons(uid)
        else:
            send(uid, "⚠️ ইংরেজি সংখ্যা দিন, যেমন 20 বা 1.5")
    elif s["step"] == "buttons":
        kb = parse_buttons(text)
        if kb:
            finish_buttons(uid, kb)
        else:
            send(uid, "⚠️ ফরম্যাট ভুল: <code>Name - https://link</code>")
    else:
        send(uid, "উপরের বাটন চাপুন, অথবা /cancel")


def on_callback(q):
    uid, data = q["from"]["id"], q.get("data", "")
    if not is_admin(uid):
        api("answerCallbackQuery", callback_query_id=q["id"], text="⛔ Admin only", show_alert=True)
        return
    api("answerCallbackQuery", callback_query_id=q["id"])
    msg = q.get("message") or {}
    s = sessions.get(uid)
    kind, _, rest = data.partition(":")

    def edit(text, kb):
        api("editMessageText", chat_id=msg["chat"]["id"], message_id=msg["message_id"],
            text=text, parse_mode="HTML", reply_markup={"inline_keyboard": kb or []})

    if kind == "cancel":
        sessions.pop(uid, None)
        send(uid, "❌ বাতিল হয়েছে।")
    elif kind == "t" and s and s["step"] == "time":
        s["every"], s["step"] = parse_interval(rest), "buttons"
        send(uid, "⏱ সিলেক্ট: <b>%s</b>" % human(s["every"]))
        ask_buttons(uid)
    elif kind == "nobtn" and s and s["step"] == "buttons":
        finish_buttons(uid, None)
    elif kind == "save" and s and s["flow"] == "auto" and s["step"] == "confirm":
        sessions.pop(uid)
        add_auto(s["source"], s["title"], s["every"], s["buttons"])
        send(uid, "✅ সেভ হয়েছে। গ্রুপে <code>/reaction_auto_message_allow</code> দিন।\n"
                  "⚠️ ইনবক্সের মূল মেসেজটি ডিলিট করবেন না।")
    elif kind == "bsend" and s and s["flow"] == "broadcast" and s["step"] == "confirm":
        sessions.pop(uid)
        send(uid, "🚀 ব্রডকাস্ট শুরু হয়েছে…")
        threading.Thread(target=do_broadcast, args=(uid, s["source"], s["buttons"]),
                         daemon=True).start()
    elif kind == "p":
        edit(*groups_view(int(rest)))
    elif kind == "g":
        key, page = rest.rsplit(":", 1)
        chat = DB["chats"].get(key)
        if chat:
            set_allowed(key, not chat["allowed"])
        edit(*groups_view(int(page)))
    elif kind in ("del", "view"):
        auto = next((a for a in DB["autos"] if a["id"] == int(rest)), None)
        if auto and kind == "view":
            copy_to(uid, auto["source"], auto["buttons"])
        elif auto:
            with lock:
                DB["autos"].remove(auto)
                save()
            edit(*auto_view())


# ───────────────────────── moderation ─────────────────────────
MOD_RIGHTS = {"ban": "can_restrict_members", "unban": "can_restrict_members",
              "kick": "can_restrict_members", "mute": "can_restrict_members",
              "unmute": "can_restrict_members", "warn": "can_restrict_members",
              "unwarn": "can_restrict_members", "warns": "can_restrict_members",
              "pin": "can_pin_messages", "unpin": "can_pin_messages",
              "del": "can_delete_messages"}
WARN_LIMIT = 3


def member_of(chat_id, user_id):
    return api("getChatMember", chat_id=chat_id, user_id=user_id).get("result", {})


def may_moderate(msg, right):
    chat_id = msg["chat"]["id"]
    if msg.get("sender_chat", {}).get("id") == chat_id:  # anonymous group admin
        return True
    uid = msg.get("from", {}).get("id")
    if is_admin(uid):
        return True
    m = member_of(chat_id, uid)
    return m.get("status") == "creator" or (m.get("status") == "administrator" and bool(m.get(right)))


def moderate(msg, cmd, arg):
    chat_id = msg["chat"]["id"]

    def say(text):
        send(chat_id, text)

    def run(method, done, **params):
        res = api(method, chat_id=chat_id, **params)
        say(done if res.get("ok") else "⚠️ হয়নি: %s\nবটকে প্রয়োজনীয় পারমিশনসহ Admin করুন।"
            % esc(res.get("description")))
        return res.get("ok")

    if msg["chat"]["type"] not in ("group", "supergroup"):
        return say("এই কমান্ডটি গ্রুপের ভিতরে দিন।")
    if not may_moderate(msg, MOD_RIGHTS[cmd]):
        return say("⛔ এই কাজের পারমিশন আপনার নেই।")

    reply = msg.get("reply_to_message")
    if reply and "forum_topic_created" in reply:
        reply = None

    if cmd in ("pin", "del"):
        if not reply:
            return say("একটি মেসেজে রিপ্লাই দিয়ে কমান্ড দিন।")
        if cmd == "pin":
            return run("pinChatMessage", "📌 পিন হয়েছে।", message_id=reply["message_id"])
        if api("deleteMessage", chat_id=chat_id, message_id=reply["message_id"]).get("ok"):
            return api("deleteMessage", chat_id=chat_id, message_id=msg["message_id"])
        return say("⚠️ ডিলিট হয়নি। বটের পারমিশন দেখুন।")
    if cmd == "unpin":
        return run("unpinChatMessage", "📌 আনপিন হয়েছে।",
                   message_id=reply["message_id"] if reply else None)

    parts = arg.split()
    if reply:
        if "sender_chat" in reply:
            return say("চ্যানেল বা anonymous মেসেজে এটা করা যায় না।")
        user = reply["from"]
        target, name = user["id"], user.get("first_name", str(user["id"]))
    elif parts and parts[0].isdigit():
        target = int(parts.pop(0))
        name = str(target)
    else:
        return say("কারো মেসেজে রিপ্লাই দিন, অথবা লিখুন: <code>/%s USER_ID</code>" % cmd)
    who = '<a href="tg://user?id=%d">%s</a>' % (target, esc(name))
    key = "%s:%d" % (chat_id, target)

    if cmd == "warns":
        return say("⚠️ %s: %d/%d" % (who, DB["warns"].get(key, 0), WARN_LIMIT))
    if cmd == "unwarn":
        with lock:
            DB["warns"].pop(key, None)
            save()
        return say("✅ %s এর সব ওয়ার্নিং মুছে ফেলা হলো।" % who)
    if cmd in ("ban", "kick", "mute", "warn"):
        if (target == ME.get("id") or is_admin(target)
                or member_of(chat_id, target).get("status") in ("creator", "administrator")):
            return say("🛡 Admin বা বটের ওপর এটা করা যাবে না।")

    if cmd == "ban":
        run("banChatMember", "🔨 %s ব্যান হলো।" % who, user_id=target)
    elif cmd == "unban":
        run("unbanChatMember", "✅ %s আনব্যান হলো।" % who, user_id=target, only_if_banned=True)
    elif cmd == "kick":  # unban of a current member removes them without banning
        run("unbanChatMember", "👢 %s কিক হলো।" % who, user_id=target)
    elif cmd == "mute":
        sec = None
        if parts:
            sec = parse_interval(parts[0])
            if not sec:
                return say("সময় ভুল। <code>/mute 15</code> বা <code>/mute 1.5</code>")
        run("restrictChatMember", "🔇 %s মিউট হলো (%s)।" % (who, human(sec) if sec else "স্থায়ী"),
            user_id=target, permissions={"can_send_messages": False},
            until_date=int(time.time()) + sec if sec else None)
    elif cmd == "unmute":
        perms = api("getChat", chat_id=chat_id).get("result", {}).get("permissions")
        if not perms:
            return say("⚠️ গ্রুপের পারমিশন পড়া যায়নি, আবার চেষ্টা করুন।")
        run("restrictChatMember", "🔊 %s আনমিউট হলো।" % who, user_id=target,
            permissions=perms, use_independent_chat_permissions=True)
    elif cmd == "warn":
        with lock:
            count = DB["warns"].get(key, 0) + 1
            DB["warns"][key] = count
            save()
        if count < WARN_LIMIT:
            say("⚠️ %s ওয়ার্নিং %d/%d" % (who, count, WARN_LIMIT))
        elif run("banChatMember", "🔨 %s %d টি ওয়ার্নিং পেয়ে ব্যান হলো।" % (who, count),
                 user_id=target):
            with lock:
                DB["warns"].pop(key, None)
                save()


# ───────────────────────── updates ─────────────────────────
def on_update(update):
    if "callback_query" in update:
        return on_callback(update["callback_query"])
    member = update.get("my_chat_member")
    if member:
        if member["new_chat_member"]["status"] in ("left", "kicked"):
            forget_chat(member["chat"]["id"])
        else:
            remember_chat(member["chat"])
        return
    msg = update.get("channel_post") or update.get("message")
    if not msg:
        return
    chat = msg["chat"]
    if "migrate_to_chat_id" in msg:  # group upgraded to supergroup
        with lock:
            old, new = str(chat["id"]), str(msg["migrate_to_chat_id"])
            if old in DB["chats"]:
                DB["chats"][new] = dict(DB["chats"].pop(old), type="supergroup")
                for a in DB["autos"]:
                    if old in a["last"]:
                        a["last"][new] = a["last"].pop(old)
                save()
        return
    if str(msg.get("left_chat_member", {}).get("id")) == str(ME.get("id")):
        return forget_chat(chat["id"])
    remember_chat(chat)

    private = chat["type"] == "private"
    uid = msg.get("from", {}).get("id")
    admin = is_admin(uid) and "channel_post" not in update
    cmd, arg = parse_command(msg.get("text"))

    if private:
        if admin:
            if msg.get("caption", "").startswith("/restore") and uid in CFG["admins"]:
                data = download_data(msg.get("document", {}).get("file_id", ""))
                if data is None:
                    send(uid, "⚠️ সঠিক data.json ফাইল পাঠান।")
                else:
                    apply_data(data)
                    backup(True)
                    send(uid, "✅ ডেটা ফিরিয়ে আনা হলো। গ্রুপ/চ্যানেল: %d" % len(DB["chats"]))
            elif cmd:
                admin_command(chat["id"], uid, cmd, arg, msg)
            elif uid in sessions:
                session_input(uid, msg)
            else:
                send(chat["id"], "💎 কমান্ড দেখতে /help")
        elif cmd == "start":
            send(chat["id"], PROMO_TEXT, promo_keyboard())
        return

    if cmd in ("broadcast_all_off", "broadcast_all_on"):
        if "channel_post" in update or may_moderate(msg, "can_restrict_members"):
            off = cmd.endswith("_off")
            with lock:
                DB["chats"][str(chat["id"])]["muted"] = off
                save()
            send(chat["id"], "🔕 এখানে বটের অটো মেসেজ, প্রোমো ও ব্রডকাস্ট বন্ধ।\nচালু করতে /broadcast_all_on"
                 if off else "🔔 আবার চালু হলো।")
        else:
            send(chat["id"], "⛔ শুধু গ্রুপ Admin এটা করতে পারবে।")
    elif cmd in MOD_RIGHTS and "channel_post" not in update:
        moderate(msg, cmd, arg)
    elif cmd and admin:
        admin_command(chat["id"], uid, cmd, arg, msg)
    emoji = pick_emoji(msg.get("text") or msg.get("caption"))
    if emoji:
        try:
            react_queue.put_nowait((chat["id"], msg["message_id"], emoji))
        except queue.Full:
            stats["fail"] += 1


def poller():
    offset = None
    while not stop.is_set():
        res = api("getUpdates", _timeout=40, offset=offset, timeout=30,
                  allowed_updates=["message", "channel_post", "callback_query", "my_chat_member"])
        stats["online"] = bool(res.get("ok"))
        if not res.get("ok"):
            log.warning("getUpdates: %s", res.get("description"))
            stop.wait(5)
            continue
        for update in res["result"]:
            offset = update["update_id"] + 1
            try:
                on_update(update)
            except Exception:
                log.exception("update failed")


# ───────────────────────── Render: backup & web ─────────────────────────
# Render Free wipes local files, so data.json is kept as a pinned file in the owner's inbox.
BACKUP_NAME = "reaction_bot_backup.json"
backup_state = {"hash": None, "msg": None}
backup_lock = threading.Lock()


def data_hash():
    with lock:
        text = json.dumps(DB, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def upload_file(method, field, fields, filename, mime, content, timeout=30):
    boundary = "----bot%d" % random.randrange(10 ** 12)
    filename = re.sub(r"[^\w.\- ]", "_", filename)[:80] or "file"
    body = b""
    for k, v in fields.items():
        body += ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
                 % (boundary, k, v)).encode()
    body += ('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\n'
             'Content-Type: %s\r\n\r\n' % (boundary, field, filename, mime)).encode()
    body += content + ("\r\n--%s--\r\n" % boundary).encode()
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/%s" % (CFG["token"], method), body,
        {"Content-Type": "multipart/form-data; boundary=" + boundary})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except ValueError:
            return {"ok": False, "description": "HTTP %d" % e.code}
    except Exception as e:
        return {"ok": False, "description": type(e).__name__}


def upload(method, field, fields, content):
    return upload_file(method, field, fields, BACKUP_NAME, "application/json", content)


def backup(force=False):
    with backup_lock:
        digest = data_hash()
        if not force and digest == backup_state["hash"]:
            return True
        with lock:
            content = json.dumps(DB, ensure_ascii=False).encode()
        owner = CFG["admins"][0]
        res = {"ok": False}
        if backup_state["msg"]:
            media = json.dumps({"type": "document", "media": "attach://file"})
            res = upload("editMessageMedia", "file", {
                "chat_id": owner, "message_id": backup_state["msg"], "media": media}, content)
        if not res.get("ok"):
            res = upload("sendDocument", "document",
                         {"chat_id": owner, "disable_notification": "true"}, content)
            if res.get("ok"):
                backup_state["msg"] = res["result"]["message_id"]
                api("pinChatMessage", chat_id=owner, message_id=backup_state["msg"],
                    disable_notification=True)
        if res.get("ok"):
            backup_state["hash"] = digest
        else:
            log.warning("backup: %s", res.get("description"))
        return bool(res.get("ok"))


def download_data(file_id):
    info = api("getFile", file_id=file_id)
    if not info.get("ok"):
        return None
    url = "https://api.telegram.org/file/bot%s/%s" % (CFG["token"], info["result"]["file_path"])
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            data = json.load(r)
    except Exception:
        return None
    if isinstance(data, dict) and isinstance(data.get("chats"), dict):
        return data
    return None


def apply_data(data):
    with lock:
        write_json(DATA_FILE, data)
        load_db()
        save()


def restore():
    res = api("getChat", chat_id=CFG["admins"][0])
    if not res.get("ok"):
        if res.get("error_code") == 400:  # owner has not pressed Start yet
            return
        sys.exit("backup check failed, retrying")  # never overwrite a backup we cannot read
    pinned = res["result"].get("pinned_message", {})
    doc = pinned.get("document", {})
    if doc.get("file_name") != BACKUP_NAME:
        return
    data = download_data(doc["file_id"])
    if data is None:
        sys.exit("backup download failed, retrying")
    apply_data(data)
    backup_state.update(msg=pinned["message_id"], hash=data_hash())


def backup_worker():
    while not stop.wait(30):
        try:
            backup()
        except Exception:
            log.exception("backup")


# ───────────────────────── web panel (MEDUSA) ─────────────────────────
WEB_COOKIE = "medusa_sid"
SESSION_TTL = 12 * 3600
MAX_BODY = 24 * 1024 * 1024
MAX_FILE = 15 * 1024 * 1024
web_sessions = {}  # token -> expiry
login_fails = {}  # key (ip or "*") -> (count, locked_until)


class WebError(Exception):
    pass


def web_password_ref():
    return os.environ.get("WEB_PASSWORD") or CFG.get("web_password") or DEFAULT_WEB_PASSWORD


def password_is_default():
    return not DB.get("web_pw") and web_password_ref() == DEFAULT_WEB_PASSWORD


def _pbkdf(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 60000).hex()


def set_web_password(pw, keep=None):
    salt = os.urandom(16)
    with lock:
        DB["web_pw"] = {"salt": salt.hex(), "hash": _pbkdf(pw, salt)}
        save()
    for token in list(web_sessions):  # everyone else must log in again
        if token != keep:
            web_sessions.pop(token, None)


def check_password(pw):
    with lock:
        rec = DB.get("web_pw")
    if rec:
        return hmac.compare_digest(_pbkdf(pw, bytes.fromhex(rec["salt"])), rec["hash"])
    return hmac.compare_digest(hashlib.sha256(pw.encode()).digest(),
                               hashlib.sha256(web_password_ref().encode()).digest())


def login_locked(ip):
    now = time.time()
    return max(login_fails.get(k, (0, 0))[1] - now for k in (ip, "*"))


def login_failed(ip):
    now = time.time()
    if len(login_fails) > 2000:
        login_fails.clear()
    for key, limit in ((ip, 5), ("*", 40)):
        count, until = login_fails.get(key, (0, 0))
        if until and until < now:
            count = 0
        count += 1
        login_fails[key] = (count, now + 300 if count >= limit else 0)


def new_session():
    now = time.time()
    for token, exp in list(web_sessions.items()):
        if exp < now:
            web_sessions.pop(token, None)
    token = secrets.token_urlsafe(32)
    web_sessions[token] = now + SESSION_TTL
    return token


def session_ok(token):
    exp = web_sessions.get(token or "")
    if exp and exp > time.time():
        return True
    web_sessions.pop(token or "", None)
    return False


def web_state(after=0):
    with lock:
        chats = [{"id": k, "title": c["title"], "type": c["type"], "allowed": bool(c["allowed"]),
                  "muted": bool(c.get("muted")), "last_sent": int(c.get("last_sent", 0))}
                 for k, c in DB["chats"].items()]
        autos = [{"id": a["id"], "title": a["title"], "every": a["every"], "human": human(a["every"]),
                  "buttons": sum(len(r) for r in (a["buttons"] or [])),
                  "targets": sum(1 for c in DB["chats"].values() if c["allowed"])} for a in DB["autos"]]
        state = {
            "me": {"username": ME.get("username", ""), "id": ME.get("id"),
                   "name": ME.get("first_name", "")},
            "online": bool(stats["online"]), "paused": bool(DB["paused"]), "promo": bool(DB["promo"]),
            "gap": DB["gap"], "ok": stats["ok"], "fail": stats["fail"], "queue": react_queue.qsize(),
            "pending_delete": len(DB["sent"]), "uptime": int(time.time() - START_TIME),
            "now": int(time.time()), "chats": chats, "autos": autos,
            "emojis": list(DB["emojis"]), "keywords": dict(DB["keywords"]),
            "owners": list(CFG["admins"]), "admins": list(DB["admins"]),
            "warns": len(DB["warns"]), "default_pw": password_is_default(),
            "bcast": dict(bcast), "panel": PANEL["url"],
        }
    state["log"] = [list(x) for x in LOG_RING if x[0] > after]
    state["log_seq"] = log_seq[0]
    return state


def parse_kb(text):
    text = (text or "").strip()
    if not text:
        return None
    kb = parse_buttons(text)
    if not kb:
        raise WebError("বাটনের ফরম্যাট ভুল:  Name - https://link   (পাশাপাশি: A - https://a && B - https://b)")
    return kb


def make_source(d):
    """Post the message into the owner's inbox; the bot copies it from there later."""
    owner = CFG["admins"][0]
    text = str(d.get("text") or "").strip()
    html = bool(d.get("html"))
    f = d.get("file")
    if isinstance(f, dict) and f.get("b64"):
        try:
            raw = base64.b64decode(f["b64"])
        except Exception:
            raise WebError("ফাইল পড়া যায়নি")
        if len(raw) > MAX_FILE:
            raise WebError("ফাইল ১৫ MB-এর বেশি")
        mime = str(f.get("mime") or "")
        name = str(f.get("name") or "file")
        if mime.startswith("image/") and mime != "image/gif" and len(raw) <= 10 * 1024 * 1024:
            method, field = "sendPhoto", "photo"
        elif mime.startswith("video/"):
            method, field = "sendVideo", "video"
        elif mime == "image/gif":
            method, field = "sendAnimation", "animation"
        else:
            method, field = "sendDocument", "document"
        fields = {"chat_id": owner}
        if text:
            fields["caption"] = text[:1024]
            if html:
                fields["parse_mode"] = "HTML"
        res = upload_file(method, field, fields, name, mime or "application/octet-stream", raw, 120)
        title = text or name
    elif text:
        res = api("sendMessage", chat_id=owner, text=text, parse_mode="HTML" if html else None)
        title = text
    else:
        raise WebError("মেসেজ লিখুন বা ফাইল দিন")
    if not res.get("ok"):
        raise WebError("Telegram: %s%s" % (res.get("description"),
                                          " — আগে বটের ইনবক্সে /start দিন" if res.get("error_code") == 400 else ""))
    return {"chat": owner, "msg": res["result"]["message_id"]}, re.sub(r"<[^>]+>", "", title)[:30] or "media"


def chat_key(d):
    key = str(d.get("id", ""))
    with lock:
        if key not in DB["chats"]:
            raise WebError("গ্রুপ পাওয়া যায়নি")
    return key


# ---- actions: each takes the request dict and returns a dict for the browser
def a_settings(d):
    with lock:
        if "paused" in d:
            DB["paused"] = bool(d["paused"])
        if "promo" in d:
            DB["promo"] = bool(d["promo"])
        if "gap" in d:
            try:
                gap = int(d["gap"])
            except (TypeError, ValueError):
                raise WebError("গ্যাপ সংখ্যা দিন")
            if not 1 <= gap <= 180:
                raise WebError("গ্যাপ ১–১৮০ মিনিট")
            DB["gap"] = gap
        save()
    return {"msg": "SETTINGS UPDATED"}


def a_chat(d):
    key = chat_key(d)
    if "allowed" in d:
        set_allowed(key, bool(d["allowed"]))
    if "muted" in d:
        with lock:
            DB["chats"][key]["muted"] = bool(d["muted"])
            save()
    return {"msg": "OK"}


def a_chat_all(d):
    value = bool(d.get("allowed"))
    with lock:
        keys = list(DB["chats"])
    for key in keys:
        set_allowed(key, value)
    return {"msg": "%d CHATS %s" % (len(keys), "ALLOWED" if value else "BLOCKED")}


def a_chat_forget(d):
    forget_chat(chat_key(d))
    return {"msg": "REMOVED FROM LIST"}


def a_chat_leave(d):
    key = chat_key(d)
    res = api("leaveChat", chat_id=int(key))
    if not res.get("ok") and not gone(res):
        raise WebError("Telegram: %s" % res.get("description"))
    forget_chat(key)
    return {"msg": "LEFT CHAT"}


def a_chat_send(d):
    key = chat_key(d)
    text = str(d.get("text") or "").strip()
    if not text:
        raise WebError("মেসেজ লিখুন")
    res = api("sendMessage", chat_id=int(key), text=text, parse_mode="HTML" if d.get("html") else None)
    if not res.get("ok"):
        raise WebError("Telegram: %s" % res.get("description"))
    track(key, res)
    return {"msg": "MESSAGE SENT"}


def a_emoji(d):
    done = []
    with lock:
        for token in str(d.get("emojis", "")).split():
            e = norm_emoji(token)
            if not e:
                continue
            if d.get("remove"):
                if e in DB["emojis"]:
                    DB["emojis"].remove(e)
                    done.append(e)
            elif e not in DB["emojis"]:
                DB["emojis"].append(e)
                done.append(e)
        save()
    if not done:
        raise WebError("কোনো বৈধ ইমোজি পাওয়া যায়নি")
    return {"msg": "%s %s" % ("REMOVED" if d.get("remove") else "ADDED", " ".join(done))}


def a_keyword(d):
    word = str(d.get("word", "")).strip().casefold()
    if not word:
        raise WebError("শব্দ লিখুন")
    with lock:
        if d.get("remove"):
            DB["keywords"].pop(word, None)
        else:
            e = norm_emoji(str(d.get("emoji", "")))
            if not e:
                raise WebError("একটি ইমোজি দিন")
            DB["keywords"][word] = e
        save()
    return {"msg": "RULE SAVED" if not d.get("remove") else "RULE DELETED"}


def a_auto_add(d):
    every = parse_interval(str(d.get("every", "")))
    if not every:
        raise WebError("সময় ভুল (যেমন 20 বা 1.5)")
    kb = parse_kb(d.get("buttons"))
    source, title = make_source(d)
    add_auto(source, title, every, kb)
    return {"msg": "AUTO MESSAGE SAVED — গ্রুপে Allow করুন"}


def find_auto(d):
    try:
        aid = int(d.get("id"))
    except (TypeError, ValueError):
        raise WebError("ভুল ID")
    with lock:
        auto = next((a for a in DB["autos"] if a["id"] == aid), None)
    if not auto:
        raise WebError("অটো মেসেজ পাওয়া যায়নি")
    return auto


def a_auto_del(d):
    auto = find_auto(d)
    with lock:
        DB["autos"].remove(auto)
        save()
    return {"msg": "DELETED"}


def a_auto_every(d):
    auto = find_auto(d)
    every = parse_interval(str(d.get("every", "")))
    if not every:
        raise WebError("সময় ভুল (যেমন 20 বা 1.5)")
    with lock:
        auto["every"] = every
        save()
    return {"msg": "INTERVAL = %s" % human(every)}


def a_auto_preview(d):
    auto = find_auto(d)
    res = copy_to(CFG["admins"][0], auto["source"], auto["buttons"])
    if not res.get("ok"):
        raise WebError("Telegram: %s" % res.get("description"))
    return {"msg": "PREVIEW → আপনার Telegram ইনবক্সে"}


def a_broadcast(d):
    if bcast["running"]:
        raise WebError("আগের ব্রডকাস্ট চলছে")
    kb = parse_kb(d.get("buttons"))
    source, _ = make_source(d)
    with lock:
        total = sum(not c.get("muted") for c in DB["chats"].values())
    threading.Thread(target=do_broadcast, args=(CFG["admins"][0], source, kb), daemon=True).start()
    return {"msg": "BROADCAST → %d TARGETS" % total}


def a_mod(d):
    try:
        chat_id = int(d.get("chat"))
    except (TypeError, ValueError):
        raise WebError("গ্রুপ বাছাই করুন")
    act = str(d.get("action", ""))
    if act not in MOD_RIGHTS:
        raise WebError("অজানা অ্যাকশন")

    def run(method, text, **params):
        res = api(method, chat_id=chat_id, **params)
        if not res.get("ok"):
            raise WebError("Telegram: %s" % res.get("description"))
        return {"msg": text}

    mid = str(d.get("msg") or "").strip()
    mid = int(mid) if mid.isdigit() else None
    if act in ("pin", "del") and not mid:
        raise WebError("মেসেজ ID দিন")
    if act == "pin":
        return run("pinChatMessage", "PINNED", message_id=mid)
    if act == "unpin":
        return run("unpinChatMessage", "UNPINNED", message_id=mid)
    if act == "del":
        return run("deleteMessage", "DELETED", message_id=mid)
    user = str(d.get("user") or "").strip()
    if not user.isdigit():
        raise WebError("USER ID দিন (শুধু সংখ্যা)")
    target = int(user)
    if target == ME.get("id"):
        raise WebError("বটের ওপর এটা করা যায় না")
    key = "%s:%d" % (chat_id, target)
    if act == "warns":
        return {"msg": "WARNS %d/%d" % (DB["warns"].get(key, 0), WARN_LIMIT)}
    if act == "unwarn":
        with lock:
            DB["warns"].pop(key, None)
            save()
        return {"msg": "WARNS CLEARED"}
    if act == "ban":
        return run("banChatMember", "BANNED", user_id=target)
    if act == "unban":
        return run("unbanChatMember", "UNBANNED", user_id=target, only_if_banned=True)
    if act == "kick":
        return run("unbanChatMember", "KICKED", user_id=target)
    if act == "mute":
        raw = str(d.get("minutes") or "").strip()
        sec = parse_interval(raw) if raw else None
        if raw and not sec:
            raise WebError("সময় ভুল (15 বা 1.5)")
        return run("restrictChatMember", "MUTED %s" % (human(sec) if sec else "PERMANENT"),
                   user_id=target, permissions={"can_send_messages": False},
                   until_date=int(time.time()) + sec if sec else None)
    if act == "unmute":
        perms = api("getChat", chat_id=chat_id).get("result", {}).get("permissions")
        if not perms:
            raise WebError("গ্রুপের পারমিশন পড়া যায়নি")
        return run("restrictChatMember", "UNMUTED", user_id=target, permissions=perms,
                   use_independent_chat_permissions=True)
    if act == "warn":
        with lock:
            count = DB["warns"].get(key, 0) + 1
            DB["warns"][key] = count
            save()
        if count >= WARN_LIMIT:
            out = run("banChatMember", "WARN %d/%d → BANNED" % (count, WARN_LIMIT), user_id=target)
            with lock:
                DB["warns"].pop(key, None)
                save()
            return out
        return {"msg": "WARN %d/%d" % (count, WARN_LIMIT)}
    raise WebError("অজানা অ্যাকশন")


def a_admin(d):
    user = str(d.get("id", "")).strip()
    if not user.isdigit():
        raise WebError("USER ID দিন (শুধু সংখ্যা)")
    target = int(user)
    if target in CFG["admins"]:
        raise WebError("ইনি বটের মালিক")
    with lock:
        if d.get("remove"):
            if target in DB["admins"]:
                DB["admins"].remove(target)
                sessions.pop(target, None)
        elif target not in DB["admins"]:
            DB["admins"].append(target)
        save()
    return {"msg": "ADMIN %s" % ("REMOVED" if d.get("remove") else "ADDED")}


def a_backup(d):
    if not backup(True):
        raise WebError("ব্যাকআপ হয়নি — আগে বটের ইনবক্সে /start দিন")
    return {"msg": "BACKUP PINNED IN TELEGRAM INBOX"}


def a_restore(d):
    data = d.get("data")
    if not (isinstance(data, dict) and isinstance(data.get("chats"), dict)):
        raise WebError("সঠিক data.json দিন")
    apply_data(data)
    backup(True)
    return {"msg": "RESTORED — %d CHATS" % len(DB["chats"])}


def a_purge(d):
    threading.Thread(target=cleanup, kwargs={"now": time.time() + DELETE_AFTER, "limit": 5000},
                     daemon=True).start()
    return {"msg": "DELETING TRACKED BOT MESSAGES…"}


def a_password(d, token=None):
    if not check_password(str(d.get("old", ""))):
        raise WebError("পুরনো পাসওয়ার্ড ভুল")
    new = str(d.get("new", ""))
    if len(new) < 6:
        raise WebError("নতুন পাসওয়ার্ড কমপক্ষে ৬ অক্ষর")
    set_web_password(new, keep=token)
    return {"msg": "PASSWORD CHANGED"}


def a_console(d):
    line = str(d.get("line", "")).strip()
    if not line:
        raise WebError("কমান্ড লিখুন")
    if not line.startswith("/"):
        line = "/" + line
    cmd, arg = parse_command(line)
    if not cmd:
        raise WebError("কমান্ড বোঝা যায়নি")
    owner = CFG["admins"][0]
    if cmd in ("reaction_auto_message", "broadcast"):
        return {"out": "ℹ AUTO / BROADCAST ট্যাব ব্যবহার করুন — সেখানে ফর্ম আছে।"}
    if cmd in ("webpass", "restore"):
        return {"out": "ℹ এটা এখানে চলে না। SYSTEM ট্যাব ব্যবহার করুন।"}
    if cmd in MOD_RIGHTS:  # /ban CHAT_ID USER_ID, /pin CHAT_ID MSG_ID ...
        p = arg.split()
        if len(p) < 2 and not (cmd == "unpin" and p):
            return {"out": "ব্যবহার: /%s CHAT_ID %s" % (
                cmd, "MESSAGE_ID" if cmd in ("pin", "unpin", "del") else "USER_ID [মিনিট]")}
        req = {"chat": p[0], "action": cmd}
        if cmd in ("pin", "unpin", "del"):
            req["msg"] = p[1] if len(p) > 1 else ""
        else:
            req["user"], req["minutes"] = p[1], " ".join(p[2:])
        return {"out": a_mod(req)["msg"]}
    msg = {"chat": {"id": owner, "type": "private"}, "from": {"id": owner}, "message_id": 0}
    tl.cap = []
    try:
        admin_command(owner, owner, cmd, arg, msg)
        out = list(tl.cap)
    finally:
        tl.cap = None
    text = "\n\n".join(out)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    return {"out": text or "(no output)"}


ACTIONS = {
    "settings": a_settings, "chat": a_chat, "chat_all": a_chat_all, "chat_forget": a_chat_forget,
    "chat_leave": a_chat_leave, "chat_send": a_chat_send, "emoji": a_emoji, "keyword": a_keyword,
    "auto_add": a_auto_add, "auto_del": a_auto_del, "auto_every": a_auto_every,
    "auto_preview": a_auto_preview, "broadcast": a_broadcast, "mod": a_mod, "admin": a_admin,
    "backup": a_backup, "restore": a_restore, "purge": a_purge, "console": a_console,
}

CSP = ("default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")


class Web(BaseHTTPRequestHandler):
    server_version = "medusa"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def ip(self):
        fwd = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        return fwd or self.client_address[0]

    def token(self):
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == WEB_COOKIE:
                return v
        return ""

    def reply(self, code, body, ctype="application/json; charset=utf-8", headers=None):
        if not isinstance(body, bytes):
            body = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_HEAD(self):
        self.reply(200, b"", "text/plain")

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/health":
            return self.reply(200, "REACTION BOT is running", "text/plain; charset=utf-8")
        authed = session_ok(self.token())
        if path in ("/", "/index.html"):
            page = APP_HTML if authed else LOGIN_HTML
            return self.reply(200, page.replace("%%BOT%%", esc(ME.get("username", ""))),
                              "text/html; charset=utf-8")
        if not authed:
            return self.reply(401, {"ok": False, "error": "auth"})
        if path == "/api/state":
            m = re.search(r"after=(\d+)", query)
            return self.reply(200, web_state(int(m.group(1)) if m else 0))
        if path == "/api/export":
            with lock:
                data = json.dumps(DB, ensure_ascii=False, indent=2)
            return self.reply(200, data, "application/json; charset=utf-8", {
                "Content-Disposition": 'attachment; filename="reaction_bot_data.json"'})
        self.reply(404, {"ok": False, "error": "not found"})

    def body(self):
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = -1
        if not 0 <= size <= MAX_BODY:
            raise WebError("request too large")
        try:
            data = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            raise WebError("bad json")
        if not isinstance(data, dict):
            raise WebError("bad json")
        return data

    def do_POST(self):
        try:
            data = self.body()
            if self.path == "/api/login":
                return self.login(data)
            token = self.token()
            if not session_ok(token):
                return self.reply(401, {"ok": False, "error": "auth"})
            if self.headers.get("X-Req") != "1":  # simple CSRF guard
                return self.reply(403, {"ok": False, "error": "forbidden"})
            if self.path == "/api/logout":
                web_sessions.pop(token, None)
                return self.reply(200, {"ok": True}, headers={
                    "Set-Cookie": "%s=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict" % WEB_COOKIE})
            name = self.path[len("/api/do/"):] if self.path.startswith("/api/do/") else ""
            if name == "password":
                result = a_password(data, token)
            elif name in ACTIONS:
                result = ACTIONS[name](data)
            else:
                return self.reply(404, {"ok": False, "error": "unknown action"})
            if name not in ("console",):
                log.info("web: %s", name)
            self.reply(200, dict(result, ok=True))
        except WebError as e:
            self.reply(400, {"ok": False, "error": str(e)})
        except Exception:
            log.exception("web request")
            self.reply(500, {"ok": False, "error": "server error"})

    def login(self, data):
        ip = self.ip()
        wait = login_locked(ip)
        if wait > 0:
            return self.reply(429, {"ok": False, "error": "locked", "retry": int(wait) + 1})
        if check_password(str(data.get("password", ""))):
            login_fails.pop(ip, None)
            token = new_session()
            log.info("web: login from %s", ip)
            cookie = "%s=%s; Max-Age=%d; Path=/; HttpOnly; SameSite=Strict" % (
                WEB_COOKIE, token, SESSION_TTL)
            if self.headers.get("X-Forwarded-Proto") == "https":
                cookie += "; Secure"
            return self.reply(200, {"ok": True}, headers={"Set-Cookie": cookie})
        login_failed(ip)
        log.warning("web: failed login from %s", ip)
        time.sleep(0.8)
        wait = login_locked(ip)
        self.reply(401, {"ok": False, "error": "denied", "retry": int(wait) + 1 if wait > 0 else 0})


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def self_ping(url):
    while not stop.wait(600):
        try:
            urllib.request.urlopen(url.rstrip("/") + "/health", timeout=30).close()
        except Exception as e:
            log.warning("ping: %s", type(e).__name__)


def start_web():
    port = int(os.environ.get("PORT") or os.environ.get("WEB_PORT") or CFG.get("web_port") or 8080)
    try:
        server = ThreadingHTTPServer(("0.0.0.0", port), Web)
    except OSError as e:
        log.warning("web panel not started: %s", e)
        return False
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = os.environ.get("RENDER_EXTERNAL_URL")
    PANEL["url"] = url or "http://%s:%d" % (lan_ip(), port)
    if url:
        threading.Thread(target=self_ping, args=(url,), daemon=True).start()
    if password_is_default():
        log.warning("web panel uses the DEFAULT password 'medusa' — change it (WEB_PASSWORD or SYSTEM tab)")
    return True


def run_server():
    if not start_web():
        sys.exit("web server could not start")
    signal.signal(signal.SIGTERM, lambda *a: stop.set())
    threading.Thread(target=backup_worker, daemon=True).start()
    print("REACTION BOT is running | chats: %d" % len(DB["chats"]), flush=True)
    while not stop.wait(1):
        pass
    backup()


# ───────────────────────── terminal UI ─────────────────────────
FONT = {
    "R": ["██▄", "█ █", "██▀", "█▀▄", "█ █"], "E": ["███", "█  ", "██ ", "█  ", "███"],
    "A": ["▄█▄", "█ █", "███", "█ █", "█ █"], "C": ["███", "█  ", "█  ", "█  ", "███"],
    "T": ["███", " █ ", " █ ", " █ ", " █ "], "I": ["███", " █ ", " █ ", " █ ", "███"],
    "O": ["███", "█ █", "█ █", "█ █", "███"], "N": ["█▄ █", "██ █", "█▀██", "█ ██", "█  █"],
    "B": ["██▄", "█ █", "██▄", "█ █", "██▀"], "0": ["███", "█ █", "█ █", "█ █", "███"],
    "1": ["▄█ ", " █ ", " █ ", " █ ", "███"], "2": ["███", "  █", "███", "█  ", "███"],
    "3": ["███", "  █", "███", "  █", "███"], "4": ["█ █", "█ █", "███", "  █", "  █"],
    "5": ["███", "█  ", "███", "  █", "███"], "6": ["███", "█  ", "███", "█ █", "███"],
    "7": ["███", "  █", "  █", "  █", "  █"], "8": ["███", "█ █", "███", "█ █", "███"],
    "9": ["███", "█ █", "███", "  █", "███"], ":": [" ", "▀", " ", "▄", " "],
}
SHADES = [231, 195, 123, 87, 51]


def big(word, width):
    out = []
    for row in range(5):
        line = " ".join(FONT[c][row] for c in word)
        out.append("\033[38;5;%dm%s%s" % (SHADES[row], " " * max(0, (width - len(line)) // 2), line))
    return out


def screen(width, height):
    with lock:
        chats = list(DB["chats"].values())
    ch = sum(c["type"] == "channel" for c in chats)
    cyan, reset = "\033[38;5;87m", "\033[0m"

    def mid(text):
        return cyan + text.center(width).rstrip()

    lines = [mid("⚚ ─── ✦ ─── ⚚")]
    lines += big("REACTION", width) + [""] + big("BOT", width)
    lines += [mid("⚚ R E A C T I O N   B O T ⚚"), "─" * width]
    lines += big(datetime.now().strftime("%H:%M:%S"), width) + [""]
    lines += [mid("👥 GROUPS : %d" % (len(chats) - ch)), mid("📢 CHANNELS : %d" % ch)]
    if PANEL["url"]:
        lines += ["", mid("🌐 PANEL: %s" % PANEL["url"]), mid("🔑 password: medusa" if password_is_default() else "🔑 password set")]
    lines = lines[:max(1, height - 2)]
    lines += [""] * max(0, height - 1 - len(lines))
    bar = " %s ON:%d | ✅%d | 🚫%d" % ("🟢" if stats["online"] else "🔴",
                                      len(chats), stats["ok"], stats["fail"])
    body = "".join(l + reset + "\033[K\n" for l in lines)
    return "\033[H" + body + "\033[48;5;17m\033[97m" + bar[:width - 2] + "\033[K" + reset


def ui():
    last_size = None
    while not stop.is_set():
        size = shutil.get_terminal_size((48, 30))
        if size != last_size:
            sys.stdout.write("\033[2J")
            last_size = size
        try:
            sys.stdout.write(screen(size.columns, size.lines))
            sys.stdout.flush()
        except Exception:
            log.exception("screen")
        stop.wait(1)


# ───────────────────────── web UI (HTML) ─────────────────────────
LOGIN_HTML = r'''<!doctype html>
<html lang="bn">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex,nofollow">
<meta name="theme-color" content="#000604">
<title>MEDUSA // ACCESS</title>
<style>
:root{--g:#00ff9c;--c:#00f0ff;--r:#ff2e63;--bg:#000604;--mono:ui-monospace,"SFMono-Regular","Cascadia Mono","Courier New",monospace}
*{box-sizing:border-box;margin:0;padding:0}
html,body{height:100%;background:var(--bg);color:var(--g);font-family:var(--mono);overflow:hidden}
body{display:flex;align-items:center;justify-content:center;min-height:100vh;min-height:100dvh;padding:16px}
canvas#rain{position:fixed;inset:0;width:100%;height:100%;z-index:0}
.scan{position:fixed;inset:0;z-index:5;pointer-events:none;background:repeating-linear-gradient(0deg,rgba(0,0,0,.28) 0 1px,transparent 1px 3px)}
.roll{position:fixed;left:0;right:0;height:140px;z-index:5;pointer-events:none;background:linear-gradient(180deg,transparent,rgba(0,255,156,.10),transparent);animation:roll 2.2s linear infinite}
@keyframes roll{from{top:-150px}to{top:100%}}
.vig{position:fixed;inset:0;z-index:5;pointer-events:none;background:radial-gradient(ellipse at center,transparent 45%,rgba(0,0,0,.85) 100%);animation:flick .13s steps(2) infinite}
@keyframes flick{0%{opacity:.92}50%{opacity:1}100%{opacity:.95}}
.rings{position:fixed;inset:0;z-index:1;display:flex;align-items:center;justify-content:center;pointer-events:none;opacity:.55}
.rings svg{position:absolute;width:min(130vmin,1100px);height:min(130vmin,1100px)}
.r1{animation:spin 7s linear infinite}.r2{animation:spin 11s linear infinite reverse}.r3{animation:spin 4.5s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.side{position:fixed;top:0;bottom:0;width:150px;z-index:2;font-size:10px;line-height:1.35;color:rgba(0,255,156,.5);overflow:hidden;white-space:pre;pointer-events:none}
.side.l{left:8px}.side.r{right:8px;text-align:right;color:rgba(0,240,255,.45)}
.hud{position:fixed;top:10px;left:0;right:0;z-index:6;display:flex;justify-content:space-between;padding:0 14px;font-size:11px;letter-spacing:1px;color:rgba(0,255,156,.8);pointer-events:none;text-shadow:0 0 6px var(--g)}
.hud b{color:var(--c)}
.ticker{position:fixed;bottom:0;left:0;right:0;z-index:6;height:24px;border-top:1px solid rgba(0,255,156,.35);background:rgba(0,10,6,.8);overflow:hidden;font-size:11px;line-height:24px;white-space:nowrap}
.ticker div{display:inline-block;padding-left:100%;animation:tick 14s linear infinite;color:var(--g)}
@keyframes tick{to{transform:translateX(-100%)}}
.ticker i{font-style:normal;color:var(--r)}
.box{position:relative;z-index:10;width:min(460px,100%);padding:26px 22px 22px;background:rgba(0,12,8,.82);border:1px solid rgba(0,255,156,.55);box-shadow:0 0 28px rgba(0,255,156,.35),inset 0 0 40px rgba(0,255,156,.07);backdrop-filter:blur(3px);animation:boxin .7s cubic-bezier(.2,.9,.2,1) both,glow 1.2s ease-in-out infinite alternate}
@keyframes boxin{from{opacity:0;transform:scale(.86) skewX(8deg);filter:blur(6px)}to{opacity:1;transform:none;filter:none}}
@keyframes glow{from{box-shadow:0 0 18px rgba(0,255,156,.25),inset 0 0 30px rgba(0,255,156,.05)}to{box-shadow:0 0 42px rgba(0,255,156,.6),inset 0 0 50px rgba(0,255,156,.1)}}
.box:before,.box:after,.box i.c1,.box i.c2{content:"";position:absolute;width:16px;height:16px;border:2px solid var(--c)}
.box:before{top:-4px;left:-4px;border-right:0;border-bottom:0}.box:after{bottom:-4px;right:-4px;border-left:0;border-top:0}
.box i.c1{top:-4px;right:-4px;border-left:0;border-bottom:0}.box i.c2{bottom:-4px;left:-4px;border-right:0;border-top:0}
.box.bad{animation:shake .45s linear,redglow .9s ease-out;border-color:var(--r)}
@keyframes shake{0%,100%{transform:translateX(0)}10%{transform:translateX(-16px) skewX(6deg)}25%{transform:translateX(15px)}40%{transform:translateX(-12px) skewX(-6deg)}55%{transform:translateX(10px)}70%{transform:translateX(-6px)}85%{transform:translateX(4px)}}
@keyframes redglow{0%{box-shadow:0 0 90px var(--r),inset 0 0 80px rgba(255,46,99,.5)}100%{box-shadow:0 0 28px rgba(255,46,99,.5)}}
.logo{width:150px;height:150px;margin:0 auto 4px;display:block;filter:drop-shadow(0 0 10px var(--g))}
.snake{transform-origin:100px 100px;animation:wig .5s ease-in-out infinite alternate}
@keyframes wig{from{transform:rotate(var(--a)) scaleY(.88)}to{transform:rotate(calc(var(--a) + 14deg)) scaleY(1.1)}}
.halo{transform-origin:100px 100px;animation:spin 3s linear infinite}
.halo2{transform-origin:100px 100px;animation:spin 1.6s linear infinite reverse}
h1{position:relative;text-align:center;font-size:clamp(36px,11vw,58px);letter-spacing:.22em;padding-left:.22em;color:#eafff6;text-shadow:0 0 14px var(--g),0 0 38px var(--g);font-weight:900;line-height:1.05}
h1:before,h1:after{content:attr(data-t);position:absolute;inset:0;padding-left:.22em}
h1:before{color:var(--r);animation:gl1 1.1s steps(1) infinite;mix-blend-mode:screen;text-shadow:none}
h1:after{color:var(--c);animation:gl2 .9s steps(1) infinite;mix-blend-mode:screen;text-shadow:none}
@keyframes gl1{0%{clip-path:inset(0 0 90% 0);transform:translate(-5px)}12%{clip-path:inset(40% 0 30% 0);transform:translate(6px)}25%{clip-path:inset(70% 0 5% 0);transform:translate(-3px)}40%{clip-path:inset(10% 0 70% 0);transform:translate(4px)}55%,100%{clip-path:inset(0 0 100% 0);transform:none}}
@keyframes gl2{0%{clip-path:inset(60% 0 20% 0);transform:translate(5px)}18%{clip-path:inset(5% 0 80% 0);transform:translate(-6px)}33%{clip-path:inset(85% 0 0 0);transform:translate(3px)}50%{clip-path:inset(30% 0 50% 0);transform:translate(-4px)}65%,100%{clip-path:inset(0 0 100% 0);transform:none}}
.sub{text-align:center;font-size:11px;letter-spacing:3px;color:var(--c);margin:6px 0 16px;text-shadow:0 0 8px var(--c);min-height:14px}
.sub:after{content:"█";animation:blink .4s steps(1) infinite}
@keyframes blink{50%{opacity:0}}
.boot{height:112px;overflow:hidden;font-size:11px;line-height:1.45;color:rgba(0,255,156,.8);border:1px dashed rgba(0,255,156,.3);padding:6px 8px;margin-bottom:14px;background:rgba(0,0,0,.4)}
.boot .ok{color:var(--g)}.boot .w{color:#ffd300}.boot .e{color:var(--r)}
.field{display:flex;align-items:center;gap:8px;border:1px solid var(--g);padding:0 10px;background:rgba(0,0,0,.6);box-shadow:0 0 12px rgba(0,255,156,.35)}
.field:focus-within{box-shadow:0 0 26px rgba(0,255,156,.8);border-color:var(--c)}
.pr{color:var(--c);font-size:12px;white-space:nowrap;text-shadow:0 0 6px var(--c)}
input{flex:1;min-width:0;background:transparent;border:0;outline:0;color:#fff;font:700 17px var(--mono);letter-spacing:.3em;padding:14px 0;caret-color:var(--g)}
button{width:100%;margin-top:12px;padding:14px;background:rgba(0,255,156,.1);color:var(--g);border:1px solid var(--g);font:900 15px var(--mono);letter-spacing:.35em;cursor:pointer;position:relative;overflow:hidden;text-shadow:0 0 8px var(--g);transition:.1s}
button:hover:not(:disabled){background:var(--g);color:#001a0f;box-shadow:0 0 34px var(--g);text-shadow:none}
button:before{content:"";position:absolute;top:0;bottom:0;width:40%;left:-60%;background:linear-gradient(90deg,transparent,rgba(255,255,255,.55),transparent);animation:shine 1.3s linear infinite}
@keyframes shine{to{left:130%}}
button:disabled{opacity:.45;cursor:not-allowed;border-color:var(--r);color:var(--r)}
.msg{margin-top:12px;text-align:center;font-size:12px;letter-spacing:2px;min-height:18px}
.msg.bad{color:var(--r);text-shadow:0 0 10px var(--r);font-weight:900}
.msg.good{color:var(--g);text-shadow:0 0 10px var(--g);font-weight:900}
.flash{position:fixed;inset:0;z-index:50;pointer-events:none;opacity:0}
.flash.red{background:rgba(255,30,80,.55);animation:fl .5s ease-out}
.flash.grn{background:rgba(0,255,156,.55);animation:fl .9s ease-out}
@keyframes fl{0%{opacity:1}100%{opacity:0}}
.grant{position:fixed;inset:0;z-index:40;display:none;align-items:center;justify-content:center;flex-direction:column;background:rgba(0,0,0,.9);font-size:clamp(26px,8vw,64px);font-weight:900;letter-spacing:.2em;color:var(--g);text-shadow:0 0 30px var(--g);text-align:center}
.grant small{font-size:13px;letter-spacing:4px;color:var(--c);margin-top:14px}
.grant.on{display:flex;animation:gr .15s steps(2) 6}
@keyframes gr{50%{filter:invert(1) hue-rotate(90deg)}}
@media(max-width:760px){.side{display:none}.hud span:nth-child(2){display:none}}
@media(prefers-reduced-motion:reduce){.roll,.rings svg,.vig{animation:none}}
</style>
</head>
<body>
<canvas id="rain"></canvas>
<div class="rings">
 <svg class="r1" viewBox="0 0 400 400" fill="none" stroke="#00ff9c" stroke-width="1"><circle cx="200" cy="200" r="190" stroke-dasharray="3 9"/><circle cx="200" cy="200" r="170" stroke-dasharray="40 14 4 14" stroke="#00f0ff"/></svg>
 <svg class="r2" viewBox="0 0 400 400" fill="none" stroke="#00ff9c" stroke-width="1.5"><circle cx="200" cy="200" r="150" stroke-dasharray="90 18"/><path d="M200 40 L214 70 L186 70Z M200 360 L214 330 L186 330Z M40 200 L70 214 L70 186Z M360 200 L330 214 L330 186Z" fill="#00ff9c"/></svg>
 <svg class="r3" viewBox="0 0 400 400" fill="none" stroke="#ff2e63" stroke-width="1"><circle cx="200" cy="200" r="120" stroke-dasharray="2 22"/></svg>
</div>
<div class="side l" id="sl"></div><div class="side r" id="sr"></div>
<div class="hud"><span>SYS::<b id="cpu">00</b>% MEM::<b id="mem">00</b>%</span><span>NODE <b id="node">0x00</b> // TOR 3 HOPS</span><span><b id="clk">00:00:00</b> UTC</span></div>

<div class="box" id="box"><i class="c1"></i><i class="c2"></i>
 <svg class="logo" viewBox="0 0 200 200" fill="none" stroke="#00ff9c" stroke-width="2.2" stroke-linecap="round">
  <g id="snakes"></g>
  <circle class="halo" cx="100" cy="100" r="52" stroke-dasharray="6 5" stroke="#00f0ff"/>
  <circle class="halo2" cx="100" cy="100" r="46" stroke-dasharray="18 8" stroke="#ff2e63" stroke-width="1.4"/>
  <path d="M42 100 Q100 52 158 100 Q100 148 42 100Z" fill="rgba(0,255,156,.08)"/>
  <circle id="iris" cx="100" cy="100" r="19" fill="rgba(0,255,156,.22)"/>
  <ellipse id="pup" cx="100" cy="100" rx="5" ry="17" fill="#00ff9c" stroke="none"/>
 </svg>
 <h1 data-t="MEDUSA">MEDUSA</h1>
 <div class="sub" id="sub"></div>
 <div class="boot" id="boot"></div>
 <form id="f" autocomplete="off">
  <div class="field"><span class="pr">root@medusa:~#</span><input id="pw" type="password" placeholder="••••••" autocomplete="current-password" autofocus spellcheck="false" aria-label="password"></div>
  <button id="go" type="submit">AUTHENTICATE</button>
 </form>
 <div class="msg" id="msg"></div>
</div>

<div class="ticker"><div id="tk"></div></div>
<div class="flash" id="fl"></div>
<div class="grant" id="gr"><span id="grt">ACCESS GRANTED</span><small>DECRYPTING SESSION…</small></div>

<script>
(function(){
"use strict";
var $=function(i){return document.getElementById(i)};
var reduce=window.matchMedia&&matchMedia("(prefers-reduced-motion: reduce)").matches;
var hex="0123456789ABCDEF";
function rh(n){var s="";while(n--)s+=hex[Math.random()*16|0];return s}
function ri(a,b){return a+Math.random()*(b-a)|0}

/* ---- matrix rain ---- */
var cv=$("rain"),cx=cv.getContext("2d"),W,H,cols,drops,speeds,FS=15;
var chars="アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモヤユヨラリルレロワヲン0123456789ABCDEF<>/\\{}[]#$%&*+=অআইউএওকখগঘচজটডতদনপবমযরলশসহ";
function size(){W=cv.width=innerWidth;H=cv.height=innerHeight;cols=Math.ceil(W/FS);drops=[];speeds=[];for(var i=0;i<cols;i++){drops.push(Math.random()*-60);speeds.push(.8+Math.random()*2.6)}}
size();addEventListener("resize",size);
function rain(){
 cx.fillStyle="rgba(0,6,4,.13)";cx.fillRect(0,0,W,H);
 cx.font="bold "+FS+"px monospace";
 for(var i=0;i<cols;i++){
  var ch=chars[Math.random()*chars.length|0],y=drops[i]*FS;
  cx.fillStyle="#d8fff0";cx.fillText(ch,i*FS,y);
  cx.fillStyle=Math.random()<.04?"#00f0ff":"#00ff9c";cx.fillText(chars[Math.random()*chars.length|0],i*FS,y-FS);
  drops[i]+=speeds[i];
  if(y>H&&Math.random()>.96){drops[i]=Math.random()*-20;speeds[i]=.8+Math.random()*2.6}
 }
 requestAnimationFrame(rain);
}
if(!reduce)rain();else{cx.fillStyle="#000604";cx.fillRect(0,0,W,H)}

/* ---- logo snakes + eye ---- */
var sn="";for(var i=0;i<14;i++){var a=i*(360/14);sn+='<path class="snake" style="--a:'+a+'deg;animation-delay:'+(-i*.09).toFixed(2)+'s;transform:rotate('+a+'deg)" d="M100 52 q9 -9 0 -18 t0 -18 t0 -14" stroke="#00ff9c" stroke-width="2.4"/>'}
$("snakes").innerHTML=sn;
addEventListener("pointermove",function(e){
 var r=$("iris").getBoundingClientRect(),dx=e.clientX-(r.left+r.width/2),dy=e.clientY-(r.top+r.height/2),d=Math.hypot(dx,dy)||1,k=Math.min(10,d/18);
 var x=dx/d*k,y=dy/d*k*.55;$("pup").setAttribute("transform","translate("+x+" "+y+")");$("iris").setAttribute("transform","translate("+x*.6+" "+y*.6+")");
});

/* ---- side hex streams, HUD, ticker ---- */
function stream(el,n){var lines=[];setInterval(function(){lines.push(rh(4)+" "+rh(8)+" "+rh(8)+" "+rh(4));if(lines.length>n)lines.shift();el.textContent=lines.join("\n")},70)}
stream($("sl"),Math.ceil(innerHeight/13));stream($("sr"),Math.ceil(innerHeight/13));
setInterval(function(){$("cpu").textContent=("0"+ri(8,99)).slice(-2);$("mem").textContent=("0"+ri(20,97)).slice(-2);$("node").textContent="0x"+rh(2);var d=new Date();$("clk").textContent=d.toISOString().slice(11,19)},90);
(function(){var t="";for(var i=0;i<14;i++){t+="TRACE "+ri(11,223)+"."+ri(0,255)+"."+ri(0,255)+"."+ri(1,255)+" → <i>"+["BLOCKED","ROUTED","SPOOFED","PROXY OK","ENCRYPTED","SCANNING"][ri(0,6)]+"</i>   ◆   "}$("tk").innerHTML=t})();

/* ---- title typing + boot log ---- */
var subs=["// RESTRICTED ACCESS","// AUTHORIZED OPERATORS ONLY","// ALL ACTIONS ARE LOGGED","// WELCOME, OPERATOR"],si=0;
function typeSub(){var s=subs[si++%subs.length],i=0,el=$("sub");el.firstChild&&(el.firstChild.nodeValue="");var tm=setInterval(function(){el.firstChild?el.firstChild.nodeValue=s.slice(0,++i):el.insertBefore(document.createTextNode(s.slice(0,++i)),el.firstChild);if(i>=s.length){clearInterval(tm);setTimeout(typeSub,1600)}},28)}
typeSub();
var bootL=[["ok","[ OK ] handshake with core ........ done"],["ok","[ OK ] tls tunnel established"],["w","[WARN] unknown fingerprint detected"],["ok","[ OK ] polling telegram gateway"],["ok","[ OK ] ghost-proxy rotation armed"],["e","[ !! ] intrusion counter-measures ON"],["ok","[ OK ] waiting for credentials"]];
var bi=0,bl=$("boot");
function bootStep(){var it=bootL[bi%bootL.length];bi++;var d=document.createElement("div");d.className=it[0];d.textContent=it[1].replace(/\.\.+/,"."+rh(3)+".");bl.appendChild(d);while(bl.children.length>7)bl.removeChild(bl.firstChild);setTimeout(bootStep,bi<7?110:350)}
bootStep();

/* ---- login ---- */
var f=$("f"),pw=$("pw"),go=$("go"),msg=$("msg"),box=$("box"),busy=false,cd=null;
function flash(c){var e=$("fl");e.className="flash";void e.offsetWidth;e.className="flash "+c}
function lockdown(sec){
 clearInterval(cd);pw.disabled=go.disabled=true;
 function t(){if(sec<=0){clearInterval(cd);pw.disabled=go.disabled=false;msg.className="msg";msg.textContent="";pw.focus();return}msg.className="msg bad";msg.textContent="⛔ LOCKDOWN — RETRY IN "+sec+"s";sec--}
 t();cd=setInterval(t,1000);
}
f.addEventListener("submit",function(e){
 e.preventDefault();if(busy||!pw.value)return;busy=true;go.textContent="DECRYPTING…";msg.className="msg";msg.textContent="";
 fetch("/api/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({password:pw.value})})
 .then(function(r){return r.json().then(function(j){return{s:r.status,j:j}})})
 .then(function(o){
  busy=false;go.textContent="AUTHENTICATE";
  if(o.j.ok){flash("grn");$("gr").className="grant on";var n=0,t=setInterval(function(){$("grt").textContent=n++<8?"ACCESS "+rh(7):"ACCESS GRANTED";if(n>10){clearInterval(t)}},60);setTimeout(function(){location.reload()},1100);return}
  pw.value="";box.classList.remove("bad");void box.offsetWidth;box.classList.add("bad");flash("red");
  if(o.j.retry>0||o.s===429){lockdown(o.j.retry||300)}else{msg.className="msg bad";msg.textContent="✖ ACCESS DENIED ✖"}
 }).catch(function(){busy=false;go.textContent="AUTHENTICATE";msg.className="msg bad";msg.textContent="LINK ERROR — RETRY"});
});
})();
</script>
</body>
</html>
'''

APP_HTML = r'''<!doctype html>
<html lang="bn">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex,nofollow">
<meta name="theme-color" content="#000604">
<title>MEDUSA // CONTROL CORE</title>
<style>
:root{--g:#00ff9c;--c:#00f0ff;--r:#ff2e63;--y:#ffd300;--bg:#000604;--pn:rgba(0,16,10,.78);--ln:rgba(0,255,156,.38);--mono:ui-monospace,"SFMono-Regular","Cascadia Mono","Courier New",monospace}
*{box-sizing:border-box;margin:0;padding:0}
html,body{height:100%;background:var(--bg);color:#bfffe3;font:13px/1.45 var(--mono)}
body{overflow:hidden}
::selection{background:var(--g);color:#000}
::-webkit-scrollbar{width:7px;height:7px}::-webkit-scrollbar-thumb{background:rgba(0,255,156,.5)}::-webkit-scrollbar-track{background:#001a10}
#rain{position:fixed;inset:0;width:100%;height:100%;z-index:0;opacity:.55}
.scan{position:fixed;inset:0;z-index:90;pointer-events:none;background:repeating-linear-gradient(0deg,rgba(0,0,0,.26) 0 1px,transparent 1px 3px)}
.roll{position:fixed;left:0;right:0;height:120px;z-index:90;pointer-events:none;background:linear-gradient(180deg,transparent,rgba(0,255,156,.08),transparent);animation:roll 2.6s linear infinite}
@keyframes roll{from{top:-130px}to{top:100%}}
.vig{position:fixed;inset:0;z-index:91;pointer-events:none;background:radial-gradient(ellipse at center,transparent 55%,rgba(0,0,0,.8));animation:flick .12s steps(2) infinite}
@keyframes flick{0%{opacity:.93}100%{opacity:1}}
.fx-off #rain,.fx-off .roll,.fx-off .ring,.fx-off .vig{display:none}
.ring{position:fixed;z-index:1;pointer-events:none;opacity:.35;width:520px;height:520px}
.ring.ra{right:-170px;bottom:-170px;animation:spin 9s linear infinite}.ring.rb{left:-200px;top:40px;animation:spin 14s linear infinite reverse}
@keyframes spin{to{transform:rotate(360deg)}}
#app{position:relative;z-index:10;height:100%;display:grid;grid-template-rows:54px 1fr 26px;grid-template-columns:196px 1fr}
header{grid-column:1/3;display:flex;align-items:center;gap:14px;padding:0 14px;border-bottom:1px solid var(--ln);background:rgba(0,10,6,.9);box-shadow:0 0 22px rgba(0,255,156,.25)}
.eye{width:38px;height:38px;flex:none;filter:drop-shadow(0 0 6px var(--g))}
.eye .h1{transform-origin:20px 20px;animation:spin 1.7s linear infinite}.eye .h2{transform-origin:20px 20px;animation:spin .9s linear infinite reverse}
.brand{position:relative;font-weight:900;font-size:20px;letter-spacing:.3em;color:#eafff6;text-shadow:0 0 10px var(--g)}
.brand:before,.brand:after{content:attr(data-t);position:absolute;left:0;top:0}
.brand:before{color:var(--r);animation:gl1 1.3s steps(1) infinite;mix-blend-mode:screen}.brand:after{color:var(--c);animation:gl2 1s steps(1) infinite;mix-blend-mode:screen}
@keyframes gl1{0%{clip-path:inset(0 0 85% 0);transform:translate(-3px)}15%{clip-path:inset(45% 0 30% 0);transform:translate(4px)}30%{clip-path:inset(75% 0 0 0);transform:translate(-2px)}45%,100%{clip-path:inset(0 0 100% 0)}}
@keyframes gl2{0%{clip-path:inset(60% 0 15% 0);transform:translate(3px)}20%{clip-path:inset(5% 0 80% 0);transform:translate(-4px)}40%{clip-path:inset(85% 0 0 0)}55%,100%{clip-path:inset(0 0 100% 0)}}
.sp{flex:1}
.led{display:flex;align-items:center;gap:6px;font-size:11px;letter-spacing:2px;white-space:nowrap}
.led i{width:10px;height:10px;border-radius:50%;background:var(--g);box-shadow:0 0 10px var(--g);animation:pulse .5s ease-in-out infinite alternate}
.led.off i{background:var(--r);box-shadow:0 0 10px var(--r)}.led.off{color:var(--r)}
@keyframes pulse{from{opacity:.4;transform:scale(.8)}to{opacity:1;transform:scale(1.15)}}
#clk{color:var(--c);font-weight:700;text-shadow:0 0 8px var(--c)}
.hb{background:transparent;color:var(--g);border:1px solid var(--ln);padding:6px 10px;font:700 11px var(--mono);letter-spacing:2px;cursor:pointer}
.hb:hover{background:var(--g);color:#001a0f}
nav{border-right:1px solid var(--ln);background:rgba(0,10,6,.82);padding:10px 8px;overflow:auto;display:flex;flex-direction:column;gap:5px}
nav button{display:flex;align-items:center;gap:9px;text-align:left;background:transparent;border:1px solid transparent;color:#7cffc6;padding:10px 10px;font:700 12px var(--mono);letter-spacing:2px;cursor:pointer;position:relative;overflow:hidden;white-space:nowrap}
nav button b{width:18px;text-align:center;color:var(--c)}
nav button:hover{border-color:var(--ln);background:rgba(0,255,156,.08);transform:translateX(4px)}
nav button.on{border-color:var(--g);background:rgba(0,255,156,.16);color:#fff;box-shadow:0 0 16px rgba(0,255,156,.5),inset 0 0 14px rgba(0,255,156,.15)}
nav button.on:after{content:"◀";position:absolute;right:8px;color:var(--g);animation:blink .35s steps(1) infinite}
@keyframes blink{50%{opacity:0}}
nav .grow{flex:1}
nav .mini{font-size:10px;color:rgba(0,255,156,.55);padding:6px;line-height:1.5;word-break:break-all}
main{overflow:auto;padding:16px;position:relative;scroll-behavior:smooth}
.view{display:none;animation:vin .28s steps(6)}.view.on{display:block}
@keyframes vin{from{opacity:0;transform:translateX(24px) skewX(-4deg);filter:blur(3px)}to{opacity:1;transform:none;filter:none}}
h2{font-size:15px;letter-spacing:.3em;color:#fff;text-shadow:0 0 10px var(--g);margin-bottom:12px;display:flex;align-items:center;gap:10px}
h2:after{content:"";flex:1;height:1px;background:linear-gradient(90deg,var(--g),transparent)}
h3{font-size:12px;letter-spacing:.2em;color:var(--c);margin:0 0 8px;text-shadow:0 0 6px var(--c)}
.grid{display:grid;gap:12px}
.g4{grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}.g2{grid-template-columns:repeat(auto-fit,minmax(320px,1fr))}
.card{position:relative;background:var(--pn);border:1px solid var(--ln);padding:14px;backdrop-filter:blur(2px);box-shadow:0 0 14px rgba(0,255,156,.1),inset 0 0 26px rgba(0,255,156,.04)}
.card:before{content:"";position:absolute;left:0;top:0;height:2px;width:100%;background:linear-gradient(90deg,transparent,var(--g),var(--c),transparent);background-size:200% 100%;animation:sweep 1.1s linear infinite}
@keyframes sweep{from{background-position:200% 0}to{background-position:-200% 0}}
.card:after{content:"";position:absolute;right:-1px;bottom:-1px;width:12px;height:12px;border:2px solid var(--c);border-left:0;border-top:0}
.stat{text-align:center;padding:16px 8px}
.stat .n{font-size:34px;font-weight:900;color:#fff;text-shadow:0 0 14px var(--g);line-height:1.1;font-variant-numeric:tabular-nums}
.stat .l{font-size:10px;letter-spacing:.25em;color:var(--c);margin-top:4px}
.stat.hit .n{animation:hit .5s steps(5)}
@keyframes hit{0%{transform:translate(-3px,2px);color:var(--r)}30%{transform:translate(3px,-2px);color:var(--c)}60%{transform:translate(-2px,0)}100%{transform:none}}
.warnbar{border:1px solid var(--r);background:rgba(255,46,99,.12);color:#ff8fab;padding:10px 12px;margin-bottom:12px;letter-spacing:1px;animation:wb .5s steps(2) infinite alternate}
@keyframes wb{from{box-shadow:0 0 6px var(--r)}to{box-shadow:0 0 22px var(--r)}}
.row{display:flex;align-items:center;gap:10px;padding:9px 10px;border:1px solid rgba(0,255,156,.2);background:rgba(0,0,0,.35);margin-bottom:6px;flex-wrap:wrap;transition:.12s}
.row:hover{border-color:var(--g);background:rgba(0,255,156,.07);transform:translateX(3px)}
.row .ti{flex:1;min-width:150px;overflow:hidden}.row .ti b{display:block;color:#fff;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.row small,.muted{color:rgba(0,255,156,.55);font-size:11px}
.ico{font-size:18px}
button.b,.b{background:rgba(0,255,156,.08);color:var(--g);border:1px solid var(--g);padding:8px 13px;font:700 12px var(--mono);letter-spacing:.15em;cursor:pointer;position:relative;overflow:hidden;transition:.08s;text-decoration:none;display:inline-block}
.b:hover{background:var(--g);color:#00150c;box-shadow:0 0 22px var(--g)}
.b:active{transform:scale(.95)}
.b.r{color:var(--r);border-color:var(--r);background:rgba(255,46,99,.08)}.b.r:hover{background:var(--r);color:#190007;box-shadow:0 0 22px var(--r)}
.b.c{color:var(--c);border-color:var(--c);background:rgba(0,240,255,.07)}.b.c:hover{background:var(--c);color:#00161a;box-shadow:0 0 22px var(--c)}
.b.sel{background:var(--g);color:#00150c;box-shadow:0 0 18px var(--g)}
.b.sm{padding:5px 9px;font-size:11px}
.b:before{content:"";position:absolute;top:0;bottom:0;width:35%;left:-60%;background:linear-gradient(90deg,transparent,rgba(255,255,255,.4),transparent)}
.b:hover:before{animation:shine .6s linear}@keyframes shine{to{left:130%}}
input[type=text],input[type=number],input[type=password],textarea,select{width:100%;background:rgba(0,0,0,.65);color:#e6fff4;border:1px solid var(--ln);padding:9px 10px;font:13px var(--mono);outline:0}
input:focus,textarea:focus,select:focus{border-color:var(--g);box-shadow:0 0 14px rgba(0,255,156,.5)}
textarea{min-height:110px;resize:vertical}
input[type=file]{width:100%;color:#7cffc6;font:12px var(--mono);border:1px dashed var(--ln);padding:8px;background:rgba(0,0,0,.4)}
input[type=file]::file-selector-button{background:rgba(0,255,156,.1);color:var(--g);border:1px solid var(--g);padding:6px 12px;margin-right:10px;font:700 11px var(--mono);letter-spacing:.15em;cursor:pointer}
input[type=range]{accent-color:#00ff9c}
select option{background:#001a10}
label.f{display:block;margin:10px 0 4px;font-size:10px;letter-spacing:.22em;color:var(--c)}
.flex{display:flex;gap:8px;align-items:center;flex-wrap:wrap}.flex>input{flex:1;min-width:90px}
.sw{position:relative;display:inline-flex;align-items:center;gap:6px;cursor:pointer;font-size:10px;letter-spacing:.15em;color:#7cffc6;user-select:none}
.sw input{position:absolute;opacity:0}
.sw span{width:38px;height:18px;border:1px solid var(--ln);background:#001a10;position:relative;transition:.1s}
.sw span:after{content:"";position:absolute;top:2px;left:2px;width:12px;height:12px;background:#375;transition:.12s}
.sw input:checked+span{border-color:var(--g);box-shadow:0 0 12px var(--g)}
.sw input:checked+span:after{left:22px;background:var(--g);box-shadow:0 0 8px var(--g)}
.sw.red input:checked+span{border-color:var(--r);box-shadow:0 0 12px var(--r)}.sw.red input:checked+span:after{background:var(--r);box-shadow:0 0 8px var(--r)}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{border:1px solid var(--ln);padding:4px 9px;cursor:pointer;background:rgba(0,0,0,.5);font-size:15px;transition:.08s;color:#cfe}
.chip:hover{border-color:var(--r);background:rgba(255,46,99,.18);transform:scale(1.15) rotate(-3deg)}
.chip.t{font-size:11px;letter-spacing:1px;color:var(--g)}.chip.t:hover{border-color:var(--g);background:var(--g);color:#001a0f}.chip.t.sel{background:var(--g);color:#001a0f}
.bar{height:14px;border:1px solid var(--g);background:#001a10;position:relative;overflow:hidden}
.bar i{display:block;height:100%;width:0;background:repeating-linear-gradient(135deg,var(--g) 0 8px,#00c97a 8px 16px);transition:width .25s;animation:stripe .35s linear infinite;background-size:22px 22px}
@keyframes stripe{to{background-position:22px 0}}
canvas.cv{width:100%;display:block;background:rgba(0,0,0,.4);border:1px solid rgba(0,255,156,.2)}
#log,#tout{background:rgba(0,0,0,.6);border:1px solid rgba(0,255,156,.25);height:300px;overflow:auto;padding:8px;font-size:12px;white-space:pre-wrap;word-break:break-word}
#log div{border-bottom:1px solid rgba(0,255,156,.06);animation:ln .2s steps(3)}@keyframes ln{from{background:rgba(0,255,156,.4);transform:translateX(-8px)}}
#log .W{color:var(--y)}#log .E,#log .C{color:var(--r)}#log .I{color:#9fe}
#tout{height:48vh;min-height:280px}
#tout .cmd{color:var(--c)}#tout .err{color:var(--r)}#tout div{margin-bottom:6px;animation:ln .2s steps(3)}
.term{display:flex;gap:8px;align-items:center;margin-top:8px;border:1px solid var(--g);background:rgba(0,0,0,.7);padding:0 10px;box-shadow:0 0 14px rgba(0,255,156,.35)}
.term span{color:var(--c);white-space:nowrap}.term input{border:0;box-shadow:none!important;background:transparent;padding:11px 0}
.toasts{position:fixed;right:14px;bottom:40px;z-index:120;display:flex;flex-direction:column;gap:8px;max-width:min(380px,calc(100vw - 28px))}
.toast{padding:10px 14px;border:1px solid var(--g);background:rgba(0,20,12,.96);color:#eafff6;box-shadow:0 0 22px rgba(0,255,156,.6);animation:tin .22s steps(5);letter-spacing:1px;font-size:12px;word-break:break-word}
.toast.bad{border-color:var(--r);box-shadow:0 0 22px rgba(255,46,99,.7);color:#ffc2d1}
@keyframes tin{from{transform:translateX(120%) skewX(-20deg)}to{transform:none}}
footer{grid-column:1/3;border-top:1px solid var(--ln);background:rgba(0,10,6,.92);overflow:hidden;white-space:nowrap;line-height:25px;font-size:11px;position:relative}
footer div{display:inline-block;padding-left:100%;animation:tick 16s linear infinite;color:var(--g)}
@keyframes tick{to{transform:translateX(-100%)}}footer i{font-style:normal;color:var(--r)}
.modal{position:fixed;inset:0;z-index:150;background:rgba(0,0,0,.78);display:flex;align-items:center;justify-content:center;padding:16px;animation:flick .1s steps(2) 4}
.mbox{width:min(520px,100%);background:#00100a;border:1px solid var(--g);box-shadow:0 0 40px rgba(0,255,156,.6);padding:18px;animation:vin .2s steps(5)}
.mbox h3{font-size:14px}.mbox p{margin:6px 0 10px;color:#bfffe3;white-space:pre-wrap}
.boot{position:fixed;inset:0;z-index:200;background:#000604;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:14px;font-size:14px;letter-spacing:.3em;color:var(--g);text-shadow:0 0 10px var(--g);cursor:pointer}
.boot .bar{width:min(320px,70vw)}.boot.gone{animation:gone .35s steps(5) forwards}@keyframes gone{to{opacity:0;transform:scale(1.4);filter:blur(8px)}}
.pick{display:grid;grid-template-columns:repeat(auto-fill,minmax(96px,1fr));gap:6px}
.kv{display:flex;justify-content:space-between;gap:10px;padding:5px 0;border-bottom:1px dashed rgba(0,255,156,.18)}.kv b{color:#fff;text-align:right;word-break:break-all}
@media(max-width:820px){
 #app{grid-template-columns:minmax(0,1fr);grid-template-rows:54px 46px minmax(0,1fr) 26px}
 header,footer{grid-column:1}header{gap:8px;padding:0 10px}#who{display:none}.hb{padding:6px 8px}
 nav{grid-column:1;flex-direction:row;border-right:0;border-bottom:1px solid var(--ln);padding:5px;overflow-x:auto;overflow-y:hidden}
 nav button{padding:8px 10px;flex:none}nav button.on:after,nav .grow,nav .mini{display:none}nav button b{display:none}
 .brand{font-size:15px;letter-spacing:.15em}#clk,.led span{display:none}.row{padding:8px}.card{padding:10px}.g2{grid-template-columns:minmax(0,1fr)}
 main{padding:10px}.stat .n{font-size:26px}.row .ti{min-width:100%}
}
@media(prefers-reduced-motion:reduce){.roll,.ring,.vig{display:none}}
</style>
</head>
<body>
<canvas id="rain"></canvas>
<svg class="ring ra" viewBox="0 0 400 400" fill="none" stroke="#00ff9c"><circle cx="200" cy="200" r="190" stroke-dasharray="4 10"/><circle cx="200" cy="200" r="150" stroke-dasharray="70 16" stroke="#00f0ff"/><path d="M200 30 l12 28h-24z M200 370 l12 -28h-24z" fill="#00ff9c"/></svg>
<svg class="ring rb" viewBox="0 0 400 400" fill="none" stroke="#ff2e63"><circle cx="200" cy="200" r="180" stroke-dasharray="2 14"/><circle cx="200" cy="200" r="140" stroke-dasharray="30 10" stroke="#00ff9c"/></svg>
<div class="scan"></div><div class="roll"></div><div class="vig"></div>

<div class="boot" id="boot"><div id="bt">DECRYPTING SESSION</div><div class="bar"><i id="bb"></i></div><div class="muted" id="bh"></div></div>

<div id="app">
 <header>
  <svg class="eye" viewBox="0 0 40 40" fill="none" stroke="#00ff9c" stroke-width="1.6"><circle class="h1" cx="20" cy="20" r="17" stroke-dasharray="5 4" stroke="#00f0ff"/><circle class="h2" cx="20" cy="20" r="13" stroke-dasharray="12 5" stroke="#ff2e63"/><path d="M6 20 Q20 8 34 20 Q20 32 6 20Z" fill="rgba(0,255,156,.12)"/><ellipse id="pup" cx="20" cy="20" rx="2" ry="5" fill="#00ff9c" stroke="none"/></svg>
  <div class="brand" data-t="MEDUSA">MEDUSA</div>
  <div class="muted" id="who">@%%BOT%%</div>
  <div class="sp"></div>
  <div class="led" id="led"><i></i><span id="ledt">BOT ONLINE</span></div>
  <div id="clk">00:00:00</div>
  <button class="hb" id="fxb" title="effects">FX</button>
  <button class="hb" id="out">LOGOUT</button>
 </header>
 <nav id="nav">
  <button data-v="dash" class="on"><b>◉</b>DASHBOARD</button>
  <button data-v="groups"><b>▣</b>GROUPS</button>
  <button data-v="auto"><b>⏱</b>AUTO MSG</button>
  <button data-v="bc"><b>➤</b>BROADCAST</button>
  <button data-v="react"><b>☻</b>REACTIONS</button>
  <button data-v="mod"><b>⚔</b>MODERATION</button>
  <button data-v="adm"><b>♛</b>ADMINS</button>
  <button data-v="term"><b>&gt;_</b>TERMINAL</button>
  <button data-v="sys"><b>⚙</b>SYSTEM</button>
  <div class="grow"></div>
  <div class="mini" id="mini"></div>
 </nav>
 <main id="main">

 <!-- DASHBOARD -->
 <section class="view on" id="v-dash">
  <h2 data-sc>DASHBOARD</h2>
  <div class="warnbar" id="pwwarn" style="display:none">⚠ DEFAULT PASSWORD IN USE — SYSTEM ট্যাবে গিয়ে এখনই পাসওয়ার্ড বদলান!</div>
  <div class="grid g4">
   <div class="card stat" data-s="groups"><div class="n">0</div><div class="l">GROUPS</div></div>
   <div class="card stat" data-s="channels"><div class="n">0</div><div class="l">CHANNELS</div></div>
   <div class="card stat" data-s="allowed"><div class="n">0</div><div class="l">AUTO ALLOWED</div></div>
   <div class="card stat" data-s="autos"><div class="n">0</div><div class="l">AUTO MSGS</div></div>
   <div class="card stat" data-s="ok"><div class="n">0</div><div class="l">REACTIONS OK</div></div>
   <div class="card stat" data-s="fail"><div class="n">0</div><div class="l">FAILED</div></div>
   <div class="card stat" data-s="queue"><div class="n">0</div><div class="l">QUEUE</div></div>
   <div class="card stat" data-s="pend"><div class="n">0</div><div class="l">TO DELETE (24h)</div></div>
  </div>
  <div class="grid g2" style="margin-top:12px">
   <div class="card"><h3>// CONTROL SWITCHES</h3>
    <div class="kv"><span>AUTO MESSAGE SCHEDULER</span><label class="sw"><input type="checkbox" id="sw-run"><span></span><em id="sw-run-t">RUN</em></label></div>
    <div class="kv"><span>PROMO (every 40 min)</span><label class="sw"><input type="checkbox" id="sw-promo"><span></span><em id="sw-promo-t">ON</em></label></div>
    <label class="f">GAP — দুই মেসেজের মাঝে বিরতি (মিনিট)</label>
    <div class="flex"><input type="number" id="gap" min="1" max="180"><button class="b" id="gapb">SET</button></div>
    <div class="kv" style="margin-top:12px"><span>UPTIME</span><b id="up">–</b></div>
    <div class="kv"><span>WARNINGS STORED</span><b id="warns">0</b></div>
   </div>
   <div class="card"><h3>// RADAR — LIVE CHATS</h3><canvas class="cv" id="radar" height="230"></canvas></div>
   <div class="card"><h3>// REACTION RATE</h3><canvas class="cv" id="spark" height="120"></canvas><div class="muted" id="rate"></div></div>
   <div class="card"><h3>// LIVE LOG</h3><div id="log"></div></div>
  </div>
 </section>

 <!-- GROUPS -->
 <section class="view" id="v-groups">
  <h2 data-sc>GROUPS &amp; CHANNELS</h2>
  <div class="flex" style="margin-bottom:10px"><input type="text" id="gq" placeholder="search… নাম বা ID">
   <button class="b" data-act="allall">ALLOW ALL</button><button class="b r" data-act="blockall">BLOCK ALL</button></div>
  <div class="muted" style="margin-bottom:8px">AUTO = অটো মেসেজ চালু &nbsp;|&nbsp; MUTE = এই চ্যাটে বটের সব মেসেজ (অটো/প্রোমো/ব্রডকাস্ট) বন্ধ</div>
  <div id="glist"></div>
 </section>

 <!-- AUTO -->
 <section class="view" id="v-auto">
  <h2 data-sc>AUTO MESSAGES</h2>
  <div class="grid g2">
   <div class="card"><h3>// NEW AUTO MESSAGE</h3>
    <label class="f">MESSAGE (লেখা)</label><textarea id="a-text" placeholder="যে মেসেজ বারবার যাবে…"></textarea>
    <label class="sw" style="margin-top:6px"><input type="checkbox" id="a-html"><span></span>HTML (&lt;b&gt; &lt;i&gt; &lt;a href&gt;)</label>
    <label class="f">PHOTO / VIDEO / FILE (ঐচ্ছিক, সর্বোচ্চ 15MB)</label><input type="file" id="a-file">
    <label class="f">EVERY — কতক্ষণ পরপর</label>
    <div class="chips" id="a-chips"></div>
    <div class="flex" style="margin-top:6px"><input type="text" id="a-every" placeholder="30 = ৩০ মিনিট, 1.5 = ১ঘ ৩০মি"></div>
    <label class="f">BUTTONS (ঐচ্ছিক)</label><textarea id="a-btn" style="min-height:70px" placeholder="Join - https://t.me/example&#10;Site - https://a.com && Help - t.me/x"></textarea>
    <div class="flex" style="margin-top:12px"><button class="b" id="a-save">SAVE AUTO MESSAGE</button></div>
    <div class="muted" style="margin-top:8px">সেভের পর GROUPS ট্যাব থেকে গ্রুপে AUTO অন করুন।</div>
   </div>
   <div class="card"><h3>// ACTIVE</h3><div id="alist"></div></div>
  </div>
 </section>

 <!-- BROADCAST -->
 <section class="view" id="v-bc">
  <h2 data-sc>BROADCAST</h2>
  <div class="card" style="max-width:760px"><h3>// SEND TO ALL CHATS (<span id="bc-n">0</span> targets)</h3>
   <label class="f">MESSAGE</label><textarea id="b-text"></textarea>
   <label class="sw" style="margin-top:6px"><input type="checkbox" id="b-html"><span></span>HTML</label>
   <label class="f">PHOTO / VIDEO / FILE</label><input type="file" id="b-file">
   <label class="f">BUTTONS</label><textarea id="b-btn" style="min-height:70px" placeholder="Join - https://t.me/example"></textarea>
   <div class="flex" style="margin-top:12px"><button class="b r" id="b-go">🚀 SEND BROADCAST</button></div>
   <div style="margin-top:14px"><div class="bar"><i id="b-bar"></i></div><div class="muted" id="b-st">IDLE</div></div>
  </div>
 </section>

 <!-- REACTIONS -->
 <section class="view" id="v-react">
  <h2 data-sc>REACTIONS</h2>
  <div class="grid g2">
   <div class="card"><h3>// RANDOM EMOJI LIST <span class="muted">(ক্লিক = মুছুন)</span></h3>
    <div class="chips" id="elist"></div>
    <div class="flex" style="margin-top:12px"><input type="text" id="e-in" placeholder="🔥 😎 💯  (স্পেস দিয়ে)"><button class="b" id="e-add">ADD</button></div>
   </div>
   <div class="card"><h3>// KEYWORD RULES</h3>
    <div class="flex"><input type="text" id="k-w" placeholder="শব্দ (hello)"><input type="text" id="k-e" placeholder="🔥" style="max-width:80px"><button class="b" id="k-add">SAVE</button></div>
    <div id="klist" style="margin-top:12px"></div>
   </div>
  </div>
 </section>

 <!-- MODERATION -->
 <section class="view" id="v-mod">
  <h2 data-sc>MODERATION</h2>
  <div class="card" style="max-width:760px">
   <label class="f">GROUP</label><select id="m-chat"></select>
   <label class="f">ACTION</label><div class="pick" id="m-acts"></div>
   <div id="m-user"><label class="f">USER ID</label><input type="text" id="m-u" inputmode="numeric" placeholder="123456789"></div>
   <div id="m-min" style="display:none"><label class="f">MUTE মিনিট (খালি = স্থায়ী, 1.5 = ১ঘ ৩০মি)</label><input type="text" id="m-m"></div>
   <div id="m-msg" style="display:none"><label class="f">MESSAGE ID</label><input type="text" id="m-i" inputmode="numeric"></div>
   <div class="flex" style="margin-top:14px"><button class="b r" id="m-go">EXECUTE</button></div>
   <div class="muted" style="margin-top:8px">বটকে গ্রুপে প্রয়োজনীয় পারমিশনসহ Admin হতে হবে।</div>
  </div>
 </section>

 <!-- ADMINS -->
 <section class="view" id="v-adm">
  <h2 data-sc>BOT ADMINS</h2>
  <div class="card" style="max-width:640px">
   <div id="adlist"></div>
   <label class="f">ADD ADMIN (USER ID)</label>
   <div class="flex"><input type="text" id="ad-in" inputmode="numeric"><button class="b" id="ad-add">ADD</button></div>
  </div>
 </section>

 <!-- TERMINAL -->
 <section class="view" id="v-term">
  <h2 data-sc>TERMINAL</h2>
  <div class="muted" style="margin-bottom:8px">বটের কমান্ডই এখানে চলে। মডারেশন: <code>/ban CHAT_ID USER_ID</code> · <code>/mute CHAT_ID USER_ID 15</code> · <code>/pin CHAT_ID MSG_ID</code></div>
  <div class="chips" id="tchips" style="margin-bottom:8px"></div>
  <div id="tout"></div>
  <div class="term"><span>root@medusa:~#</span><input type="text" id="tin" autocomplete="off" spellcheck="false" placeholder="/help"></div>
 </section>

 <!-- SYSTEM -->
 <section class="view" id="v-sys">
  <h2 data-sc>SYSTEM</h2>
  <div class="grid g2">
   <div class="card"><h3>// DATA</h3>
    <div class="flex"><button class="b" id="s-bk">BACKUP → TELEGRAM</button><a class="b c" href="/api/export" download>DOWNLOAD data.json</a></div>
    <label class="f">RESTORE data.json</label><input type="file" id="s-rf" accept=".json,application/json">
    <div class="flex" style="margin-top:8px"><button class="b r" id="s-rs">RESTORE</button></div>
    <div class="flex" style="margin-top:14px"><button class="b r" id="s-pg">DELETE TRACKED BOT MESSAGES NOW</button></div>
   </div>
   <div class="card"><h3>// CHANGE PASSWORD</h3>
    <label class="f">OLD</label><input type="password" id="p-o" autocomplete="current-password">
    <label class="f">NEW (min 6)</label><input type="password" id="p-n" autocomplete="new-password">
    <label class="f">REPEAT</label><input type="password" id="p-r" autocomplete="new-password">
    <div class="flex" style="margin-top:12px"><button class="b" id="p-go">CHANGE</button></div>
    <div class="muted" style="margin-top:8px">ভুলে গেলে Telegram-এ বটকে লিখুন: /webpass নতুন_পাসওয়ার্ড</div>
   </div>
   <div class="card"><h3>// INFO</h3><div id="info"></div></div>
   <div class="card"><h3>// FX</h3>
    <label class="f">RAIN SPEED</label><input type="range" id="fx-s" min="1" max="6" value="3" style="width:100%">
    <label class="f">RAIN DENSITY</label><input type="range" id="fx-d" min="1" max="3" value="2" style="width:100%">
    <div class="muted" style="margin-top:8px">ফোন স্লো লাগলে উপরের FX বাটনে চেপে এফেক্ট বন্ধ করুন।</div>
   </div>
  </div>
 </section>
 </main>
 <footer><div id="tk"></div></footer>
</div>
<div class="toasts" id="toasts"></div>

<script>
(function(){
"use strict";
var $=function(i){return document.getElementById(i)};
var qs=function(s,r){return (r||document).querySelector(s)},qa=function(s,r){return Array.prototype.slice.call((r||document).querySelectorAll(s))};
var hexs="0123456789ABCDEF";
function rh(n){var s="";while(n--)s+=hexs[Math.random()*16|0];return s}
function ri(a,b){return a+Math.random()*(b-a)|0}
function esc(s){return String(s).replace(/[&<>"']/g,function(c){return{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]})}
function store(k,v){try{if(v===undefined)return localStorage.getItem(k);localStorage.setItem(k,v)}catch(e){return null}}
var reduce=window.matchMedia&&matchMedia("(prefers-reduced-motion: reduce)").matches;
var ST=null,view="dash",seq=0,lastOk=null,rates=[],fx=store("fx")!=="0"&&!reduce,rainSpeed=+(store("rs")||3),rainDen=+(store("rd")||2);

/* ---------- api ---------- */
function api(name,data){
 return fetch("/api/do/"+name,{method:"POST",headers:{"Content-Type":"application/json","X-Req":"1"},body:JSON.stringify(data||{})})
 .then(function(r){if(r.status===401){location.reload();throw 0}return r.json()})
 .then(function(j){if(!j.ok)throw new Error(j.error||"error");return j});
}
function act(name,data,okmsg){
 return api(name,data).then(function(j){toast(j.msg||okmsg||"OK");poll();return j}).catch(function(e){if(e){e.shown=1;toast(e.message||"ERROR",1)}throw e});
}
function toast(t,bad){var d=document.createElement("div");d.className="toast"+(bad?" bad":"");d.textContent=(bad?"✖ ":"✔ ")+t;$("toasts").appendChild(d);setTimeout(function(){d.remove()},bad?6000:3200);while($("toasts").children.length>5)$("toasts").firstChild.remove()}

/* ---------- modal ---------- */
function modal(o){
 return new Promise(function(res){
  var m=document.createElement("div");m.className="modal";
  m.innerHTML='<div class="mbox"><h3>'+esc(o.title||"")+'</h3>'+(o.text?'<p>'+esc(o.text)+'</p>':"")+(o.input?(o.multi?'<textarea id="mi" style="min-height:120px">':'<input type="text" id="mi">')+(o.multi?'</textarea>':""):"")+(o.html?'<label class="sw" style="margin-top:8px"><input type="checkbox" id="mh"><span></span>HTML</label>':"")+'<div class="flex" style="margin-top:14px;justify-content:flex-end"><button class="b sm" id="mc">CANCEL</button><button class="b sm '+(o.danger?"r":"")+'" id="mo">'+esc(o.ok||"OK")+'</button></div></div>';
  document.body.appendChild(m);var inp=qs("#mi",m);if(inp){inp.value=o.value||"";inp.focus()}
  function done(v){m.remove();res(v)}
  qs("#mc",m).onclick=function(){done(null)};
  qs("#mo",m).onclick=function(){done(o.input?{v:inp.value,html:!!(qs("#mh",m)&&qs("#mh",m).checked)}:{})};
  m.addEventListener("keydown",function(e){if(e.key==="Escape")done(null);if(e.key==="Enter"&&!o.multi)qs("#mo",m).click()});
 });
}

/* ---------- matrix rain ---------- */
var cv=$("rain"),cx=cv.getContext("2d"),W,H,cols,drops,spd,FS=16;
var chars="アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモヤユヨラリルレロワヲン01ABCDEF<>/{}[]#$%&*অআইউকখগচজটডতদনপবমযরলশসহ";
function rsize(){W=cv.width=innerWidth;H=cv.height=innerHeight;FS=rainDen===1?22:rainDen===3?12:16;cols=Math.ceil(W/FS);drops=[];spd=[];for(var i=0;i<cols;i++){drops.push(Math.random()*-60);spd.push(.5+Math.random()*rainSpeed)}}
rsize();addEventListener("resize",rsize);
(function rain(){
 if(fx){
  cx.fillStyle="rgba(0,6,4,.15)";cx.fillRect(0,0,W,H);cx.font="bold "+FS+"px monospace";
  for(var i=0;i<cols;i++){var y=drops[i]*FS;cx.fillStyle="#baffe0";cx.fillText(chars[Math.random()*chars.length|0],i*FS,y);cx.fillStyle=Math.random()<.05?"#00f0ff":"#00ff9c";cx.fillText(chars[Math.random()*chars.length|0],i*FS,y-FS);drops[i]+=spd[i];if(y>H&&Math.random()>.95){drops[i]=Math.random()*-20;spd[i]=.5+Math.random()*rainSpeed}}
 }
 requestAnimationFrame(rain);
})();
function setFx(on){fx=on;document.body.classList.toggle("fx-off",!on);store("fx",on?"1":"0");$("fxb").style.opacity=on?1:.5;if(!on){cx.clearRect(0,0,W,H)}}
setFx(fx);
$("fxb").onclick=function(){setFx(!fx)};
$("fx-s").value=rainSpeed;$("fx-d").value=rainDen;
$("fx-s").oninput=function(){rainSpeed=+this.value;store("rs",rainSpeed);rsize()};
$("fx-d").oninput=function(){rainDen=+this.value;store("rd",rainDen);rsize()};

/* ---------- eye follows pointer ---------- */
addEventListener("pointermove",function(e){var r=$("pup").getBoundingClientRect(),dx=e.clientX-(r.left+r.width/2),dy=e.clientY-(r.top+r.height/2),d=Math.hypot(dx,dy)||1,k=Math.min(4,d/40);$("pup").setAttribute("transform","translate("+dx/d*k+" "+dy/d*k*.5+")")});

/* ---------- scramble text ---------- */
function scramble(el,txt){if(!fx){el.textContent=txt;return}var n=0,len=txt.length;var t=setInterval(function(){var s="";for(var i=0;i<len;i++)s+=i<n?txt[i]:(txt[i]===" "||txt[i]==="&"?txt[i]:chars[Math.random()*40|0]);el.textContent=s;n+=1.2;if(n>len+1){el.textContent=txt;clearInterval(t)}},22)}
var titles={};qa("h2[data-sc]").forEach(function(h){titles[h.parentNode.id]=h.textContent});

/* ---------- navigation ---------- */
function show(v){
 view=v;qa("nav button[data-v]").forEach(function(b){b.classList.toggle("on",b.dataset.v===v)});
 qa(".view").forEach(function(s){s.classList.toggle("on",s.id==="v-"+v)});
 var h=qs("#v-"+v+" h2");if(h)scramble(h.firstChild||h,titles["v-"+v]||h.textContent);
 store("view",v);if(ST)render();$("main").scrollTop=0;
}
$("nav").addEventListener("click",function(e){var b=e.target.closest("button[data-v]");if(b)show(b.dataset.v)});

/* ---------- boot sequence ---------- */
(function(){
 var b=$("boot"),bar=$("bb"),p=0,steps=["INJECTING SESSION KEY","BYPASSING FIREWALL","MOUNTING /dev/medusa","HANDSHAKE OK","ACCESS GRANTED"];
 var t=setInterval(function(){p+=ri(6,18);if(p>100)p=100;bar.style.width=p+"%";$("bh").textContent=rh(8)+" "+rh(8)+" "+rh(8);$("bt").textContent=steps[Math.min(4,p/22|0)];if(p>=100){clearInterval(t);setTimeout(end,150)}},60);
 function end(){b.classList.add("gone");setTimeout(function(){b.remove()},380)}
 b.onclick=end;
})();

/* ---------- helpers for rendering ---------- */
function setHTML(el,html){if(el._h!==html){el._h=html;el.innerHTML=html}}
function fmtUp(s){var d=s/86400|0,h=s%86400/3600|0,m=s%3600/60|0;return(d?d+"d ":"")+h+"h "+m+"m "+(s%60)+"s"}
var shown={};
function setStat(k,v){var el=qs('[data-s="'+k+'"]');if(!el)return;var n=el.firstChild;if(shown[k]===v)return;var from=shown[k]||0;shown[k]=v;el.classList.remove("hit");void el.offsetWidth;el.classList.add("hit");var t0=performance.now(),dur=600;(function f(t){var k2=Math.min(1,(t-t0)/dur);n.textContent=Math.round(from+(v-from)*k2).toLocaleString();if(k2<1)requestAnimationFrame(f)})(t0)}

/* ---------- render ---------- */
function render(){
 var s=ST;if(!s)return;
 var led=$("led");led.classList.toggle("off",!s.online);$("ledt").textContent=s.online?"BOT ONLINE":"BOT OFFLINE";
 $("who").textContent="@"+s.me.username;
 $("pwwarn").style.display=s.default_pw?"block":"none";
 var groups=s.chats.filter(function(c){return c.type!=="channel"}).length,chn=s.chats.length-groups;
 $("mini").innerHTML="NODE "+esc(String(s.me.id||""))+"<br>"+s.chats.length+" CHATS<br>"+(s.paused?"⏸ PAUSED":"▶ RUNNING");
 if(view==="dash"){
  setStat("groups",groups);setStat("channels",chn);setStat("allowed",s.chats.filter(function(c){return c.allowed}).length);setStat("autos",s.autos.length);
  setStat("ok",s.ok);setStat("fail",s.fail);setStat("queue",s.queue);setStat("pend",s.pending_delete);
  var r=$("sw-run");if(document.activeElement!==r)r.checked=!s.paused;$("sw-run-t").textContent=s.paused?"PAUSED":"RUNNING";
  var pr=$("sw-promo");if(document.activeElement!==pr)pr.checked=s.promo;$("sw-promo-t").textContent=s.promo?"ON":"OFF";
  if(document.activeElement!==$("gap"))$("gap").value=s.gap;
  $("up").textContent=fmtUp(s.uptime);$("warns").textContent=s.warns;
 }
 if(view==="groups")renderGroups();
 if(view==="auto")renderAutos();
 if(view==="bc")renderBc();
 if(view==="react")renderReact();
 if(view==="mod")renderModChats();
 if(view==="adm")renderAdmins();
 if(view==="sys")renderInfo();
}
function renderGroups(){
 var q=$("gq").value.trim().toLowerCase(),list=ST.chats.slice().sort(function(a,b){return a.title.toLowerCase()<b.title.toLowerCase()?-1:1});
 if(q)list=list.filter(function(c){return c.title.toLowerCase().indexOf(q)>-1||c.id.indexOf(q)>-1});
 setHTML($("glist"),list.length?list.map(function(c){
  return '<div class="row"><span class="ico">'+(c.type==="channel"?"📢":"👥")+'</span><div class="ti"><b>'+esc(c.title)+'</b><small>'+esc(c.id)+' · '+esc(c.type)+'</small></div>'+
  '<label class="sw"><input type="checkbox" data-chg="allow" data-id="'+esc(c.id)+'"'+(c.allowed?" checked":"")+'><span></span>AUTO</label>'+
  '<label class="sw red"><input type="checkbox" data-chg="mute" data-id="'+esc(c.id)+'"'+(c.muted?" checked":"")+'><span></span>MUTE</label>'+
  '<button class="b sm c" data-act="gsend" data-id="'+esc(c.id)+'">MSG</button><button class="b sm r" data-act="gleave" data-id="'+esc(c.id)+'">LEAVE</button><button class="b sm" data-act="gforget" data-id="'+esc(c.id)+'" title="তালিকা থেকে সরান">✕</button></div>'}).join(""):'<div class="muted">কোনো চ্যাট নেই — বটকে গ্রুপে যোগ করে একটা মেসেজ দিন।</div>');
}
function renderAutos(){
 setHTML($("alist"),ST.autos.length?ST.autos.map(function(a){
  return '<div class="row"><span class="ico">⏱</span><div class="ti"><b>#'+a.id+' · '+esc(a.title)+'</b><small>every '+esc(a.human)+' · '+a.buttons+' btn · '+a.targets+' chats</small></div>'+
  '<button class="b sm c" data-act="aprev" data-id="'+a.id+'">PREVIEW</button><button class="b sm" data-act="aevery" data-id="'+a.id+'" data-v="'+a.every/60+'">TIME</button><button class="b sm r" data-act="adel" data-id="'+a.id+'">DEL</button></div>'}).join(""):'<div class="muted">কোনো অটো মেসেজ নেই।</div>');
}
function renderBc(){
 var n=ST.chats.filter(function(c){return !c.muted}).length;$("bc-n").textContent=n;
 var b=ST.bcast,done=b.ok+b.fail,pct=b.total?Math.round(done/b.total*100):0;
 $("b-bar").style.width=pct+"%";$("b-st").textContent=b.running?("SENDING… "+done+"/"+b.total+"  ✔"+b.ok+"  ✖"+b.fail):(b.total?("DONE  ✔"+b.ok+"  ✖"+b.fail):"IDLE");
}
function renderReact(){
 setHTML($("elist"),ST.emojis.length?ST.emojis.map(function(e){return '<span class="chip" data-act="edel" data-e="'+esc(e)+'">'+esc(e)+'</span>'}).join(""):'<span class="muted">খালি</span>');
 var k=Object.keys(ST.keywords);
 setHTML($("klist"),k.length?k.map(function(w){return '<div class="row"><b style="flex:1">'+esc(w)+'</b><span class="ico">'+esc(ST.keywords[w])+'</span><button class="b sm r" data-act="kdel" data-w="'+esc(w)+'">DEL</button></div>'}).join(""):'<div class="muted">কোনো নিয়ম নেই</div>');
}
function renderModChats(){
 var sel=$("m-chat"),cur=sel.value,html=ST.chats.filter(function(c){return c.type!=="channel"}).map(function(c){return '<option value="'+esc(c.id)+'">'+esc(c.title)+' ('+esc(c.id)+')</option>'}).join("")||'<option value="">— no groups —</option>';
 if(sel._h!==html){sel._h=html;sel.innerHTML=html;if(cur)sel.value=cur}
}
function renderAdmins(){
 setHTML($("adlist"),ST.owners.map(function(a){return '<div class="row"><span class="ico">👑</span><b style="flex:1">'+a+'</b><small>OWNER</small></div>'}).join("")+
  ST.admins.map(function(a){return '<div class="row"><span class="ico">🛡</span><b style="flex:1">'+a+'</b><button class="b sm r" data-act="addel" data-id="'+a+'">REMOVE</button></div>'}).join(""));
}
function renderInfo(){
 setHTML($("info"),[["BOT","@"+ST.me.username],["BOT ID",ST.me.id],["PANEL",ST.panel||location.origin],["UPTIME",fmtUp(ST.uptime)],["OWNERS",ST.owners.length],["EXTRA ADMINS",ST.admins.length]].map(function(x){return '<div class="kv"><span>'+x[0]+'</span><b>'+esc(x[1])+'</b></div>'}).join(""));
}

/* ---------- radar + spark ---------- */
var rad=$("radar"),rc=rad.getContext("2d"),ang=0;
function hash(s){var h=0;for(var i=0;i<s.length;i++)h=(h*31+s.charCodeAt(i))|0;return h}
function drawRadar(){
 if(view==="dash"){
  var w=rad.width=rad.clientWidth,h=rad.height=230,cx0=w/2,cy=h/2,R=Math.min(w,h)/2-6;
  rc.clearRect(0,0,w,h);rc.strokeStyle="rgba(0,255,156,.35)";rc.lineWidth=1;
  for(var i=1;i<=4;i++){rc.beginPath();rc.arc(cx0,cy,R*i/4,0,7);rc.stroke()}
  rc.beginPath();rc.moveTo(cx0-R,cy);rc.lineTo(cx0+R,cy);rc.moveTo(cx0,cy-R);rc.lineTo(cx0,cy+R);rc.stroke();
  ang+=.09;
  var g=rc.createConicGradient?rc.createConicGradient(ang,cx0,cy):null;
  if(g){g.addColorStop(0,"rgba(0,255,156,.65)");g.addColorStop(.12,"rgba(0,255,156,0)");g.addColorStop(1,"rgba(0,255,156,0)");rc.fillStyle=g;rc.beginPath();rc.arc(cx0,cy,R,0,7);rc.fill()}
  rc.strokeStyle="#00ff9c";rc.beginPath();rc.moveTo(cx0,cy);rc.lineTo(cx0+Math.cos(ang)*R,cy+Math.sin(ang)*R);rc.stroke();
  if(ST)ST.chats.forEach(function(c){var hh=hash(c.id),a=(hh%3600)/3600*6.2832,d=.25+(((hh>>8)&255)/255)*.72,x=cx0+Math.cos(a)*R*d,y=cy+Math.sin(a)*R*d,diff=((ang-a)%6.2832+6.2832)%6.2832,glow=Math.max(0,1-diff/2.2);rc.fillStyle=c.muted?"rgba(255,46,99,"+(.35+glow*.65)+")":(c.allowed?"rgba(0,240,255,"+(.35+glow*.65)+")":"rgba(0,255,156,"+(.25+glow*.7)+")");rc.beginPath();rc.arc(x,y,2.5+glow*3.5,0,7);rc.fill()});
 }
 requestAnimationFrame(drawRadar);
}
drawRadar();
function drawSpark(){
 var c=$("spark");if(!c)return;var w=c.width=c.clientWidth,h=c.height=120,rc2=c.getContext("2d");rc2.clearRect(0,0,w,h);
 var mx=Math.max.apply(null,rates.concat([1])),n=rates.length,bw=w/60;
 rates.forEach(function(v,i){var bh=v/mx*(h-14);rc2.fillStyle=i===n-1?"#00f0ff":"#00ff9c";rc2.fillRect(w-(n-i)*bw+1,h-bh-2,bw-2,bh)});
 $("rate").textContent="+"+(rates[n-1]||0)+" reactions / 2s   (peak "+mx+")";
}

/* ---------- polling ---------- */
var fails=0;
function poll(){
 return fetch("/api/state?after="+seq,{headers:{"X-Req":"1"}}).then(function(r){if(r.status===401){location.reload();throw 0}return r.json()}).then(function(s){
  fails=0;ST=s;
  if(lastOk!==null){rates.push(Math.max(0,s.ok-lastOk));if(rates.length>60)rates.shift()}lastOk=s.ok;
  s.log.forEach(function(l){logLine(l)});seq=s.log_seq;
  render();if(view==="dash")drawSpark();
 }).catch(function(e){if(e===0)return;fails++;if(fails>1){$("led").classList.add("off");$("ledt").textContent="LINK LOST"}});
}
function logLine(l){var d=document.createElement("div"),el=$("log");d.className=l[2][0];d.textContent=new Date(l[1]*1000).toTimeString().slice(0,8)+" "+l[2].slice(0,4)+" "+l[3];el.appendChild(d);while(el.children.length>150)el.firstChild.remove();el.scrollTop=el.scrollHeight}
setInterval(poll,2000);poll();
setInterval(function(){$("clk").textContent=new Date().toTimeString().slice(0,8)},250);
(function(){var t="";for(var i=0;i<16;i++)t+="NODE "+ri(11,223)+"."+ri(0,255)+"."+ri(0,255)+"."+ri(1,255)+" <i>"+["SECURE","ENCRYPTED","ROUTED","PROXY OK","MONITORED"][ri(0,5)]+"</i> ◆ ";$("tk").innerHTML=t})();

/* ---------- events ---------- */
function fileB64(inp){return new Promise(function(res,rej){var f=inp.files&&inp.files[0];if(!f)return res(null);if(f.size>15*1024*1024)return rej(new Error("ফাইল ১৫MB-এর বেশি"));var r=new FileReader();r.onload=function(){res({name:f.name,mime:f.type,b64:String(r.result).split(",")[1]||""})};r.onerror=function(){rej(new Error("ফাইল পড়া যায়নি"))};r.readAsDataURL(f)})}
function ask(title,text,ok,danger){return modal({title:title,text:text,ok:ok||"CONFIRM",danger:danger})}

document.addEventListener("change",function(e){
 var t=e.target,k=t.dataset&&t.dataset.chg;
 if(k==="allow")act("chat",{id:t.dataset.id,allowed:t.checked});
 else if(k==="mute")act("chat",{id:t.dataset.id,muted:t.checked});
 else if(t.id==="sw-run")act("settings",{paused:!t.checked});
 else if(t.id==="sw-promo")act("settings",{promo:t.checked});
});
$("gap").addEventListener("keydown",function(e){if(e.key==="Enter")$("gapb").click()});
$("gapb").onclick=function(){act("settings",{gap:$("gap").value})};
$("gq").oninput=function(){renderGroups()};
$("out").onclick=function(){fetch("/api/logout",{method:"POST",headers:{"Content-Type":"application/json","X-Req":"1"},body:"{}"}).then(function(){location.reload()})};

document.addEventListener("click",function(e){
 var t=e.target.closest("[data-act]");if(!t)return;var a=t.dataset.act,id=t.dataset.id;
 if(a==="allall")ask("ALLOW ALL","সব গ্রুপ/চ্যানেলে অটো মেসেজ চালু হবে।","ALLOW").then(function(r){if(r)act("chat_all",{allowed:true})});
 else if(a==="blockall")ask("BLOCK ALL","সব চ্যাটে অটো মেসেজ বন্ধ হবে।","BLOCK",1).then(function(r){if(r)act("chat_all",{allowed:false})});
 else if(a==="gsend")modal({title:"SEND MESSAGE",text:"এই চ্যাটে বট মেসেজ পাঠাবে",input:1,multi:1,html:1,ok:"SEND"}).then(function(r){if(r&&r.v.trim())act("chat_send",{id:id,text:r.v,html:r.html})});
 else if(a==="gleave")ask("LEAVE CHAT","বট এই চ্যাট ছেড়ে চলে যাবে।","LEAVE",1).then(function(r){if(r)act("chat_leave",{id:id})});
 else if(a==="gforget")ask("REMOVE","শুধু তালিকা থেকে সরানো হবে (বট ছাড়বে না, কোনো মেসেজ এলে আবার আসবে)।","REMOVE").then(function(r){if(r)act("chat_forget",{id:id})});
 else if(a==="aprev")act("auto_preview",{id:id});
 else if(a==="aevery")modal({title:"CHANGE INTERVAL",text:"মিনিট (30) বা ঘণ্টা.মিনিট (1.5)",input:1,value:t.dataset.v,ok:"SET"}).then(function(r){if(r)act("auto_every",{id:id,every:r.v})});
 else if(a==="adel")ask("DELETE #"+id,"এই অটো মেসেজ মুছে যাবে।","DELETE",1).then(function(r){if(r)act("auto_del",{id:id})});
 else if(a==="edel")act("emoji",{emojis:t.dataset.e,remove:true});
 else if(a==="kdel")act("keyword",{word:t.dataset.w,remove:true});
 else if(a==="addel")ask("REMOVE ADMIN",id,"REMOVE",1).then(function(r){if(r)act("admin",{id:id,remove:true})});
});

/* auto form */
var intervals=[["10","10m"],["15","15m"],["20","20m"],["30","30m"],["40","40m"],["50","50m"],["1.0","1h"],["1.5","1.5h"],["2.0","2h"],["3.0","3h"],["6.0","6h"],["12.0","12h"],["24.0","24h"]];
$("a-chips").innerHTML=intervals.map(function(i){return '<span class="chip t" data-iv="'+i[0]+'">'+i[1]+'</span>'}).join("");
$("a-chips").addEventListener("click",function(e){var c=e.target.closest("[data-iv]");if(!c)return;$("a-every").value=c.dataset.iv;qa(".chip.t",$("a-chips")).forEach(function(x){x.classList.toggle("sel",x===c)})});
$("a-save").onclick=function(){
 fileB64($("a-file")).then(function(f){return act("auto_add",{text:$("a-text").value,html:$("a-html").checked,file:f,every:$("a-every").value,buttons:$("a-btn").value})}).then(function(){$("a-text").value="";$("a-btn").value="";$("a-file").value=""}).catch(function(e){if(e&&!e.shown)toast(e.message,1)});
};
$("b-go").onclick=function(){
 ask("🚀 BROADCAST","মেসেজটি সব চ্যাটে পাঠানো হবে। নিশ্চিত?","SEND NOW",1).then(function(r){if(!r)return;
  fileB64($("b-file")).then(function(f){return act("broadcast",{text:$("b-text").value,html:$("b-html").checked,file:f,buttons:$("b-btn").value})}).then(function(){$("b-text").value="";$("b-file").value=""}).catch(function(e){if(e&&!e.shown)toast(e.message,1)})});
};
$("e-add").onclick=function(){act("emoji",{emojis:$("e-in").value}).then(function(){$("e-in").value=""}).catch(function(){})};
$("k-add").onclick=function(){act("keyword",{word:$("k-w").value,emoji:$("k-e").value}).then(function(){$("k-w").value="";$("k-e").value=""}).catch(function(){})};
$("ad-add").onclick=function(){act("admin",{id:$("ad-in").value}).then(function(){$("ad-in").value=""}).catch(function(){})};

/* moderation */
var acts=[["ban","BAN"],["unban","UNBAN"],["kick","KICK"],["mute","MUTE"],["unmute","UNMUTE"],["warn","WARN"],["warns","WARNS"],["unwarn","UNWARN"],["pin","PIN"],["unpin","UNPIN"],["del","DELETE MSG"]],mact="ban";
$("m-acts").innerHTML=acts.map(function(a){return '<button class="b sm'+(a[0]===mact?" sel":"")+'" data-ma="'+a[0]+'">'+a[1]+'</button>'}).join("");
function mshow(){var u=["ban","unban","kick","mute","unmute","warn","warns","unwarn"].indexOf(mact)>-1;$("m-user").style.display=u?"":"none";$("m-min").style.display=mact==="mute"?"":"none";$("m-msg").style.display=u?"none":""}
$("m-acts").addEventListener("click",function(e){var b=e.target.closest("[data-ma]");if(!b)return;mact=b.dataset.ma;qa("#m-acts .b").forEach(function(x){x.classList.toggle("sel",x===b)});mshow()});mshow();
$("m-go").onclick=function(){
 var d={chat:$("m-chat").value,action:mact,user:$("m-u").value,minutes:$("m-m").value,msg:$("m-i").value};
 var danger=["ban","kick","mute","del"].indexOf(mact)>-1;
 (danger?ask(mact.toUpperCase(),"চালাবেন?","EXECUTE",1):Promise.resolve({})).then(function(r){if(r)act("mod",d).catch(function(){})});
};

/* terminal */
var hist=[],hi=0;
["/help","/stats","/groups","/admins","/reactions","/auto_list","/pause","/resume","/promo on","/promo off"].forEach(function(c){var s=document.createElement("span");s.className="chip t";s.textContent=c;s.onclick=function(){$("tin").value=c;run()};$("tchips").appendChild(s)});
function tp(cls,txt){var d=document.createElement("div");d.className=cls;d.textContent=txt;$("tout").appendChild(d);$("tout").scrollTop=$("tout").scrollHeight}
tp("","MEDUSA TERMINAL — type /help");
function run(){var v=$("tin").value.trim();if(!v)return;hist.push(v);hi=hist.length;$("tin").value="";tp("cmd","root@medusa:~# "+v);
 api("console",{line:v}).then(function(j){tp("",j.out);poll()}).catch(function(e){if(e)tp("err","ERR: "+e.message)})}
$("tin").addEventListener("keydown",function(e){if(e.key==="Enter")run();else if(e.key==="ArrowUp"&&hi>0){this.value=hist[--hi];e.preventDefault()}else if(e.key==="ArrowDown"){this.value=hi<hist.length-1?hist[++hi]:"";hi=Math.min(hi,hist.length)}});

/* system */
$("s-bk").onclick=function(){act("backup")};
$("s-pg").onclick=function(){ask("DELETE TRACKED MESSAGES","বটের পাঠানো সব ট্র্যাক করা অটো/প্রোমো/ব্রডকাস্ট মেসেজ এখনই ডিলিট হবে।","DELETE",1).then(function(r){if(r)act("purge")})};
$("s-rs").onclick=function(){var f=$("s-rf").files[0];if(!f)return toast("data.json বাছাই করুন",1);var r=new FileReader();r.onload=function(){var data;try{data=JSON.parse(r.result)}catch(x){return toast("JSON ভুল",1)}ask("RESTORE","বর্তমান ডেটা মুছে এই ফাইলের ডেটা বসবে।","RESTORE",1).then(function(k){if(k)act("restore",{data:data}).catch(function(){})})};r.readAsText(f)};
$("p-go").onclick=function(){if($("p-n").value!==$("p-r").value)return toast("নতুন পাসওয়ার্ড মেলেনি",1);act("password",{old:$("p-o").value,new:$("p-n").value}).then(function(){$("p-o").value=$("p-n").value=$("p-r").value=""}).catch(function(){})};

var v0=store("view");if(v0&&$("v-"+v0))show(v0);
})();
</script>
</body>
</html>
'''

# ───────────────────────── main ─────────────────────────
def main():
    load_config()
    load_db()
    handler = RotatingFileHandler(LOG_FILE, maxBytes=500000, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    server_mode = "PORT" in os.environ
    if server_mode:
        log.addHandler(logging.StreamHandler(sys.stdout))  # show errors in Render Logs
    ring = RingHandler()
    ring.setLevel(logging.INFO)
    log.addHandler(ring)
    log.setLevel(logging.INFO)

    res = api("getMe")
    if not res.get("ok"):
        sys.exit("সংযোগ হয়নি: %s\nইন্টারনেট দেখুন। টোকেন ভুল হলে config.json মুছে আবার চালান।"
                 % res.get("description"))
    ME.update(res["result"])
    if server_mode:
        restore()
    hold_after_start()
    api("deleteWebhook")  # polling does not work while a webhook is set
    stats["online"] = True
    for target in (poller, react_worker, scheduler):
        threading.Thread(target=target, daemon=True).start()
    if server_mode:
        return run_server()
    start_web()  # panel also runs on Termux / PC: open the address shown on screen
    sys.stdout.write("\033[?1049h\033[?25l")
    try:
        ui()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        sys.stdout.write("\033[0m\033[?25h\033[?1049l")


if __name__ == "__main__":
    main()