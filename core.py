"""Anime Search Bot - core logic (no Telegram dependency).

Caption parsing, database (SQLite locally, Postgres when DATABASE_URL is set),
search, suggest and the card design.
"""
import html
import json
import os
import random
import re
import sqlite3
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path

try:
    import psycopg2
    import psycopg2.extras
except ImportError:  # only needed when DATABASE_URL is used
    psycopg2 = None


# ───────────────────────── env ─────────────────────────
def load_env(path=".env"):
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


# ───────────────────────── text helpers ─────────────────────────
def esc(s):
    return html.escape(str(s or ""), quote=False)


def norm(s):
    s = re.sub(r"[^\w\s]", " ", (s or "").lower())
    return re.sub(r"\s+", " ", s).strip()


# ───────────────────────── caption parser ─────────────────────────
FIELD_RE = re.compile(
    r"^(season|episodes?|quality|language|audio\s*track|runtime|g[ae]nres?|movie)\b\s*[:\-–=]*\s*(.*)$",
    re.I,
)
TITLE_PREFIX = re.compile(r"^(title|name)\s*[:\-–=]+\s*", re.I)
NEEDS_DIGIT = {"season", "episodes", "movie"}


def parse_caption(text):
    """Return dict: title, type (movie/season/None), movie, season, episodes,
    quality, language, runtime, genres."""
    data = {}
    seen_field = False
    for raw in (text or "").splitlines():
        line = re.sub(r"^[^\w]+", "", raw.strip()).strip()
        if not line:
            continue
        m = FIELD_RE.match(line)
        if m:
            key = re.sub(r"\s+", "", m.group(1).lower())
            val = m.group(2).strip().rstrip(",").strip()
            key = {"episode": "episodes", "audiotrack": "language",
                   "genre": "genres", "ganre": "genres", "ganres": "genres"}.get(key, key)
            if key in NEEDS_DIGIT and not re.match(r"\d", val):
                m = None  # e.g. a title like "Season of Love"
            else:
                seen_field = True
                if val and key not in data:
                    data[key] = val
                continue
        if not seen_field and "title" not in data:
            data["title"] = TITLE_PREFIX.sub("", line).strip()
    if not data.get("title"):
        for raw in (text or "").splitlines():
            line = re.sub(r"^[^\w]+", "", raw.strip()).strip()
            if line and not FIELD_RE.match(line):
                data["title"] = TITLE_PREFIX.sub("", line).strip()
                break
        else:
            data["title"] = "Unknown"
    # Movie নাকি Season: কখনো জিজ্ঞাসা করা হয় না, লেখা দেখে নিজেই ঠিক করে
    mm = re.search(r"\bmovie\b\s*[-:–=]*\s*(\d+)", text or "", re.I)
    rt = data.get("runtime", "")
    if "movie" in data:
        kind = "movie"
    elif "season" in data or "episodes" in data:
        kind = "season"
    elif mm or re.search(r"\bmovie\b", data["title"], re.I):
        kind = "movie"
    elif re.search(r"\b\d+\s*h\b|\b\d{2,3}\s*min", rt, re.I) and not re.search(r"per\s*ep", rt, re.I):
        kind = "movie"
    else:
        kind = "season"
    if kind == "movie":
        data.setdefault("movie", mm.group(1) if mm else "01")
    data["type"] = kind
    return data


# ───────────────────────── card design ─────────────────────────
ICONS = {"movie": "🎬", "season": "🍿", "episodes": "📺", "quality": "💎",
         "language": "🎧", "runtime": "⏱", "genres": "🎭"}
LINE = "━━━━━━━━━━━━━━━━━━━━━━━"


def build_caption(a, icons=True, powered_by="", powered_url=""):
    def row(key, label, value):
        mark = ICONS[key] if icons else "•"
        return f"{mark} {label}: {esc(value)}"

    rows = []
    if a["type"] == "movie":
        mark = ICONS["movie"] if icons else "•"
        rows.append(f"{mark} Movie - {esc(a['movie'])}" if a.get("movie") else f"{mark} Movie")
    else:
        if a.get("season"):
            rows.append(row("season", "Season", a["season"]))
        if a.get("episodes"):
            rows.append(row("episodes", "Episodes", a["episodes"]))
    for key, label in (("quality", "Quality"), ("language", "Language"),
                       ("runtime", "Runtime"), ("genres", "Genres")):
        if a.get(key):
            rows.append(row(key, label, a[key]))

    body = f"{LINE}\n" + "\n".join(rows) + f"\n{LINE}"
    out = f"<b>Title:- {esc(a['title'])}</b>\n\n<blockquote><b>{body}</b></blockquote>"
    if powered_by:
        name = esc(powered_by)
        if powered_url:
            name = f'<a href="{html.escape(powered_url, quote=True)}">{name}</a>'
        out += f"\n\n<blockquote><b>ᴘᴏᴡᴇʀᴇᴅ ʙʏ: {name}</b></blockquote>"
    return out[:1024]


# ───────────────────────── suggest parser ─────────────────────────
GENERIC_SUGGEST = {"suggest", "suggests", "suggest me", "suggests me", "anime suggest",
                   "anime suggests", "suggest anime", "suggests anime", "suggest me anime"}


def parse_suggest(text):
    """None = not a suggest message, "" = random any, "action" = genre."""
    t = norm(text)
    if t in GENERIC_SUGGEST:
        return ""
    m = re.match(r"^suggests? (.+)$", t)
    if not m:
        return None
    g = re.sub(r"^(me|some|an|a)\s+", "", m.group(1))
    g = re.sub(r"\s+anime$", "", g).strip()
    return "" if g in ("", "anime") else g


# ───────────────────────── database ─────────────────────────
SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS anime(
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, type TEXT, movie TEXT, season TEXT,
  episodes TEXT, quality TEXT, language TEXT, runtime TEXT, genres TEXT,
  photo_id TEXT, link TEXT, src_chat INTEGER, src_msg INTEGER,
  created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS keywords(anime_id INTEGER, kw TEXT);
CREATE INDEX IF NOT EXISTS kw_idx ON keywords(kw);
CREATE TABLE IF NOT EXISTS channels(chat_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS groups_allowed(chat_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS pending(
  id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, photo_id TEXT, caption TEXT,
  post_link TEXT, src_chat INTEGER, src_msg INTEGER, data TEXT, status TEXT DEFAULT 'new',
  filters TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS admins(user_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""
PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS anime(
  id SERIAL PRIMARY KEY, title TEXT, type TEXT, movie TEXT, season TEXT,
  episodes TEXT, quality TEXT, language TEXT, runtime TEXT, genres TEXT,
  photo_id TEXT, link TEXT, src_chat BIGINT, src_msg BIGINT,
  created TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS keywords(anime_id INTEGER, kw TEXT);
CREATE INDEX IF NOT EXISTS kw_idx ON keywords(kw);
CREATE TABLE IF NOT EXISTS channels(chat_id BIGINT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS groups_allowed(chat_id BIGINT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS pending(
  id SERIAL PRIMARY KEY, owner BIGINT, photo_id TEXT, caption TEXT,
  post_link TEXT, src_chat BIGINT, src_msg BIGINT, data TEXT, status TEXT DEFAULT 'new',
  filters TEXT, created TIMESTAMP DEFAULT now());
CREATE TABLE IF NOT EXISTS admins(user_id BIGINT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""
ACTIVE = ("ask_title", "ask_type", "ask_filters", "ask_link")
RETRY = (psycopg2.OperationalError, psycopg2.InterfaceError) if psycopg2 else ()


def split_filters(text):
    seen, out = set(), []
    for part in re.split(r"[,\n،]+", text or ""):
        k = norm(part)
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out


class DB:
    """SQLite by default; Postgres (Neon/Supabase) when `url` is given."""

    def __init__(self, path="anime.db", url=None):
        self.url, self.path, self.pg = url, path, bool(url)
        self.lock = threading.RLock()
        self._connect()
        for stmt in (PG_SCHEMA if self.pg else SQLITE_SCHEMA).split(";"):
            if stmt.strip():
                self._run(stmt)

    # -- low level --
    def _connect(self):
        if self.pg:
            if psycopg2 is None:
                raise RuntimeError("DATABASE_URL সেট করা আছে কিন্তু psycopg2-binary ইন্সটল নেই।")
            self.c = psycopg2.connect(self.url, connect_timeout=15,
                                      cursor_factory=psycopg2.extras.RealDictCursor)
            self.c.autocommit = True
        else:
            self.c = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
            self.c.row_factory = sqlite3.Row

    def _run(self, sql, params=(), fetch=None):
        """fetch: None | 'all' | 'one' | 'rows' | 'id'"""
        if self.pg:
            sql = sql.replace("?", "%s")
            if fetch == "id":
                sql += " RETURNING id"
        with self.lock:
            for attempt in (1, 2):
                try:
                    cur = self.c.cursor()
                    cur.execute(sql, params)
                    if fetch == "all":
                        return [dict(r) for r in cur.fetchall()]
                    if fetch == "one":
                        r = cur.fetchone()
                        return dict(r) if r else None
                    if fetch == "rows":
                        return cur.rowcount
                    if fetch == "id":
                        return cur.fetchone()["id"] if self.pg else cur.lastrowid
                    return None
                except RETRY:
                    if attempt == 2:
                        raise
                    try:
                        self.c.close()
                    except Exception:
                        pass
                    self._connect()

    # -- channels / groups --
    def add_channel(self, cid):
        self._run("INSERT INTO channels(chat_id) VALUES(?) ON CONFLICT DO NOTHING", (cid,))

    def remove_channel(self, cid):
        self._run("DELETE FROM channels WHERE chat_id=?", (cid,))

    def channels(self):
        return [r["chat_id"] for r in self._run("SELECT chat_id FROM channels", fetch="all")]

    def has_channel(self, cid):
        return self._run("SELECT 1 AS x FROM channels WHERE chat_id=?", (cid,), "one") is not None

    def allow_group(self, cid):
        self._run("INSERT INTO groups_allowed(chat_id) VALUES(?) ON CONFLICT DO NOTHING", (cid,))

    def disallow_group(self, cid):
        self._run("DELETE FROM groups_allowed WHERE chat_id=?", (cid,))

    def group_allowed(self, cid):
        return self._run("SELECT 1 AS x FROM groups_allowed WHERE chat_id=?", (cid,), "one") is not None

    # -- pending queue --
    def source_seen(self, chat, msg):
        if chat is None or msg is None:
            return False
        q = "SELECT 1 AS x FROM {} WHERE src_chat=? AND src_msg=?"
        return bool(self._run(q.format("pending"), (chat, msg), "one")
                    or self._run(q.format("anime"), (chat, msg), "one"))

    def add_pending(self, owner, photo_id, caption, post_link, src_chat, src_msg):
        return self._run(
            "INSERT INTO pending(owner,photo_id,caption,post_link,src_chat,src_msg,data) VALUES(?,?,?,?,?,?,?)",
            (owner, photo_id, caption, post_link, src_chat, src_msg,
             json.dumps(parse_caption(caption), ensure_ascii=False)), "id")

    @staticmethod
    def _pending(row):
        if not row:
            return None
        p = dict(row)
        p["data"] = json.loads(p["data"] or "{}")
        p["filters"] = json.loads(p["filters"]) if p["filters"] else []
        return p

    def get_pending(self, pid):
        return self._pending(self._run("SELECT * FROM pending WHERE id=?", (pid,), "one"))

    def active(self, owner):
        q = ",".join("?" * len(ACTIVE))
        return self._pending(self._run(
            f"SELECT * FROM pending WHERE owner=? AND status IN ({q}) ORDER BY id LIMIT 1",
            (owner, *ACTIVE), "one"))

    def next_new(self, owner):
        return self._pending(self._run(
            "SELECT * FROM pending WHERE owner=? AND status='new' ORDER BY id LIMIT 1", (owner,), "one"))

    def count_waiting(self, owner):
        return self._run("SELECT COUNT(*) AS n FROM pending WHERE owner=? AND status='new'",
                         (owner,), "one")["n"]

    def update_pending(self, pid, status=None, data=None, filters=None):
        if status is not None:
            self._run("UPDATE pending SET status=? WHERE id=?", (status, pid))
        if data is not None:
            self._run("UPDATE pending SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False), pid))
        if filters is not None:
            self._run("UPDATE pending SET filters=? WHERE id=?", (json.dumps(filters, ensure_ascii=False), pid))

    def add_anime(self, d, photo_id, link, src_chat, src_msg, filters):
        aid = self._run(
            "INSERT INTO anime(title,type,movie,season,episodes,quality,language,runtime,genres,"
            "photo_id,link,src_chat,src_msg) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (d.get("title"), d.get("type"), d.get("movie"), d.get("season"), d.get("episodes"),
             d.get("quality"), d.get("language"), d.get("runtime"), d.get("genres"),
             photo_id, link, src_chat, src_msg), "id")
        for k in set(filters or []) | {norm(d.get("title"))}:
            if k:
                self._run("INSERT INTO keywords(anime_id, kw) VALUES(?,?)", (aid, k))
        return aid

    def finish(self, pid, link):
        p = self.get_pending(pid)
        aid = self.add_anime(p["data"], p["photo_id"], link, p["src_chat"], p["src_msg"], p["filters"])
        self._run("UPDATE pending SET status='done' WHERE id=?", (pid,))
        return aid

    def exists_same(self, title, season, movie, link):
        return self._run(
            "SELECT id FROM anime WHERE lower(title)=lower(?) AND COALESCE(season,'')=? "
            "AND COALESCE(movie,'')=? AND COALESCE(link,'')=? LIMIT 1",
            (title or "", season or "", movie or "", link or ""), "one") is not None

    # -- anime --
    def get_anime(self, aid):
        return self._run("SELECT * FROM anime WHERE id=?", (aid,), "one")

    def find_by_title(self, title):
        return self._run("SELECT * FROM anime WHERE lower(title)=lower(?) ORDER BY id DESC LIMIT 1",
                         (title or "",), "one")

    def keywords_of(self, aid):
        return [r["kw"] for r in self._run("SELECT kw FROM keywords WHERE anime_id=?", (aid,), "all")]

    def delete_anime(self, aid):
        n = self._run("DELETE FROM anime WHERE id=?", (aid,), "rows")
        self._run("DELETE FROM keywords WHERE anime_id=?", (aid,))
        return n

    def list_anime(self, limit=20):
        return self._run("SELECT id,title,type,season,movie FROM anime ORDER BY id DESC LIMIT ?",
                         (limit,), "all")

    def count(self):
        return self._run("SELECT COUNT(*) AS n FROM anime", fetch="one")["n"]

    def _dup_groups(self, rows):
        groups = {}
        for r in rows:
            key = (norm(r["title"]), r["season"] or "", r["movie"] or "", r["type"])
            r["_key"] = key
            groups.setdefault(key, []).append(r["id"])
        return {k: ids for k, ids in groups.items() if len(ids) > 1}

    def library(self, view="all", q="", limit=1000):
        """Website library. view='dup' হলে একই নাম+season/movie যে anime ২+ বার আছে শুধু সেগুলো।
        Returns (rows, duplicate_count, total)."""
        kws = {}
        for r in self._run("SELECT anime_id, kw FROM keywords ORDER BY kw", fetch="all"):
            kws.setdefault(r["anime_id"], []).append(r["kw"])
        rows = self._run("SELECT id,title,type,season,movie FROM anime", fetch="all")
        total = len(rows)
        dups = self._dup_groups(rows)
        dup_ids = {i for ids in dups.values() for i in ids}
        first = {k: min(ids) for k, ids in dups.items()}

        def sk(r):
            digits = re.sub(r"\D", "", r["season"] or "")
            return (norm(r["title"]), int(digits) if digits else 0, r["id"])

        ql = (q or "").strip().lower()
        out = []
        for r in sorted(rows, key=sk):
            r["filters"] = kws.get(r["id"], [])
            r["dup"] = r["id"] in dup_ids
            r["original"] = first.get(r["_key"]) == r["id"]
            del r["_key"]
            if view == "dup" and not r["dup"]:
                continue
            if ql and ql not in r["title"].lower() and not any(ql in k for k in r["filters"]):
                continue
            out.append(r)
        return out[:limit], len(dup_ids), total

    def remove_duplicates(self):
        rows = self._run("SELECT id,title,type,season,movie FROM anime", fetch="all")
        removed = 0
        for ids in self._dup_groups(rows).values():
            for i in sorted(ids)[1:]:
                self.delete_anime(i)
                removed += 1
        return removed

    def find_anime(self, q="", limit=60):
        q = (q or "").strip().lower()
        if q:
            return self._run("SELECT id,title,type,season,movie FROM anime WHERE lower(title) LIKE ? "
                             "ORDER BY id DESC LIMIT ?", ("%" + q + "%", limit), "all")
        return self.list_anime(limit)

    # -- search / suggest --
    def search(self, text, limit=8, max_words=6):
        q = norm(text)
        if len(q) < 2:
            return []
        words = len(q.split())
        best = {}
        for r in self._run("SELECT anime_id, kw FROM keywords", fetch="all"):
            kw, score = r["kw"], 0
            if q == kw:
                score = 3
            elif words <= max_words and len(kw) >= 3 and re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", q):
                score = 2
            elif words <= max_words and len(q) >= 3 and re.search(rf"(?<!\w){re.escape(q)}(?!\w)", kw):
                score = 1
            if score and score > best.get(r["anime_id"], 0):
                best[r["anime_id"]] = score
        if not best:
            return []
        top = max(best.values())
        ids = [i for i, s in best.items() if s == top]
        marks = ",".join("?" * len(ids))
        season = (r"COALESCE(NULLIF(regexp_replace(season, '\D', '', 'g'), '')::int, 0)"
                  if self.pg else "CAST(season AS INTEGER)")
        rows = self._run(f"SELECT * FROM anime WHERE id IN ({marks}) ORDER BY title, {season}, id",
                         tuple(ids), "all")
        return rows[:limit]

    def random_anime(self, genre=""):
        if not genre:
            return self._run("SELECT * FROM anime ORDER BY RANDOM() LIMIT 1", fetch="one")
        g = norm(genre)
        pool = [r for r in self._run("SELECT * FROM anime WHERE genres IS NOT NULL", fetch="all")
                if re.search(rf"(?<!\w){re.escape(g)}", norm(r["genres"]))]
        return random.choice(pool) if pool else None

    # -- admins / settings --
    def add_admin(self, uid):
        self._run("INSERT INTO admins(user_id) VALUES(?) ON CONFLICT DO NOTHING", (uid,))

    def remove_admin(self, uid):
        return self._run("DELETE FROM admins WHERE user_id=?", (uid,), "rows")

    def admins(self):
        return [r["user_id"] for r in self._run("SELECT user_id FROM admins", fetch="all")]

    def groups(self):
        return [r["chat_id"] for r in self._run("SELECT chat_id FROM groups_allowed", fetch="all")]

    def set_setting(self, key, value):
        self._run("INSERT INTO settings(key, value) VALUES(?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))

    def get_setting(self, key):
        r = self._run("SELECT value FROM settings WHERE key=?", (key,), "one")
        return r["value"] if r else None

    def del_setting(self, key):
        self._run("DELETE FROM settings WHERE key=?", (key,))

    def stats(self):
        return {r["type"]: r["n"] for r in self._run(
            "SELECT type, COUNT(*) AS n FROM anime GROUP BY type", fetch="all")}

    # -- backup / restore --
    def export_all(self):
        kws = {}
        for r in self._run("SELECT anime_id, kw FROM keywords", fetch="all"):
            kws.setdefault(r["anime_id"], []).append(r["kw"])
        anime = []
        for r in self._run("SELECT * FROM anime ORDER BY id", fetch="all"):
            r.pop("created", None)
            r["keywords"] = kws.get(r.pop("id"), [])
            anime.append(r)
        return {"snac_backup": 1, "anime": anime, "channels": self.channels(),
                "groups": self.groups(), "admins": self.admins(),
                "backup_group": self.get_setting("backup_group")}

    def import_all(self, data):
        added = skipped = 0
        for a in data.get("anime", []):
            if not a.get("title") or not a.get("photo_id") or not a.get("link"):
                skipped += 1
            elif self.exists_same(a["title"], a.get("season"), a.get("movie"), a["link"]):
                skipped += 1
            else:
                self.add_anime(a, a["photo_id"], a["link"], a.get("src_chat"), a.get("src_msg"),
                               a.get("keywords", []))
                added += 1
        for c in data.get("channels", []):
            self.add_channel(int(c))
        for g in data.get("groups", []):
            self.allow_group(int(g))
        for u in data.get("admins", []):
            self.add_admin(int(u))
        if data.get("backup_group") and not self.get_setting("backup_group"):
            self.set_setting("backup_group", data["backup_group"])
        return added, skipped


# ───────────────────────── Telegram posting (website → group) ─────────────────────────
def _tg_call(api, method, fields, fkey=None, file=None):
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))
    if file:
        fname, ctype, content = file
        safe = re.sub(r'["\r\n]', "_", fname or "file")
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{fkey}"; filename="{safe}"\r\n'
                      f'Content-Type: {ctype}\r\n\r\n').encode("utf-8"))
        parts.append(content)
        parts.append(b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(api + method, b"".join(parts),
                                 {"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            j = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read())
        except Exception:
            return False, f"Telegram error {e.code}"
    except Exception:
        return False, "Network error talking to Telegram"
    return bool(j.get("ok")), j.get("description", "")


def tg_post(token, chat, text, bold=True, file=None, base="https://api.telegram.org"):
    """text / photo / video / file কে chat এ পাঠায়। file = (filename, content_type, bytes)।"""
    api = f"{base}/bot{token}/"
    text = (text or "").strip()

    def fmt(t):
        return (f"<b>{esc(t)}</b>", "HTML") if bold else (t, None)

    if not file:
        if not text:
            return False, "Nothing to send"
        if len(text) > 4096:
            return False, "Text too long (max 4096 characters)"
        body, pm = fmt(text)
        data = {"chat_id": chat, "text": body}
        if pm:
            data["parse_mode"] = pm
        ok, err = _tg_call(api, "sendMessage", data)
        return ok, "Posted" if ok else (err or "Failed")

    fname, ctype, content = file
    ctype = (ctype or "application/octet-stream").lower()
    kind = "document"
    if ctype in ("image/jpeg", "image/png") and len(content) <= 10 * 1024 * 1024:
        kind = "photo"
    elif ctype == "image/gif":
        kind = "animation"
    elif ctype.startswith("video/"):
        kind = "video"
    methods = {"photo": "sendPhoto", "animation": "sendAnimation", "video": "sendVideo", "document": "sendDocument"}
    short = len(text) <= 1024
    data = {"chat_id": chat}
    if text and short:
        body, pm = fmt(text)
        data["caption"] = body
        if pm:
            data["parse_mode"] = pm
    first = dict(data)
    if kind == "video":
        first["supports_streaming"] = "true"
    ok, err = _tg_call(api, methods[kind], first, kind, (fname, ctype, content))
    if not ok and kind != "document":
        ok, err = _tg_call(api, "sendDocument", data, "document", (fname, ctype, content))
    if not ok:
        return False, err or "Upload failed"
    if text and not short:
        body, pm = fmt(text)
        d2 = {"chat_id": chat, "text": body[:4096]}
        if pm:
            d2["parse_mode"] = pm
        _tg_call(api, "sendMessage", d2)
    return True, "Posted"
