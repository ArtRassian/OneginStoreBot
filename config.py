"""
Конфигурация бота: токен и статические константы.
"""
from pathlib import Path
import os
from dotenv import load_dotenv

load_dotenv()

# === настройки ===
PHOTO_SEARCH_RESULTS = 3

# === настройка подключений ===
GOOGLE_API_JSON = "data/solar-fuze-470216-g2-4c17ccf8372e.json"  # путь не секрет, но сам файл — да (см. .gitignore)
GOOGLE_SPREADSHEET_ID = os.environ["GOOGLE_SPREADSHEET_ID"]
# client_email должен иметь доступ к таблице
SHEETS_API_SCOPES = "https://www.googleapis.com/auth/spreadsheets.readonly"

BOT_TOKEN = os.environ["BOT_TOKEN_TEST"]
# BOT_TOKEN_TEST = os.environ.get("BOT_TOKEN_TEST")  # опционально, для тестового бота

# === Внутренние связи ===
# === НЕ ТРОГАТЬ ЕСЛИ НЕ ЗНАЕШЬ! ===
PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
SHEETS_SET_PATH = DATA_DIR / "sheets.dat"
DEFAULT_INDEX_PATH = DATA_DIR / "products_index"
PRODUCTS_DATABASE_PATH = DATA_DIR / "products.db"
PRODUCT_IMAGES_DIR = DATA_DIR / "product_images"
BOT_VERSION = "V0.9.2 от 21.08.2026"
DEFAULT_XLSX_PATH = DATA_DIR / "✅🔥НАЛИЧИЕ ТОВАРА.xlsx"