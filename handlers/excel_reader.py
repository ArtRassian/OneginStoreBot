"""
Загрузка данных о товарах: с фотографиями (для построения/пересборки векторного
индекса) и без фотографий (для быстрого обновления остатков по размерам).

ВАЖНО про фото и Google Drive API:
Drive API официально ограничивает экспорт файла (files.export) 10 МБ —
это лимит не на размер самой таблицы, а именно на программный экспорт через API.
Наша таблица весит 200+ МБ из-за фото, поэтому выгрузить её программно С картинками
через API НЕЛЬЗЯ вообще — Google вернёт 403 "This file is too large to be exported".
Отсюда и разделение на два метода ниже:

  download_with_photos()       — работает НЕ с живой таблицей напрямую, а с файлом
                                  .xlsx, который нужно скачать вручную через
                                  Файл -> Скачать -> Microsoft Excel (.xlsx) в браузере.
                                  Это единственный способ вытащить фото из тяжёлой
                                  таблицы — программно через API тут не обойти.

  refresh_stock_without_photos() — читает значения ЖИВОЙ таблицы напрямую через
                                  Sheets API (values.batchGet). Лимита в 10 МБ тут
                                  нет вообще, т.к. метод возвращает только текст/числа,
                                  а не файл целиком — картинки в ответ не попадают,
                                  сколько бы их ни было и сколько бы лист ни весил
                                  визуально.

Оба метода принимают sheets: set[str] — обрабатываются только те вкладки, что
переданы явно, остальные пропускаются целиком.

Установка:
    pip install openpyxl pillow google-api-python-client google-auth --break-system-packages
"""

import io
import pickle
import config
from pathlib import Path

import openpyxl
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from PIL import Image

from handlers.embedding import ProductIndex, get_embedding

SHEETS_SET_PATH = "data/sheets.dat"
SHEETS_API_SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]


def download_with_photos(
    xlsx_path: str,
    sheets: set[str],
    code_column: str = "F",
    photo_column: str = "E",
    output_path: str = "products_index",
) -> ProductIndex:
    """
    Строит векторный индекс из ВРУЧНУЮ скачанного .xlsx (см. предупреждение
    в шапке файла про лимит экспорта в 10 МБ — с живой таблицы напрямую нельзя).

    xlsx_path:    путь к вручную скачанному .xlsx
    sheets:       названия вкладок, которые нужно обработать — остальные пропускаются
    code_column:  буква столбца с кодом товара (общая для всех обрабатываемых листов)
    photo_column: буква столбца именно с ФОТО товара — важно, что в строке может быть
                  ещё и картинка с размерной сеткой в другом столбце (не фото товара),
                  и её брать в индекс не нужно, иначе она попадёт туда как "похожая"
                  на все товары подряд
    output_path:  префикс файлов индекса (products_index.faiss / products_index.codes.pkl)
    """
    wb = openpyxl.load_workbook(xlsx_path)  # ВАЖНО: не read_only — иначе не будет ws._images
    index = ProductIndex()
    skipped = 0
    processed_sheets = 0
    photo_col_idx = _column_letter_to_index(photo_column)

    for sheet_name in wb.sheetnames:
        if sheet_name not in sheets:
            continue
        processed_sheets += 1
        ws = wb[sheet_name]

        # openpyxl хранит все вставленные картинки листа в ws._images.
        # У каждой картинки есть anchor с привязкой к ячейке — по нему узнаём и строку
        # (значит, код товара в той же строке), и столбец (значит, что это именно
        # фото товара, а не, например, картинка с размерной сеткой в соседнем столбце).
        for img in ws._images:
            if img.anchor._from.col != photo_col_idx:
                continue  # это не столбец с фото товара (например, размерная сетка) — пропускаем

            row = img.anchor._from.row + 1  # openpyxl anchor нумерует строки с 0
            code = ws[f"{code_column}{row}"].value

            if code is None:
                skipped += 1
                continue

            image_bytes = img._data()
            pil_image = Image.open(io.BytesIO(image_bytes))

            embedding = get_embedding(pil_image)
            index.add(embedding, str(code), sizes={})  # остатки заполнит refresh_stock_without_photos
            print(f"[{sheet_name}] строка {row}: код {code} — добавлен")

    print(
        f"\nГотово: листов обработано {processed_sheets}, товаров в индексе {len(index.codes)}, "
        f"пропущено (нет кода) {skipped}"
    )
    index.save(output_path)
    return index


def refresh_stock_without_photos(
    index: ProductIndex,
    spreadsheet_id: str,
    sheets: set[str],
    credentials_path: str = config.GOOGLE_API_JSON,
    code_column: str = "F",
    header_row: int = 1,
) -> int:
    """
    Обновляет index.sizes остатками ЖИВОЙ Google Таблицы через Sheets API —
    без скачивания файла и без картинок, одним запросом сразу по всем sheets
    (batchGet считает пачку любого размера как один запрос к квоте).

    Товары, которых нет в index.codes (например, для них ещё не построен эмбеддинг
    по фото), — пропускаются: обновлять остатки можно только для уже известных кодов.

    Возвращает число товаров, для которых обновились остатки.
    """
    creds = Credentials.from_service_account_file(credentials_path, scopes=SHEETS_API_SCOPES)
    service = build("sheets", "v4", credentials=creds)

    ranges = [f"'{name.replace(chr(39), chr(39) * 2)}'!A:Z" for name in sheets]  # ' -> '' на случай апострофа в названии листа
    response = service.spreadsheets().values().batchGet(
        spreadsheetId=spreadsheet_id,
        ranges=ranges,
    ).execute()

    code_col_idx = _column_letter_to_index(code_column)
    code_to_position = {code: i for i, code in enumerate(index.codes)}
    updated = 0

    for value_range in response.get("valueRanges", []):
        rows = value_range.get("values", [])
        if len(rows) < header_row:
            continue

        headers = rows[header_row - 1]  # строка с названиями размеров: S, M, L, XL, 2XL, 3XL...

        for row in rows[header_row:]:
            if len(row) <= code_col_idx or not row[code_col_idx]:
                continue  # нет кода в этой строке

            code = str(row[code_col_idx])
            position = code_to_position.get(code)
            if position is None:
                continue  # код есть в таблице остатков, но в векторном индексе его нет (нет фото)

            new_sizes: dict[str, int] = {}
            for col_idx, header in enumerate(headers):
                if col_idx == code_col_idx or not header:
                    continue
                cell_value = row[col_idx] if col_idx < len(row) else None
                if cell_value is None or cell_value == "":
                    continue  # ячейка реально пустая (не "not cell_value" — 0 в Python falsy, но это валидный остаток)
                try:
                    new_sizes[header] = int(cell_value)
                except ValueError:
                    continue  # не число — не размер с количеством, пропускаем

            if new_sizes:
                index.sizes[position] = new_sizes
                updated += 1

    return updated


def _column_letter_to_index(letter: str) -> int:
    """'A' -> 0, 'B' -> 1, ..., 'F' -> 5."""
    return ord(letter.upper()) - ord("A")


def load_sheets_set(path: str | Path = SHEETS_SET_PATH) -> set[str]:
    """
    Возвращает множество названий листов, которые нужно обрабатывать.
    Если файл ещё не существует — создаёт его с пустым множеством внутри и возвращает set().
    """
    path = Path(path)

    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            pickle.dump(set(), f)
        return set()

    with open(path, "rb") as f:
        return pickle.load(f)


def add_sheet(sheet: str, path: str | Path = SHEETS_SET_PATH) -> None:
    """Добавляет название листа в сохранённое множество обрабатываемых листов."""
    sheets = load_sheets_set(path)
    sheets.add(sheet)
    with open(path, "wb") as f:
        pickle.dump(sheets, f)


if __name__ == "__main__":
    sheets = load_sheets_set()
    download_with_photos("../../../Загрузки/data.xlsx", sheets=sheets)
