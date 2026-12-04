#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Premium Reaction Bot — Python standard library only (Termux friendly)."""
import hashlib
import json
import logging
import os
import queue
import random
import re
import shutil
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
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
        stop.wait(0.1)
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
        with lock:
            now = time.time()
            DB["autos"].append({
                "id": DB["next_id"], "source": s["source"], "title": s["title"],
                "every": s["every"], "buttons": s["buttons"],
                "last": {k: now for k, c in DB["chats"].items() if c["allowed"]}})
            DB["next_id"] += 1
            save()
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


def upload(method, field, fields, content):
    boundary = "----bot%d" % random.randrange(10 ** 12)
    body = b""
    for k, v in fields.items():
        body += ('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
                 % (boundary, k, v)).encode()
    body += ('--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\n'
             'Content-Type: application/json\r\n\r\n' % (boundary, field, BACKUP_NAME)).encode()
    body += content + ("\r\n--%s--\r\n" % boundary).encode()
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/%s" % (CFG["token"], method), body,
        {"Content-Type": "multipart/form-data; boundary=" + boundary})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except Exception as e:
        return {"ok": False, "description": type(e).__name__}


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


class Health(BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()

    def do_GET(self):
        self.do_HEAD()
        self.wfile.write(b"REACTION BOT is running")

    def log_message(self, *args):
        pass


def self_ping(url):
    while not stop.wait(600):
        try:
            urllib.request.urlopen(url, timeout=30).close()
        except Exception as e:
            log.warning("ping: %s", type(e).__name__)


def run_server():
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ["PORT"])), Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = os.environ.get("RENDER_EXTERNAL_URL")
    if url:
        threading.Thread(target=self_ping, args=(url,), daemon=True).start()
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
