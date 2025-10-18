# =========================
#  ШОКОЛАДКА 🍫 — бот
#  Меню: 🧾 Оформить заказ / ℹ️ Вопрос по вышивке
#  QA стабильный; после контакта — комментарий и «Спасибо за заказ»
#  /start и /menu всегда возвращают в меню и выключают QA
#  Усилены таймауты + автопереподключение
# =========================

import os, csv, asyncio, traceback, time
from datetime import datetime
from collections import defaultdict, deque

from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.error import TimedOut, NetworkError
from telegram.ext import (
    Application, MessageHandler, CallbackQueryHandler,
    ContextTypes, ConversationHandler, filters, CommandHandler
)

# === OpenAI (опционально) ===
try:
    from openai import OpenAI
except Exception:
    OpenAI = None

BRAND_NAME = "Иголочка"
CURRENCY = "₽"

# Кнопки
BTN_ORDER = "🧾 Оформить заказ"
BTN_QA    = "ℹ️ Вопрос по вышивке"
BTN_BACK  = "↩️ В меню"
BTN_SEND  = "✅ Отправить заявку"

TXT = {
    "hello":      f"Сладкий привет! 👋 Я бот студии *{BRAND_NAME}*.",
    "menu":       "Главное меню:",
    "qa_hint":    "Задай вопрос текстом — отвечу по материалам, уходу, ограничениям по размерам и т. п.",
    "choose_item":"Выбери тип изделия:",
    "ask_design": "🎨 Какой тип дизайна?",
    "ask_size":   "📏 Выбери размер вышивки:",
    "estimate_now":"Ориентировочная цена (обычный срок): *≈ {price} {curr}*.\nТеперь выбери срок ⏰.",
    "ask_deadline":"⏰ Срок выполнения?",
    "ask_contact":"📱 Оставь контакт (телеграм @ник или телефон):",
    "ask_comment":"✍️ Оставь комментарий к заказу (пожелания, ссылка на рефы). Если нечего добавить — пришли «-».",
    "summary_title":"Проверь заявку:",
    "summary": (
        "• Изделие: {item}\n"
        "• Дизайн: {design}\n"
        "• Размер: {size}\n"
        "• Срок: {deadline}\n"
        "• Контакт: {contact}\n"
        "• Комментарий: {comment}\n\n"
        "Примерная цена: *≈ {total} {curr}*\n"
        "_Точную стоимость подтверждаем при согласовании макета и изделия._"
    ),
    "thanks": "Спасибо за заказ! 🙌 Дизайнер свяжется с вами в ближайшее время.",
    "admin_title":"🆕 *Новая заявка*",
    "admin_line":(
        "Пользователь: `{username}` (id {uid})\n"
        "Изделие: *{item}* | Размер: *{size}* | Дизайн: *{design}* | Срок: *{deadline}*\n"
        "Контакт: *{contact}*\n"
        "Комментарий: {comment}\n"
        "Внутренние: Изделие *{garment_price} {curr}* | Расходники *{consum} {curr}* | "
        "Работа *{design_fee} {curr}* | Размер *{size_fee} {curr}* | Срочность ×{rush}\n"
        "Итог (оценка): *≈ {total} {curr}*\n"
        "Дата: {date}"
    ),
}

# ===== Экономика (клиент это не видит)
OUR_GARMENT_PRICE = {"Футболка":1200,"Худи":2300,"Свитшот":2000,"Своя вещь":0}
CONSUMABLES = 500
DESIGN_FEES = {
    "Простой логотип/текст":           1200,
    "Вектор/мульт (чёткие контуры)":   2200,
    "Сложный растр (комикс/персонаж)": 3200,
    "Фотореал (портрет/питомец)":      4000,
}
SIZE_EXTRA = {
    "8×8 см":300,"10×10 см":600,"10×15 см":1000,
    "12×18 см":1500,"14×20 см":2000,"14×26 см":2600
}
RUSH_K = {"Обычный (3–5 дн)":1.0,"Срочно (1–2 дн)":1.3}

ITEM_BTNS = [["Футболка","Худи","Свитшот"],["Своя вещь"]]
SIZE_BTNS = [["8×8 см","10×10 см","10×15 см"],["12×18 см","14×20 см","14×26 см"]]
DEADLINE_BTNS = [["Обычный (3–12 дн)","Срочно (2–4 дн)"]]
DEFAULT_DEADLINE = "Обычный (3–12 дн)"

# ===== ENV
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
BOT_TOKEN      = os.getenv("BOT_TOKEN")
ADMIN_CHAT_ID  = 1850814523  # при желании поставь свой chat_id

client = OpenAI(api_key=OPENAI_API_KEY) if (OpenAI and OPENAI_API_KEY) else None
MEMORY = defaultdict(lambda: deque(maxlen=8))
SYSTEM_PROMPT = (
    "Ты помощник по машинной вышивке. Отвечай кратко и по делу. "
    "Если спрашивают цену — предложи оформить заказ; цена примерная."
)

# ===== Состояния
(MENU, ORDER_ITEM, ORDER_DESIGN, ORDER_SIZE, ORDER_DEADLINE, ORDER_CONTACT, ORDER_COMMENT) = range(7)

# ===== Утилиты
def ikb(rows): return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=t) for t in row] for row in rows])
def kb_menu():     return ikb([[BTN_ORDER],[BTN_QA]])
def kb_items():    return ikb(ITEM_BTNS)
def kb_design():   return ikb([list(DESIGN_FEES.keys())[:2], list(DESIGN_FEES.keys())[2:]])
def kb_size():     return ikb(SIZE_BTNS)
def kb_deadline(): return ikb(DEADLINE_BTNS)

def ensure_csv(path="orders.csv"):
    if not os.path.exists(path):
        with open(path,"w",newline="",encoding="utf-8") as f:
            csv.writer(f).writerow(
                ["date","user_id","username","item","design","size","deadline","contact","comment",
                 "garment_price","consum","design_fee","size_fee","rush","estimate_total"]
            )
def money(n): return f"{int(n):,}".replace(",", " ")

def calc_total(item, size, design, deadline):
    garment_price = OUR_GARMENT_PRICE.get(item, 0)
    consum = CONSUMABLES
    design_fee = DESIGN_FEES.get(design, 0)
    size_fee = SIZE_EXTRA.get(size, 0)
    rush = RUSH_K.get(deadline, 1.0)
    work_sum = consum + design_fee + size_fee
    total = garment_price + int(round(work_sum * rush))
    return total, garment_price, consum, design_fee, size_fee, rush

def fallback_answer():
    return ("По уходу за вышивкой:\n"
            "• Стирать наизнанку 30°C, деликатный режим.\n"
            "• Без отбеливателей/хлора, жидкое средство.\n"
            "• Сушка на воздухе; гладить с изнанки через ткань (до 110–120°C).")

def ai_reply_sync(uid, text):
    if client is None:
        return fallback_answer()
    try:
        hist = [{"role":"system","content":SYSTEM_PROMPT}]
        for role,msg in MEMORY[uid]: hist.append({"role":role,"content":msg})
        hist.append({"role":"user","content":text})
        resp = client.chat.completions.create(model="gpt-4o-mini", messages=hist, temperature=0.4, max_tokens=350)
        ans = (resp.choices[0].message.content or "").strip()
        MEMORY[uid].append(("user",text)); MEMORY[uid].append(("assistant",ans))
        return ans or fallback_answer()
    except Exception:
        traceback.print_exc()
        return fallback_answer()

# ===== Хендлеры

async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команды /start и /menu всегда возвращают в меню и выключают QA."""
    context.user_data["welcomed"] = True
    context.user_data.pop("qa", None)
    await update.message.reply_text(TXT["menu"], reply_markup=kb_menu(), parse_mode="Markdown")
    return MENU

# Первое сообщение -> привет + меню (один раз)
async def welcome_and_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.user_data.get("welcomed"):
        context.user_data["welcomed"] = True
        await update.message.reply_text(TXT["hello"], parse_mode="Markdown")
    await update.message.reply_text(TXT["menu"], reply_markup=kb_menu(), parse_mode="Markdown")
    return MENU

# Роутер главного меню
async def menu_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; choice = q.data
    await q.answer()

    if choice == BTN_ORDER:
        context.user_data.clear()  # очищаем только корзину; QA не трогаем
        await q.edit_message_text(TXT["choose_item"], reply_markup=kb_items())
        return ORDER_ITEM

    if choice == BTN_QA:
        context.user_data["qa"] = True  # включаем QA
        await q.edit_message_text(TXT["qa_hint"])
        return MENU

    await q.edit_message_text(TXT["menu"], reply_markup=kb_menu()); return MENU

# Шаги заказа
async def item_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q=update.callback_query; item=q.data
    if item not in sum(ITEM_BTNS,[]): await q.answer(); return ORDER_ITEM
    context.user_data["item"]=item
    await q.answer()
    await q.edit_message_text(TXT["ask_design"], reply_markup=kb_design()); return ORDER_DESIGN

async def design_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q=update.callback_query; design=q.data
    if design not in DESIGN_FEES: await q.answer(); return ORDER_DESIGN
    context.user_data["design"]=design
    await q.answer()
    await q.edit_message_text(TXT["ask_size"], reply_markup=kb_size()); return ORDER_SIZE

async def size_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q=update.callback_query; size=q.data
    if size not in sum(SIZE_BTNS,[]): await q.answer(); return ORDER_SIZE
    context.user_data["size"]=size
    await q.answer()
    est,*_ = calc_total(context.user_data["item"], size, context.user_data["design"], DEFAULT_DEADLINE)
    await q.edit_message_text(TXT["estimate_now"].format(price=money(est), curr=CURRENCY),
                              parse_mode="Markdown", reply_markup=kb_deadline())
    return ORDER_DEADLINE

async def deadline_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q=update.callback_query; deadline=q.data
    if deadline not in sum(DEADLINE_BTNS,[]): await q.answer(); return ORDER_DEADLINE
    context.user_data["deadline"]=deadline
    await q.answer()
    await q.edit_message_text(TXT["ask_contact"]); return ORDER_CONTACT

# контакт -> просим комментарий
async def contact_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    contact = (update.message.text or "").strip()
    context.user_data["contact"] = contact
    await update.message.reply_text(TXT["ask_comment"])
    return ORDER_COMMENT

# комментарий -> считаем, «спасибо», CSV, админу (без меню)
async def comment_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
    comment = (update.message.text or "").strip()
    if comment == "-": comment = ""
    context.user_data["comment"] = comment

    total, gp, cons, df, sf, rush = calc_total(
        context.user_data.get("item"),
        context.user_data.get("size"),
        context.user_data.get("design"),
        context.user_data.get("deadline"),
    )
    ensure_csv()
    u = update.effective_user
    with open("orders.csv","a",newline="",encoding="utf-8") as f:
        csv.writer(f).writerow([
            datetime.now().strftime("%Y-%m-%d %H:%M"),
            u.id, f"@{u.username}" if u.username else u.full_name,
            context.user_data.get("item",""), context.user_data.get("design",""),
            context.user_data.get("size",""), context.user_data.get("deadline",""),
            context.user_data.get("contact",""), comment,
            gp, cons, df, sf, rush, total
        ])

    if ADMIN_CHAT_ID:
        try:
            msg = (f"{TXT['admin_title']}\n" + TXT["admin_line"].format(
                username=f"@{u.username}" if u.username else u.full_name, uid=u.id,
                item=context.user_data.get("item",""), size=context.user_data.get("size",""),
                design=context.user_data.get("design",""), deadline=context.user_data.get("deadline",""),
                contact=context.user_data.get("contact",""), comment=comment,
                garment_price=money(gp), curr=CURRENCY, consum=money(cons),
                design_fee=money(df), size_fee=money(sf), rush=rush,
                total=money(total), date=datetime.now().strftime("%Y-%m-%d %H:%M")
            ))
            await update.get_bot().send_message(chat_id=ADMIN_CHAT_ID, text=msg, parse_mode="Markdown")
        except Exception:
            traceback.print_exc()

    await update.message.reply_text(TXT["thanks"])
    return MENU

# Тексты: если QA включён — отвечаем ИИ; иначе первое касание даёт меню
async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        txt = (update.message.text or "").strip()

        if context.user_data.get("qa"):
            ans = await asyncio.to_thread(ai_reply_sync, update.effective_user.id, txt)
            await update.message.reply_text(ans)
            return MENU

        if not context.user_data.get("welcomed"):
            return await welcome_and_menu(update, context)

        return await welcome_and_menu(update, context)

    except Exception:
        traceback.print_exc()
        await update.message.reply_text("Что-то пошло не так. Попробуй ещё раз.")
        return MENU

# ===== Запуск с усиленными таймаутами и переподключением
def main():
    print("ENV OPENAI_API_KEY:", "есть" if OPENAI_API_KEY else "НЕТ!")
    print("ENV BOT_TOKEN:", "есть" if BOT_TOKEN else "НЕТ!")

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .read_timeout(30)
        .write_timeout(30)
        .get_updates_read_timeout(30)
        .build()
    )

    conv = ConversationHandler(
        entry_points=[
            CommandHandler("start", start_cmd),
            CommandHandler("menu", start_cmd),
            MessageHandler(filters.ALL & ~filters.StatusUpdate.ALL, welcome_and_menu)
        ],
        states={
            MENU: [
                CallbackQueryHandler(menu_router),
                MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler),
            ],
            ORDER_ITEM:     [CallbackQueryHandler(item_chosen)],
            ORDER_DESIGN:   [CallbackQueryHandler(design_chosen)],
            ORDER_SIZE:     [CallbackQueryHandler(size_chosen)],
            ORDER_DEADLINE: [CallbackQueryHandler(deadline_chosen)],
            ORDER_CONTACT:  [MessageHandler(filters.TEXT & ~filters.COMMAND, contact_received)],
            ORDER_COMMENT:  [MessageHandler(filters.TEXT & ~filters.COMMAND, comment_received)],
        },
        fallbacks=[CommandHandler("start", start_cmd), CommandHandler("menu", start_cmd)],
        allow_reentry=False,   # не перезапускаем разговор на каждое сообщение
    )
    app.add_handler(conv)

    while True:
        try:
            print("Бот запущен. Жду сообщения…")
            app.run_polling(close_loop=False, allowed_updates=Update.ALL_TYPES)
        except (TimedOut, NetworkError) as e:
            print(f"[СЕТЕВАЯ ОШИБКА] {e}. Переподключаюсь через 3 сек…")
            time.sleep(3)
            continue
        except Exception as e:
            print(f"[НЕОЖИДАННАЯ ОШИБКА] {e}")
            traceback.print_exc()
            time.sleep(3)
            continue

if __name__ == "__main__":
    main()
