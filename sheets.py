"""Работа с Google Таблицей RabotaBot-Заявки."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

logger = logging.getLogger("rabotabot.sheets")

_PROJECT_DIR = Path(__file__).resolve().parent

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
# A–H: ID | Дата/Время | Username | Имя | Телефон | Вакансия | Сумма | Статус
SHEET_RANGE_APPEND = "A:H"
SHEET_RANGE_READ = "A:H"


def normalize_phone(phone: str) -> str:
    """
    normalizePhone: единый вид только из цифр (11 цифр, обычно 77…).

    1) Убирает пробелы, тире, скобки, плюсы — оставляем только цифры
    2) Если 10 цифр и начинается с 7 — добавляем 7 спереди → 11 цифр
    3) Если 11 цифр и начинается с 8 — заменяем 8 на 7

    Примеры:
      775-267-08-44     → 77752670844
      8 (775) 267-08-44 → 77752670844
      +7-775-267-08-44  → 77752670844
    """
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10 and digits.startswith("7"):
        digits = "7" + digits
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    return digits


# Имя как в задании (тот же алгоритм)
normalizePhone = normalize_phone


def format_phone_for_sheet(phone: str) -> str:
    """В таблицу пишем тот же нормализованный номер (только цифры)."""
    return normalize_phone(phone)


def _get_sheet_id() -> str:
    sheet_id = (os.getenv("SHEET_ID") or "").strip()
    if not sheet_id:
        raise RuntimeError("В .env не указан SHEET_ID")
    return sheet_id


def _get_credentials_path() -> str:
    raw = (os.getenv("GOOGLE_CREDENTIALS") or "credentials.json").strip()
    path = Path(raw)
    if not path.is_absolute():
        path = _PROJECT_DIR / path
    if not path.is_file():
        raise RuntimeError(
            f"Файл ключа Google не найден: {path}. "
            "Положи credentials.json в папку бота и проверь GOOGLE_CREDENTIALS в .env"
        )
    return str(path)


def _get_service():
    """Подключение к Google Sheets через сервисный аккаунт."""
    creds = Credentials.from_service_account_file(
        _get_credentials_path(),
        scopes=SCOPES,
    )
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def appendOrderToSheet(
    order_id: str,
    datetime_str: str,
    username: str,
    name: str,
    phone: str,
    vacancy: str,
    amount: int | float = 0,
    status: str = "Новый отклик",
) -> dict[str, Any]:
    """
    Добавляет новую строку-заявку в таблицу.

    Колонки: ID заявки | Дата/Время | Username | Имя | Телефон | Вакансия | Сумма | Статус
    """
    service = _get_service()
    sheet_id = _get_sheet_id()
    phone_norm = format_phone_for_sheet(phone) if phone else ""
    values = [[
        order_id,
        datetime_str,
        username or "",
        name or "",
        phone_norm,
        vacancy or "",
        amount,
        status,
    ]]
    result = (
        service.spreadsheets()
        .values()
        .append(
            spreadsheetId=sheet_id,
            range=SHEET_RANGE_APPEND,
            # RAW: иначе Google может принять +7… как формулу
            valueInputOption="RAW",
            insertDataOption="INSERT_ROWS",
            body={"values": values},
        )
        .execute()
    )
    logger.info("Заявка %s записана в таблицу", order_id)
    return result


def getOrderStatusByPhone(phone: str) -> dict[str, str] | None:
    """
    Ищет последнюю заявку по телефону.

    Возвращает {"vacancy": "...", "status": "..."} или None, если не найдено.
    """
    needle = normalize_phone(phone)
    if not needle:
        return None

    service = _get_service()
    sheet_id = _get_sheet_id()
    result = (
        service.spreadsheets()
        .values()
        .get(
            spreadsheetId=sheet_id,
            range=SHEET_RANGE_READ,
        )
        .execute()
    )
    rows = result.get("values") or []
    if len(rows) <= 1:
        return None

    # Идём с конца: берём самую свежую заявку с этим телефоном
    # Индексы: 0=ID, 1=дата, 2=username, 3=имя, 4=телефон, 5=вакансия, 6=сумма, 7=статус
    for row in reversed(rows[1:]):
        row_phone = normalize_phone(row[4] if len(row) > 4 else "")
        if row_phone and row_phone == needle:
            vacancy = row[5] if len(row) > 5 else ""
            status = row[7] if len(row) > 7 else ""
            return {"vacancy": vacancy or "—", "status": status or "—"}

    return None
