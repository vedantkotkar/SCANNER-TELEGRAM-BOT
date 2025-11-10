# bot.py
import os, requests, json, sqlite3, logging
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters, CallbackQueryHandler, ContextTypes

BACKEND_URL = os.environ.get("BACKEND_URL")  # e.g. https://exam-ocr-backend.onrender.com
BACKEND_TOKEN = os.environ.get("BACKEND_TOKEN")  # must match backend
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
if not TELEGRAM_TOKEN or not BACKEND_URL:
    raise RuntimeError("Set TELEGRAM_TOKEN and BACKEND_URL env vars")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# sqlite setup (local file)
DB_PATH = os.environ.get("DB_PATH", "students.db")
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
c = conn.cursor()
c.execute("""
CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT,
    first_name TEXT,
    middle_name TEXT,
    surname TEXT,
    class_std TEXT,
    mobile TEXT,
    school TEXT,
    medium TEXT,
    raw_ocr TEXT,
    raw_llm TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
""")
conn.commit()

def format_result(res):
    lines = []
    full_name = " ".join(filter(None, [res.get("first_name",""), res.get("middle_name",""), res.get("surname","")])).strip()
    if full_name: lines.append(f"Name: {full_name}")
    if res.get("class_std"): lines.append(f"Class: {res.get('class_std')}")
    if res.get("mobile"): lines.append(f"Mobile: {res.get('mobile')}")
    if res.get("school"): lines.append(f"School: {res.get('school')}")
    return "\n".join(lines)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("📸 Please send an image of student data to scan.")

async def receive_image(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    photo = msg.photo[-1] if msg.photo else None
    if not photo:
        await msg.reply_text("Please send an image.")
        return
    await msg.reply_text("🖼️ Image received! Scanning student data with AI...")

    f = await photo.get_file()
    file_bytes = await f.download_as_bytearray()

    # send to backend
    headers = {"x-backend-token": BACKEND_TOKEN} if BACKEND_TOKEN else {}
    files = {"file": ("form.jpg", file_bytes, "image/jpeg")}
    resp = requests.post(f"{BACKEND_URL}/extract", headers=headers, files=files, timeout=60)
    if resp.status_code != 200:
        await msg.reply_text(f"Extraction failed: {resp.status_code} {resp.text}")
        return
    data = resp.json()
    # format
    text = format_result(data)
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Save Data", callback_data=json.dumps({"act":"save","data":data})),
         InlineKeyboardButton("✏️ Edit Data", callback_data=json.dumps({"act":"edit","data":data}))]
    ])
    await msg.reply_text("📋 Extracted Student Data:\n\n" + text, reply_markup=keyboard)

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    payload = json.loads(query.data)
    act = payload.get("act")
    data = payload.get("data", {})
    if act == "save":
        # save to sqlite
        full_name = " ".join(filter(None,[data.get("first_name",""), data.get("middle_name",""), data.get("surname","")])).strip()
        c.execute("""
            INSERT INTO students (name, first_name, middle_name, surname, class_std, mobile, school, medium, raw_ocr, raw_llm)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (full_name, data.get("first_name",""), data.get("middle_name",""), data.get("surname",""),
              data.get("class_std","") or data.get("class",""), data.get("mobile",""), data.get("school",""), data.get("medium",""),
              data.get("raw_ocr",""), data.get("raw_llm","")))
        conn.commit()
        await query.edit_message_text("✅ Saved.")
    elif act == "edit":
        # simple: send the JSON back and ask user to reply with corrected JSON (or implement a nicer edit flow)
        await query.edit_message_text("✏️ Reply with corrected data in format `first_name|middle_name|surname|class|mobile|school|medium`")

async def manual_edit_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # expects text in the exact pipe-separated format
    txt = update.message.text.strip()
    parts = txt.split("|")
    if len(parts) < 7:
        await update.message.reply_text("Invalid format. Use: first_name|middle_name|surname|class|mobile|school|medium")
        return
    first, middle, surname, cls, mobile, school, medium = parts[:7]
    full = " ".join(filter(None, [first, middle, surname]))
    c.execute("""
        INSERT INTO students (name, first_name, middle_name, surname, class_std, mobile, school, medium)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (full, first, middle, surname, cls, mobile, school, medium))
    conn.commit()
    await update.message.reply_text("✅ Edited & Saved.")

def main():
    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, receive_image))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), manual_edit_handler))
    app.run_polling()

if __name__ == "__main__":
    main()
