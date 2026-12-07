# Anime Search Bot

## ১. ফ্রি ডাটাবেস (Neon Postgres) নাও
Render ফ্রি তে ফাইল মুছে যায়, তাই ডাটা রাখতে বাইরের ডাটাবেস লাগবে।
1. neon.tech এ ফ্রি অ্যাকাউন্ট খোলো, একটা Project বানাও
2. Dashboard এ **Connection string** কপি করো (দেখতে `postgresql://user:pass@host/db?sslmode=require`)
3. এটাই তোমার `DATABASE_URL`

## ২. GitHub এ আপলোড
`bot.py`, `core.py`, `web.py`, `requirements.txt` repo তে রাখো। `.env` আপলোড করবে না।

## ৩. Render এ Web Service
New → **Web Service** → repo কানেক্ট → Instance Type: **Free**
- Build Command: `pip install -r requirements.txt`
- Start Command: `python bot.py`
- Environment Variables:
  - `BOT_TOKEN`, `ADMIN_IDS`, `DATABASE_URL`
  - `POWERED_BY` = `SNAC Hindi Dub Anime`
  - `PREMIUM_ICONS` = `0` (ইমোজি না চাইলে)
  - `PYTHON_VERSION` = `3.12.7`

## ৪. ঘুমিয়ে পড়া ঠেকানো
Render ফ্রি সার্ভিস ১৫ মিনিট কেউ না ডাকলে ঘুমায়। বট নিজেই নিজেকে ping করে, তবু নিশ্চিত থাকতে:
uptimerobot.com এ ফ্রি অ্যাকাউন্ট → New Monitor → HTTP(s) → তোমার Render URL (`https://xxx.onrender.com`) → ৫ মিনিট interval।

## ৫. BotFather ও টেলিগ্রাম
- BotFather → Bot Settings → **Group Privacy → Turn off**
- Bot কে চ্যানেলে **admin** বানাও
- inbox এ `/add_channel -100xxxxxxxxxx`, গ্রুপে `/anime_filter_allow`

## ব্যবহার
| কাজ | কীভাবে |
|---|---|
| anime যোগ | allowed চ্যানেলে পোস্ট দাও, বা পোস্ট bot কে forward করো |
| তারপর | bot inbox এ filter নাম (কমা দিয়ে) → Watch Now লিংক চাইবে |
| সার্চ | গ্রুপে anime এর নাম বা filter লেখো |
| Suggest | `suggest`, `suggest me` → random; `suggest action` → genre থেকে random |
| অন্যান্য | `/list`, `/delete <id>`, `/channels`, `/remove_channel <id>`, `/anime_filter_disallow` |

## নতুন কমান্ড
| কমান্ড | কাজ |
|---|---|
| `/total` (বা `/stats`) | কতগুলো anime, Movie/Season, channel, group, admin |
| `/backup` | inbox এ `snac_backup_...json` ফাইল পাঠায় (এটা নিজের কাছে সেভ রাখো) |
| `/restore` | এরপর backup ফাইল পাঠালে সব ফিরে আসে (anime, channel, group, admin) |
| `/add_admin <id>` | নতুন admin (owner ছাড়া কেউ পারবে না)। তার মেসেজে reply করেও দেওয়া যায় |
| `/remove_admin <id>`, `/admins` | বাদ দেওয়া ও লিস্ট |
| `/snac_backup_file_group` | (গ্রুপে) এরপর নতুন anime যোগ হলে কপি ওই গ্রুপে জমা হয় |
| `/snac_backup_file_group_off` | (গ্রুপে) বন্ধ |

**ডাটা হারালে ফেরানোর দুই উপায়:**
1. `/restore` দিয়ে backup ফাইল পাঠাও
2. backup গ্রুপের মেসেজগুলো select করে bot এর inbox এ forward করো (কমান্ড লাগে না, নিজে নিজে restore হয়)

ওয়েবসাইটে (Render URL) hacker-style SNAC ANIME পেজ দেখা যায়।

## লোকাল (Termux) এ চালাতে
`DATABASE_URL` ফাঁকা রাখলে SQLite (`anime.db`) ব্যবহার হবে, আর `python bot.py` দিলেই চলবে।

## ওয়েবসাইট কন্ট্রোল প্যানেল
- Render URL এ গিয়ে access key দাও (ডিফল্ট `medusa`)। বদলাতে Render Environment এ `WEB_PASSWORD` সেট করো।
- ভিতরে: anime সংখ্যা, bot চালু/বন্ধ, চ্যানেল/গ্রুপ/admin যোগ-বাদ, backup ডাউনলোড ও restore, anime সার্চ ও ডিলিট।

## পার্মানেন্ট সেটিং
`bot.py` এর `PERM_CHANNELS`, `PERM_GROUPS`, `PERM_BACKUP_GROUP` প্রতিবার চালুর সময় নিজে যোগ হয়, ডাটা মুছলেও ফিরে আসে।

## লিংক
ফরওয়ার্ড/চ্যানেল পোস্টের `WATCH & DOWNLOAD` লেখার hyperlink (বা URL বাটন) থেকেই লিংক নেওয়া হয়, তাই bot শুধু filter নাম চায়।

## Backup pin
Daily backup ফাইল গ্রুপে pin হয় (আগেরটা unpin)। Bot কে গ্রুপে admin করে "Pin messages" অধিকার দিতে হবে।

## ওয়েবসাইট: Anime Library ও Post
- **Anime Library:** পুরো নাম, Movie/Season, ID ও সব filter সহ দেখায়। প্রতিটার পাশে DELETE বাটন।
  - `DUPLICATES` বাটন: একই নাম + একই Season/Movie যেটা ২ বার বা বেশি আছে শুধু সেগুলো (ORIGINAL/DUPLICATE চিহ্নসহ)। `DELETE ALL DUPLICATES` চাপলে সবচেয়ে পুরনোটা রেখে বাকিগুলো মুছে যায়।
  - `ALL` বাটন: সবগুলো।
- **Post to Group:** গ্রুপ/চ্যানেল বেছে লেখা লিখে বা ছবি/ভিডিও/ফাইল দিয়ে POST NOW চাপলে bot ওখানে পাঠায় (সর্বোচ্চ 48 MB)।
