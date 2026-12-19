import os
import re
import sqlite3
from threading import Thread
from flask import Flask
from datetime import datetime
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

# ==========================================
# الإعدادات الأساسية
# ==========================================
# ضع توكن البوت الخاص بك هنا من @BotFather
TOKEN = os.environ["BOT_TOKEN"]

# ضع كلمة السر التي تريدها للدخول إلى البوت (غيّرها لما يناسبك)
BOT_PASSWORD = os.environ["BOT_PASSWORD"]

# ملف قاعدة البيانات
DB_FILE = "jackbot_v4.db"

bot = telebot.TeleBot(TOKEN, parse_mode="HTML")


def get_conn():
    conn = sqlite3.connect(DB_FILE, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with get_conn() as conn:
        # جدول المعاملات (أضفنا message_id لربط كل معاملة برسالتها)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS entries_v4 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                message_id INTEGER,
                party_name TEXT NOT NULL,
                entry_type TEXT NOT NULL,
                expr_text TEXT NOT NULL,
                value REAL NOT NULL,
                logged_at TEXT NOT NULL
            )
        """)
        # جدول نسب الرسوم
        conn.execute("""
            CREATE TABLE IF NOT EXISTS rates_v4 (
                chat_id INTEGER PRIMARY KEY,
                deposit_rate REAL NOT NULL DEFAULT 0.0,
                payment_rate REAL NOT NULL DEFAULT 0.0
            )
        """)
        # جدول المستخدمين المصرح لهم بكلمة السر
        conn.execute("""
            CREATE TABLE IF NOT EXISTS auth_users (
                user_id INTEGER PRIMARY KEY,
                authorized_at TEXT NOT NULL
            )
        """)
        conn.commit()


# ==========================================
# دوال الحماية بكلمة السر
# ==========================================
def is_authorized(user_id):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT user_id FROM auth_users WHERE user_id = ?", (user_id,)
        ).fetchone()
        return row is not None


def authorize_user(user_id):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO auth_users (user_id, authorized_at) VALUES (?, ?)",
            (user_id, now_str)
        )
        conn.commit()


# ==========================================
# دوال قاعدة البيانات
# ==========================================
def ensure_rates(chat_id):
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO rates_v4 (chat_id, deposit_rate, payment_rate) VALUES (?, 0.0, 0.0)",
            (chat_id,)
        )
        row = conn.execute(
            "SELECT deposit_rate, payment_rate FROM rates_v4 WHERE chat_id = ?",
            (chat_id,)
        ).fetchone()
        conn.commit()
        return float(row["deposit_rate"]), float(row["payment_rate"])


def update_rate(chat_id, kind, val):
    ensure_rates(chat_id)
    with get_conn() as conn:
        if kind == "deposit":
            conn.execute("UPDATE rates_v4 SET deposit_rate = ? WHERE chat_id = ?", (val, chat_id))
        else:
            conn.execute("UPDATE rates_v4 SET payment_rate = ? WHERE chat_id = ?", (val, chat_id))
        conn.commit()


def add_entry(chat_id, message_id, party_name, entry_type, expr_text, value):
    now_str = datetime.now().strftime("%d/%m %H:%M")
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO entries_v4 (chat_id, message_id, party_name, entry_type, expr_text, value, logged_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (chat_id, message_id, party_name, entry_type, expr_text, value, now_str)
        )
        conn.commit()


def delete_entry_by_message_id(chat_id, message_id):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, party_name, entry_type, value FROM entries_v4 WHERE chat_id = ? AND message_id = ? LIMIT 1",
            (chat_id, message_id)
        ).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM entries_v4 WHERE id = ?", (row["id"],))
        conn.commit()
        return dict(row)


def delete_last_entry(chat_id):
    with get_conn() as conn:
        last = conn.execute(
            "SELECT id, party_name, entry_type, value FROM entries_v4 WHERE chat_id = ? ORDER BY id DESC LIMIT 1",
            (chat_id,)
        ).fetchone()
        if not last:
            return None
        conn.execute("DELETE FROM entries_v4 WHERE id = ?", (last["id"],))
        conn.commit()
        return dict(last)


def clear_invoice(chat_id):
    with get_conn() as conn:
        conn.execute("DELETE FROM entries_v4 WHERE chat_id = ?", (chat_id,))
        conn.commit()


# ==========================================
# دوال الحساب والتنسيق
# ==========================================
def fmt_num(num):
    val = round(float(num), 4)
    if abs(val - round(val)) < 1e-9:
        return str(int(round(val)))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def safe_eval_math(expr):
    if not expr or not re.fullmatch(r"[0-9+\-*/.]+", expr):
        return None
    if expr[0] in "*/." or expr[-1] in "+-*/.":
        return None
    if ".." in expr or "//" in expr or "**" in expr:
        return None

    tokens = re.findall(r"\d+(?:\.\d+)?|[+\-*/]", expr)
    if "".join(tokens) != expr:
        return None

    try:
        md_stack = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok in ("*", "/"):
                if not md_stack or i + 1 >= len(tokens):
                    return None
                left = md_stack.pop()
                right = float(tokens[i + 1])
                if tok == "*":
                    md_stack.append(left * right)
                else:
                    if right == 0:
                        return None
                    md_stack.append(left / right)
                i += 2
            elif tok in ("+", "-"):
                md_stack.append(tok)
                i += 1
            else:
                md_stack.append(float(tok))
                i += 1

        if not md_stack or isinstance(md_stack[0], str):
            return None

        total = md_stack[0]
        i = 1
        while i < len(md_stack):
            op = md_stack[i]
            if i + 1 >= len(md_stack) or isinstance(md_stack[i + 1], str):
                return None
            nxt = md_stack[i + 1]
            if op == "+":
                total += nxt
            elif op == "-":
                total -= nxt
            else:
                return None
            i += 2

        return float(total)
    except Exception:
        return None


def is_pure_calc_expression(text):
    s = text.strip().replace(" ", "")
    if not s or not re.fullmatch(r"[0-9+\-*/.]+", s):
        return False
    return any(op in s[1:] for op in "+-*/")


def parse_entry_message(text, fallback_name):
    raw = text.strip()
    if not raw:
        return None

    lower = raw.lower()
    if lower in ("kidokid", "kd", "تصفير", "مسح الحساب", "الحساب", "كشف", "التقرير"):
        return None
    if raw.startswith(("رسوم الايداع", "رسوم الإيداع", "رسوم الدفع", "/")):
        return None

    # 1. حالة k100 أو K100 -> إضافة إلى المدفوعات
    if lower.startswith("k") and len(raw) > 1 and re.search(r"\d", raw[1:]):
        math_part = raw[1:].strip().replace(" ", "")
        computed = safe_eval_math(math_part)
        if computed is None or computed == 0:
            return None
        abs_val = abs(computed)
        expr_display = f"{math_part}" if ("*" in math_part or "/" in math_part) else f"{fmt_num(abs_val)}*1"
        return {
            "party_name": fallback_name,
            "entry_type": "payment",
            "expr_text": expr_display,
            "value": abs_val,
        }

    # 2. حالة -100 -> خصم مباشر من المتبقي
    if raw.startswith("-"):
        math_part = raw[1:].strip().replace(" ", "")
        computed = safe_eval_math(math_part)
        if computed is None or computed == 0:
            return None
        abs_val = abs(computed)
        expr_display = f"-{math_part}" if ("*" in math_part or "/" in math_part) else f"-{fmt_num(abs_val)}"
        return {
            "party_name": fallback_name,
            "entry_type": "deduct",
            "expr_text": expr_display,
            "value": abs_val,
        }

    # 3. حالة +100 أو رقم موجب -> إضافة إلى الإيداعات
    sign_prefix = ""
    body = raw
    if body[0] == "+":
        sign_prefix = "+"
        body = body[1:].strip()

    name_matches = re.findall(r"[A-Za-z\u0600-\u06FF_]+", body)
    math_part = re.sub(r"[A-Za-z\u0600-\u06FF_\s]+", "", body)

    if not math_part or not re.search(r"\d", math_part):
        return None

    computed = safe_eval_math(math_part)
    if computed is None or computed == 0:
        return None

    abs_val = abs(computed)
    expr_display = f"{math_part}" if ("*" in math_part or "/" in math_part) else f"{fmt_num(abs_val)}*1"
    party_name = "_".join(name_matches) if name_matches else fallback_name

    # إذا كان يبدأ بـ + أو رقم بدون اسم -> إيداع
    entry_type = "deposit"
    if name_matches and sign_prefix != "+":
        entry_type = "payment"

    return {
        "party_name": party_name,
        "entry_type": entry_type,
        "expr_text": expr_display,
        "value": abs_val,
    }


def render_report(chat_id, minimized=False):
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT party_name, entry_type, expr_text, value, logged_at
            FROM entries_v4
            WHERE chat_id = ?
            ORDER BY id ASC
            """,
            (chat_id,)
        ).fetchall()

    dep_rate, pay_rate = ensure_rates(chat_id)

    deposits = [r for r in rows if r["entry_type"] == "deposit"]
    payments = [r for r in rows if r["entry_type"] == "payment"]
    deducts = [r for r in rows if r["entry_type"] == "deduct"]

    total_dep = sum(float(r["value"]) for r in deposits)
    total_pay = sum(float(r["value"]) for r in payments)
    total_deduct = sum(float(r["value"]) for r in deducts)

    dep_fee_amount = total_dep * (dep_rate / 100.0)
    pay_fee_amount = total_pay * (pay_rate / 100.0)

    net_dep = total_dep - dep_fee_amount
    net_pay = total_pay + pay_fee_amount
    remaining = net_dep - net_pay - total_deduct

    lines = []

    if not minimized:
        lines.append(f"<b>الإيداع ({len(deposits)})</b>\n")
        for r in deposits[-15:]:
            lines.append(f"{r['logged_at']} ({r['expr_text']})={fmt_num(r['value'])} <b>{r['party_name']}</b>")
        lines.append(f"\nإجمالي الإيداعات: <b>{fmt_num(total_dep)}</b>\n")

        lines.append(f"<b>المدفوعات ({len(payments)})</b>\n")
        for r in payments[-15:]:
            lines.append(f"{r['logged_at']} ({r['expr_text']})={fmt_num(r['value'])} <b>{r['party_name']}</b>")
        lines.append("")

        if deducts:
            lines.append(f"<b>خصومات المتبقي ({len(deducts)})</b>\n")
            for r in deducts[-10:]:
                lines.append(f"{r['logged_at']} ({r['expr_text']}) <b>{r['party_name']}</b>")
            lines.append("")

    lines.append(f"رسوم الإيداع: {fmt_num(dep_rate)}%   نسبة الإيداع: {fmt_num(dep_fee_amount)}")
    lines.append(f"رسوم الدفع: {fmt_num(pay_rate)}%     نسبة الدفع: {fmt_num(pay_fee_amount)}")
    lines.append(f"إجمالي الإيداعات: <b>{fmt_num(total_dep)}</b>")
    lines.append(f"الإيداع الصافي: <b>{fmt_num(net_dep)}</b>")
    lines.append(f"المدفوعات: <b>{fmt_num(net_pay)}</b>")
    if total_deduct > 0:
        lines.append(f"الخصومات: <b>-{fmt_num(total_deduct)}</b>")
    lines.append(f"المتبقي: <b>{fmt_num(remaining)}</b>")

    markup = InlineKeyboardMarkup()
    if minimized:
        markup.add(InlineKeyboardButton("|عرض التفاصيل|", callback_data="view_full"))
    else:
        markup.add(InlineKeyboardButton("|تصغير الرسالة|", callback_data="view_min"))

    return "\n".join(lines), markup


# ==========================================
# التحقق من كلمة السر قبل أي أمر
# ==========================================
def check_auth(message):
    user_id = message.from_user.id
    if is_authorized(user_id):
        return True

    # إذا أرسل كلمة السر الصحيحة
    if message.text and message.text.strip() == BOT_PASSWORD:
        authorize_user(user_id)
        bot.reply_to(
            message,
            "✅ <b>تم تفعيل حسابك بنجاح!</b>\nيمكنك الآن استخدام البوت.\n\n"
            "• <code>+100</code> ← إضافة إلى الإيداعات\n"
            "• <code>k100</code> ← إضافة إلى المدفوعات\n"
            "• <code>-100</code> ← خصم من المتبقي\n"
            "• <code>kd</code> (مع الرد على رسالة) ← حذف تلك المعاملة أو آخر معاملة\n"
            "• <code>kidokid</code> ← تصفير الحساب بالكامل"
        )
        return False  # لمنع معالجة كلمة السر كرقم

    bot.reply_to(message, "🔒 <b>هذا البوت محمي!</b>\nيرجى إرسال كلمة السر أولاً لاستخدامه.")
    return False


# ==========================================
# معالجات الأوامر والرسائل
# ==========================================
@bot.message_handler(commands=["start", "go"])
def on_go(message):
    if not check_auth(message):
        return
    bot.reply_to(
        message,
        "👋 أهلاً بك في <b>Jackbot v4</b>!\n\n"
        "• <code>+100</code> ← إيداع\n"
        "• <code>k100</code> ← مدفوعات\n"
        "• <code>-100</code> ← خصم من المتبقي\n"
        "• <code>10*4+5*9</code> ← يرد بالناتج فقط <code>=85</code>\n"
        "• <code>kd</code> (رد على رسالة المعاملة أو بدون رد) ← حذف المعاملة / آخر معاملة\n"
        "• <code>kidokid</code> ← تصفير الحساب بالكامل\n"
        "• <code>رسوم الايداع 2</code> / <code>رسوم الدفع 1</code>"
    )


@bot.message_handler(func=lambda m: bool(m.text and m.text.strip().lower() == "kidokid"))
def on_clear_invoice(message):
    if not check_auth(message):
        return
    clear_invoice(message.chat.id)
    bot.reply_to(message, "🗑️ تم تصفير الحساب بالكامل بنجاح.")


@bot.message_handler(func=lambda m: bool(m.text and m.text.strip().lower() == "kd"))
def on_delete_entry(message):
    if not check_auth(message):
        return

    deleted = None
    # إذا قام المستخدم بالرد على رسالة معاملة محددة
    if message.reply_to_message:
        deleted = delete_entry_by_message_id(message.chat.id, message.reply_to_message.message_id)

    # إذا لم يرد على رسالة (أو لم تُعثر الرسالة)، يحذف آخر معاملة
    if not deleted:
        deleted = delete_last_entry(message.chat.id)

    if not deleted:
        bot.reply_to(message, "⚠️ لا توجد معاملات لحذفها.")
        return

    types_ar = {"deposit": "إيداع", "payment": "مدفوعات", "deduct": "خصم من المتبقي"}
    kind_ar = types_ar.get(deleted["entry_type"], "معاملة")
    text, markup = render_report(message.chat.id, minimized=False)
    bot.reply_to(
        message,
        f"↩️ تم حذف المعاملة: <b>{deleted['party_name']}</b> ({kind_ar}: <b>{fmt_num(deleted['value'])}</b>)\n\n{text}",
        reply_markup=markup
    )


@bot.message_handler(func=lambda m: bool(m.text and m.text.strip().startswith(("رسوم الايداع", "رسوم الإيداع"))))
def on_set_deposit_rate(message):
    if not check_auth(message):
        return
    nums = re.findall(r"\d+(?:\.\d+)?", message.text)
    if nums:
        update_rate(message.chat.id, "deposit", float(nums[0]))
        bot.reply_to(message, f"✅ تم تحديث رسوم الإيداع إلى <b>{fmt_num(float(nums[0]))}%</b>")


@bot.message_handler(func=lambda m: bool(m.text and m.text.strip().startswith("رسوم الدفع")))
def on_set_payment_rate(message):
    if not check_auth(message):
        return
    nums = re.findall(r"\d+(?:\.\d+)?", message.text)
    if nums:
        update_rate(message.chat.id, "payment", float(nums[0]))
        bot.reply_to(message, f"✅ تم تحديث رسوم الدفع إلى <b>{fmt_num(float(nums[0]))}%</b>")


@bot.message_handler(func=lambda m: bool(m.text and m.text.strip() in ("الحساب", "كشف", "التقرير", "/report")))
def on_report(message):
    if not check_auth(message):
        return
    text, markup = render_report(message.chat.id, minimized=False)
    bot.reply_to(message, text, reply_markup=markup)


@bot.message_handler(func=lambda m: bool(m.text))
def on_message(message):
    if not check_auth(message):
        return

    raw_text = message.text.strip()

    if is_pure_calc_expression(raw_text):
        clean_expr = raw_text.replace(" ", "").lstrip("+")
        res = safe_eval_math(clean_expr)
        if res is not None:
            bot.reply_to(message, f"={fmt_num(res)}")
        return

    fallback = message.from_user.username or message.from_user.first_name or "User"
    parsed = parse_entry_message(raw_text, fallback)
    if not parsed:
        return

    add_entry(
        chat_id=message.chat.id,
        message_id=message.message_id,
        party_name=parsed["party_name"],
        entry_type=parsed["entry_type"],
        expr_text=parsed["expr_text"],
        value=parsed["value"],
    )

    text, markup = render_report(message.chat.id, minimized=False)
    bot.reply_to(message, text, reply_markup=markup)


@bot.callback_query_handler(func=lambda call: call.data in ("view_min", "view_full"))
def on_toggle_view(call):
    if not is_authorized(call.from_user.id):
        bot.answer_callback_query(call.id, "🔒 غير مصرح لك باستخدام البوت.", show_alert=True)
        return
    minimized = (call.data == "view_min")
    text, markup = render_report(call.message.chat.id, minimized=minimized)
    try:
        bot.edit_message_text(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            text=text,
            reply_markup=markup,
        )
    except Exception:
        pass
    bot.answer_callback_query(call.id)


# ==========================================
# سيرفر صغير لإبقاء البوت حيًا على الاستضافة
# ==========================================
web_app = Flask(__name__)

@web_app.route("/")
def home():
    return "Bot is running"

def keep_alive():
    port = int(os.environ.get("PORT", 8080))
    Thread(target=lambda: web_app.run(host="0.0.0.0", port=port), daemon=True).start()


if __name__ == "__main__":
    init_db()
    keep_alive()
    print("Jackbot v4 is running...")
    bot.infinity_polling(skip_pending=True, allowed_updates=["message", "callback_query"])
