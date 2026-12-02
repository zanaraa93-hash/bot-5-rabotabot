"""
RabotaBot — Резюме и отклики
Telegram-бот: ссылка на вакансию + голосовое о себе → резюме и письмо.
Заявки пишутся в Google Таблицу.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import tempfile
import uuid
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message
from dotenv import load_dotenv
from openai import AsyncOpenAI

from sheets import appendOrderToSheet, getOrderStatusByPhone, normalize_phone

# .env и файлы всегда рядом с этим проектом (даже если запуск из другой папки)
_PROJECT_DIR = Path(__file__).resolve().parent
load_dotenv(_PROJECT_DIR / ".env")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
MAX_VOICE_DURATION_SEC = int(os.getenv("MAX_VOICE_DURATION_SEC", "120"))

ALMATY_TZ = ZoneInfo("Asia/Almaty")
URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("rabotabot")


class ApplyForm(StatesGroup):
    """Шаги отклика: ссылка → голос → телефон."""

    waiting_vacancy = State()
    waiting_voice = State()
    waiting_phone = State()


class StatusForm(StatesGroup):
    """Проверка статуса по телефону."""

    waiting_phone = State()


class _TextExtractor(HTMLParser):
    """Достаёт обычный текст из HTML страницы вакансии."""

    def __init__(self) -> None:
        super().__init__()
        self._chunks: list[str] = []
        self._skip = False

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag in {"script", "style", "noscript"}:
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"}:
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip:
            text = data.strip()
            if text:
                self._chunks.append(text)

    def get_text(self) -> str:
        return "\n".join(self._chunks)


def extract_url(text: str) -> str | None:
    match = URL_RE.search(text or "")
    return match.group(0).rstrip(".,);]") if match else None


async def fetch_vacancy_text(url: str) -> str:
    """Пробуем скачать текст вакансии. Если не вышло — вернём только ссылку."""
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=20.0,
            headers={"User-Agent": "RabotaBot/1.0"},
        ) as client:
            response = await client.get(url)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            if "html" not in content_type and "text" not in content_type:
                return f"Ссылка на вакансию: {url}"
            parser = _TextExtractor()
            parser.feed(response.text)
            text = parser.get_text()
            # Обрезаем, чтобы не раздувать промпт
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
            if len(text) > 6000:
                text = text[:6000] + "…"
            return text or f"Ссылка на вакансию: {url}"
    except Exception as exc:  # noqa: BLE001
        logger.warning("Не удалось прочитать вакансию %s: %s", url, exc)
        return f"Ссылка на вакансию: {url}\n(текст страницы недоступен)"


async def download_voice(bot: Bot, file_id: str) -> Path:
    file = await bot.get_file(file_id)
    if not file.file_path:
        raise RuntimeError("Telegram не вернул путь к голосовому файлу.")
    tmp = tempfile.NamedTemporaryFile(suffix=".ogg", delete=False)
    tmp_path = Path(tmp.name)
    tmp.close()
    try:
        await bot.download_file(file.file_path, destination=tmp_path)
        return tmp_path
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


async def transcribe_voice(client: AsyncOpenAI, audio_path: Path) -> str:
    with audio_path.open("rb") as audio_file:
        result = await client.audio.transcriptions.create(
            model="whisper-1",
            file=audio_file,
            language="ru",
        )
    text = (result.text or "").strip()
    if len(text) < 10:
        raise RuntimeError("Не разобрала голос. Запиши ещё раз чуть подробнее.")
    return text


async def generate_resume_and_letter(
    client: AsyncOpenAI,
    *,
    vacancy_url: str,
    vacancy_text: str,
    about_me: str,
) -> str:
    system = (
        "Ты карьерный помощник для Казахстана (Алматы). "
        "По тексту вакансии и рассказу кандидата сделай:\n"
        "1) Короткое резюме (имя/роль если есть, опыт, навыки, сильные стороны)\n"
        "2) Сопроводительное письмо под эту вакансию (дружелюбно, без воды)\n"
        "Пиши по-русски. Формат:\n"
        "📄 РЕЗЮМЕ\n...\n\n✉️ СОПРОВОДИТЕЛЬНОЕ ПИСЬМО\n..."
    )
    user = (
        f"Ссылка на вакансию: {vacancy_url}\n\n"
        f"Текст вакансии:\n{vacancy_text}\n\n"
        f"Рассказ кандидата о себе:\n{about_me}"
    )
    completion = await client.chat.completions.create(
        model=OPENAI_MODEL,
        temperature=0.4,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    content = completion.choices[0].message.content
    if not content or not content.strip():
        raise RuntimeError("Модель вернула пустой ответ.")
    return content.strip()


def make_order_id() -> str:
    return f"RB-{datetime.now(ALMATY_TZ).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"


def now_almaty_str() -> str:
    return datetime.now(ALMATY_TZ).strftime("%d.%m.%Y %H:%M")


def split_message(text: str, limit: int = 4000) -> list[str]:
    """Telegram режет сообщения длиннее ~4096 символов."""
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    while text:
        parts.append(text[:limit])
        text = text[limit:]
    return parts


SHEET_UNAVAILABLE_MSG = (
    "Временно не могу связаться с таблицей, попробуйте через минуту, "
    "ваша заявка не потерялась"
)


def extract_phone(raw: str | None) -> str | None:
    """Достаём телефон и сразу через normalizePhone → 11 цифр (7…)."""
    if not raw:
        return None
    phone = normalize_phone(raw.strip())
    if len(phone) != 11 or not phone.startswith("7"):
        return None
    return phone


async def call_sheet_with_retry(func, *args, action: str = "sheets"):
    """
    Вызов Google Sheets с 1 повтором через 2 секунды.
    Бот не падает: исключения ловим снаружи и отвечаем пользователю.
    """
    try:
        return await asyncio.to_thread(func, *args)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "Google Таблица недоступна (%s, попытка 1): %s: %s",
            action,
            type(exc).__name__,
            exc,
        )
        await asyncio.sleep(2)
        try:
            return await asyncio.to_thread(func, *args)
        except Exception as exc2:  # noqa: BLE001
            logger.error(
                "Google Таблица недоступна (%s, попытка 2): %s: %s",
                action,
                type(exc2).__name__,
                exc2,
            )
            raise


async def save_application_phone(
    message: Message,
    state: FSMContext,
    phone: str,
) -> None:
    """Пишем заявку в таблицу после того, как резюме уже готово."""
    data = await state.get_data()
    vacancy = data.get("vacancy_title") or data.get("vacancy_url") or ""
    user = message.from_user
    username = f"@{user.username}" if user and user.username else ""
    name = (user.full_name if user else "") or ""
    order_id = make_order_id()
    when = now_almaty_str()

    try:
        await call_sheet_with_retry(
            appendOrderToSheet,
            order_id,
            when,
            username,
            name,
            phone,
            vacancy,
            0,
            "Новый отклик",
            action="сохранение заявки",
        )
    except Exception:  # noqa: BLE001
        await message.answer(SHEET_UNAVAILABLE_MSG)
        # Состояние НЕ сбрасываем: можно повторить телефон без нового резюме
        return

    await state.clear()
    await message.answer(
        f"Заявку сохранила ✅\n"
        f"ID: {order_id}\n"
        f"Статус: Новый отклик\n\n"
        f"Позже можно проверить через /status"
    )


def create_dispatcher(openai_client: AsyncOpenAI) -> Dispatcher:
    dp = Dispatcher()

    @dp.message(CommandStart())
    async def cmd_start(message: Message, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(ApplyForm.waiting_vacancy)
        await message.answer(
            "Привет! Кинь ссылку на вакансию + расскажи о себе голосом, "
            "я сделаю резюме под неё"
        )
        await message.answer(
            "Шаг 1: пришли ссылку на вакансию (Kaspi Работа, hh.kz и т.д.).\n"
            "Потом попросим голосовое о себе.\n\n"
            "Команда /status — проверить статус отклика по телефону."
        )

    @dp.message(Command("status"))
    async def cmd_status(message: Message, state: FSMContext) -> None:
        await state.clear()
        await state.set_state(StatusForm.waiting_phone)
        await message.answer(
            "Проверим статус отклика.\n"
            "Напиши номер телефона, который указывала в заявке "
            "(например +77001234567)."
        )

    @dp.message(Command("cancel"))
    async def cmd_cancel(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer("Ок, отменила. Нажми /start, чтобы начать заново.")

    async def _reply_status(message: Message, state: FSMContext, phone: str) -> None:
        try:
            found = await call_sheet_with_retry(
                getOrderStatusByPhone,
                phone,
                action="проверка /status",
            )
        except Exception:  # noqa: BLE001
            await message.answer(SHEET_UNAVAILABLE_MSG)
            return

        await state.clear()
        if not found:
            await message.answer(
                "По этому телефону заявок не нашла.\n"
                "Проверь номер (8…, +7…, с пробелами/тире — всё ок) "
                "или сначала оформи отклик через /start."
            )
            return
        await message.answer(
            f"Вакансия: {found['vacancy']}\nСтатус: {found['status']}"
        )

    @dp.message(StatusForm.waiting_phone, F.contact)
    async def status_by_contact(message: Message, state: FSMContext) -> None:
        contact = message.contact
        phone = extract_phone(contact.phone_number if contact else None)
        if not phone:
            await message.answer("В контакте нет нормального номера. Напиши телефон текстом.")
            return
        await _reply_status(message, state, phone)

    @dp.message(StatusForm.waiting_phone, F.text)
    async def status_by_phone(message: Message, state: FSMContext) -> None:
        phone = extract_phone(message.text)
        if not phone:
            await message.answer("Похоже, это не телефон. Пришли номер ещё раз.")
            return
        await _reply_status(message, state, phone)

    @dp.message(ApplyForm.waiting_vacancy, F.text)
    async def got_vacancy_link(message: Message, state: FSMContext) -> None:
        url = extract_url(message.text or "")
        if not url:
            await message.answer(
                "Нужна ссылка на вакансию (начинается с http:// или https://)."
            )
            return
        await state.update_data(vacancy_url=url)
        await state.set_state(ApplyForm.waiting_voice)
        await message.answer(
            "Отлично, ссылку сохранила.\n"
            "Шаг 2: запиши голосовое о себе — опыт, навыки, чего хочешь."
        )

    @dp.message(ApplyForm.waiting_voice, F.voice)
    async def got_voice(message: Message, state: FSMContext, bot: Bot) -> None:
        voice = message.voice
        if voice is None:
            return
        if voice.duration > MAX_VOICE_DURATION_SEC:
            await message.answer(
                f"Голосовое слишком длинное ({voice.duration} сек). "
                f"Запиши короче — до {MAX_VOICE_DURATION_SEC} сек."
            )
            return

        data = await state.get_data()
        vacancy_url = data.get("vacancy_url")
        if not vacancy_url:
            await state.set_state(ApplyForm.waiting_vacancy)
            await message.answer("Сначала пришли ссылку на вакансию.")
            return

        wait_msg = await message.answer(
            "Слушаю голос и готовлю резюме… Это займёт около минуты."
        )
        audio_path: Path | None = None
        try:
            vacancy_text = await fetch_vacancy_text(vacancy_url)
            audio_path = await download_voice(bot, voice.file_id)
            about_me = await transcribe_voice(openai_client, audio_path)
            logger.info("Расшифровка: %s символов", len(about_me))
            result_text = await generate_resume_and_letter(
                openai_client,
                vacancy_url=vacancy_url,
                vacancy_text=vacancy_text,
                about_me=about_me,
            )
            await state.update_data(
                about_me=about_me,
                vacancy_title=vacancy_url,
                generated_text=result_text,
            )
            await state.set_state(ApplyForm.waiting_phone)
            for part in split_message(result_text):
                await message.answer(part)
            await message.answer(
                "Готово!\n"
                "Шаг 3: напиши свой телефон или отправь контакт — "
                "сохраню отклик в таблицу."
            )
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка генерации резюме")
            await message.answer(
                "Не получилось собрать резюме. "
                "Попробуй ещё раз голосовое или начни заново через /start."
            )
        finally:
            if audio_path is not None:
                audio_path.unlink(missing_ok=True)
            try:
                await wait_msg.delete()
            except Exception:  # noqa: BLE001
                pass

    @dp.message(ApplyForm.waiting_voice)
    async def waiting_voice_hint(message: Message) -> None:
        await message.answer("Жду голосовое сообщение о тебе 🎤")

    @dp.message(ApplyForm.waiting_phone, F.contact)
    async def got_phone_contact(message: Message, state: FSMContext) -> None:
        contact = message.contact
        phone = extract_phone(contact.phone_number if contact else None)
        if not phone:
            await message.answer("В контакте нет нормального номера. Напиши телефон текстом.")
            return
        await save_application_phone(message, state, phone)

    @dp.message(ApplyForm.waiting_phone, F.text)
    async def got_phone(message: Message, state: FSMContext) -> None:
        phone = extract_phone(message.text)
        if not phone:
            await message.answer(
                "Пришли номер телефона, например +77771234567 "
                "или 87771234567"
            )
            return
        await save_application_phone(message, state, phone)

    @dp.message(ApplyForm.waiting_vacancy)
    async def waiting_vacancy_hint(message: Message) -> None:
        await message.answer("Пришли ссылку на вакансию (с http:// или https://).")

    @dp.message(F.text)
    async def fallback(message: Message) -> None:
        await message.answer(
            "Нажми /start — сделаем резюме под вакансию.\n"
            "Или /status — проверить статус отклика."
        )

    return dp


async def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("В .env не указан BOT_TOKEN")
    if not OPENAI_API_KEY:
        raise SystemExit("В .env не указан OPENAI_API_KEY (нужен для голоса и резюме)")

    bot = Bot(token=BOT_TOKEN)
    openai_client = AsyncOpenAI(api_key=OPENAI_API_KEY)
    dp = create_dispatcher(openai_client)

    logger.info("RabotaBot запущен. Ожидаю сообщения…")
    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()
        await openai_client.close()


if __name__ == "__main__":
    asyncio.run(main())
