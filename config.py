"""
Конфигурация бота: токен, идентификаторы и пути.

Секреты берутся из переменных окружения (или из файла .env):
  BOT_TOKEN_TEST / BOT_TOKEN  — токен бота (приоритет у BOT_TOKEN_TEST)
  GOOGLE_SPREADSHEET_ID       — id Google-таблицы с остатками
"""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


class ConfigError(RuntimeError):
    """Не хватает обязательной настройки."""


def _require(*names: str) -> str:
    """Возвращает значение первой заданной непустой переменной окружения."""
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    raise ConfigError(
        "Не задана переменная окружения: " + " или ".join(names)
    )


# === Внутренние связи ===
# === НЕ ТРОГАТЬ ЕСЛИ НЕ ЗНАЕШЬ! ===
PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
SHEETS_SET_PATH = DATA_DIR / "sheets.dat"
DEFAULT_INDEX_PATH = DATA_DIR / "products_index"
PRODUCTS_DATABASE_PATH = DATA_DIR / "products.db"
PRODUCT_IMAGES_DIR = DATA_DIR / "product_images"
DEFAULT_XLSX_PATH = DATA_DIR / "✅🔥НАЛИЧИЕ ТОВАРА.xlsx"

# === настройки ===
PHOTO_SEARCH_RESULTS = 3
BOT_VERSION = "V0.9.7 от 25.08.2026"

# === настройка подключений ===
# Путь не секрет, но сам файл — да (он в .gitignore; в GitHub Actions
# записывается из секрета GOOGLE_API_JSON).
GOOGLE_API_JSON = str(DATA_DIR / "solar-fuze-470216-g2-4c17ccf8372e.json")
GOOGLE_SPREADSHEET_ID = _require("GOOGLE_SPREADSHEET_ID")
# client_email должен иметь доступ к таблице.
# Именно список: если передать строку, библиотека Google разобьёт её на символы.
SHEETS_API_SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]

BOT_TOKEN = _require("BOT_TOKEN_TEST", "BOT_TOKEN")

# Не обрабатывать сообщения, накопившиеся, пока бот был выключен.
DROP_PENDING_UPDATES = os.getenv("DROP_PENDING_UPDATES", "").strip().lower() in {
    "1",
    "true",
    "yes",
}
