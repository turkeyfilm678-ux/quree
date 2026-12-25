import telebot
from telebot import types
import requests
import json
import time
import logging
import os
import re
import unicodedata
import html
import threading
import queue
import secrets

# ==========================================
# ⚙️ الإعدادات
# ==========================================
BOT_TOKEN = "123456789:WEB_ONLY_PLACEHOLDER_TOKEN"  # Web-only; no Telegram API calls are made
OWNER_ID = 8498035054
OWNER_USERNAME = "@FLEX_404"
OWNER_USERNAME_TG = "@FLEX_404" # يوزر حسابك للتوجيه للشراء

CHANNEL_USERNAME = "@flexsolver"  # يوزر الجروب/القناة اللي هيوصلها إشعار كل حل
WELCOME_GIF = None

BASE = "https://egy.app.spx-learning-square.com"
SUBJECT = 7
QUREO_BASE = "https://me-tp.qureo.education"
QUREO_PORTAL = "https://me-portal.qureo.education"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
USERS = {}

# ==========================================
# 💾 حفظ وتحميل المستخدمين والإحصائيات والفرص والحظر
# ==========================================
USERS_FILE = "users_db.json"

def load_db():
    try:
        if os.path.exists(USERS_FILE):
            with open(USERS_FILE, "r", encoding="utf-8") as f: 
                data = json.load(f)
                if "users" not in data: data["users"] = []
                if "success" not in data: data["success"] = 0
                if "failed" not in data: data["failed"] = 0
                if "credits" not in data: data["credits"] = {}
                if "banned" not in data: data["banned"] = {}
                return data
    except: pass
    return {"users": [], "success": 0, "failed": 0, "credits": {}, "banned": {}}

def save_db(data):
    try:
        with open(USERS_FILE, "w", encoding="utf-8") as f: 
            json.dump(data, f, ensure_ascii=False, indent=2)
    except: pass

DB = load_db()
DB.setdefault("wallet_egp", {})
DB.setdefault("topup_requests", [])
DB.setdefault("user_profiles", {})
DB.setdefault("credits", {})
save_db(DB)
USER_FLOW = {}
ADMIN_SESSIONS = set()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "flex01030")
TOPUP_PHONE = "01030814309"
TOPUP_AMOUNTS = (10, 20, 30, 40, 50)
ATTEMPT_PACK_PRICES = {5: 25, 10: 40, 25: 80, 35: 100, 50: 165}
WALLET_LOCK = threading.RLock()
ATTEMPTS_LOCK = threading.RLock()

def remember_user(msg):
    """Keep Telegram usernames mapped to IDs so Admin can grant attempts by @username."""
    try:
        uid = str(msg.from_user.id)
        profile = DB.setdefault("user_profiles", {}).setdefault(uid, {})
        profile["username"] = (msg.from_user.username or "").lower()
        profile["first_name"] = msg.from_user.first_name or ""
        if msg.from_user.id not in DB.setdefault("users", []):
            DB["users"].append(msg.from_user.id)
        save_db(DB)
    except Exception:
        logging.exception("Could not update user profile")

def find_user_id_by_username(value):
    """Resolve a username from profiles and any saved transaction records.

    Telegram Bot API cannot reliably look up arbitrary private users by username.
    Existing top-up requests, however, already contain both username and user_id.
    """
    value = (value or "").strip().lstrip("@").lower()
    if not value:
        return None
    if value.isdigit():
        return str(int(value))

    # Primary source: profiles saved when a user sends /start or a message.
    for uid, profile in DB.get("user_profiles", {}).items():
        saved = (profile.get("username") or "").strip().lstrip("@").lower()
        if saved == value:
            return str(uid)

    # Fallback: old database versions may not have user_profiles populated,
    # while top-up history still stores the username together with the Telegram ID.
    for req in reversed(DB.get("topup_requests", [])):
        saved = (req.get("username") or "").strip().lstrip("@").lower()
        if saved == value and req.get("user_id") is not None:
            uid = str(req["user_id"])
            DB.setdefault("user_profiles", {}).setdefault(uid, {})["username"] = value
            save_db(DB)
            return uid

    # Last resort: Telegram may resolve a public username, but this is not
    # guaranteed for private users or users unknown to the bot.
    try:
        chat = bot.get_chat("@" + value)
        uid = str(chat.id)
        DB.setdefault("user_profiles", {}).setdefault(uid, {})["username"] = value
        save_db(DB)
        return uid
    except Exception:
        return None

def get_attempts(user_id):
    if int(user_id) == OWNER_ID:
        return "max"
    return DB.setdefault("credits", {}).get(str(user_id), 0)

def consume_user_attempt(user_id):
    """Deduct one attempt only after the platform accepts the login."""
    if int(user_id) == OWNER_ID:
        return True
    uid = str(user_id)
    with ATTEMPTS_LOCK:
        credits = DB.setdefault("credits", {})
        current = credits.get(uid, 0)
        if current == "max":
            return True
        try:
            current = int(current or 0)
        except (TypeError, ValueError):
            current = 0
        if current < 1:
            return False
        credits[uid] = current - 1
        save_db(DB)
        return True

def send_solve_channel_notice(platform_name, solved, total, student_identifier=""):
    """Publish a solve notice showing only the first two identifier characters."""
    solve_number = secrets.randbelow(900000) + 100000
    identifier_prefix = str(student_identifier or "")[:2]
    masked_identifier = html.escape(identifier_prefix) + "********************"
    caption = (
        "✅ <b>تم حل جديد!</b>\n"
        f"<code>#{solve_number}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"📚 المادة: <b>{html.escape(str(platform_name))}</b>\n"
        f"📝 الأسئلة/العناصر المنجزة: <b>{int(solved)}</b> من <b>{int(total)}</b>\n"
        f"🔒 بيانات صاحب الحل: <code>{masked_identifier}</code>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "<i>FLEX VIP • حل جديد</i>"
    )
    image_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flex_channel_banner.jpg")
    try:
        with open(image_path, "rb") as photo:
            bot.send_photo(CHANNEL_USERNAME, photo, caption=caption, parse_mode="HTML")
    except Exception:
        logging.exception("Failed to publish solve notification to %s", CHANNEL_USERNAME)

def get_wallet_balance(user_id):
    return int(DB.setdefault("wallet_egp", {}).get(str(user_id), 0) or 0)

def get_main_keyboard(chat_id):
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(types.InlineKeyboardButton("☕ JavaScript", callback_data="sel_js"))
    markup.add(types.InlineKeyboardButton("🐍 Python", callback_data="sel_python"))
    markup.add(types.InlineKeyboardButton("💼 الثقافة المالية", callback_data="sel_spx"))
    markup.add(types.InlineKeyboardButton("🎟️ محاولاتي", callback_data="my_balance"))
    markup.add(types.InlineKeyboardButton("🛒 طلب محاولات", callback_data="attempts_order"))
    markup.add(types.InlineKeyboardButton("🌐 موقعي", url="https://flexproj-bugtwjxj.manus.space/"))
    markup.add(types.InlineKeyboardButton("🌐 موقع2", url="https://flexsolver-49jh6krg.manus.space/"))
    if chat_id == OWNER_ID:
        markup.add(types.InlineKeyboardButton("🛠 Admin", callback_data="admin_panel"))
    return markup

def attempts_label(chat_id):
    value = get_attempts(chat_id)
    if chat_id == OWNER_ID or value == "max":
        return "غير محدودة ♾️"
    return str(int(value or 0))

def send_home(chat_id, text=None):
    if text is None:
        text = (
            "👋 أهلاً بيك في <b>FLEX VIP</b>\n"
            f"🎟️ عدد محاولاتك: <b>{attempts_label(chat_id)}</b>\n\n"
            "اختار من القايمة:"
        )
    image_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flex_home_banner.jpg")
    try:
        with open(image_path, "rb") as photo:
            bot.send_photo(chat_id, photo, caption=text, reply_markup=get_main_keyboard(chat_id), parse_mode="HTML")
    except FileNotFoundError:
        bot.send_message(chat_id, text, reply_markup=get_main_keyboard(chat_id), parse_mode="HTML")
    except Exception:
        logging.exception("Could not send FLEX home banner; falling back to text")
        bot.send_message(chat_id, text, reply_markup=get_main_keyboard(chat_id), parse_mode="HTML")

def send_topup_menu(chat_id):
    markup = types.InlineKeyboardMarkup(row_width=1)
    for amount in TOPUP_AMOUNTS:
        markup.add(types.InlineKeyboardButton(f"🎟️ {amount} محاولة — {ATTEMPT_PACK_PRICES[amount]} جنيه", callback_data=f"topup_{amount}"))
    markup.add(types.InlineKeyboardButton("↩️ رجوع للقائمة", callback_data="home"))
    bot.send_message(chat_id, "🎟️ <b>اختار باقة المحاولات اللي عايز تطلبها:</b>", reply_markup=markup, parse_mode="HTML")

def show_admin_panel(chat_id):
    if chat_id != OWNER_ID or chat_id not in ADMIN_SESSIONS:
        bot.send_message(chat_id, "⛔ غير مصرح لك بفتح لوحة الإدارة.")
        return
    requests_list = [r for r in DB.get("topup_requests", []) if r.get("status") == "pending"]
    admin_menu = types.InlineKeyboardMarkup(row_width=1)
    admin_menu.add(types.InlineKeyboardButton("➕ إضافة محاولات", callback_data="admin_add_attempts"))
    admin_menu.add(types.InlineKeyboardButton("➖ إزالة محاولات", callback_data="admin_remove_attempts"))
    admin_menu.add(types.InlineKeyboardButton("🎁 إضافة محاولة مجانية للكل", callback_data="admin_free_attempt_all"))
    admin_menu.add(types.InlineKeyboardButton("🔄 تحديث طلبات الشحن", callback_data="admin_panel"))
    bot.send_message(chat_id, f"🛠 <b>لوحة Admin</b>\nطلبات الشحن المعلقة: <b>{len(requests_list)}</b>", reply_markup=admin_menu, parse_mode="HTML")
    if not requests_list:
        return
    for req in requests_list:
        markup = types.InlineKeyboardMarkup(row_width=2)
        markup.add(
            types.InlineKeyboardButton("✅ قبول وإضافة المحاولات", callback_data=f"topup_approve_{req['id']}"),
            types.InlineKeyboardButton("❌ رفض", callback_data=f"topup_reject_{req['id']}")
        )
        username = ("@" + req["username"]) if req.get("username") else "بدون يوزر"
        txt = (
            f"🧾 <b>طلب شحن #{req['id']}</b>\n"
            f"👤 الاسم: {html.escape(req.get('name', 'غير متاح'))}\n"
            f"🔗 الحساب: {html.escape(username)}\n"
            f"🆔 ID: <code>{req['user_id']}</code>\n"
            f"🎟️ عدد المحاولات المطلوبة: <b>{req.get('attempts', 0)} محاولة</b>\n"
            f"💵 المبلغ المطلوب: <b>{req['amount']} جنيه</b>\n"
            f"📱 رقم التحويل منه: <code>{html.escape(req['sender_phone'])}</code>"
        )
        bot.send_message(chat_id, txt, reply_markup=markup, parse_mode="HTML")


# ==========================================
# 💎 نظام أكواد VIP (دائم + 1000 كود لمرة واحدة)
# ==========================================
VIP_CODES_FILE = "vip_codes_state.json"
PERMANENT_VIP_CODE = "flexxxsolver"
LIMITED_50_VIP_CODE = "flexvip50"
LIMITED_50_VIP_MAX = 50
INITIAL_SINGLE_USE_CODES = ['VIP-00HI-TT8R', 'VIP-00YI-OVBT', 'VIP-0640-3WXI', 'VIP-06ON-035N', 'VIP-07D4-GXN8', 'VIP-0D08-HWSQ', 'VIP-0D0E-36FM', 'VIP-0ECE-8947', 'VIP-0FJZ-ERN4', 'VIP-0GU7-L4T2', 'VIP-0IGK-9U7K', 'VIP-0KSR-EEIQ', 'VIP-0T49-6R9J', 'VIP-0TLY-EOYA', 'VIP-0VDE-KKHS', 'VIP-0VDO-MIDO', 'VIP-0XM7-423M', 'VIP-0XS1-OCF8', 'VIP-0YHZ-XFON', 'VIP-0Z5J-CQX6', 'VIP-1099-J73Y', 'VIP-120G-ZJS6', 'VIP-126G-PX2H', 'VIP-15RR-R7Q9', 'VIP-160W-VF7N', 'VIP-167V-UF1B', 'VIP-17I3-O06F', 'VIP-18HD-8BIR', 'VIP-199A-C6Z8', 'VIP-1A1K-UY4R', 'VIP-1A8A-MC4J', 'VIP-1AA6-G4U2', 'VIP-1C02-I36Y', 'VIP-1ELN-JWCS', 'VIP-1F5U-LNPI', 'VIP-1GRB-U9BO', 'VIP-1II9-AWCW', 'VIP-1ISG-LBSD', 'VIP-1L7P-F79U', 'VIP-1MUS-3UZ3', 'VIP-1MYC-CP6S', 'VIP-1PDR-EVF1', 'VIP-1QRW-FQZT', 'VIP-1RRR-3RP5', 'VIP-1T6W-Z587', 'VIP-1U1C-SFMJ', 'VIP-1UFV-T2PJ', 'VIP-1UR0-87GK', 'VIP-1V4E-ULSZ', 'VIP-1V5Z-3R3U', 'VIP-1XP3-YM2N', 'VIP-1XPH-ZE1J', 'VIP-1YSX-HGYF', 'VIP-213M-3HYZ', 'VIP-233B-OH1F', 'VIP-23BW-3Q8A', 'VIP-26T8-SQ67', 'VIP-290U-FN4R', 'VIP-2AAI-U34E', 'VIP-2ASQ-9K5R', 'VIP-2BCD-TMH9', 'VIP-2BZE-YEO4', 'VIP-2EF0-3RKA', 'VIP-2FIQ-2QTX', 'VIP-2JUZ-F9HW', 'VIP-2KSQ-G3RY', 'VIP-2LHP-G8PF', 'VIP-2MLT-23FE', 'VIP-2OAZ-4Q6Z', 'VIP-2OHZ-ZY4U', 'VIP-2P3Z-AEXB', 'VIP-2QJH-99X3', 'VIP-2QW0-V9NB', 'VIP-2QXG-MJIN', 'VIP-2RF3-W7CS', 'VIP-2RYL-1879', 'VIP-2SW5-V7Y2', 'VIP-2TAW-MS00', 'VIP-2TH4-9VU0', 'VIP-2TKW-FE8R', 'VIP-2U67-Q1NU', 'VIP-2UDW-JE0J', 'VIP-2WDO-XDD1', 'VIP-2Y1C-SICI', 'VIP-312G-HI07', 'VIP-32MO-Q96T', 'VIP-35CE-DL9N', 'VIP-35SM-MHE7', 'VIP-36KQ-1ZNY', 'VIP-37E6-LBAO', 'VIP-38HO-HVW8', 'VIP-38M7-5I6S', 'VIP-3BTW-AQYN', 'VIP-3E9Z-1P7I', 'VIP-3F2P-XJCM', 'VIP-3GZW-KW3O', 'VIP-3HTZ-QAP9', 'VIP-3KVH-AN7U', 'VIP-3LJU-3BX2', 'VIP-3NLT-A3AS', 'VIP-3OCV-N05Z', 'VIP-3OK8-YUXU', 'VIP-3POR-F6PG', 'VIP-3PW4-MN59', 'VIP-3QMA-DQ61', 'VIP-3QUE-27QL', 'VIP-3SCT-ZKS8', 'VIP-3ST6-G54D', 'VIP-3U1U-U4DP', 'VIP-3U4E-CJJJ', 'VIP-3UEJ-P3ZZ', 'VIP-3UEZ-LLJ8', 'VIP-3UX7-YJ17', 'VIP-3V93-3D0H', 'VIP-3VQM-P7DO', 'VIP-3WUF-KMRK', 'VIP-3XUT-THLS', 'VIP-40F3-G22V', 'VIP-42WK-VD5I', 'VIP-45Q4-6FY5', 'VIP-483X-IGYI', 'VIP-48OO-WUUR', 'VIP-48QR-X143', 'VIP-48RF-6VPZ', 'VIP-49MH-A062', 'VIP-4B4B-VIQ1', 'VIP-4C31-J8RJ', 'VIP-4CMH-7DPA', 'VIP-4CZ7-5M58', 'VIP-4D8J-XFT1', 'VIP-4DFM-OHY9', 'VIP-4HH4-39Q4', 'VIP-4JSX-8GID', 'VIP-4MHA-46FK', 'VIP-4NHG-9Z1I', 'VIP-4NOE-V2ON', 'VIP-4OEN-3QIF', 'VIP-4PEQ-TSA6', 'VIP-4VH8-67E6', 'VIP-4VRN-JOUW', 'VIP-4W6B-0SW4', 'VIP-4X5Z-S53L', 'VIP-4Y1E-9W7O', 'VIP-4ZMZ-KTOM', 'VIP-5012-XRL5', 'VIP-545V-ABS3', 'VIP-551U-L0DR', 'VIP-55Q5-H49K', 'VIP-55VS-7ZYZ', 'VIP-56LQ-ZWKN', 'VIP-58SG-R1I1', 'VIP-5AJZ-P2H1', 'VIP-5AXL-4I8L', 'VIP-5E0H-VYRR', 'VIP-5F47-P43L', 'VIP-5GWP-I7X1', 'VIP-5HS1-CTS5', 'VIP-5IE4-SWG5', 'VIP-5RDX-URP4', 'VIP-5RKU-M5MX', 'VIP-5V9M-XR5H', 'VIP-5W4L-MJ38', 'VIP-5Y9V-ALG1', 'VIP-5ZKZ-9ENW', 'VIP-60A7-YJ7P', 'VIP-618E-4O2X', 'VIP-61NB-M72S', 'VIP-61O2-GFRF', 'VIP-62OT-JEHM', 'VIP-66HQ-9BFJ', 'VIP-671W-IEUB', 'VIP-69L0-NFZY', 'VIP-6B7I-SE8K', 'VIP-6BVA-WULD', 'VIP-6BWZ-AEJ9', 'VIP-6DKQ-D0RU', 'VIP-6FRQ-C27T', 'VIP-6GI4-0QVD', 'VIP-6HCM-3RJR', 'VIP-6HFD-S0K5', 'VIP-6KBW-RAMY', 'VIP-6LV4-BHBZ', 'VIP-6M2S-MYRC', 'VIP-6MGX-XS6R', 'VIP-6NAF-M2TP', 'VIP-6O20-998M', 'VIP-6ORE-014M', 'VIP-6QM4-PY96', 'VIP-6SJJ-NBAI', 'VIP-6SVB-OKFB', 'VIP-6UYH-ETHE', 'VIP-6YU4-4N7Z', 'VIP-6ZAD-ZR9N', 'VIP-6ZS9-M7ES', 'VIP-70Q1-U6YG', 'VIP-74A0-NMAL', 'VIP-75H7-8REA', 'VIP-77HD-VFUY', 'VIP-77P0-X485', 'VIP-7A3K-QBZA', 'VIP-7AOC-PSEI', 'VIP-7BK5-RJYC', 'VIP-7D3X-T83Q', 'VIP-7EBM-PLXI', 'VIP-7EQ4-H2J6', 'VIP-7F2F-LAFP', 'VIP-7GVS-0MIJ', 'VIP-7HK2-2SSJ', 'VIP-7I51-5QFZ', 'VIP-7IFR-QWWF', 'VIP-7KHR-9WOO', 'VIP-7KQJ-H2GM', 'VIP-7LC6-796G', 'VIP-7LFJ-E9GY', 'VIP-7M52-WMV9', 'VIP-7NBR-EL7W', 'VIP-7PU4-D6R2', 'VIP-7QZR-VW7F', 'VIP-7R1F-UU9K', 'VIP-7SK9-HN2P', 'VIP-7TM6-ZHTR', 'VIP-7UNS-0VT2', 'VIP-7V3P-57YV', 'VIP-7WEI-W9KU', 'VIP-7X2N-T07K', 'VIP-7XZG-HGTF', 'VIP-7Y1T-DRMW', 'VIP-7Y4H-MQGF', 'VIP-7ZM2-6F2W', 'VIP-80JN-OFP9', 'VIP-81XC-1JMO', 'VIP-851U-NO6T', 'VIP-87KZ-6UMK', 'VIP-8B6E-F5KI', 'VIP-8B7O-60EL', 'VIP-8BRB-WD83', 'VIP-8BVV-DPPG', 'VIP-8DK6-CP64', 'VIP-8DMI-GQ4D', 'VIP-8EC0-XPFX', 'VIP-8HLI-TM7C', 'VIP-8HV9-UEEU', 'VIP-8L4D-NDK2', 'VIP-8L4J-A80K', 'VIP-8L7Q-PVBC', 'VIP-8LX7-AKWP', 'VIP-8M9K-Z2PT', 'VIP-8N1L-FV0V', 'VIP-8OIR-ROUM', 'VIP-8P0D-TKYB', 'VIP-8QQB-0CSN', 'VIP-8QVC-60QE', 'VIP-8RP5-38DW', 'VIP-8TO5-4IWW', 'VIP-8UU7-5GRI', 'VIP-8YE1-1BTA', 'VIP-8ZRY-9ONH', 'VIP-90PJ-Y7CD', 'VIP-9279-6XH7', 'VIP-92D3-UBED', 'VIP-94DZ-EOZY', 'VIP-96AO-Z7ID', 'VIP-96CI-BDA5', 'VIP-96M8-KQDU', 'VIP-96UZ-CM5X', 'VIP-97AE-DVG2', 'VIP-98D8-580P', 'VIP-9AEW-BJ3Q', 'VIP-9EOY-KVKX', 'VIP-9H8P-3KUF', 'VIP-9I2Y-GD42', 'VIP-9JBW-B2SF', 'VIP-9LAI-AS49', 'VIP-9MRY-8UEA', 'VIP-9PG8-SZ1Q', 'VIP-9Q4L-OHUZ', 'VIP-9R2P-VH10', 'VIP-9RX5-MSB9', 'VIP-9ULP-PE98', 'VIP-9UNN-9ZCT', 'VIP-9WF1-BRXS', 'VIP-9Y6P-DF75', 'VIP-9Z9O-ZWNS', 'VIP-A2VJ-Z9AV', 'VIP-A2WN-QCCQ', 'VIP-A3N9-ZIZX', 'VIP-A4AZ-FE7U', 'VIP-A5Z7-CVH8', 'VIP-A8DZ-1510', 'VIP-A974-RUL4', 'VIP-A995-MAS3', 'VIP-A9E3-KOEB', 'VIP-AA42-ZG69', 'VIP-AAON-FJSA', 'VIP-AC38-3LWT', 'VIP-ADT6-MI57', 'VIP-AJ14-W95D', 'VIP-AK0D-M6CY', 'VIP-AMJN-GYW5', 'VIP-APLW-KA44', 'VIP-AQK7-PX7L', 'VIP-ATBE-OAXM', 'VIP-ATBV-MMEB', 'VIP-ATKB-YG8N', 'VIP-AU9F-ULB6', 'VIP-AW4X-OM4M', 'VIP-AYKP-OVQ2', 'VIP-AYZU-5Q5G', 'VIP-B151-X2QK', 'VIP-B4JP-BNLG', 'VIP-B6E2-AKA0', 'VIP-B6FZ-7W2L', 'VIP-B6WE-M2N2', 'VIP-B6YZ-CDVS', 'VIP-B8IG-Y0DL', 'VIP-BAX1-GCJW', 'VIP-BBQ1-15JZ', 'VIP-BDDS-1YFX', 'VIP-BFGS-BKNV', 'VIP-BG8M-ZIKO', 'VIP-BGUB-34NK', 'VIP-BH35-9G53', 'VIP-BI0S-WDQK', 'VIP-BI7F-KX3X', 'VIP-BIGM-JYA4', 'VIP-BJJ6-RAF6', 'VIP-BJPT-AB50', 'VIP-BJYD-UZLS', 'VIP-BKUL-H0GK', 'VIP-BLWO-0LXM', 'VIP-BMC7-DUOU', 'VIP-BQSY-VKFX', 'VIP-BUAA-00H0', 'VIP-BVHC-N1EL', 'VIP-BY3A-98Z4', 'VIP-BY8P-ZWV5', 'VIP-BYRO-XFZF', 'VIP-BZHP-A1LV', 'VIP-BZSF-EZVH', 'VIP-C15B-26IB', 'VIP-C2FU-PDV9', 'VIP-C3GW-STC7', 'VIP-C3SH-CQCC', 'VIP-C6CC-WOOL', 'VIP-C6FP-781Y', 'VIP-C6JV-UJZG', 'VIP-C6VI-T3EJ', 'VIP-C7IM-JS34', 'VIP-CB6E-4934', 'VIP-CBLA-JVEO', 'VIP-CBNJ-JO0N', 'VIP-CEG8-Z0DV', 'VIP-CEGK-Y2P2', 'VIP-CEGP-GMY4', 'VIP-CEPT-J3BO', 'VIP-CFA0-LNLS', 'VIP-CHB4-WOAI', 'VIP-CIJR-4HBQ', 'VIP-CL76-7N3T', 'VIP-CMB0-OLVJ', 'VIP-CN84-2RNB', 'VIP-CNNJ-17Y4', 'VIP-CPB9-AR4Y', 'VIP-CQ9H-L0LO', 'VIP-CQLU-WD0Z', 'VIP-CY9L-DVWI', 'VIP-CYAP-8N9E', 'VIP-CYJD-NJI4', 'VIP-CZB9-8SQL', 'VIP-D0XH-OZX7', 'VIP-D1BT-UURH', 'VIP-D4W3-JGQE', 'VIP-D58O-ZNSH', 'VIP-D7MA-0DTF', 'VIP-D7OZ-VP02', 'VIP-D7T4-NZRC', 'VIP-DBIV-T2CQ', 'VIP-DC0O-UP0E', 'VIP-DCV7-S7D9', 'VIP-DEG0-796Y', 'VIP-DFWG-C95P', 'VIP-DG7S-0FN0', 'VIP-DJGS-2EIL', 'VIP-DNLF-I5GV', 'VIP-DO1U-QGYK', 'VIP-DP1U-P8WD', 'VIP-DPO4-P8FP', 'VIP-DPX4-TAIO', 'VIP-DSFR-ASOG', 'VIP-DT9L-NDOF', 'VIP-DU2E-R8BP', 'VIP-DWL2-H3MW', 'VIP-DWXR-KUPV', 'VIP-DXY2-3ZO1', 'VIP-DZJR-UY66', 'VIP-DZR8-INJL', 'VIP-E0L6-OUA0', 'VIP-E0LE-33RF', 'VIP-E16K-04DV', 'VIP-E5XN-DM1K', 'VIP-E6Y7-NFEX', 'VIP-E7PA-Q5PU', 'VIP-E7V8-85VW', 'VIP-E94W-BYEP', 'VIP-EAVQ-H3IV', 'VIP-EB21-OFDQ', 'VIP-EC87-J0MA', 'VIP-EFW5-ATFP', 'VIP-EGGJ-A2PE', 'VIP-EH1Z-PM7R', 'VIP-ELZF-3G1E', 'VIP-EMAW-YFHH', 'VIP-ENE9-XN52', 'VIP-EPFH-V3BO', 'VIP-EQ26-3KCA', 'VIP-ES0T-868T', 'VIP-ES7Z-5GBT', 'VIP-ETR5-LQRL', 'VIP-EUZ8-UBXC', 'VIP-EX0K-6RPH', 'VIP-EXQ8-OL1X', 'VIP-EZRF-UE26', 'VIP-F1IR-ISM3', 'VIP-F1QN-V0H3', 'VIP-F71Q-EW74', 'VIP-F873-W0WM', 'VIP-F8GV-ZRPJ', 'VIP-FDVG-IHTG', 'VIP-FEXK-TY2E', 'VIP-FFV5-V10Z', 'VIP-FK6S-MB9P', 'VIP-FL1J-TF6X', 'VIP-FL3R-SGVA', 'VIP-FMIS-X3GH', 'VIP-FQCL-U5RP', 'VIP-FSAQ-PEDH', 'VIP-FSRF-OX88', 'VIP-FTIE-2FM9', 'VIP-FUCE-DAW1', 'VIP-G2SI-6IPR', 'VIP-G3XP-6R2V', 'VIP-G5V0-5O26', 'VIP-G70U-DL08', 'VIP-G9SM-VHG8', 'VIP-GB26-OZWP', 'VIP-GCF6-TJXU', 'VIP-GCQ6-MNI2', 'VIP-GCUA-SB08', 'VIP-GDPX-B1HE', 'VIP-GDYM-2OPZ', 'VIP-GE1T-H9XX', 'VIP-GJX3-QQZQ', 'VIP-GK0T-9R31', 'VIP-GK4A-BT7C', 'VIP-GKQT-LBUO', 'VIP-GLQS-RM5M', 'VIP-GMV0-MB5I', 'VIP-GMZO-7651', 'VIP-GO2Z-8OTT', 'VIP-GPAW-OQZI', 'VIP-GQ6U-QYEV', 'VIP-GQGU-2XGB', 'VIP-GRQA-Q4R7', 'VIP-GSHQ-5UW9', 'VIP-GSMH-WSU2', 'VIP-GW2E-8TOZ', 'VIP-GYOX-4QIL', 'VIP-H0JK-9HZB', 'VIP-H0T2-IATE', 'VIP-H0UO-WK1S', 'VIP-H189-RKIE', 'VIP-H1JV-NE8R', 'VIP-H1YA-0Q19', 'VIP-H2AR-OJ20', 'VIP-H2S7-65LV', 'VIP-H31K-IC0J', 'VIP-H4NE-KVG1', 'VIP-H4Z0-H8AL', 'VIP-H518-91X4', 'VIP-H5DX-KV3E', 'VIP-H6VK-ZZUW', 'VIP-HBYL-173H', 'VIP-HC12-Q7KL', 'VIP-HDLX-C6NN', 'VIP-HDT5-6GQG', 'VIP-HDTE-3XH7', 'VIP-HFTJ-IE1M', 'VIP-HGNE-QECO', 'VIP-HGWH-QGB8', 'VIP-HJ2W-R7C1', 'VIP-HK3U-U9LJ', 'VIP-HKB0-OPCX', 'VIP-HLF7-JHTB', 'VIP-HOJM-LZNG', 'VIP-HPQK-UMWD', 'VIP-HQGV-8LHN', 'VIP-HSG1-CA3E', 'VIP-HUS6-LGGP', 'VIP-HX7P-H1JJ', 'VIP-HY8G-YTNT', 'VIP-I1FD-F7P6', 'VIP-I3DE-11BV', 'VIP-I493-0ZAT', 'VIP-I4YZ-VWPH', 'VIP-I5UH-EUUB', 'VIP-I6RO-HO7T', 'VIP-I77N-B6NP', 'VIP-I8FV-U960', 'VIP-I9LW-GWOX', 'VIP-IAQO-Z2Q3', 'VIP-IBEH-0P1I', 'VIP-IC5J-CRYI', 'VIP-IFHD-A8KO', 'VIP-IG2U-CKE3', 'VIP-IGC8-NO6S', 'VIP-IGXG-7GSU', 'VIP-II8K-GSWS', 'VIP-IJM2-DHD1', 'VIP-ILK1-CQS3', 'VIP-INT9-C9NK', 'VIP-IQFZ-YUZB', 'VIP-IWJU-93SS', 'VIP-IYAF-DWFF', 'VIP-IYSH-K2PY', 'VIP-IZNK-40G6', 'VIP-J3FY-C3ZL', 'VIP-J4H0-HLQP', 'VIP-J6RI-FUAJ', 'VIP-J7EU-K5GZ', 'VIP-J7F4-ZO7V', 'VIP-J889-YM59', 'VIP-J94P-BSU5', 'VIP-JB9W-9OAZ', 'VIP-JBG0-BHMD', 'VIP-JBVJ-M52Y', 'VIP-JDO6-V1W8', 'VIP-JEWW-HHVR', 'VIP-JF2A-UYHH', 'VIP-JHIU-HII8', 'VIP-JJBM-STA8', 'VIP-JK0G-7Z20', 'VIP-JK3E-0RIK', 'VIP-JLPP-998C', 'VIP-JLRA-QBEL', 'VIP-JLYR-MHB2', 'VIP-JNAY-NBO4', 'VIP-JNDH-D2YU', 'VIP-JQX0-Z09I', 'VIP-JRCQ-ONFP', 'VIP-JRUK-QK9R', 'VIP-JSA4-PZPU', 'VIP-JSL5-N4AV', 'VIP-JUN6-9FEC', 'VIP-JYBN-HLY8', 'VIP-JZ03-JDUT', 'VIP-K282-TZ9F', 'VIP-K2DQ-89QA', 'VIP-K3D9-ZODL', 'VIP-K4QZ-3LRJ', 'VIP-K4T1-UD3F', 'VIP-K6SZ-Z368', 'VIP-K8AS-K5UN', 'VIP-KB4M-TVQY', 'VIP-KB7T-DK6U', 'VIP-KBWS-DNYW', 'VIP-KFGQ-C1D0', 'VIP-KHRZ-RB5R', 'VIP-KI40-K0J3', 'VIP-KI84-P40L', 'VIP-KKSB-LKEX', 'VIP-KKZV-L4T5', 'VIP-KMVC-7O78', 'VIP-KORN-LVLG', 'VIP-KPCR-NAPT', 'VIP-KPZ1-0MVS', 'VIP-KQBY-GE38', 'VIP-KRSS-4DRM', 'VIP-KT95-DTMO', 'VIP-KTYU-1S9U', 'VIP-KV9O-35QE', 'VIP-KZZR-7ZF3', 'VIP-L1F4-7HXV', 'VIP-L1WL-HUWE', 'VIP-L37D-A58Y', 'VIP-L3D9-3WF0', 'VIP-L50F-0R8D', 'VIP-L5KC-4I7G', 'VIP-L5L4-AOKC', 'VIP-L7UH-ZER8', 'VIP-L7YP-5R1D', 'VIP-L9G4-PYQM', 'VIP-L9QM-H3HT', 'VIP-LA35-AK6P', 'VIP-LANZ-JN1T', 'VIP-LDYU-XZ3A', 'VIP-LFAL-ZA88', 'VIP-LGM3-NYAA', 'VIP-LGZF-JK9A', 'VIP-LJ96-3DME', 'VIP-LKCC-UQI7', 'VIP-LKXW-A3US', 'VIP-LLN7-RZ6M', 'VIP-LLOZ-YOA2', 'VIP-LOBJ-3KIX', 'VIP-LS1K-0PXU', 'VIP-LUC0-GL0D', 'VIP-LUR1-XWII', 'VIP-LUZ2-I934', 'VIP-LV28-U6U7', 'VIP-LWS5-P58T', 'VIP-LXKV-TCFN', 'VIP-LYG5-COLZ', 'VIP-LYNF-79XU', 'VIP-M1PE-RAO6', 'VIP-M2T1-DIDE', 'VIP-M3PY-APD9', 'VIP-M3TP-6WGT', 'VIP-M4OB-3JYD', 'VIP-M542-DKNC', 'VIP-M71T-IPZG', 'VIP-M7V7-0B9U', 'VIP-M8W0-FMAG', 'VIP-M97Z-WFLN', 'VIP-MA76-2Q2K', 'VIP-MA7I-NISP', 'VIP-MDHC-SD0K', 'VIP-MEFR-8TVJ', 'VIP-MGC5-EK88', 'VIP-MIVV-E6Q4', 'VIP-MJUN-Q5S5', 'VIP-MMBJ-8LL7', 'VIP-MMR2-Z1WB', 'VIP-MO1T-88IS', 'VIP-MPJD-7A7N', 'VIP-MQ12-39QF', 'VIP-MQDY-DSR7', 'VIP-MQP2-VWO1', 'VIP-MT30-75BY', 'VIP-MVKF-8IZU', 'VIP-MVQ8-M37V', 'VIP-MZRH-O2VG', 'VIP-MZU8-44RE', 'VIP-N2GM-WIQM', 'VIP-N33Y-282P', 'VIP-N6FE-WEEI', 'VIP-N7R3-YHET', 'VIP-N8DN-8PP4', 'VIP-N9PN-74BC', 'VIP-NAJR-RDIV', 'VIP-NBJF-8JV5', 'VIP-NE4M-E2OY', 'VIP-NEVS-I0FA', 'VIP-NH95-C410', 'VIP-NI1S-MEEC', 'VIP-NI2X-ACMO', 'VIP-NJI5-1V5H', 'VIP-NNQ0-HRQM', 'VIP-NNZW-NOR7', 'VIP-NOCG-GXR5', 'VIP-NOG0-6N6B', 'VIP-NQGT-6VV5', 'VIP-NRC0-Z2MV', 'VIP-NS32-QYB3', 'VIP-NT6Y-7FAP', 'VIP-NUCK-0DCF', 'VIP-NUWC-3QZA', 'VIP-NUZM-REQ6', 'VIP-NVH5-GHKJ', 'VIP-NW1P-PLRH', 'VIP-NW2I-9MY2', 'VIP-O4AT-T1TA', 'VIP-O4FZ-CAG9', 'VIP-O4LO-AFL6', 'VIP-O4M5-KT3R', 'VIP-O4XK-2QWY', 'VIP-O4XR-87QF', 'VIP-O59G-C0JU', 'VIP-O9F5-RZ3Q', 'VIP-OAR5-9FKJ', 'VIP-OAS1-HXF6', 'VIP-OETE-NGZ5', 'VIP-OFG4-SUQL', 'VIP-OG17-UXLU', 'VIP-OGV3-61NZ', 'VIP-OI2T-84ON', 'VIP-OJ4B-LJFI', 'VIP-OLR0-0EWC', 'VIP-OM57-F06V', 'VIP-OMCX-Z4JM', 'VIP-OMLM-NQR0', 'VIP-OMTI-NWCI', 'VIP-ONI5-4CGT', 'VIP-OOXJ-ROEL', 'VIP-OSJO-BQGE', 'VIP-OVEB-WMGN', 'VIP-OVQ4-JKHN', 'VIP-OVTU-DOI1', 'VIP-OY44-H8TL', 'VIP-P0YM-BYGK', 'VIP-P14L-2VP9', 'VIP-P390-9S15', 'VIP-P3EJ-YV2U', 'VIP-P4DR-VVNX', 'VIP-P53B-6P41', 'VIP-PAUX-8MIU', 'VIP-PC3V-KXL4', 'VIP-PC9U-F8H7', 'VIP-PDXD-CZ4N', 'VIP-PEXJ-E8EV', 'VIP-PFK1-F5DI', 'VIP-PGGM-TO1D', 'VIP-PGYF-QZEJ', 'VIP-PHAN-KZHZ', 'VIP-PLPU-F6LJ', 'VIP-PLQN-6WIK', 'VIP-PM80-6U8C', 'VIP-PMJ2-0PAD', 'VIP-PNN8-NR6S', 'VIP-POR8-ID6T', 'VIP-PRIR-9EBZ', 'VIP-PRTC-SL2Z', 'VIP-PUBN-ZUZW', 'VIP-PVH7-OWYU', 'VIP-PX88-RX87', 'VIP-PZPJ-TK4Q', 'VIP-Q02V-C170', 'VIP-Q0UB-XTMH', 'VIP-Q0ZX-JDHT', 'VIP-Q1FN-CY8F', 'VIP-Q1HT-JLME', 'VIP-Q1JZ-MVRV', 'VIP-Q5J5-P04F', 'VIP-Q76Z-FPI5', 'VIP-Q880-6MLC', 'VIP-Q9LH-XLI1', 'VIP-QC15-LRDU', 'VIP-QISO-ZSYS', 'VIP-QIW2-8C9B', 'VIP-QIWA-ODO0', 'VIP-QJHK-SOBA', 'VIP-QKHR-TORR', 'VIP-QLBY-GQ8V', 'VIP-QM9I-WGCQ', 'VIP-QO96-IEE9', 'VIP-QP71-GEA7', 'VIP-QQ39-1JN9', 'VIP-QRLT-N89D', 'VIP-QRMY-F3D3', 'VIP-QRU6-JXWW', 'VIP-QTUJ-U20N', 'VIP-QUFM-PVB7', 'VIP-QWYZ-8HDO', 'VIP-R0V3-91UU', 'VIP-R49B-HTTZ', 'VIP-R4NJ-QASH', 'VIP-R71G-BB5Q', 'VIP-R9YQ-UMZN', 'VIP-RAHN-HGEO', 'VIP-RALN-XSUN', 'VIP-RBEF-PUBM', 'VIP-RBXD-XJP5', 'VIP-RBYC-KXWK', 'VIP-RC1M-J98Q', 'VIP-RCYE-KIGT', 'VIP-REHJ-GVFI', 'VIP-RENL-P9W3', 'VIP-RJE0-4WXC', 'VIP-RJNT-SOSY', 'VIP-RK8A-RO34', 'VIP-RMDM-FD8U', 'VIP-ROM8-1ED8', 'VIP-RSBB-MO78', 'VIP-RSK0-UIF0', 'VIP-RTLU-COLY', 'VIP-RUVF-RWD5', 'VIP-RWP7-LCHX', 'VIP-RXH3-WUEM', 'VIP-RXWY-YCQW', 'VIP-S03T-S9TW', 'VIP-S0TA-8V7J', 'VIP-S115-BFKM', 'VIP-S12P-ZUD6', 'VIP-S19L-QY6P', 'VIP-S2DG-2194', 'VIP-S2EY-JVJ6', 'VIP-S2MA-4WAH', 'VIP-S3LI-BZ07', 'VIP-S5DA-N452', 'VIP-S85G-Z082', 'VIP-S88I-KZPN', 'VIP-S9NT-7T2C', 'VIP-SBTI-XNQM', 'VIP-SC5L-PQCR', 'VIP-SD53-VIAX', 'VIP-SEOF-QDD5', 'VIP-SFBX-LY1N', 'VIP-SH1F-GC42', 'VIP-SHKR-KKIF', 'VIP-SHP6-0W5F', 'VIP-SJOH-VE57', 'VIP-SLAS-3IKH', 'VIP-SLB5-H25I', 'VIP-SLHG-DYW9', 'VIP-SMQM-7TL0', 'VIP-SNZE-FB9X', 'VIP-SOV5-0ONB', 'VIP-SRN8-IWOJ', 'VIP-SRZN-D2H6', 'VIP-SSKF-062I', 'VIP-SSU8-25UT', 'VIP-STGM-NM34', 'VIP-SXCD-VF7F', 'VIP-SYQ3-RLLB', 'VIP-SZ25-OI8Q', 'VIP-T0HO-OPJE', 'VIP-T5S9-O3ML', 'VIP-T8JX-KPL1', 'VIP-T8TK-BFVV', 'VIP-T8ZX-7P4I', 'VIP-T95X-WA5N', 'VIP-TA6G-GQFY', 'VIP-TAWY-X5TP', 'VIP-TDZ5-7B5X', 'VIP-TDZ7-RZ1G', 'VIP-TEL4-RZM8', 'VIP-TFSY-Q1HV', 'VIP-TG2X-SZTY', 'VIP-TG48-UX52', 'VIP-TI1C-7ZAA', 'VIP-TIRB-D8DG', 'VIP-TJIB-3X17', 'VIP-TK6G-QGD4', 'VIP-TKSX-X4G0', 'VIP-TO10-T64P', 'VIP-TOSL-1A4H', 'VIP-TP0O-MP9W', 'VIP-TPJ5-WTBM', 'VIP-TQ5D-0HVC', 'VIP-TS2S-GD89', 'VIP-TTAN-TICK', 'VIP-TVA5-YRNS', 'VIP-TWIN-8LWW', 'VIP-TYMM-6LTX', 'VIP-TZBL-5DC6', 'VIP-U1TE-KXMT', 'VIP-U3MB-SCE8', 'VIP-U61J-OAYB', 'VIP-U85N-VLSM', 'VIP-U8WO-B3SU', 'VIP-U97F-BV93', 'VIP-U9CY-61QY', 'VIP-UBNV-8EH9', 'VIP-UDG7-31OZ', 'VIP-UEPK-3M2B', 'VIP-UFZX-X21N', 'VIP-UIG4-I5W0', 'VIP-UJ8T-6KZK', 'VIP-UJHG-8OOH', 'VIP-ULFB-WV1I', 'VIP-UM98-LV8K', 'VIP-UNWS-1FZ6', 'VIP-UPP7-XIH7', 'VIP-UQ95-E5IQ', 'VIP-USS8-JDU6', 'VIP-UW4D-LJEH', 'VIP-UWOU-6MSY', 'VIP-UXL4-2SUI', 'VIP-V3MH-Z8C8', 'VIP-V4BV-OINM', 'VIP-V4UV-TZ9T', 'VIP-V5U5-NPUK', 'VIP-V654-8MR4', 'VIP-V8MB-RZRP', 'VIP-V8WS-38D5', 'VIP-V90O-T97W', 'VIP-VAHB-80XJ', 'VIP-VB9S-NY5Z', 'VIP-VDBB-69GC', 'VIP-VENB-Y43O', 'VIP-VF97-WG9D', 'VIP-VFBW-M81M', 'VIP-VFKB-Z186', 'VIP-VGEC-Z1VV', 'VIP-VHA3-KTU6', 'VIP-VHY3-C4E9', 'VIP-VK37-95UH', 'VIP-VM4W-J6X8', 'VIP-VQ6M-UINB', 'VIP-VQT2-CVKI', 'VIP-VRRR-K4UA', 'VIP-VTKO-G9AT', 'VIP-VUVT-D896', 'VIP-VV54-ZTE4', 'VIP-VVPQ-9HD6', 'VIP-VY7F-5I5C', 'VIP-VZBA-CPAH', 'VIP-W105-COHF', 'VIP-W26L-UIAP', 'VIP-W41P-JMFC', 'VIP-W42Q-FA3Q', 'VIP-W46F-TY0A', 'VIP-W7CD-2X0W', 'VIP-W9G1-XSRT', 'VIP-W9OW-S6HY', 'VIP-WB5V-AO7R', 'VIP-WBAH-T1B3', 'VIP-WBV1-1VXP', 'VIP-WM06-PKSC', 'VIP-WQTT-WVNZ', 'VIP-WRIA-H96H', 'VIP-WS3E-BJT0', 'VIP-WT16-FAYT', 'VIP-WT4Q-5NCU', 'VIP-WUEP-8KXM', 'VIP-WV5J-O378', 'VIP-WXGV-EAD2', 'VIP-WYDA-N5O8', 'VIP-WZ3M-I5YF', 'VIP-WZL9-9HU4', 'VIP-WZLB-MLUI', 'VIP-X0NA-EP4T', 'VIP-X4HE-M1I3', 'VIP-X4ZW-PG5F', 'VIP-X6OS-3CZJ', 'VIP-X80I-5GTH', 'VIP-XC7Q-4MVZ', 'VIP-XCR6-AY0G', 'VIP-XE5Q-SC5A', 'VIP-XEWS-NLDH', 'VIP-XEYU-V634', 'VIP-XF39-O8C6', 'VIP-XFLW-NZIL', 'VIP-XH90-LGDU', 'VIP-XHQ0-T8A1', 'VIP-XHXE-M8VS', 'VIP-XIL8-GIFO', 'VIP-XJW3-O8AG', 'VIP-XKA0-JQ9N', 'VIP-XP2B-JDXD', 'VIP-XR9L-7PCC', 'VIP-XT0K-BLKO', 'VIP-XTA7-DM76', 'VIP-XUOU-0DKG', 'VIP-XUQK-SEN0', 'VIP-Y0OH-520S', 'VIP-Y18I-CT9I', 'VIP-Y8M7-1054', 'VIP-Y9KU-M802', 'VIP-Y9RM-5B0R', 'VIP-YB50-E7TV', 'VIP-YB5U-AVRO', 'VIP-YGH6-GGXL', 'VIP-YHIV-2NCR', 'VIP-YHMT-0AHJ', 'VIP-YI1N-JCLQ', 'VIP-YIIH-S7XA', 'VIP-YIMU-YY6T', 'VIP-YJR7-8X05', 'VIP-YNG1-U4BW', 'VIP-YPD6-1LTW', 'VIP-YRFP-KAJZ', 'VIP-YU31-IMRY', 'VIP-YVPV-GRHW', 'VIP-YW5X-CALA', 'VIP-YWB0-R8Z3', 'VIP-YWMT-VNGJ', 'VIP-YYL8-O16P', 'VIP-YZEV-WEWO', 'VIP-YZUS-NRD6', 'VIP-Z42I-SFF7', 'VIP-Z9D3-D0WC', 'VIP-ZARG-LDMN', 'VIP-ZC6J-2I7R', 'VIP-ZDZY-TU49', 'VIP-ZEA5-29LQ', 'VIP-ZFH9-1IRP', 'VIP-ZGVD-TK46', 'VIP-ZL6V-347R', 'VIP-ZLIE-R7KQ', 'VIP-ZLOW-JK46', 'VIP-ZMBC-LO4C', 'VIP-ZMY2-9OTC', 'VIP-ZN73-ONDE', 'VIP-ZNWU-R92V', 'VIP-ZO11-L3E0', 'VIP-ZO4I-S9ME', 'VIP-ZOPM-L6SF', 'VIP-ZPVA-GUO7', 'VIP-ZPYL-NFAP', 'VIP-ZQ0R-0YK8', 'VIP-ZQAY-YU6M', 'VIP-ZQPI-3U6L', 'VIP-ZS74-1A7Q', 'VIP-ZUO1-U4TO', 'VIP-ZUSF-2ZNX', 'VIP-ZX57-YZHA', 'VIP-ZY9G-G8I3', 'VIP-ZYD2-2FPM', 'VIP-ZYSU-CI28', 'VIP-ZZ5M-CXKS']

VIP_LOCK = threading.Lock()
VIP_VERIFIED_USERS = set()

def load_vip_state():
    default_state = {
        "unused_codes": list(INITIAL_SINGLE_USE_CODES),
        "used_codes": {},
        "vip_users": [],
        "flexvip50_solved_students": [],
        "user_active_vip_code": {},
        "one_solve_consumed_codes": []
    }
    if os.path.exists(VIP_CODES_FILE):
        try:
            with open(VIP_CODES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                if "unused_codes" not in data:
                    data["unused_codes"] = list(INITIAL_SINGLE_USE_CODES)
                if "used_codes" not in data:
                    data["used_codes"] = {}
                if "vip_users" not in data:
                    data["vip_users"] = []
                if "flexvip50_solved_students" not in data:
                    data["flexvip50_solved_students"] = []
                if "user_active_vip_code" not in data:
                    data["user_active_vip_code"] = {}
                if "one_solve_consumed_codes" not in data:
                    data["one_solve_consumed_codes"] = []
                return data
        except Exception:
            pass
    save_vip_state(default_state)
    return default_state

def save_vip_state(state):
    try:
        with open(VIP_CODES_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print("⚠️ خطأ في حفظ حالة أكواد VIP:", e)

VIP_STATE = load_vip_state()

def is_user_vip(cid):
    scid = str(cid)
    if cid in VIP_VERIFIED_USERS and USERS.get(cid, {}).get("vip_unlocked", False):
        return True
    if USERS.get(cid, {}).get("vip_unlocked", False):
        return True
    return False

def get_vip_offers_and_contact_text():
    owner_clean = OWNER_USERNAME_TG.lstrip("@")
    nl = chr(10)
    return (
        f"أهلاً بك في الـ VIP 💎{nl}"
        f"━━━━━━━━━━━━━━━━━━━━{nl}"
        f"أدخل كود الـ VIP أولاً لفتح خيارات الحل.{nl}{nl}"
        f"💰 عروض الـ VIP:{nl}"
        f"• الطالب بـ 12{nl}"
        f"• الـ 2 بـ 22{nl}"
        f"• الـ 5 بـ 50{nl}"
        f"• الـ 10 بـ 75{nl}{nl}"
        f"📩 تواصل مع المطور <code>@{html.escape(owner_clean)}</code>، حوّل على الرقم <code>01030814309</code>، ابعت اسكرين التحويل، واستلم الكود منه.{nl}"
        f"━━━━━━━━━━━━━━━━━━━━{nl}"
        f"🔑 من فضلك أرسل كود الـ VIP الآن:"
    )

def send_vip_prompt(cid, custom_prefix=""):
    owner_clean = OWNER_USERNAME_TG.lstrip("@")
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(types.InlineKeyboardButton("👨‍💻 التواصل مع المطور (إرسال اسكرين التحويل)", url=f"https://t.me/{owner_clean}"))
    body = get_vip_offers_and_contact_text()
    nl = chr(10)
    full_msg = f"{custom_prefix}{nl}{nl}{body}" if custom_prefix else body
    bot.send_message(cid, full_msg, reply_markup=markup, parse_mode="HTML")

def get_user_vip_code(cid):
    scid = str(cid)
    code = USERS.get(cid, {}).get("vip_code")
    if code:
        return code
    with VIP_LOCK:
        return VIP_STATE.get("user_active_vip_code", {}).get(scid)

def check_flexvip50_can_solve(cid, student_id):
    if get_user_vip_code(cid) != LIMITED_50_VIP_CODE:
        return True, ""
    sid_clean = str(student_id or "").strip()
    with VIP_LOCK:
        solved_students = VIP_STATE.setdefault("flexvip50_solved_students", [])
        if sid_clean in solved_students:
            return True, ""
        if len(solved_students) >= LIMITED_50_VIP_MAX:
            return False, "❌ تم انتهاء الكود"
    return True, ""

def record_flexvip50_solved_student(cid, student_id):
    if get_user_vip_code(cid) != LIMITED_50_VIP_CODE:
        return False
    sid_clean = str(student_id or "").strip()
    if not sid_clean:
        return False
    with VIP_LOCK:
        solved_students = VIP_STATE.setdefault("flexvip50_solved_students", [])
        if sid_clean not in solved_students and len(solved_students) < LIMITED_50_VIP_MAX:
            solved_students.append(sid_clean)
            save_vip_state(VIP_STATE)
        return len(solved_students) >= LIMITED_50_VIP_MAX

def expire_user_vip_session(cid, reason_msg="❌ تم انتهاء الكود"):
    scid = str(cid)
    VIP_VERIFIED_USERS.discard(cid)
    with VIP_LOCK:
        if scid in VIP_STATE.get("vip_users", []):
            VIP_STATE["vip_users"].remove(scid)
        VIP_STATE.get("user_active_vip_code", {}).pop(scid, None)
        save_vip_state(VIP_STATE)
    USERS[cid] = {"running": False}
    send_home(cid, reason_msg or "اختار من القايمة:")

def redeem_vip_code(cid, raw_code):
    code_str = (raw_code or "").strip()
    scid = str(cid)
    if not code_str:
        return False, "❌ لم يتم إدخال كود. أرسل كود الـ VIP الصحيح."
    if code_str == PERMANENT_VIP_CODE:
        with VIP_LOCK:
            VIP_VERIFIED_USERS.add(cid)
            if scid not in VIP_STATE["vip_users"]:
                VIP_STATE["vip_users"].append(scid)
            VIP_STATE.setdefault("user_active_vip_code", {})[scid] = PERMANENT_VIP_CODE
            save_vip_state(VIP_STATE)
        return True, "✅ تم تفعيل كود الـ VIP الدائم بنجاح!"
    if code_str == LIMITED_50_VIP_CODE:
        with VIP_LOCK:
            solved_students = VIP_STATE.setdefault("flexvip50_solved_students", [])
            if len(solved_students) >= LIMITED_50_VIP_MAX:
                return False, "❌ تم انتهاء الكود"
            VIP_VERIFIED_USERS.add(cid)
            if scid not in VIP_STATE["vip_users"]:
                VIP_STATE["vip_users"].append(scid)
            VIP_STATE.setdefault("user_active_vip_code", {})[scid] = LIMITED_50_VIP_CODE
            save_vip_state(VIP_STATE)
        return True, "✅ تم تفعيل كود الـ VIP الدائم بنجاح!"
    with VIP_LOCK:
        unused = VIP_STATE.get("unused_codes", [])
        used = VIP_STATE.get("used_codes", {})
        if code_str in unused:
            consumed = VIP_STATE.setdefault("one_solve_consumed_codes", [])
            if code_str in consumed:
                unused.remove(code_str)
                used[code_str] = scid
                save_vip_state(VIP_STATE)
                return False, "❌ هذا الكود مستخدم من قبل ولا يصلح مرة أخرى."
            unused.remove(code_str)
            used[code_str] = scid
            if scid not in VIP_STATE["vip_users"]:
                VIP_STATE["vip_users"].append(scid)
            VIP_STATE.setdefault("user_active_vip_code", {})[scid] = code_str
            VIP_VERIFIED_USERS.add(cid)
            save_vip_state(VIP_STATE)
            return True, "✅ تم تفعيل كود الـ VIP بنجاح (صالح لحل واحد فقط)."
        elif code_str in used:
            return False, "❌ هذا الكود مستخدم من قبل ولا يصلح مرة أخرى."
        else:
            return False, "❌ كود الـ VIP غير صحيح."

def handle_vip_code_input(msg):
    cid = msg.chat.id
    entered_code = (msg.text or "").strip()
    ok, status_msg = redeem_vip_code(cid, entered_code)
    if ok:
        USERS[cid] = {"running": False, "awaiting_vip_code": False, "vip_unlocked": True, "vip_code": entered_code}
        if cid not in DB["users"]:
            DB["users"].append(cid)
            save_db(DB)
        name = msg.from_user.first_name or "مستخدم"
        nl = chr(10)
        welcome_txt = (
            f"💎 <b>أهلاً بك في الـ VIP يا {html.escape(name)}!</b>{nl}"
            f"{status_msg}{nl}{nl}"
            "تم فتح خيارات الحل، اختر المادة الآن:"
        )
        bot.send_message(cid, welcome_txt, reply_markup=get_main_keyboard(cid), parse_mode="HTML")
    else:
        USERS[cid] = {"running": False, "awaiting_vip_code": True, "vip_unlocked": False}
        send_vip_prompt(cid, custom_prefix=status_msg)

# ==========================================
# 🛡️ التحقق من الاشتراك
# ==========================================
def check_subscription(user_id):
    try:
        member = bot.get_chat_member(CHANNEL_USERNAME, user_id)
        if member.status in ['creator', 'administrator', 'member']:
            return True
    except Exception as e:
        print(f"Sub Check Error: {e}")
    return False

def send_subscribe_msg(cid):
    markup = types.InlineKeyboardMarkup(row_width=1)
    markup.add(types.InlineKeyboardButton("📢 اشترك في القناة", url="https://t.me/flexsolver"))
    markup.add(types.InlineKeyboardButton("✅ تحقق من الاشتراك", callback_data="check_sub"))
    try:
        bot.send_message(cid, "⚠️ <b>عذراً عزيزي،</b>\n\nللاستفادة من البوت، يجب عليك الاشتراك في قناتنا أولاً.\n\n👇 اضغط على اشترك ثم تحقق:", reply_markup=markup, parse_mode="HTML")
    except Exception as e:
        print(f"Error sending subscribe msg: {e}")

@bot.callback_query_handler(func=lambda call: call.data == "check_sub")
def callback_check_sub(call):
    cid = call.message.chat.id
    if check_subscription(cid):
        bot.answer_callback_query(call.id, "✅ تم التحقق بنجاح!")
        bot.delete_message(cid, call.message.message_id)
        cmd_start(call.message)
    else:
        bot.answer_callback_query(call.id, "❌ أنت لم تشترك في القناة بعد!", show_alert=True)

# ==========================================
# 🧹 دوال المطابقة (SPX)
# ==========================================
def canon(t):
    if not t: return ""
    t = html.unescape(str(t))
    t = re.sub(r'\[\[.*?\]\]', '', t)
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', t)).strip()

def norm(t):
    return canon(t).replace(' ', '').replace('"', '').replace("'", '').replace('`', '').lower()

def find_spx_answer(question_text):
    q_clean = canon(question_text)
    if 'levels' in STUDY_DATA:
        for lvl in STUDY_DATA['levels'].values():
            for q in lvl.get('questions', []):
                if canon(q.get('question', '')) == q_clean: return q.get('answer', '')
    for level, qs in ANSWERS_LEVEL.items():
        if isinstance(qs, list):
            for item in qs:
                if isinstance(item, dict) and item.get('answer'):
                    if len(q_clean) > 20 and canon(item['answer'])[:30] in q_clean: return item['answer']
    return None

def match_option(options, answer_text, is_spx=True):
    if not answer_text: return None
    ans_clean = norm(answer_text)
    for opt in options:
        txt = opt.get('text', '') if is_spx else opt.get('content', '')
        if norm(txt) == ans_clean: return opt['id']
    for opt in options:
        txt = opt.get('text', '') if is_spx else opt.get('content', '')
        if ans_clean in norm(txt): return opt['id']
    return None


def load_json(path):
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f: return json.load(f)
    except Exception: pass
    return {}

STUDY_DATA = load_json("study_data.json")
ANSWERS_LEVEL = load_json("answers_by_level.json")

# ==========================================
# 🤖 محرك SPX (الثقافة المالية)
# ==========================================
class SPXSolver:
    def __init__(self, login_id, password):
        self.login_id = login_id
        self.password = password
        self.s = requests.Session()
        self.s.headers.update({
            "accept": "application/json, text/plain, */*",
            "content-type": "application/json",
            "origin": BASE,
            "referer": f"{BASE}/subjects/{SUBJECT}/curriculum",
            "user-agent": "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 Chrome/139.0.0.0 Mobile Safari/537.36",
        })
        self.token = None

    def _req(self, method, path, **kw):
        url = path if path.startswith("http") else f"{BASE}{path}"
        try: return self.s.request(method, url, timeout=10, **kw)
        except Exception: return None

    def _get(self, path):
        r = self._req("GET", path)
        if r and r.status_code == 200:
            try: return r.json()
            except: return None
        return None

    def _post(self, path, payload=None): return self._req("POST", path, json=payload or {})
    def _put(self, path, payload=None): return self._req("PUT", path, json=payload or {})

    def login(self):
        r = self._post("/api/v1/auth/login", {"login_id": self.login_id, "password": self.password})
        if not r or r.status_code != 200: return False
        try: body = r.json()
        except: return False
        self.token = body.get("token") or (body.get("data") or {}).get("token")
        if not self.token:
            for c in self.s.cookies:
                if c.name == "learning_token":
                    self.token = c.value
                    break
        if not self.token: return False
        self.s.headers["authorization"] = f"Bearer {self.token}"
        return True

    def find_next(self):
        cur = self._get(f"/api/v1/subjects/{SUBJECT}/curriculum")
        if not cur or 'data' not in cur: return None, 0, 0
        total, completed, next_item = 0, 0, None
        for unit in cur['data']:
            for item in unit.get('items', []):
                total += 1
                if item.get('is_completed'): completed += 1
                elif not next_item: next_item = item
        return ("DONE", completed, total) if not next_item else (next_item, completed, total)

    def solve_chapter(self, chapter_id):
        d = self._get(f"/api/v1/chapters/{chapter_id}/blocks")
        if not d or 'data' not in d: return {"ok": False, "total": 0, "solved": 0}
        blocks = d['data'].get('blocks', [])
        cleared = set(d['data'].get('chapter', {}).get('cleared_block_ids', []))
        questions = [b for b in blocks if b.get('type') == 'question']
        
        solved = 0
        for q in questions:
            if q['id'] in cleared:
                solved += 1; continue
            for opt in q.get('options', []):
                r = self._post(f"/api/v1/chapters/{chapter_id}/answer", {"block_id": q['id'], "selected_option_id": opt['id'], "hint_used": 0})
                if r and r.status_code == 200:
                    try:
                        ans = r.json().get('data', {})
                        if ans.get('is_correct'): solved += 1; break
                        if ans.get('correct_option_id'):
                            self._post(f"/api/v1/chapters/{chapter_id}/answer", {"block_id": q['id'], "selected_option_id": ans['correct_option_id'], "hint_used": 0})
                            solved += 1; break
                    except: pass
        self._post(f"/api/v1/chapters/{chapter_id}/complete")
        return {"ok": True, "solved": solved, "total": len(questions)}

    def solve_review(self, review_id):
        r = self._post(f"/api/v1/reviews/{review_id}/complete")
        return {"ok": r and r.status_code == 200, "solved": 1, "total": 1}

    def solve_test(self, test_id):
        r = self._post(f"/api/v1/tests/{test_id}/start")
        if not r or r.status_code != 200: return {"ok": False, "solved": 0, "total": 0}
        try:
            data = r.json()['data']
            questions_map = data.get('questions', {})
            options_map = data.get('options', {})
            test_questions = data.get('test_questions', [])
        except: return {"ok": False, "solved": 0, "total": 0}
        
        solved = 0
        answers_batch = []
        for tq in test_questions:
            t_id = tq['id']
            q_id = str(tq['question_id'])
            q_text = questions_map.get(q_id, {}).get('question_text', '')
            options = options_map.get(q_id, [])
            if not q_text or not options: continue
            
            ans_text = find_spx_answer(q_text)
            chosen_id = match_option(options, ans_text, True) if ans_text else options[0]['id']
            answers_batch.append((t_id, chosen_id))
            if chosen_id: solved += 1
        
        for t_id, chosen_id in answers_batch:
            self._put(f"/api/v1/tests/{test_id}/questions/{t_id}/answer", {"selected_option_id": chosen_id})
        
        time.sleep(0.5)
        self._post(f"/api/v1/tests/{test_id}/submit")
        time.sleep(1)
        h = self._get(f"/api/v1/tests/{test_id}/history")
        passed, score = False, 0
        if h and 'data' in h:
            for e in h['data']:
                if e.get('status') == 'completed':
                    passed, score = e.get('passed'), e.get('correct_count', 0); break
        return {"ok": passed, "solved": score, "total": len(test_questions)}

# ==========================================
# 🐍 محرك Qureo (بايثون + JavaScript)
# ==========================================
def run_qureo_tool(cid_tg, message_id, STUDENT_ID, PASSWORD, content_id, json_file, platform_name):
    def load_json_tool(p):
        if not os.path.exists(p): return {}
        try:
            with open(p, encoding="utf-8") as f: return json.load(f)
        except: return {}

    max_data = load_json_tool(json_file)
    if not max_data:
        try: bot.edit_message_text(f"❌ ملف {json_file} مش موجود!", cid_tg, message_id)
        except: pass
        return

    try: bot.edit_message_text(f"⏳ جاري تسجيل الدخول لـ {platform_name}...", cid_tg, message_id)
    except: pass

    s = requests.Session()
    s.headers.update({
        "authority": "me-tp.qureo.education",
        "content-type": "application/json",
        "origin": QUREO_BASE,
        "referer": f"{QUREO_BASE}/",
        "user-agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/139.0.0.0 Safari/537.36"
    })
    lh = s.headers.copy()
    lh["origin"] = QUREO_PORTAL
    lh["referer"] = f"{QUREO_PORTAL}/"
    
    r = s.post(f"{QUREO_PORTAL}/oauth2/password-login", json={"student_id": STUDENT_ID, "password": PASSWORD}, headers=lh)
    token = s.cookies.get("egy_student_access_token")
    
    if not token: 
        try: bot.edit_message_text(f"❌ فشل الدخول! رد السيرفر: {r.status_code}.", cid_tg, message_id)
        except: pass
        DB["failed"] += 1
        save_db(DB)
        return
    
    if not consume_user_attempt(cid_tg):
        try: bot.edit_message_text("❌ محاولاتك خلصت قبل بدء الحل. تواصل مع الإدارة.", cid_tg, message_id)
        except: pass
        return

    s.headers["authorization"] = f"Bearer {token}"
    s.cookies.set("student_selected_content_id", content_id, domain="me-tp.qureo.education")

    def fix_indentation(code):
        if not code or not isinstance(code, str): return code
        lines = code.split('\n')
        fixed_lines = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                fixed_lines.append("")
            elif stripped.startswith("//") or stripped.startswith("console.log") or stripped.startswith("let ") or stripped.startswith("if ") or stripped.startswith("for ") or stripped.startswith("function ") or stripped.startswith("while "):
                if not line.startswith("  "):
                    fixed_lines.append("  " + stripped)
                else:
                    fixed_lines.append(line)
            else:
                fixed_lines.append(line)
        return '\n'.join(fixed_lines)

    def check_status(cid):
        s.cookies.set("_cf_s_path", f"/contents/chapter/{cid}", domain="me-tp.qureo.education")
        try:
            res = s.get(f"{QUREO_BASE}/api/study/students/chapters/{cid}")
            if res.status_code == 200:
                data = res.json()
                return data.get('best_correct_count', 0), data.get('completed_at') is not None
        except: pass
        return 0, False

    def solve_lectures(cid):
        s.cookies.set("_cf_s_path", f"/contents/chapter/{cid}", domain="me-tp.qureo.education")
        try:
            r = s.get(f"{QUREO_BASE}/api/study/chapters/{cid}")
            if r.status_code == 200:
                lectures = r.json().get('lectures', [])
                for lec in lectures:
                    s.put(f"{QUREO_BASE}/api/study/students/lectures/{lec['id']}", json={})
                    s.put(f"{QUREO_BASE}/api/study/students/lectures/{lec['id']}/complete", json={})
        except: pass

    def _safe_json_response(response):
        try:
            return response.json() if response is not None else {}
        except Exception:
            return {}

    def _get_result(cid, is_review=True):
        result_kind = "review/result" if is_review else "test/result"
        res = s.get(f"{QUREO_BASE}/api/study/students/chapters/{cid}/{result_kind}", timeout=20)
        body = _safe_json_response(res)
        return body.get("result", body) if isinstance(body, dict) else {}

    def _extract_model_answers(result):
        answers = {}
        for item in result.get("choice_results", []) or []:
            correct_id = next((x.get("choice", {}).get("id") for x in item.get("choices", []) or []
                               if x.get("correct") and isinstance(x.get("choice"), dict)), None)
            if correct_id is not None:
                answers[str(item.get("question_id"))] = ("choice", correct_id)
        for item in result.get("description_results", []) or []:
            model = item.get("model_answer")
            if model:
                answers[str(item.get("question_id"))] = ("description", model)
        return answers

    def _answer_question(qid, qtype, value, is_review=True):
        route = "review-questions" if is_review else "test-questions"
        if qtype == "description":
            endpoint = f"{QUREO_BASE}/api/study/students/{route}/{qid}/answer/description"
            payload = {"answer_code": str(value)}
        else:
            endpoint = f"{QUREO_BASE}/api/study/students/{route}/{qid}/answer/choice"
            payload = {"choice_id": int(value)}
        try:
            return s.put(endpoint, json=payload, timeout=20)
        except Exception:
            return None

    def _extract_qid(question):
        return str((question.get("question") or {}).get("id", ""))

    chapter_review_types = {}

    def solve_chapter(cid):
        # Follow the MANDO app's Qureo workflow: read the chapter result,
        # open the student's test, obtain model answers from the result API,
        # submit them, then verify the persisted score from the platform.
        s.cookies.set("_cf_s_path", f"/contents/chapter/{cid}", domain="me-tp.qureo.education")
        is_review = chapter_review_types.get(str(cid), True)
        try:
            chapter_res = s.get(f"{QUREO_BASE}/api/study/chapters/{cid}", timeout=20)
            if chapter_res.status_code != 200:
                return False, 0, 0
            chapter_data = _safe_json_response(chapter_res)
            chapter_meta = chapter_data.get("chapter", {}) if isinstance(chapter_data, dict) else {}
            total = int(chapter_meta.get("question_count", 0) or 0)
            if chapter_data.get("test_type") == "test":
                is_review = False
            lectures = sorted(chapter_data.get("lectures", []) or [], key=lambda x: x.get("seq", 0))
        except Exception:
            return False, 0, 0

        # Complete lecture content (including model solutions where exposed by the course API).
        for lec in lectures:
            try:
                lid = lec.get("id")
                if not lid:
                    continue
                s.put(f"{QUREO_BASE}/api/study/students/lectures/{lid}", json={}, timeout=20)
                lecture_res = s.get(f"{QUREO_BASE}/api/study/lectures/{lid}", timeout=20)
                lecture_data = _safe_json_response(lecture_res)
                for talk in lecture_data.get("talks", []) or []:
                    talk_type = talk.get("type")
                    body = talk.get("body") or {}
                    value = None
                    if talk_type in ("try", "try_large"):
                        codes = body.get("codes", []) or []
                        code = next((x for x in codes if x.get("editable")), codes[0] if codes else {})
                        if body.get("editor_type") in ("part", "line"):
                            placeholders = code.get("placeholders", []) or []
                            partial = [{"name": x.get("name", ""), "code": x.get("model_answer", "")} for x in placeholders]
                            value = {f"{talk_type}_partial": {"lang": code.get("lang") or ("python" if "python" in content_id else "javascript"), "answers": partial}}
                        elif code.get("model_answer"):
                            value = {talk_type: {"lang": code.get("lang") or ("python" if "python" in content_id else "javascript"), "answer": code["model_answer"]}}
                    elif talk_type in ("choice_question", "choice_survey"):
                        choices = body.get("choices", []) or []
                        if choices:
                            value = {talk_type: {"value": choices[0].get("value")}}
                    elif talk_type == "puzzle":
                        model = body.get("model_answer") or [x.get("id") for x in body.get("cards", []) if x.get("id")]
                        if model:
                            value = {"puzzle": {"answer": model}}
                    if value is not None:
                        s.put(f"{QUREO_BASE}/api/study/students/lecture-talks/{talk.get('id')}", json={"value": value}, timeout=20)
                s.put(f"{QUREO_BASE}/api/study/students/lectures/{lid}/complete", json={}, timeout=20)
            except Exception:
                continue

        if total <= 0:
            state = _get_result(cid, is_review)
            total = int(state.get("total_count", 0) or state.get("question_count", 0) or 0)
            if total <= 0 and state.get("correct_count", 0):
                return True, int(state.get("correct_count", 0)), int(state.get("correct_count", 0))

        try:
            state_res = s.get(f"{QUREO_BASE}/api/study/students/chapters/{cid}/test", timeout=20)
            state = _safe_json_response(state_res)
            result = _get_result(cid, is_review)
            correct = int(result.get("correct_count", 0) or 0)
            if total and not state.get("work_in_process") and state.get("visible_result") and correct >= total:
                return True, correct, total

            open_res = s.put(f"{QUREO_BASE}/api/study/students/chapters/{cid}/test", json={}, timeout=20)
            if open_res is None or open_res.status_code not in (200, 201, 204):
                return False, correct, total
            time.sleep(0.3)
            questions_res = s.get(f"{QUREO_BASE}/api/study/chapters/{cid}/test", timeout=20)
            questions = _safe_json_response(questions_res)
            if not isinstance(questions, list) or not questions:
                return False, correct, total
            if total <= 0:
                total = len(questions)

            answers = _extract_model_answers(result)
            # If the platform has not revealed the result key yet, make a first
            # legitimate attempt and re-read the result endpoint for model answers.
            if len(answers) < len(questions):
                for question in questions:
                    qid = _extract_qid(question)
                    choices = question.get("choices") or []
                    if not qid:
                        continue
                    if choices:
                        _answer_question(qid, "choice", choices[0].get("id"), is_review)
                    elif question.get("descriptions") is not None:
                        descriptions = question.get("descriptions") or []
                        editable = next((x for x in descriptions if isinstance(x, dict) and x.get("editable")), descriptions[0] if descriptions else {})
                        lang = str(editable.get("lang", "javascript")) if isinstance(editable, dict) else "javascript"
                        dummy = "print()" if "python" in lang.lower() else "console.log();"
                        _answer_question(qid, "description", dummy, is_review)
                time.sleep(1.2)
                result = _get_result(cid, is_review)
                correct = int(result.get("correct_count", 0) or 0)
                if correct >= total:
                    return True, correct, total
                answers = _extract_model_answers(result)
                if len(answers) < len(questions):
                    return False, correct, total
                # A fresh test session is needed before applying the extracted answers.
                s.put(f"{QUREO_BASE}/api/study/students/chapters/{cid}/test", json={}, timeout=20)
                time.sleep(0.4)
                questions_res = s.get(f"{QUREO_BASE}/api/study/chapters/{cid}/test", timeout=20)
                questions = _safe_json_response(questions_res)
                if not isinstance(questions, list) or not questions:
                    return False, correct, total

            submitted = 0
            for question in questions:
                qid = _extract_qid(question)
                answer = answers.get(qid)
                if qid and answer:
                    response = _answer_question(qid, answer[0], answer[1], is_review)
                    if response is not None and response.status_code in (200, 201, 204):
                        submitted += 1
            time.sleep(1.2)
            result = _get_result(cid, is_review)
            correct = int(result.get("correct_count", 0) or 0)
            return (correct >= total and total > 0), correct, total
        except Exception as exc:
            logging.exception("Qureo chapter %s failed: %s", cid, exc)
            return False, 0, total

    # Discover the real chapter IDs from the signed-in student's course,
    # rather than assuming that chapter IDs are consecutive or fixed forever.
    chapters_to_solve = []
    try:
        course_res = s.get(f"{QUREO_BASE}/api/study/courses/{content_id}", timeout=20)
        course_data = _safe_json_response(course_res)
        section = course_data.get("basic_section") if isinstance(course_data, dict) else None
        section_id = section.get("id") if isinstance(section, dict) else None
        if section_id is None:
            sections = course_data.get("sections", []) if isinstance(course_data, dict) else []
            if sections and isinstance(sections[0], dict):
                section_id = sections[0].get("id")
        if section_id is not None:
            section_res = s.get(f"{QUREO_BASE}/api/study/sections/{section_id}", timeout=20)
            section_data = _safe_json_response(section_res)
            chapters_to_solve = section_data.get("chapters", []) if isinstance(section_data, dict) else []
            chapters_to_solve = sorted(chapters_to_solve, key=lambda item: item.get("seq", 0))
            for chapter in chapters_to_solve:
                chapter_review_types[str(chapter.get("id"))] = chapter.get("test_type", "review") == "review"
    except Exception:
        logging.exception("Could not discover Qureo course chapters")

    # Compatibility fallback for course versions that do not expose sections.
    if not chapters_to_solve:
        total_fallback = 54 if content_id == "javascript_ar" else 25
        start_fallback = 90001 if content_id == "javascript_ar" else 511001
        chapters_to_solve = [{"id": start_fallback + i} for i in range(total_fallback)]
    total_chapters = len(chapters_to_solve)

    activities = ["🚀 بدء..."]
    last_update_time = 0
    fail_count = 0
    failed_chapters = []
    locked_chapters = 0

    for chap_idx, chapter_entry in enumerate(chapters_to_solve):
        if not USERS.get(cid_tg, {}).get('running'): break
        cid = chapter_entry.get("id")
        
        if time.time() - last_update_time > 2:
            percent = int(((chap_idx + 1) / total_chapters) * 100)
            progress_bar = "█" * (percent // 10) + "░" * (10 - (percent // 10))
            status_text = (
                f"⏳ <b>جاري الحل ({platform_name})...</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"👤 كود: <code>{STUDENT_ID}</code>\n"
                f"📊 التقدم: <code>[{progress_bar}] {percent}%</code>\n"
                f"🎯 العنصر: <code>فصل {chap_idx + 1} من {total_chapters}</code>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📝 <b>آخر النشاطات:</b>\n"
            )
            for act in activities[-4:]: status_text += f"• {act}\n"
            try: bot.edit_message_text(status_text, cid_tg, message_id)
            except: pass
            last_update_time = time.time()
        
        solve_lectures(cid)
        ok, solved, total = solve_chapter(cid)
        
        if total == -1:
            activities.append(f"🔒 فصل {chap_idx + 1} (مقفول)")
            locked_chapters += 1
        elif total == 0:
            activities.append(f"⚠️ فصل {chap_idx + 1} (خطأ - هنعيد المحاولة)")
            failed_chapters.append((chap_idx, chapter_entry))
        elif ok:
            activities.append(f"✅ فصل {chap_idx + 1} (PERFECT)")
        else:
            activities.append(f"❌ فصل {chap_idx + 1} ({solved}/{total} - هنعيد المحاولة)")
            failed_chapters.append((chap_idx, chapter_entry))

    # Retry chapters that the platform did not confirm as completed. This also
    # catches earlier false-success records because solve_chapter re-reads the
    # student's persisted result before deciding that a chapter is complete.
    still_failed = []
    if failed_chapters:
        activities.append(f"🔄 إعادة محاولة {len(failed_chapters)} فصل غير مكتمل...")
    for chap_idx, chapter_entry in failed_chapters:
        if not USERS.get(cid_tg, {}).get('running'):
            still_failed.append((chap_idx, chapter_entry))
            continue
        retry_cid = chapter_entry.get("id")
        try:
            time.sleep(0.8)
            solve_lectures(retry_cid)
            retry_ok, retry_solved, retry_total = solve_chapter(retry_cid)
        except Exception:
            logging.exception("Retry failed for Qureo chapter %s", retry_cid)
            retry_ok, retry_solved, retry_total = False, 0, 0
        if retry_ok:
            activities.append(f"✅ فصل {chap_idx + 1} اتحل بعد إعادة المحاولة ({retry_solved}/{retry_total})")
        else:
            activities.append(f"❌ فصل {chap_idx + 1} لسه غير مكتمل ({retry_solved}/{retry_total})")
            still_failed.append((chap_idx, chapter_entry))

    fail_count = locked_chapters + len(still_failed)
    reached_50_limit = False
    if fail_count == 0 and total_chapters > 0:
        DB["success"] += 1
        reached_50_limit = record_flexvip50_solved_student(cid_tg, STUDENT_ID)
        send_solve_channel_notice(platform_name, total_chapters, total_chapters, STUDENT_ID)
    else:
        DB["failed"] += 1
    
    # مجاني بالكامل - لا يتم خصم أي فرص

    save_db(DB)

    final_status = "🎉 <b>تم حل المنهج بالكامل!</b>" if fail_count == 0 and total_chapters > 0 else "⚠️ <b>الحل غير مكتمل؛ راجع الفصول التي لم تؤكد المنصة حلها.</b>"
    final_text = (
        f"{final_status}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 كود: <code>{STUDENT_ID}</code>\n"
        f"📸 <b>أرسل صورة النتيجة لـ</b> {OWNER_USERNAME}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📝 <b>ملخص النشاط:</b>\n"
    )
    for act in activities[-10:]: final_text += f"• {act}\n"
    try: bot.edit_message_text(final_text, cid_tg, message_id)
    except: pass
    if reached_50_limit:
        expire_user_vip_session(cid_tg, "❌ تم انتهاء الكود")
    elif fail_count == 0 and total_chapters > 0 and consume_one_solve_code_if_applicable(cid_tg):
        send_vip_prompt(cid_tg, custom_prefix="✅ تم إنهاء الحل، وهذا الكود صالح لحل واحد فقط.")

# ==========================================
# 🧠 محرك SPX (الثالثة) - اللفة الرئيسية
# ==========================================
def run_spx_tool(cid_tg, message_id, login_id, password):
    solver = SPXSolver(login_id, password)
    if not solver.login():
        try: bot.edit_message_text("❌ فشل الدخول للثقافة المالية!", cid_tg, message_id)
        except: pass
        DB["failed"] += 1
        save_db(DB)
        return

    if not consume_user_attempt(cid_tg):
        try: bot.edit_message_text("❌ محاولاتك خلصت قبل بدء الحل. تواصل مع الإدارة.", cid_tg, message_id)
        except: pass
        return

    activities = ["🚀 بدء..."]
    last_update_time = 0
    fail_count = 0

    while USERS.get(cid_tg, {}).get('running'):
        item, completed, total = solver.find_next()
        if item == "DONE" or not item: break
        
        item_title = item.get('title', '')
        itype = item.get('item_type')
        item_id = item.get('id')
        
        if itype == "chapter":
            res = solver.solve_chapter(item_id)
        elif itype == "review":
            solver.solve_review(item_id)
            res = {"solved": 1, "total": 1}
        elif itype == "test":
            res = solver.solve_test(item_id)
        else:
            res = {}
        
        activities.append(f"✅ {item_title[:20]}")
        if not res.get('ok', True): fail_count += 1
        
        if time.time() - last_update_time > 2:
            percent = int((completed / total) * 100) if total > 0 else 0
            progress_bar = "█" * (percent // 10) + "░" * (10 - (percent // 10))
            
            status_text = (
                f"⏳ <b>جاري حل الثقافة المالية...</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"👤 كود: <code>{login_id}</code>\n"
                f"📊 التقدم: <code>[{progress_bar}] {percent}%</code>\n"
                f"🎯 العنصر: <code>{item_title[:40]}</code>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📝 <b>آخر النشاطات:</b>\n"
            )
            for act in activities[-4:]: status_text += f"• {act}\n"
            
            try: bot.edit_message_text(status_text, cid_tg, message_id)
            except: pass
            last_update_time = time.time()

    reached_50_limit_spx = False
    if fail_count > 0 or completed == 0 or total == 0:
        DB["failed"] += 1
    else:
        DB["success"] += 1
        reached_50_limit_spx = record_flexvip50_solved_student(cid_tg, login_id)
        send_solve_channel_notice("الثقافة المالية", max(0, completed), max(0, total), login_id)
        
    # مجاني بالكامل - لا يتم خصم أي فرص
        
    save_db(DB)

    final_status = "🎉 <b>تم إنهاء الثقافة المالية!</b>" if fail_count == 0 and completed > 0 and total > 0 else "⚠️ <b>الحل غير مكتمل!</b>"
    final_text = (
        f"{final_status}\\n"
        f"━━━━━━━━━━━━━━━━━━━━\\n"
        f"👤 كود: <code>{login_id}</code>\\n"
        f"📸 <b>أرسل صورة النتيجة لـ</b> {OWNER_USERNAME}\\n"
    )
    try: bot.edit_message_text(final_text, cid_tg, message_id)
    except: pass
    if reached_50_limit_spx:
        expire_user_vip_session(cid_tg, "❌ تم انتهاء الكود")
    elif fail_count == 0 and completed > 0 and consume_one_solve_code_if_applicable(cid_tg):
        send_vip_prompt(cid_tg, custom_prefix="✅ تم إنهاء الحل، وهذا الكود صالح لحل واحد فقط.")

# ==========================================
# 🎨 الواجهة الرئيسية
# ==========================================
@bot.message_handler(commands=["start"])
def cmd_start(msg):
    remember_user(msg)
    cid = msg.chat.id
    if DB.get("banned", {}).get(str(cid)):
        bot.send_message(cid, "🚫 <b>عذراً، أنت محظور من استخدام البوت.</b>", parse_mode="HTML")
        return
    if not check_subscription(cid):
        send_subscribe_msg(cid)
        return
    if cid not in DB["users"]:
        DB["users"].append(cid)
        save_db(DB)
    USERS.setdefault(cid, {"running": False})
    USERS[cid]["running"] = False
    USER_FLOW.pop(cid, None)
    send_home(cid)

# ==========================================
# 👑 أوامر الأونر
# ==========================================
@bot.message_handler(commands=["cmds"])
def cmd_owner_commands(msg):
    cid = msg.chat.id
    if cid != OWNER_ID: return
    text = (
        f"👑 <b>أوامر المالك</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📊 <code>/cmd</code> - الإحصائيات\n"
        f"➕ <code>/solve [ID] [العدد]</code> - إضافة فرص\n"
        f"💎 <code>/vip [ID]</code> - تفعيل VIP\n"
        f"❌ <code>/unvip [ID]</code> - إزالة VIP\n"
        f"🔄 <code>/reset [ID]</code> - تصفير الفرص\n"
        f"🚫 <code>/ban [ID]</code> - حظر مستخدم\n"
        f"📢 <code>/broadcast [رسالتك]</code> - إذاعة\n"
    )
    bot.send_message(cid, text, parse_mode="HTML")

@bot.message_handler(commands=["vip"])
def cmd_owner_vip(msg):
    cid = msg.chat.id
    if cid != OWNER_ID: return
    try:
        args = msg.text.replace("/vip", "").strip().split()
        if len(args) < 1:
            bot.reply_to(msg, "⚠️ <b>الاستخدام الصحيح:</b>\n<code>/vip 8549348815</code>", parse_mode="HTML")
            return
        target_id = args[0]
        if "credits" not in DB: DB["credits"] = {}
        DB["credits"][target_id] = "max"
        save_db(DB)
        bot.reply_to(msg, f"💎 تم تفعيل <b>العضوية اللانهائية (VIP)</b> للطالب <code>{target_id}</code>.", parse_mode="HTML")
    except Exception as e:
        bot.reply_to(msg, f"⚠️ خطأ: {e}")

@bot.message_handler(commands=["unvip"])
def cmd_owner_unvip(msg):
    cid = msg.chat.id
    if cid != OWNER_ID: return
    try:
        args = msg.text.replace("/unvip", "").strip().split()
        if len(args) < 1: return
        target_id = args[0]
        if "credits" in DB and target_id in DB["credits"]:
            del DB["credits"][target_id]
            save_db(DB)
            bot.reply_to(msg, f"✅ تم إزالة الـ VIP من الطالب <code>{target_id}</code>.", parse_mode="HTML")
        else:
            bot.reply_to(msg, f"⚠️ هذا الطالب ليس VIP بالفعل.")
    except Exception as e:
        bot.reply_to(msg, f"⚠️ خطأ: {e}")

@bot.message_handler(commands=["ban"])
def cmd_owner_ban(msg):
    cid = msg.chat.id
    if cid != OWNER_ID: return
    try:
        args = msg.text.replace("/ban", "").strip().split()
        if len(args) < 1: return
        target_id = args[0]
        if "banned" not in DB: DB["banned"] = {}
        DB["banned"][target_id] = True
        save_db(DB)
        bot.reply_to(msg, f"🚫 تم حظر الطالب <code>{target_id}</code> من استخدام البوت.", parse_mode="HTML")
    except Exception as e:
        bot.reply_to(msg, f"⚠️ خطأ: {e}")

@bot.message_handler(commands=["reset"])
def cmd_owner_reset(msg):
    cid = msg.chat.id
    if cid != OWNER_ID: return
    try:
        args = msg.text.replace("/reset", "").strip().split()
        if len(args) < 1: return
        target_id = args[0]
        if "credits" not in DB: DB["credits"] = {}
        DB["credits"][target_id] = 0
        save_db(DB)
        bot.reply_to(msg, f"🔄 تم تصفير فرص الطالب <code>{target_id}</code>.", parse_mode="HTML")
    except Exception as e:
        bot.reply_to(msg, f"⚠️ خطأ: {e}")

@bot.message_handler(commands=["solve"])
def cmd_owner_add_credit(msg):
    cid = msg.chat.id
    if cid != OWNER_ID: return
    try:
        args = msg.text.replace("/solve", "").strip().split()
        if len(args) < 2:
            bot.reply_to(msg, "⚠️ <b>الاستخدام الصحيح:</b>\n<code>/solve 8549348815 10</code>", parse_mode="HTML")
            return
        target_id = args[0]
        amount = int(args[1])
        if "credits" not in DB: DB["credits"] = {}
        if DB["credits"].get(target_id) == "max":
            bot.reply_to(msg, f"⚠️ هذا الطالب VIP بالفعل.")
            return
        if target_id not in DB["credits"]: DB["credits"][target_id] = 0
        DB["credits"][target_id] += amount
        save_db(DB)
        bot.reply_to(msg, f"✅ تم إضافة <code>{amount}</code> فرصة للطالب <code>{target_id}</code>.", parse_mode="HTML")
    except ValueError:
        bot.reply_to(msg, "⚠️ <b>الاستخدام الصحيح:</b>\n<code>/solve 8549348815 10</code>", parse_mode="HTML")

@bot.message_handler(commands=["cmd"])
def cmd_owner_stats(msg):
    cid = msg.chat.id
    if cid != OWNER_ID: return
    db = load_db()
    text = (
        f"👑 <b>لوحة تحكم البوت</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 إجمالي المستخدمين: <code>{len(db.get('users', []))}</code>\n"
        f"✅ عمليات ناجحة: <code>{db.get('success', 0)}</code>\n"
        f"❌ عمليات فاشلة: <code>{db.get('failed', 0)}</code>\n"
    )
    bot.send_message(cid, text, parse_mode="HTML")

@bot.message_handler(commands=["broadcast"])
def cmd_owner_broadcast(msg):
    cid = msg.chat.id
    if cid != OWNER_ID: return
    text_to_send = msg.text.replace("/broadcast", "").strip()
    if not text_to_send:
        bot.reply_to(msg, "⚠️ <b>الاستخدام:</b> <code>/broadcast رسالتك هنا</code>", parse_mode="HTML")
        return
    db = load_db()
    users = db.get("users", [])
    if not users:
        bot.reply_to(msg, "⚠️ مفيش مستخدمين مسجلين.")
        return
    sent_count = 0
    failed_count = 0
    status_msg = bot.reply_to(msg, f"⏳ جاري الإرسال لـ {len(users)} مستخدم...")
    for user_id in users:
        try:
            bot.send_message(user_id, f"📢 <b>رسالة إدارية:</b>\n\n{text_to_send}", parse_mode="HTML")
            sent_count += 1
            time.sleep(0.05)
        except: failed_count += 1
    bot.edit_message_text(
        f"✅ <b>تمت الإذاعة!</b>\n\n📤 تم الإرسال لـ: <code>{sent_count}</code>\n🚫 فشل الإرسال لـ: <code>{failed_count}</code>",
        chat_id=cid, message_id=status_msg.message_id, parse_mode="HTML"
    )

# ==========================================
# 🧠 استقبال الأزرار
# ==========================================
@bot.callback_query_handler(func=lambda c: True)
def cb(call):
    cid = call.message.chat.id
    data = call.data or ""

    if data == "check_sub":
        if check_subscription(cid):
            bot.answer_callback_query(call.id, "✅ تم التحقق من الاشتراك.")
            send_home(cid, "✅ الاشتراك اتأكد. اختار من القايمة:")
        else:
            bot.answer_callback_query(call.id, "لسه الاشتراك مش ظاهر عندي.", show_alert=True)
        return
    if data == "home":
        bot.answer_callback_query(call.id)
        send_home(cid)
        return
    if data in ("topup_menu", "attempts_order"):
        bot.answer_callback_query(call.id)
        send_topup_menu(cid)
        return
    if re.fullmatch(r"topup_(10|20|30|40|50)", data):
        amount = int(data.split("_")[-1])
        if amount not in TOPUP_AMOUNTS:
            bot.answer_callback_query(call.id, "قيمة غير صحيحة.", show_alert=True)
            return
        USER_FLOW[cid] = {"step": "sender_phone", "amount": amount}
        bot.answer_callback_query(call.id)
        bot.send_message(cid, f"🎟️ طلبك: <b>{amount} محاولة</b> بسعر <b>{ATTEMPT_PACK_PRICES[amount]} جنيه</b>.\\n\\nحوّل المبلغ على الرقم:\\n<code>{TOPUP_PHONE}</code>\\n\\nبعد التحويل، اكتب رقم الموبايل اللي حولت منه.", parse_mode="HTML")
        return
    if data == "my_balance":
        bot.answer_callback_query(call.id, ("محاولاتك: غير محدودة ♾️" if cid == OWNER_ID or get_attempts(cid) == "max" else f"محاولاتك المتبقية: {get_attempts(cid)}"), show_alert=True)
        return
    if data == "admin_panel":
        if cid != OWNER_ID:
            bot.answer_callback_query(call.id, "⛔ القسم ده للإدارة فقط.", show_alert=True)
            return
        USER_FLOW[cid] = {"step": "admin_password"}
        bot.answer_callback_query(call.id)
        bot.send_message(cid, "🔐 اكتب كلمة سر لوحة Admin:")
        return
    if data == "admin_remove_attempts":
        if cid != OWNER_ID or cid not in ADMIN_SESSIONS:
            bot.answer_callback_query(call.id, "⛔ غير مصرح.", show_alert=True)
            return
        USER_FLOW[cid] = {"step": "admin_remove_username"}
        bot.answer_callback_query(call.id)
        bot.send_message(cid, "👤 ابعت يوزر الشخص اللي عايز تشيل منه محاولات (مثال: @username):")
        return

    if data == "admin_add_attempts":
        if cid != OWNER_ID or cid not in ADMIN_SESSIONS:
            bot.answer_callback_query(call.id, "⛔ غير مصرح.", show_alert=True)
            return
        USER_FLOW[cid] = {"step": "admin_attempt_username"}
        bot.answer_callback_query(call.id)
        bot.send_message(cid, "👤 ابعت يوزر الشخص اللي عايز تضيف له محاولات (مثال: @username):")
        return

    if data.startswith("free_claim_"):
        campaign_id = data[len("free_claim_"):]
        uid = str(call.from_user.id)
        try:
            member = bot.get_chat_member(CHANNEL_USERNAME, call.from_user.id)
            if getattr(member, "status", "left") in ("left", "kicked"):
                bot.answer_callback_query(call.id, "لازم تكون عضو في الجروب الأول عشان تستلم المحاولة.", show_alert=True)
                return
        except Exception:
            logging.exception("Could not verify group membership for free attempt claim")
            bot.answer_callback_query(call.id, "تعذر التأكد من عضويتك. تأكد أن البوت مشرف في الجروب وحاول تاني.", show_alert=True)
            return
        with ATTEMPTS_LOCK:
            campaigns = DB.setdefault("free_attempt_campaigns", {})
            campaign = campaigns.get(campaign_id)
            if not campaign:
                bot.answer_callback_query(call.id, "العرض ده انتهى أو غير متاح.", show_alert=True)
                return
            claimed = campaign.setdefault("claimed", [])
            if uid in claimed:
                bot.answer_callback_query(call.id, "استلمت المحاولة المجانية قبل كده بالفعل.", show_alert=True)
                return
            credits = DB.setdefault("credits", {})
            if uid != str(OWNER_ID) and credits.get(uid, 0) != "max":
                try:
                    credits[uid] = int(credits.get(uid, 0) or 0) + 1
                except (TypeError, ValueError):
                    credits[uid] = 1
            claimed.append(uid)
            users = DB.setdefault("users", [])
            if call.from_user.id not in users and uid not in {str(x) for x in users}:
                users.append(call.from_user.id)
            profile = DB.setdefault("user_profiles", {}).setdefault(uid, {})
            profile["username"] = (call.from_user.username or "").lower()
            profile["first_name"] = call.from_user.first_name or ""
            save_db(DB)
        bot.answer_callback_query(call.id, "🎁 اتضافت لك محاولة مجانية بنجاح!", show_alert=True)
        try:
            bot.send_message(call.from_user.id, "🎁 <b>مبروك! اتضافت لك محاولة مجانية واحدة.</b>", parse_mode="HTML")
        except Exception:
            pass
        return

    if data == "admin_free_attempt_all":
        if cid != OWNER_ID or cid not in ADMIN_SESSIONS:
            bot.answer_callback_query(call.id, "⛔ غير مصرح.", show_alert=True)
            return
        # Telegram does not expose a complete member list to bots. Create a one-time
        # claim campaign so every group member can receive one attempt by pressing the button.
        campaign_id = secrets.token_hex(4)
        with ATTEMPTS_LOCK:
            DB.setdefault("free_attempt_campaigns", {})[campaign_id] = {"claimed": [], "created_at": int(time.time())}
            save_db(DB)
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("🎁 استلام محاولة مجانية", callback_data=f"free_claim_{campaign_id}"))
        bot.answer_callback_query(call.id, "تم نشر عرض المحاولة المجانية في الجروب.", show_alert=True)
        try:
            bot.send_message(
                CHANNEL_USERNAME,
                "🎁 <b>محاولة مجانية لكل أعضاء الجروب!</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "اضغط الزر لاستلام محاولة مجانية واحدة على حسابك.\n"
                "كل عضو يقدر يستلمها مرة واحدة فقط.\n"
                "✨ بواسطة <b>FLEX</b>",
                reply_markup=markup,
                parse_mode="HTML"
            )
            bot.send_message(cid, "✅ تم نشر زر استلام المحاولة المجانية في الجروب. كل عضو يضغط عليه تُضاف له محاولة واحدة، حتى لو مش مسجل في البوت قبل كده.")
        except Exception:
            logging.exception("Failed to publish free-attempt claim campaign to %s", CHANNEL_USERNAME)
            bot.send_message(cid, "⚠️ تعذر نشر العرض. تأكد أن البوت مشرف في الجروب وله صلاحية إرسال الرسائل.")
        show_admin_panel(cid)
        return

    if data.startswith("topup_approve_") or data.startswith("topup_reject_"):
        if cid != OWNER_ID or cid not in ADMIN_SESSIONS:
            bot.answer_callback_query(call.id, "⛔ غير مصرح.", show_alert=True)
            return
        if data.startswith("topup_approve_"):
            action, req_id = "approve", data[len("topup_approve_"):]
        else:
            action, req_id = "reject", data[len("topup_reject_"):]
        req = next((r for r in DB.get("topup_requests", []) if str(r.get("id")) == req_id), None)
        if not req or req.get("status") != "pending":
            bot.answer_callback_query(call.id, "الطلب اتعالج قبل كده.", show_alert=True)
            return
        if action == "approve":
            if req.get("attempts"):
                target_id = str(req["user_id"])
                credits = DB.setdefault("credits", {})
                current = credits.get(target_id, 0)
                if current != "max":
                    credits[target_id] = int(current or 0) + int(req["attempts"])
                req["status"] = "approved"
                save_db(DB)
                try:
                    bot.send_message(req["user_id"], f"✅ تمت الموافقة على طلبك!\\n🎟️ تمت إضافة {req['attempts']} محاولة إلى حسابك.\\nرصيد محاولاتك الحالي: {attempts_label(req['user_id'])}")
                except Exception:
                    pass
                bot.answer_callback_query(call.id, "تمت إضافة المحاولات.")
                bot.edit_message_text(f"✅ تم قبول الطلب #{req_id} وإضافة {req['attempts']} محاولة.", cid, call.message.message_id)
            else:
                with WALLET_LOCK:
                    wallet = DB.setdefault("wallet_egp", {})
                    key = str(req["user_id"])
                    wallet[key] = int(wallet.get(key, 0) or 0) + int(req["amount"])
                    req["status"] = "approved"
                    save_db(DB)
                try:
                    bot.send_message(req["user_id"], f"✅ تمت إضافة الرصيد بنجاح!\\n💰 تمت إضافة {req['amount']} جنيه إلى رصيدك.\\nرصيدك الحالي: {get_wallet_balance(req['user_id'])} جنيه.")
                except Exception:
                    pass
                bot.answer_callback_query(call.id, "تمت إضافة الرصيد.")
                bot.edit_message_text(f"✅ تم قبول الطلب #{req_id} وإضافة {req['amount']} جنيه.", cid, call.message.message_id)
        else:
            req["status"] = "rejected"
            save_db(DB)
            try:
                bot.send_message(req["user_id"], "❌ تم رفض طلب شحن الرصيد. لو عندك إيصال تحويل تواصل مع الإدارة.")
            except Exception:
                pass
            bot.answer_callback_query(call.id, "تم رفض الطلب.")
            bot.edit_message_text(f"❌ تم رفض الطلب #{req_id}.", cid, call.message.message_id)
        return
    if data in ("sel_js", "sel_python", "sel_spx"):
        platform_map = {"sel_js": ("js", "JavaScript"), "sel_python": ("python", "Python"), "sel_spx": ("spx", "الثقافة المالية")}
        platform, title = platform_map[data]
        USERS.setdefault(cid, {"running": False})
        USERS[cid]["platform"] = platform
        USERS[cid].pop("login_id", None)
        USERS[cid].pop("password", None)
        bot.answer_callback_query(call.id)
        bot.send_message(cid, f"✅ اخترت <b>{title}</b>\\n\\n📝 أرسل كود الطالب:", parse_mode="HTML")
        return
    if data == "start_solve":
        if "login_id" in USERS.get(cid, {}) and "password" in USERS.get(cid, {}):
            ok_q, q_notice = enqueue_solve_job(cid, call.message.message_id, USERS[cid].get("platform"))
            bot.answer_callback_query(call.id, q_notice, show_alert=not ok_q)
        else:
            bot.answer_callback_query(call.id, "⚠️ البيانات ناقصة.", show_alert=True)
        return
    bot.answer_callback_query(call.id)

# ==========================================
# 🆔 استقبال الكود والباسورد
# ==========================================
@bot.message_handler(func=lambda msg: not msg.text or not msg.text.startswith("/"))
def route_text_messages(msg):
    remember_user(msg)
    cid = msg.chat.id
    text_in = (msg.text or "").strip()
    flow = USER_FLOW.get(cid, {})

    if flow.get("step") == "admin_password":
        USER_FLOW.pop(cid, None)
        if cid == OWNER_ID and text_in == ADMIN_PASSWORD:
            ADMIN_SESSIONS.add(cid)
            bot.send_message(cid, "✅ تم فتح لوحة Admin.")
            show_admin_panel(cid)
        else:
            bot.send_message(cid, "❌ كلمة السر غير صحيحة.")
        return

    if flow.get("step") == "admin_remove_username":
        if cid != OWNER_ID or cid not in ADMIN_SESSIONS:
            USER_FLOW.pop(cid, None)
            return
        target_id = find_user_id_by_username(text_in)
        if not target_id:
            bot.send_message(cid, "⚠️ اليوزر مش موجود في سجل البوت. خلي الشخص يعمل /start الأول، وبعدها جرّب تاني.")
            return
        USER_FLOW[cid] = {"step": "admin_remove_amount", "target_id": target_id, "username": text_in}
        bot.send_message(cid, "🔢 اكتب عدد المحاولات اللي عايز تشيلها:")
        return

    if flow.get("step") == "admin_remove_amount":
        if cid != OWNER_ID or cid not in ADMIN_SESSIONS:
            USER_FLOW.pop(cid, None)
            return
        try:
            amount = int(text_in)
            if amount <= 0:
                raise ValueError
        except ValueError:
            bot.send_message(cid, "⚠️ اكتب رقم صحيح أكبر من صفر.")
            return
        target_id = str(flow["target_id"])
        current = DB.setdefault("credits", {}).get(target_id, 0)
        if current == "max":
            bot.send_message(cid, "⚠️ الحساب ده محاولاته غير محدودة (VIP)، مش هينفع إزالة عدد منها. أزل VIP الأول.")
            USER_FLOW.pop(cid, None)
            show_admin_panel(cid)
            return
        try:
            current = int(current or 0)
        except (TypeError, ValueError):
            current = 0
        removed = min(current, amount)
        DB["credits"][target_id] = current - removed
        save_db(DB)
        USER_FLOW.pop(cid, None)
        bot.send_message(cid, f"✅ تم إزالة {removed} محاولة من المستخدم <code>{target_id}</code>. المتبقي: <b>{current-removed}</b>.", parse_mode="HTML")
        try:
            bot.send_message(int(target_id), f"➖ تم تحديث محاولاتك. المحاولات المتبقية: <b>{current-removed}</b>.", parse_mode="HTML")
        except Exception:
            pass
        show_admin_panel(cid)
        return

    if flow.get("step") == "admin_attempt_username":
        if cid != OWNER_ID or cid not in ADMIN_SESSIONS:
            USER_FLOW.pop(cid, None)
            return
        target_id = find_user_id_by_username(text_in)
        if not target_id:
            bot.send_message(cid, "⚠️ اليوزر مش موجود في سجل البوت. خلي الشخص يعمل /start الأول، وبعدها جرّب تاني.")
            return
        USER_FLOW[cid] = {"step": "admin_attempt_amount", "target_id": target_id, "username": text_in}
        bot.send_message(cid, "🔢 اكتب عدد المحاولات اللي عايز تضيفها، أو اكتب <code>flex999</code> للمحاولات اللانهائية.", parse_mode="HTML")
        return

    if flow.get("step") == "admin_attempt_amount":
        if cid != OWNER_ID or cid not in ADMIN_SESSIONS:
            USER_FLOW.pop(cid, None)
            return
        target_id = str(flow["target_id"])
        if text_in.lower() == "flex999":
            DB.setdefault("credits", {})[target_id] = "max"
            result = "محاولات غير محدودة ♾️"
        else:
            try:
                amount = int(text_in)
                if amount <= 0:
                    raise ValueError
            except ValueError:
                bot.send_message(cid, "⚠️ اكتب رقم أكبر من صفر أو flex999.")
                return
            current = DB.setdefault("credits", {}).get(target_id, 0)
            if current == "max":
                result = "الحساب عنده محاولات غير محدودة بالفعل ♾️"
            else:
                DB["credits"][target_id] = int(current or 0) + amount
                result = f"تمت إضافة {amount} محاولة. الإجمالي: {DB['credits'][target_id]}"
        save_db(DB)
        USER_FLOW.pop(cid, None)
        try:
            bot.send_message(int(target_id), f"🎟️ تم تحديث محاولاتك: <b>{html.escape(result)}</b>", parse_mode="HTML")
        except Exception:
            pass
        bot.send_message(cid, f"✅ {result} للمستخدم <code>{target_id}</code>.", parse_mode="HTML")
        show_admin_panel(cid)
        return

    if flow.get("step") == "sender_phone":
        # Validate Egyptian sender number; hyphen is placed last to avoid an invalid regex range.
        if not re.fullmatch(r"[0-9+ -]{8,20}", text_in):
            bot.send_message(cid, "⚠️ رقم التحويل غير صحيح. اكتب الرقم بالأرقام فقط أو مع + أو مسافات.")
            return
        amount = int(flow["amount"])
        reqs = DB.setdefault("topup_requests", [])
        next_id = max([int(r.get("id", 0)) for r in reqs] or [0]) + 1
        req = {
            "id": next_id, "user_id": cid,
            "username": getattr(msg.from_user, "username", None),
            "name": getattr(msg.from_user, "first_name", None) or "غير متاح",
            "amount": ATTEMPT_PACK_PRICES[amount], "attempts": amount, "sender_phone": text_in,
            "status": "pending", "created_at": int(time.time())
        }
        reqs.append(req)
        save_db(DB)

        admin_markup = types.InlineKeyboardMarkup(row_width=2)
        admin_markup.add(
            types.InlineKeyboardButton("✅ قبول وإضافة المحاولات", callback_data=f"topup_approve_{next_id}"),
            types.InlineKeyboardButton("❌ رفض", callback_data=f"topup_reject_{next_id}")
        )
        uname = ("@" + req["username"]) if req.get("username") else "بدون يوزر"
        admin_text = (
            f"🔔 <b>طلب محاولات جديد #{next_id}</b>\n"
            f"👤 الاسم: {html.escape(req['name'])} ({html.escape(uname)})\n"
            f"🆔 Telegram ID: <code>{cid}</code>\n"
            f"🎟️ عدد المحاولات المطلوبة: <b>{amount} محاولة</b>\n"
            f"💵 المبلغ المطلوب: <b>{ATTEMPT_PACK_PRICES[amount]} جنيه</b>\n"
            f"📱 رقم التحويل منه: <code>{html.escape(text_in)}</code>\n"
            f"📌 الحالة: في انتظار مراجعة الإدارة"
        )
        try:
            bot.send_message(OWNER_ID, admin_text, reply_markup=admin_markup, parse_mode="HTML")
            bot.send_message(cid, "✅ تم إرسال طلب المحاولات للإدارة بنجاح. هيوصلك إشعار بعد مراجعة الطلب.")
        except Exception as e:
            logging.exception("Top-up request #%s saved but notification failed", next_id)
            try:
                bot.send_message(cid, "⚠️ تم حفظ طلبك، لكن تعذر إرسال إشعار للإدارة حاليًا. تواصل مع الإدارة أو حاول لاحقًا.")
            except Exception:
                pass
            # Keep the request pending so it remains visible in Admin > pending requests.
        USER_FLOW.pop(cid, None)
        return

    if cid in USERS and "platform" in USERS[cid] and "login_id" not in USERS[cid]:
        step_id(msg)


def step_id(msg):
    cid = msg.chat.id
    USERS[cid]['login_id'] = msg.text.strip()
    m = bot.send_message(cid, "🔑 أرسل كلمة المرور:")
    bot.register_next_step_handler(m, step_pass)

def step_pass(msg):
    cid = msg.chat.id
    pw = msg.text.strip()
    try: bot.delete_message(cid, msg.message_id)
    except: pass
    if cid not in USERS or 'platform' not in USERS[cid]:
        bot.send_message(cid, "⚠️ الجلسة انتهت، يرجى إرسال /start من جديد.")
        return
    USERS[cid]['password'] = pw
    
    markup = types.InlineKeyboardMarkup().add(types.InlineKeyboardButton("🚀 بدء الحل التلقائي", callback_data="start_solve"))
    bot.send_message(cid, "✅ <b>تم حفظ البيانات!</b>\n\nاضغط لبدء الحل.", reply_markup=markup, parse_mode="HTML")

# ==========================================
# 🚀 تشغيل البوت
# ==========================================

# ==========================================
# 🚦 نظام الطابور (لتخفيف الضغط على السيرفر)
# ==========================================
SOLVE_QUEUE = queue.Queue()
QUEUE_LOCK = threading.Lock()
ACTIVE_JOB = None  # dict with cid, platform, login_id, etc.
WAITING_JOBS = []  # ordered list of dicts with cid, msg_id, platform, login_id, password, content_id, json_file, platform_name


def get_queue_position(cid):
    with QUEUE_LOCK:
        for idx, job in enumerate(WAITING_JOBS, start=1):
            if job["cid"] == cid:
                return idx, len(WAITING_JOBS)
        return None, len(WAITING_JOBS)


def notify_waiting_users():
    with QUEUE_LOCK:
        snapshot = [
            (idx, job["cid"], job["msg_id"], job["login_id"], len(WAITING_JOBS))
            for idx, job in enumerate(WAITING_JOBS, start=1)
        ]
    for pos, w_cid, w_msg_id, w_login_id, total_waiting in snapshot:
        ahead = pos - 1
        txt = (
            f"⏳ <b>يوجد ضغط حالياً على البوت</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 كود: <code>{html.escape(str(w_login_id))}</code>\n"
            f"🎟️ <b>دورك في الطابور:</b> <code>#{pos}</code>\n"
            f"👥 <b>المنتظرون قبلك:</b> <code>{ahead}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>سيبدأ الحل تلقائياً بمجرد وصول دورك.</i>"
        )
        try:
            bot.edit_message_text(txt, w_cid, w_msg_id, parse_mode="HTML")
        except Exception:
            pass


def consume_one_solve_code_if_applicable(cid):
    code = get_user_vip_code(cid)
    if not code:
        return False
    if code == PERMANENT_VIP_CODE or code == LIMITED_50_VIP_CODE:
        return False
    scid = str(cid)
    with VIP_LOCK:
        consumed = VIP_STATE.setdefault("one_solve_consumed_codes", [])
        if code not in consumed:
            consumed.append(code)
        used = VIP_STATE.setdefault("used_codes", {})
        used[code] = scid
        if scid in VIP_STATE.get("vip_users", []):
            VIP_STATE["vip_users"].remove(scid)
        VIP_STATE.get("user_active_vip_code", {}).pop(scid, None)
        save_vip_state(VIP_STATE)
    VIP_VERIFIED_USERS.discard(cid)
    USERS[cid] = {"running": False, "awaiting_vip_code": True, "vip_unlocked": False}
    return True

def enqueue_solve_job(cid, msg_id, platform):
    user_data = USERS.get(cid, {})
    login_id = user_data.get("login_id")
    password = user_data.get("password")
    if not login_id or not password:
        return False, "⚠️ البيانات ناقصة."

    can_solve, block_reason = check_flexvip50_can_solve(cid, login_id)
    if not can_solve:
        expire_user_vip_session(cid, block_reason)
        return False, block_reason

    with QUEUE_LOCK:
        if ACTIVE_JOB and ACTIVE_JOB.get("cid") == cid:
            return False, "⏳ لديك عملية حل قيد التنفيذ حالياً."
        if any(j.get("cid") == cid for j in WAITING_JOBS):
            return False, "🎟️ أنت موجود بالفعل في الطابور، انتظر دورك."

        if platform == "spx":
            job = {
                "cid": cid,
                "msg_id": msg_id,
                "platform": "spx",
                "login_id": login_id,
                "password": password,
                "platform_name": "الثقافة المالية",
            }
        elif platform == "js":
            job = {
                "cid": cid,
                "msg_id": msg_id,
                "platform": "qureo",
                "login_id": login_id,
                "password": password,
                "content_id": "javascript_ar",
                "json_file": "javascript_final_db.json",
                "platform_name": "JavaScript",
            }
        elif platform == "python":
            job = {
                "cid": cid,
                "msg_id": msg_id,
                "platform": "qureo",
                "login_id": login_id,
                "password": password,
                "content_id": "python_short_ar",
                "json_file": "max.json",
                "platform_name": "Python",
            }
        else:
            return False, "⚠️ يرجى اختيار المادة أولاً."

        # Check availability here, but deduct only after the platform confirms login.
        if cid != OWNER_ID:
            available = DB.setdefault("credits", {}).get(str(cid), 0)
            if available != "max":
                try:
                    if int(available or 0) < 1:
                        return False, "❌ محاولاتك خلصت. تواصل مع الإدارة لزيادة المحاولات."
                except (TypeError, ValueError):
                    return False, "❌ رصيد المحاولات غير صالح. تواصل مع الإدارة."

        has_active = ACTIVE_JOB is not None
        WAITING_JOBS.append(job)
        pos = len(WAITING_JOBS)
        ahead = pos - 1

    USERS[cid]["queued"] = True
    SOLVE_QUEUE.put(job)

    if has_active or ahead > 0:
        wait_msg = (
            f"⏳ <b>يوجد ضغط حالياً على البوت</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"👤 كود: <code>{html.escape(str(login_id))}</code>\n"
            f"🎟️ <b>دورك في الطابور:</b> <code>#{pos}</code>\n"
            f"👥 <b>المنتظرون قبلك:</b> <code>{ahead}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"<i>تمت إضافتك للطابور وسيبدأ الحل تلقائياً عند وصول دورك.</i>"
        )
        try:
            bot.edit_message_text(wait_msg, cid, msg_id, parse_mode="HTML")
        except Exception:
            pass
        return True, f"🎟️ تمت إضافتك للطابور — دورك #{pos}"
    else:
        return True, "🚀 بدأ الحل!"


def queue_worker():
    global ACTIVE_JOB
    while True:
        job = SOLVE_QUEUE.get()
        cid = job["cid"]
        msg_id = job["msg_id"]
        try:
            with QUEUE_LOCK:
                if job in WAITING_JOBS:
                    WAITING_JOBS.remove(job)
                ACTIVE_JOB = job

            if cid not in USERS:
                USERS[cid] = {}
            USERS[cid]["queued"] = False
            USERS[cid]["running"] = True

            notify_waiting_users()

            start_notice = (
                f"🚀 <b>وصل دورك! جاري بدء الحل...</b>\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"👤 كود: <code>{html.escape(str(job['login_id']))}</code>\n"
                f"📚 المادة: <b>{html.escape(str(job['platform_name']))}</b>"
            )
            try:
                bot.edit_message_text(start_notice, cid, msg_id, parse_mode="HTML")
            except Exception:
                pass

            if job["platform"] == "spx":
                run_spx_tool(cid, msg_id, job["login_id"], job["password"])
            else:
                run_qureo_tool(
                    cid,
                    msg_id,
                    job["login_id"],
                    job["password"],
                    job["content_id"],
                    job["json_file"],
                    job["platform_name"],
                )
        except Exception as e:
            print(f"⚠️ خطأ أثناء تنفيذ مهمة الطابور للمستخدم {cid}: {e}")
            try:
                bot.send_message(cid, f"⚠️ حدث خطأ أثناء تنفيذ الحل: <code>{html.escape(str(e))}</code>", parse_mode="HTML")
            except Exception:
                pass
        finally:
            if cid in USERS:
                USERS[cid]["running"] = False
                USERS[cid]["queued"] = False
            with QUEUE_LOCK:
                ACTIVE_JOB = None
            notify_waiting_users()
            SOLVE_QUEUE.task_done()

if __name__ == "__main__":
    threading.Thread(target=queue_worker, daemon=True).start()
    print("👑 SONIC X (JS + Python + SPX) Started with Queue...")
    while True:
        try:
            bot.infinity_polling(timeout=60, long_polling_timeout=60)
        except Exception as e:
            print(f"⚠️ انقطع الاتصال: {e}")
            time.sleep(5)
