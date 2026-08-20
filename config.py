"""
Конфигурация бота: токен и статические константы.
"""
from pathlib import Path

from torch.distributed.checkpoint import logger

# окружения (например, через python-dotenv: BOT_TOKEN = os.environ["BOT_TOKEN"]),
# чтобы секрет не хранился в репозитории.

GOOGLE_API_JSON = "data/solar-fuze-470216-g2-4c17ccf8372e.json"
GOOGLE_SPREADSHEET_ID = "15aQCNVdd07RPNTs9BYRRZgVX5tVzNZg564ZsOgVsCEg"
#client_email должен иметь доступ к таблице

PHOTO_SEARCH_RESULTS = 3

"""
Ниже содержаться пути сохранения/поиска файлов
"""
PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"

SHEETS_SET_PATH = DATA_DIR / "sheets.dat"
DEFAULT_XLSX_PATH = DATA_DIR / "✅🔥НАЛИЧИЕ ТОВАРА.xlsx"
DEFAULT_INDEX_PATH = DATA_DIR / "products_index"

SHEETS_API_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets.readonly"
]

PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"

PRODUCTS_DATABASE_PATH = DATA_DIR / "products.db"
PRODUCT_IMAGES_DIR = DATA_DIR / "product_images"

# Test ip "8058533681:AAEhTclcmE4zii78oepoyGr5z_OMBWhrYik"
# Orig pi "8110402735:AAF1OH2TWQwNa1SRXwQpZm4bBhtWHMAWhHY"
BOT_TOKEN = "8110402735:AAF1OH2TWQwNa1SRXwQpZm4bBhtWHMAWhHY"

BOT_VERSION = "V0.8.3 от 13.08.2026"