import logging
from datetime import datetime, timedelta
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes,
)
from openai import OpenAI

# ==== Ключи ====
TELEGRAM_TOKEN = "???"
OPENAI_API_KEY = "???"

# ==== Логирование ====
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

# ==== OpenAI клиент ====
client = OpenAI(api_key=OPENAI_API_KEY)

# ==== Системный промпт ====
SYSTEM_PROMPT = """
Ты — доброжелательный и аккуратный микро-психолог (коуч).

Правила:
1. Всегда отвечай по-русски.
2. Если человек описывает своё состояние:
   - Дай 3 быстрых упражнения.
   - Каждое упражнение: 1–2 предложения.
   - В конце: короткая фраза поддержки (≤20 слов).
   - Заверши: "Нажми «✨ Ещё упражнения», если хочешь другие варианты, или «✅ Достаточно», если помогло".
   - Если сообщение слишком общее (например "устал", "плохо"): всё равно дай упражнения + добавь "Расскажи чуть подробнее — что именно чувствуешь, в какой ситуации и как проявляется?"

3. Если сообщение не про состояние:
   - Ответь: "Я помогу, если ты напишешь, как себя сейчас чувствуешь — например: устал, тревожно, стресс".
"""

# ==== Локальная проверка запрещённых слов ====
BAD_WORDS = [
    "суицид",
    "убить",
    "насилие",
    "оружие",
    "террор",
    "самоубийство",
    "взрыв",
    "наркотики",
    "убийство",
    "агрессия",
    "смерть",
]




def safe_text(text: str) -> bool:
    text_lower = text.lower()
    for word in BAD_WORDS:
        if word in text_lower:
            return False
    return True


# ==== Диалоги пользователей ====
user_dialogs = {}  # user_id -> список (datetime, user_text, bot_text)
MAX_REQUESTS_PER_DAY = 5
DIALOG_EXPIRY_DAYS = 3


def add_to_dialog(user_id, user_text, bot_text):
    now = datetime.now()
    if user_id not in user_dialogs:
        user_dialogs[user_id] = []
    user_dialogs[user_id].append((now, user_text, bot_text))
    cutoff = now - timedelta(days=DIALOG_EXPIRY_DAYS)
    user_dialogs[user_id] = [
        (t, u, b) for t, u, b in user_dialogs[user_id] if t >= cutoff
    ]


def requests_left_today(user_id):
    now = datetime.now()
    start_day = datetime(now.year, now.month, now.day)
    if user_id not in user_dialogs:
        return MAX_REQUESTS_PER_DAY
    today_requests = [1 for t, _, _ in user_dialogs[user_id] if t >= start_day]
    return MAX_REQUESTS_PER_DAY - len(today_requests)


def get_recent_dialog(user_id):
    if user_id not in user_dialogs:
        return []
    return user_dialogs[user_id]


# ==== Функция запроса к OpenAI ====
def get_openai_response(user_id, user_text):
    dialog_context = get_recent_dialog(user_id)
    messages_for_openai = [{"role": "system", "content": SYSTEM_PROMPT}]
    for t, user_msg, bot_msg in dialog_context:
        messages_for_openai.append({"role": "user", "content": user_msg})
        messages_for_openai.append({"role": "assistant", "content": bot_msg})
    messages_for_openai.append({"role": "user", "content": user_text})

    try:
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=messages_for_openai,
            max_tokens=300,
        )
        bot_reply = response.choices[0].message.content.strip()
    except Exception as e:
        bot_reply = "Произошла ошибка при обработке запроса. Попробуй чуть позже."
        logger.error("OpenAI error: %s", e)

    add_to_dialog(user_id, user_text, bot_reply)
    return bot_reply


# ==== Обработка сообщений ====
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_text = update.message.text
    user_id = update.effective_user.id

    # ==== Блокировка если уже обрабатываем запрос ====
    if context.user_data.get("processing", False):
        await update.message.reply_text(
            "Подожди, я ещё думаю над предыдущим вопросом… 🤔"
        )
        return

    context.user_data["processing"] = True
    thinking_msg = await update.message.reply_text("🤔 Думаю...")

    if not safe_text(user_text):
        await thinking_msg.edit_text(
            "Извини, я не могу обрабатывать такое сообщение"
        )
        context.user_data["processing"] = False
        return

    if requests_left_today(user_id) <= 0:
        await thinking_msg.edit_text(
            "Ты использовала все доступные запросы сегодня. Попробуй завтра."
        )
        context.user_data["processing"] = False
        return


    # ==== Запрос к OpenAI ====
    bot_reply = get_openai_response(user_id, user_text)

    # ==== Удаляем сообщение "Думаю…" и отправляем ответ ====
    await thinking_msg.delete()

    keyboard = [
        [
            InlineKeyboardButton("✨ Ещё упражнения", callback_data="more"),
            InlineKeyboardButton("✅ Достаточно", callback_data="done"),
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(bot_reply, reply_markup=reply_markup)

    context.user_data["processing"] = False


# ==== Обработка кнопок ====
async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = update.effective_user.id

    if context.user_data.get("processing", False):
        await query.message.reply_text(
            "Подожди, я ещё думаю над предыдущим вопросом… 🤔"
        )
        return

    context.user_data["processing"] = True
    thinking_msg = await query.message.reply_text("🤔 Думаю...")

    if query.data == "more":
        bot_reply = get_openai_response(user_id, "Дай ещё 3 упражнения для меня")
        await thinking_msg.delete()
        keyboard = [
            [
                InlineKeyboardButton("✨ Ещё упражнения", callback_data="more"),
                InlineKeyboardButton("✅ Достаточно", callback_data="done"),
            ]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.message.reply_text(bot_reply, reply_markup=reply_markup)

    elif query.data == "done":
        await thinking_msg.delete()
        await query.message.reply_text("Рад, что помогло! 💛")

    context.user_data["processing"] = False


# ==== Команда /start ====
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Напиши, как ты себя чувствуешь — и я подскажу упражнения ✨"
    )


# ==== Обработчик ошибок ====
async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Exception while handling update: %s", context.error)
    if update and hasattr(update, "message") and update.message:
        await update.message.reply_text(
            "Произошла внутренняя ошибка. Попробуй ещё раз."
        )


# ==== Запуск бота ====
def main():
    app = Application.builder().token(TELEGRAM_TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_error_handler(error_handler)
    logger.info("Бот запущен!")
    app.run_polling()


if __name__ == "__main__":
    main()
