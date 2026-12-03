# REACTION BOT — Render

1. @BotFather এ /revoke দিয়ে নতুন টোকেন নিন। Termux এর বট বন্ধ করুন।
2. github.com এ একটি Private repository বানান, এই ফোল্ডারের ভিতরের ফাইলগুলো আপলোড করুন।
3. render.com > New > Web Service > repository সিলেক্ট করুন।
   - Language: Python 3
   - Build Command: pip install -r requirements.txt
   - Start Command: python bot.py
   - Instance Type: Free
4. Environment Variables: BOT_TOKEN, ADMIN_ID
5. Deploy করুন। Logs এ "REACTION BOT is running" দেখাবে।
6. বটের ইনবক্সে /start দিন।
7. পুরোনো ডেটা: data.json ফাইলটি বটের ইনবক্সে পাঠান, ক্যাপশনে /restore লিখুন।
8. (ভালো হয়) uptimerobot.com এ আপনার onrender.com লিংক ৫ মিনিট পরপর মনিটর করুন।

ইনবক্সে পিন করা reaction_bot_backup.json ডিলিট বা আনপিন করবেন না।
এর উপরে অন্য কিছু পিন করবেন না।
config.json বা টোকেন GitHub এ আপলোড করবেন না।
