import asyncio
import logging
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Optional, Dict, Any

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    Message,
    CallbackQuery,
)
from aiogram.utils.keyboard import ReplyKeyboardBuilder

# ========== Конфигурация ==========
TOKEN = "8722554938:AAGQmiqwhbN15NhC8Q73X33wxnk8ZUiy7os"
ADMIN_ID = 1940800577 # Замените на реальный ID администратора

# ========== Логирование ==========
logging.basicConfig(level=logging.INFO)

# ========== База данных для банов ==========
DB_NAME = "bans.db"

def init_db():
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS bans (
            user_id INTEGER PRIMARY KEY,
            ban_until INTEGER
        )
        """
    )
    conn.commit()
    conn.close()

def add_ban(user_id: int, until: datetime):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR REPLACE INTO bans (user_id, ban_until) VALUES (?, ?)",
        (user_id, int(until.timestamp())),
    )
    conn.commit()
    conn.close()

def remove_ban(user_id: int):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM bans WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()

def is_banned(user_id: int) -> Optional[datetime]:
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute("SELECT ban_until FROM bans WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        until = datetime.fromtimestamp(row[0])
        if until > datetime.now():
            return until
        else:
            # Если срок истёк, удаляем запись
            remove_ban(user_id)
            return None
    return None

# ========== Инициализация бота и диспетчера ==========
bot = Bot(token=TOKEN)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)

# ========== Состояния FSM ==========
class IdeaForm(StatesGroup):
    waiting_for_game_name = State()
    waiting_for_theme = State()
    waiting_for_meaning = State()
    waiting_for_donate = State()

class SupportForm(StatesGroup):
    waiting_for_text = State()

class AdminStates(StatesGroup):
    waiting_for_reject_reason = State()
    waiting_for_support_answer = State()

# ========== Клавиатуры ==========
main_menu_kb = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="💡 Предложить идею")],
        [KeyboardButton(text="🆘 Техподдержка")],
    ],
    resize_keyboard=True,
)

# Клавиатура для выбора наличия доната
donate_kb = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="Да"), KeyboardButton(text="Нет")],
    ],
    resize_keyboard=True,
)

# ========== Глобальные хранилища временных данных ==========
# Для хранения данных запросов (идеи и обращения) по уникальному ID
pending_requests: Dict[str, Dict[str, Any]] = {}

# Генератор ID
request_counter = 0

def generate_request_id() -> str:
    global request_counter
    request_counter += 1
    return f"req_{request_counter}"

# ========== Вспомогательные функции ==========
def get_user_link(user: types.User) -> str:
    if user.username:
        return f"@{user.username}"
    else:
        return f"[{user.full_name}](tg://user?id={user.id})"

def build_idea_text(user: types.User, game_name: str, theme: str, meaning: str, donate: str) -> str:
    return (
        f"💡 Вам предложили идею\n\n"
        f"👤 Пользователь - {get_user_link(user)}\n\n"
        f"✏️ Название игры: {game_name}\n"
        f"🪄 Тематика: {theme}\n"
        f"💎 Смысл игры: {meaning}\n"
        f"💸 Донат: {donate}"
    )

def build_support_text(user: types.User, text: str) -> str:
    return (
        f"‼️ Обращение в техподдержку\n\n"
        f"Пишет - {get_user_link(user)}\n\n"
        f"Текст: {text}"
    )

# ========== Middleware для проверки бана ==========
from aiogram import BaseMiddleware
from typing import Callable, Dict, Any, Awaitable

class BanMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[Message, Dict[str, Any]], Awaitable[Any]],
        event: Message,
        data: Dict[str, Any]
    ) -> Any:
        if event.from_user.id == ADMIN_ID:
            return await handler(event, data)

        banned_until = is_banned(event.from_user.id)
        if banned_until:
            await event.answer(
                f"🚫 Вы забанены до {banned_until.strftime('%d.%m.%Y %H:%M')}.\n"
                "Обратитесь к администратору для разблокировки."
            )
            return  # просто выходим, не вызывая handler
        return await handler(event, data)

# Зарегистрируйте middleware после создания dp
dp.message.middleware(BanMiddleware())

# ========== Обработчики команд ==========
@dp.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "👋 Добро пожаловать! Используйте меню ниже для взаимодействия.",
        reply_markup=main_menu_kb,
    )

# ---------- Админские команды ----------
@dp.message(Command("ban"))
async def cmd_ban(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        await message.answer("⛔ У вас нет прав для этой команды.")
        return

    parts = message.text.split(maxsplit=3)
    if len(parts) < 4:
        await message.answer(
            "❌ Неверный формат.\n"
            "Используйте: /ban <число> <часов|дней> <@username или id>"
        )
        return

    _, count_str, unit, target = parts
    try:
        count = int(count_str)
    except ValueError:
        await message.answer("❌ Число должно быть целым.")
        return

    if count <= 0:
        await message.answer("❌ Число должно быть положительным.")
        return

    unit_lower = unit.lower()
    if unit_lower not in ("часов", "дней", "час", "день", "часа", "дня"):
        await message.answer("❌ Единица должна быть 'часов' или 'дней'.")
        return

    # Определяем пользователя
    user_id = None
    if target.startswith("@"):
        try:
            chat = await bot.get_chat(target)
            user_id = chat.id
        except Exception:
            await message.answer("❌ Не удалось найти пользователя с таким username.")
            return
    else:
        try:
            user_id = int(target)
        except ValueError:
            await message.answer("❌ Некорректный идентификатор.")
            return

    # Вычисляем срок
    if unit_lower.startswith("час"):
        delta = timedelta(hours=count)
    else:  # дни
        delta = timedelta(days=count)

    ban_until = datetime.now() + delta

    add_ban(user_id, ban_until)

    # Уведомляем пользователя о бане (если бот может написать)
    try:
        await bot.send_message(
            user_id,
            f"🚫 Вы были забанены до {ban_until.strftime('%d.%m.%Y %H:%M')}.\n"
            "Причина: по решению администратора."
        )
    except Exception:
        pass

    await message.answer(
        f"✅ Пользователь {target} забанен до {ban_until.strftime('%d.%m.%Y %H:%M')}."
    )

@dp.message(Command("unban"))
async def cmd_unban(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        await message.answer("⛔ У вас нет прав для этой команды.")
        return

    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("❌ Используйте: /unban <@username или id>")
        return

    _, target = parts

    user_id = None
    if target.startswith("@"):
        try:
            chat = await bot.get_chat(target)
            user_id = chat.id
        except Exception:
            await message.answer("❌ Не удалось найти пользователя с таким username.")
            return
    else:
        try:
            user_id = int(target)
        except ValueError:
            await message.answer("❌ Некорректный идентификатор.")
            return

    remove_ban(user_id)
    await message.answer(f"✅ Пользователь {target} разбанен.")

# ========== Обработчики главного меню ==========
@dp.message(F.text == "💡 Предложить идею")
async def propose_idea(message: Message, state: FSMContext):
    await state.set_state(IdeaForm.waiting_for_game_name)
    await message.answer(
        "✏️ Введите название игры:",
        reply_markup=ReplyKeyboardMarkup(keyboard=[], resize_keyboard=True),  # убираем меню
    )

@dp.message(F.text == "🆘 Техподдержка")
async def support_request(message: Message, state: FSMContext):
    await state.set_state(SupportForm.waiting_for_text)
    await message.answer(
        "📝 Напишите ваше обращение в техподдержку:",
        reply_markup=ReplyKeyboardMarkup(keyboard=[], resize_keyboard=True),
    )

# ========== FSM для идеи ==========
@dp.message(IdeaForm.waiting_for_game_name)
async def process_game_name(message: Message, state: FSMContext):
    await state.update_data(game_name=message.text)
    await state.set_state(IdeaForm.waiting_for_theme)
    await message.answer("🪄 Введите тематику игры:")

@dp.message(IdeaForm.waiting_for_theme)
async def process_theme(message: Message, state: FSMContext):
    await state.update_data(theme=message.text)
    await state.set_state(IdeaForm.waiting_for_meaning)
    await message.answer("💎 Опишите смысл игры:")

@dp.message(IdeaForm.waiting_for_meaning)
async def process_meaning(message: Message, state: FSMContext):
    await state.update_data(meaning=message.text)
    await state.set_state(IdeaForm.waiting_for_donate)
    await message.answer(
        "💸 Есть ли в игре донат? (Да / Нет)",
        reply_markup=donate_kb,
    )

@dp.message(IdeaForm.waiting_for_donate)
async def process_donate(message: Message, state: FSMContext):
    if message.text not in ("Да", "Нет"):
        await message.answer("Пожалуйста, выберите 'Да' или 'Нет' с помощью кнопок.")
        return

    data = await state.get_data()
    game_name = data.get("game_name")
    theme = data.get("theme")
    meaning = data.get("meaning")
    donate = message.text

    # Генерируем уникальный ID запроса
    request_id = generate_request_id()
    pending_requests[request_id] = {
        "type": "idea",
        "user_id": message.from_user.id,
        "game_name": game_name,
        "theme": theme,
        "meaning": meaning,
        "donate": donate,
    }

    # Отправляем админу
    text = build_idea_text(message.from_user, game_name, theme, meaning, donate)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Согласился с идеей",
                    callback_data=f"approve_idea:{request_id}"
                ),
                InlineKeyboardButton(
                    text="❌ Отказ от идеи",
                    callback_data=f"reject_idea:{request_id}"
                ),
            ]
        ]
    )
    await bot.send_message(ADMIN_ID, text, reply_markup=keyboard)

    await message.answer(
        "✅ Ваша идея отправлена администратору. Ожидайте ответа.",
        reply_markup=main_menu_kb,
    )
    await state.clear()

# ========== FSM для техподдержки ==========
@dp.message(SupportForm.waiting_for_text)
async def process_support_text(message: Message, state: FSMContext):
    text = message.text
    request_id = generate_request_id()
    pending_requests[request_id] = {
        "type": "support",
        "user_id": message.from_user.id,
        "text": text,
    }

    admin_text = build_support_text(message.from_user, text)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Ответить",
                    callback_data=f"answer_support:{request_id}"
                ),
                InlineKeyboardButton(
                    text="❌ Игнорировать",
                    callback_data=f"ignore_support:{request_id}"
                ),
            ]
        ]
    )
    await bot.send_message(ADMIN_ID, admin_text, reply_markup=keyboard)

    await message.answer(
        "✅ Ваше обращение отправлено в техподдержку. Ожидайте ответа.",
        reply_markup=main_menu_kb,
    )
    await state.clear()

# ========== Обработчики действий администратора ==========
@dp.callback_query(F.data.startswith("approve_idea:"))
async def approve_idea(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("⛔ У вас нет прав.", show_alert=True)
        return

    request_id = callback.data.split(":")[1]
    data = pending_requests.get(request_id)
    if not data or data["type"] != "idea":
        await callback.answer("❌ Запрос не найден или уже обработан.", show_alert=True)
        return

    user_id = data["user_id"]
    # Удаляем клавиатуру у админа
    await callback.message.edit_reply_markup(reply_markup=None)

    # Отправляем пользователю одобрение
    text = (
        "✅ Вашу идею приняли и рассмотрели и она будет реализована если в игре имеется донат и часть дохода ~50% с игры "
        "будете получать вы если игроки конечно будут вкладываться в проект удачи вам и следите за новостями в "
        "https://t.me/MOONSHADerp и там же можете увидеть вашу игру если вы не увидите то администратор сообщит вам "
        "об этом если нет то пишите в поддержку или админу если вы знаете вы его лично"
    )
    try:
        await bot.send_message(user_id, text)
    except Exception:
        await callback.answer("❌ Не удалось отправить сообщение пользователю.", show_alert=True)
        return

    # Удаляем запрос
    del pending_requests[request_id]
    await callback.answer("✅ Одобрено!")

@dp.callback_query(F.data.startswith("reject_idea:"))
async def reject_idea(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("⛔ У вас нет прав.", show_alert=True)
        return

    request_id = callback.data.split(":")[1]
    data = pending_requests.get(request_id)
    if not data or data["type"] != "idea":
        await callback.answer("❌ Запрос не найден или уже обработан.", show_alert=True)
        return

    # Удаляем клавиатуру
    await callback.message.edit_reply_markup(reply_markup=None)

    # Сохраняем в состояние ID запроса и пользователя
    await state.set_state(AdminStates.waiting_for_reject_reason)
    await state.update_data(request_id=request_id, user_id=data["user_id"])

    await callback.message.answer(
        "✏️ Напишите причину отказа (она будет отправлена пользователю):"
    )
    await callback.answer()

@dp.message(AdminStates.waiting_for_reject_reason)
async def process_reject_reason(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return

    reason = message.text
    data = await state.get_data()
    request_id = data.get("request_id")
    user_id = data.get("user_id")

    if not request_id or not user_id:
        await message.answer("❌ Ошибка: данные не найдены.")
        await state.clear()
        return

    # Отправляем пользователю
    text = (
        f"❌ Ваша идея отклонена\n\n"
        f"✏️ Причина: {reason}\n\n"
        "Извините нас ждем ваш следующих идей спасибо что вы с нами следите за новостями в https://t.me/MOONSHADerp"
    )
    try:
        await bot.send_message(user_id, text)
    except Exception:
        await message.answer("❌ Не удалось отправить сообщение пользователю.")
        await state.clear()
        return

    # Удаляем запрос
    if request_id in pending_requests:
        del pending_requests[request_id]

    await message.answer("✅ Причина отправлена пользователю.")
    await state.clear()

# ---------- Обработка техподдержки ----------
@dp.callback_query(F.data.startswith("answer_support:"))
async def answer_support(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("⛔ У вас нет прав.", show_alert=True)
        return

    request_id = callback.data.split(":")[1]
    data = pending_requests.get(request_id)
    if not data or data["type"] != "support":
        await callback.answer("❌ Запрос не найден или уже обработан.", show_alert=True)
        return

    await callback.message.edit_reply_markup(reply_markup=None)

    await state.set_state(AdminStates.waiting_for_support_answer)
    await state.update_data(request_id=request_id, user_id=data["user_id"])

    await callback.message.answer("✏️ Напишите ответ пользователю:")
    await callback.answer()

@dp.callback_query(F.data.startswith("ignore_support:"))
async def ignore_support(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        await callback.answer("⛔ У вас нет прав.", show_alert=True)
        return

    request_id = callback.data.split(":")[1]
    data = pending_requests.get(request_id)
    if not data or data["type"] != "support":
        await callback.answer("❌ Запрос не найден или уже обработан.", show_alert=True)
        return

    await callback.message.edit_reply_markup(reply_markup=None)

    user_id = data["user_id"]
    text = (
        "❌ Ваше обращение проигнорировано напишите нормально и адекватное обращение в поддержку через час\n\n"
        "Извините нас ждем ваш следующего обращения спасибо что вы с нами следите за новостями в https://t.me/MOONSHADerp"
    )
    try:
        await bot.send_message(user_id, text)
    except Exception:
        await callback.answer("❌ Не удалось отправить сообщение пользователю.", show_alert=True)
        return

    del pending_requests[request_id]
    await callback.answer("✅ Обращение проигнорировано.")

@dp.message(AdminStates.waiting_for_support_answer)
async def process_support_answer(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return

    answer_text = message.text
    data = await state.get_data()
    request_id = data.get("request_id")
    user_id = data.get("user_id")

    if not request_id or not user_id:
        await message.answer("❌ Ошибка: данные не найдены.")
        await state.clear()
        return

    text = (
        f"‼️ Ответ техподдержки\n\n"
        f"Текст: {answer_text}\n\n"
        "Удачи вам и следите за новостями в https://t.me/MOONSHADerp"
    )
    try:
        await bot.send_message(user_id, text)
    except Exception:
        await message.answer("❌ Не удалось отправить сообщение пользователю.")
        await state.clear()
        return

    if request_id in pending_requests:
        del pending_requests[request_id]

    await message.answer("✅ Ответ отправлен пользователю.")
    await state.clear()

# ========== Запуск бота ==========
async def main():
    init_db()
    await dp.start_polling(bot, skip_updates=True)

if __name__ == "__main__":
    asyncio.run(main())