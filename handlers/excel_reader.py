"""
Загрузка товаров из XLSX и чтение остатков из живой Google Таблицы.

Основные возможности:

1. download_with_photos()
   Строит FAISS-индекс из вручную скачанного XLSX с фотографиями.

2. refresh_stock_without_photos()
   Загружает актуальные остатки из Google Sheets и записывает их
   в ProductIndex.sizes.

3. get_stock_by_code()
   Возвращает остатки по размерам для конкретного кода товара.

4. count_sizes_in_stock_by_code()
   Возвращает количество различных размеров в наличии.

5. get_total_quantity_by_code()
   Возвращает общее количество единиц товара по всем размерам.

6. iter_all_products()
   Перебирает вообще все коды товаров из Google Таблицы.

Особенности таблицы:

- код товара имеет формат #C03, #J1, #K6 и т. п.;
- строка заголовков может находиться не на первой строке;
- внутри листа может быть несколько независимых товарных блоков;
- размеры могут называться как угодно;
- размерные данные всегда располагаются правее столбца с фотографиями;
- целые числа считаются количеством товара;
- десятичное значение вроде 10,5 считается размером с количеством 1;
- текст вроде "10 паков" считается количеством 10;
- текст вроде "L 2" считается количеством 2.
"""

from __future__ import annotations

import io
import pickle
import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import openpyxl
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from openpyxl.utils.cell import column_index_from_string
from PIL import Image

import config
from handlers.embedding import ProductIndex, get_embedding


PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_DIR / "data"

SHEETS_SET_PATH = DATA_DIR / "sheets.dat"
DEFAULT_XLSX_PATH = DATA_DIR / "data.xlsx"
DEFAULT_INDEX_PATH = DATA_DIR / "products_index"

SHEETS_API_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets.readonly"
]

# Читаем до AZ, чтобы не потерять размеры, находящиеся после Z.
SHEETS_READ_RANGE = "A:AZ"

# Код должен начинаться с # и содержать хотя бы один символ после него.
# Поддерживаются латинские/кириллические буквы, числа и несколько разделителей.
PRODUCT_CODE_PATTERN = re.compile(
    r"^#[A-ZА-ЯЁ0-9][A-ZА-ЯЁ0-9._/-]*$",
    flags=re.IGNORECASE,
)

# Используется только для извлечения количества из текста:
# "10 паков" -> 10
# "L 2" -> 2
INTEGER_PATTERN = re.compile(r"-?\d+")

# Десятичный формат рассматривается как размер, а не количество.
DECIMAL_PATTERN = re.compile(r"^\d+[.,]\d+$")

# Слова, по которым можно найти столбец фотографии в строке заголовков.
# Не требуется точное совпадение: достаточно наличия части "фото".
PHOTO_HEADER_PARTS = (
    "ФОТО",
    "PHOTO",
    "ИЗОБРАЖ",
    "КАРТИН",
)


@dataclass(slots=True)
class ProductStock:
    """
    Данные об остатках одного товара.
    """

    code: str
    sizes: dict[str, int]
    sheet_names: tuple[str, ...] = ()

    @property
    def available_size_count(self) -> int:
        """
        Количество различных размеров с положительным остатком.

        Например:
            {"S": 3, "M": 0, "L": 2}

        Результат:
            2
        """
        return sum(
            1
            for quantity in self.sizes.values()
            if quantity > 0
        )

    @property
    def total_quantity(self) -> int:
        """
        Общее количество единиц товара по всем размерам.

        Например:
            {"S": 3, "M": 0, "L": 2}

        Результат:
            5
        """
        return sum(
            quantity
            for quantity in self.sizes.values()
            if quantity > 0
        )


def normalize_product_code(value: object) -> str:
    """
    Приводит код товара к единому формату.

    Примеры:
        "#C03"   -> "#C03"
        " #c03 " -> "#C03"
        "C03"    -> "#C03"

    Если передан пустой код, возвращает пустую строку.
    """
    if value is None:
        return ""

    code = str(value).strip().upper()

    if not code:
        return ""

    if not code.startswith("#"):
        code = f"#{code}"

    return code


def is_product_code(value: object) -> bool:
    """
    Проверяет, похоже ли значение на код товара.

    Примеры:
        #C03 -> True
        #J1  -> True
        #K6  -> True
        ART  -> False
    """
    if value is None:
        return False

    raw_value = str(value).strip()

    # При автоматическом переборе таблицы требуем, чтобы решётка
    # действительно присутствовала в самой ячейке.
    if not raw_value.startswith("#"):
        return False

    code = normalize_product_code(raw_value)

    return PRODUCT_CODE_PATTERN.fullmatch(code) is not None


def normalize_text(value: object) -> str:
    """
    Нормализует текст ячейки для внутреннего сравнения.
    """
    if value is None:
        return ""

    text = str(value).strip()
    text = re.sub(r"\s+", " ", text)

    return text


def normalize_size_name(value: object) -> str:
    """
    Нормализует название размера без строгого распознавания формата.

    Примеры:
        " 42-46 (L) " -> "42-46 (L)"
        "xl"          -> "XL"
        "10,5"        -> "10.5"
    """
    text = normalize_text(value)

    if not text:
        return ""

    return text.upper().replace(",", ".")


def row_contains_photo_header(row: list[Any]) -> bool:
    """
    Проверяет, есть ли в строке ячейка с заголовком фотографии.
    """
    return find_photo_column(row) is not None


def find_photo_column(row: list[Any]) -> int | None:
    """
    Возвращает индекс самого правого столбца фотографии в строке заголовков.

    Ищется не точное название, а наличие слов вроде:
        ФОТО
        ФОТО/РАЗМЕР
        PHOTO
        ИЗОБРАЖЕНИЕ

    Самый правый найденный столбец используется как граница:
    размерные данные находятся правее него.
    """
    found_column: int | None = None

    for column_index, value in enumerate(row):
        text = normalize_text(value).upper()

        if not text:
            continue

        if any(part in text for part in PHOTO_HEADER_PARTS):
            found_column = column_index

    return found_column


def find_code_in_row(row: list[Any]) -> tuple[int, str] | None:
    """
    Ищет код товара в любой ячейке строки.

    Возвращает:
        (индекс столбца, нормализованный код)

    или None, если кода нет.
    """
    for column_index, value in enumerate(row):
        if is_product_code(value):
            return column_index, normalize_product_code(value)

    return None


def parse_integer_quantity(value: object) -> int | None:
    """
    Пытается извлечь количество товара.

    Примеры:
        3          -> 3
        "3"        -> 3
        "10 паков" -> 10
        "L 2"      -> 2
        0          -> 0
        "10,5"     -> None

    Десятичные значения не считаются количеством. Они обрабатываются
    отдельно как размеры обуви или другие дробные размеры.
    """
    if value is None or isinstance(value, bool):
        return None

    if isinstance(value, int):
        return max(value, 0)

    if isinstance(value, float):
        if value.is_integer():
            return max(int(value), 0)

        return None

    text = normalize_text(value)

    if not text:
        return None

    if DECIMAL_PATTERN.fullmatch(text):
        return None

    match = INTEGER_PATTERN.search(text)

    if match is None:
        return None

    quantity = int(match.group())

    return max(quantity, 0)


def is_decimal_size(value: object) -> bool:
    """
    Проверяет, является ли значение дробным размером.

    Примеры:
        "10,5" -> True
        "10.5" -> True
        10.5   -> True
        "10"   -> False
    """
    if value is None or isinstance(value, bool):
        return False

    if isinstance(value, float):
        return not value.is_integer()

    text = normalize_text(value)

    return DECIMAL_PATTERN.fullmatch(text) is not None


def parse_size_cell(
    header: object,
    cell_value: object,
) -> tuple[str, int] | None:
    """
    Преобразует одну размерную ячейку в пару:

        (название размера, количество)

    Правила:

    1. Если значение целое:
           заголовок L, значение 2
           -> ("L", 2)

    2. Если значение содержит количество:
           заголовок 42-46 (L), значение "10 паков"
           -> ("42-46 (L)", 10)

           заголовок 42-46 (L), значение "L 2"
           -> ("42-46 (L)", 2)

    3. Если значение дробное:
           заголовок US, значение "10,5"
           -> ("US 10.5", 1)

    4. Если значение текстовое без числа:
           заголовок РАЗМЕР, значение "XL"
           -> ("РАЗМЕР XL", 1)

    Форматы размеров заранее не перечисляются.
    """
    if cell_value is None:
        return None

    raw_value = normalize_text(cell_value)

    if not raw_value:
        return None

    size_header = normalize_size_name(header)

    if not size_header:
        return None

    if is_decimal_size(cell_value):
        size_value = normalize_size_name(cell_value)

        if not size_value:
            return None

        return f"{size_header} {size_value}", 1

    quantity = parse_integer_quantity(cell_value)

    if quantity is not None:
        return size_header, quantity

    # Текстовое значение без цифр рассматриваем как сам размер.
    size_value = normalize_size_name(cell_value)

    if not size_value:
        return None

    return f"{size_header} {size_value}", 1


def get_nearest_photo_header(
    rows: list[list[Any]],
    product_row_index: int,
) -> tuple[int, list[Any]] | None:
    """
    Ищет ближайшую предыдущую строку заголовков со столбцом фотографии.

    Это позволяет:
      - иметь заголовок не на первой строке;
      - иметь несколько блоков на одном листе;
      - менять расположение столбцов между блоками.

    Возвращает:
        (индекс столбца фотографии, строка заголовков)

    или None.
    """
    for row_index in range(product_row_index - 1, -1, -1):
        row = rows[row_index]
        photo_column = find_photo_column(row)

        if photo_column is not None:
            return photo_column, row

    return None


def parse_product_row(
    sheet_name: str,
    rows: list[list[Any]],
    product_row_index: int,
) -> ProductStock | None:
    """
    Разбирает строку товара.

    Все заполненные ячейки правее столбца фотографии рассматриваются
    как потенциальные размерные данные. Служебный текст без числового
    значения в большинстве случаев будет пропущен или станет текстовым
    размером только при наличии заголовка соответствующего столбца.
    """
    row = rows[product_row_index]
    code_info = find_code_in_row(row)

    if code_info is None:
        return None

    _, code = code_info

    header_info = get_nearest_photo_header(
        rows=rows,
        product_row_index=product_row_index,
    )

    if header_info is None:
        return ProductStock(
            code=code,
            sizes={},
            sheet_names=(sheet_name,),
        )

    photo_column, header_row = header_info
    sizes: dict[str, int] = {}

    first_size_column = photo_column + 1
    maximum_column = max(len(header_row), len(row))

    for column_index in range(first_size_column, maximum_column):
        header = (
            header_row[column_index]
            if column_index < len(header_row)
            else None
        )

        cell_value = (
            row[column_index]
            if column_index < len(row)
            else None
        )

        if header is None or normalize_text(header) == "":
            continue

        parsed = parse_size_cell(
            header=header,
            cell_value=cell_value,
        )

        if parsed is None:
            continue

        size_name, quantity = parsed

        # Один размер может встретиться несколько раз.
        sizes[size_name] = sizes.get(size_name, 0) + quantity

    return ProductStock(
        code=code,
        sizes=sizes,
        sheet_names=(sheet_name,),
    )


def iter_products_from_rows(
    sheet_name: str,
    rows: list[list[Any]],
) -> Iterator:
    """
    Перебирает все товары одного листа.

    Номер строки заголовков и номер столбца с кодом определять заранее
    не требуется.
    """
    for row_index, row in enumerate(rows):
        if find_code_in_row(row) is None:
            continue

        product = parse_product_row(
            sheet_name=sheet_name,
            rows=rows,
            product_row_index=row_index,
        )

        if product is not None:
            yield product


def _build_sheets_service(credentials_path: str):
    """
    Создаёт клиент Google Sheets API.
    """
    creds = Credentials.from_service_account_file(
        credentials_path,
        scopes=SHEETS_API_SCOPES,
    )

    return build(
        "sheets",
        "v4",
        credentials=creds,
        cache_discovery=False,
    )


def _escape_sheet_name(sheet_name: str) -> str:
    """
    Экранирует апострофы в названии листа для A1 notation.
    """
    return sheet_name.replace("'", "''")


def load_sheet_rows(
    spreadsheet_id: str,
    sheets: set[str],
    credentials_path: str = config.GOOGLE_API_JSON,
) -> dict[str, list[list[Any]]]:
    """
    Загружает значения всех указанных листов одним batchGet-запросом.

    Фотографии не загружаются: Sheets API возвращает только значения ячеек.
    """
    if not sheets:
        return {}

    service = _build_sheets_service(credentials_path)
    ordered_sheets = sorted(sheets)

    ranges = [
        f"'{_escape_sheet_name(sheet_name)}'!{SHEETS_READ_RANGE}"
        for sheet_name in ordered_sheets
    ]

    response = (
        service.spreadsheets()
        .values()
        .batchGet(
            spreadsheetId=spreadsheet_id,
            ranges=ranges,
            valueRenderOption="UNFORMATTED_VALUE",
        )
        .execute()
    )

    result: dict[str, list[list[Any]]] = {}
    value_ranges = response.get("valueRanges", [])

    for position, sheet_name in enumerate(ordered_sheets):
        if position < len(value_ranges):
            rows = value_ranges[position].get("values", [])
        else:
            rows = []

        result[sheet_name] = rows

    return result


def iter_all_products(
    spreadsheet_id: str,
    sheets: set[str],
    credentials_path: str = config.GOOGLE_API_JSON,
    merge_duplicates: bool = True,
) -> Iterator:
    """
    Перебирает вообще все коды товаров на всех переданных листах.

    Если merge_duplicates=True, одинаковые коды объединяются:
      - остатки одинаковых размеров суммируются;
      - названия листов сохраняются без повторений.

    Пример:

        for product in iter_all_products(
            spreadsheet_id=SPREADSHEET_ID,
            sheets=load_sheets_set(),
        ):
            print(product.code, product.sizes)
    """
    rows_by_sheet = load_sheet_rows(
        spreadsheet_id=spreadsheet_id,
        sheets=sheets,
        credentials_path=credentials_path,
    )

    if not merge_duplicates:
        for sheet_name, rows in rows_by_sheet.items():
            yield from iter_products_from_rows(
                sheet_name=sheet_name,
                rows=rows,
            )

        return

    products_by_code: dict[str, ProductStock] = {}

    for sheet_name, rows in rows_by_sheet.items():
        for product in iter_products_from_rows(
            sheet_name=sheet_name,
            rows=rows,
        ):
            existing = products_by_code.get(product.code)

            if existing is None:
                products_by_code[product.code] = ProductStock(
                    code=product.code,
                    sizes=dict(product.sizes),
                    sheet_names=product.sheet_names,
                )
                continue

            merged_sizes = dict(existing.sizes)

            for size, quantity in product.sizes.items():
                merged_sizes[size] = (
                    merged_sizes.get(size, 0) + quantity
                )

            merged_sheet_names = tuple(
                dict.fromkeys(
                    existing.sheet_names + product.sheet_names
                )
            )

            products_by_code[product.code] = ProductStock(
                code=product.code,
                sizes=merged_sizes,
                sheet_names=merged_sheet_names,
            )

    yield from products_by_code.values()


def get_stock_by_code(
    spreadsheet_id: str,
    sheets: set[str],
    product_code: str,
    credentials_path: str = config.GOOGLE_API_JSON,
    only_available: bool = True,
) -> ProductStock | None:
    """
    Возвращает остатки товара по коду.

    Код можно передавать с решёткой или без неё:

        #C03
        C03
        c03

    Возвращает:
        ProductStock — товар найден;
        None         — товар не найден.
    """
    requested_code = normalize_product_code(product_code)

    if not requested_code:
        return None

    for product in iter_all_products(
        spreadsheet_id=spreadsheet_id,
        sheets=sheets,
        credentials_path=credentials_path,
        merge_duplicates=True,
    ):
        if product.code != requested_code:
            continue

        if not only_available:
            return product

        available_sizes = {
            size: quantity
            for size, quantity in product.sizes.items()
            if quantity > 0
        }

        return ProductStock(
            code=product.code,
            sizes=available_sizes,
            sheet_names=product.sheet_names,
        )

    return None


def count_sizes_in_stock_by_code(
    spreadsheet_id: str,
    sheets: set[str],
    product_code: str,
    credentials_path: str = config.GOOGLE_API_JSON,
) -> int | None:
    """
    Возвращает количество различных размеров в наличии.

    Например:

        {
            "S": 3,
            "M": 0,
            "L": 1,
            "XL": 1,
        }

    Результат:
        3

    Возвращает:
        int  — количество размеров;
        0    — товар найден, но остатков нет;
        None — код товара не найден.
    """
    product = get_stock_by_code(
        spreadsheet_id=spreadsheet_id,
        sheets=sheets,
        product_code=product_code,
        credentials_path=credentials_path,
        only_available=True,
    )

    if product is None:
        return None

    return product.available_size_count


def get_total_quantity_by_code(
    spreadsheet_id: str,
    sheets: set[str],
    product_code: str,
    credentials_path: str = config.GOOGLE_API_JSON,
) -> int | None:
    """
    Возвращает общее количество единиц товара по всем размерам.

    Например:

        {
            "S": 3,
            "M": 0,
            "L": 1,
            "XL": 1,
        }

    Результат:
        5
    """
    product = get_stock_by_code(
        spreadsheet_id=spreadsheet_id,
        sheets=sheets,
        product_code=product_code,
        credentials_path=credentials_path,
        only_available=True,
    )

    if product is None:
        return None

    return product.total_quantity


def refresh_stock_without_photos(
    index: ProductIndex,
    spreadsheet_id: str,
    sheets: set[str],
    credentials_path: str = config.GOOGLE_API_JSON,
    save_path: str | Path | None = None,
) -> int:
    """
    Обновляет index.sizes актуальными остатками из Google Sheets.

    Строки заголовков и расположение столбцов определяются автоматически.
    Одинаковые коды объединяются.

    Возвращает количество позиций FAISS-индекса, для которых были
    обновлены остатки.

    Если save_path передан, обновлённый индекс сразу сохраняется.
    """
    products_by_code = {
        product.code: product
        for product in iter_all_products(
            spreadsheet_id=spreadsheet_id,
            sheets=sheets,
            credentials_path=credentials_path,
            merge_duplicates=True,
        )
    }

    # Защита для старых индексов, в которых поле sizes отсутствовало
    # или имело неправильную длину.
    if not hasattr(index, "sizes"):
        index.sizes = [{} for _ in index.codes]

    if len(index.sizes) < len(index.codes):
        index.sizes.extend(
            {}
            for _ in range(len(index.codes) - len(index.sizes))
        )
    elif len(index.sizes) > len(index.codes):
        index.sizes = index.sizes[:len(index.codes)]

    updated = 0

    for position, stored_code in enumerate(index.codes):
        code = normalize_product_code(stored_code)
        product = products_by_code.get(code)

        if product is None:
            continue

        index.sizes[position] = dict(product.sizes)
        updated += 1

    if save_path is not None:
        index.save(str(save_path))

    return updated


def download_with_photos(
    xlsx_path: str | Path = DEFAULT_XLSX_PATH,
    sheets: set[str] | None = None,
    code_column: str = "A",
    photo_column: str = "D",
    output_path: str | Path = DEFAULT_INDEX_PATH,
) -> ProductIndex:
    """
    Строит векторный индекс из вручную скачанного XLSX.

    Для совместимости можно явно передать code_column и photo_column.

    Обрабатываются только листы из sheets. Если sheets=None,
    используются листы из data/sheets.dat.
    """
    xlsx_path = Path(xlsx_path)
    output_path = Path(output_path)

    if sheets is None:
        sheets = load_sheets_set()

    if not sheets:
        raise ValueError(
            "Список обрабатываемых листов пуст"
        )

    if not xlsx_path.exists():
        raise FileNotFoundError(
            f"XLSX-файл не найден: {xlsx_path}"
        )

    workbook = openpyxl.load_workbook(
        xlsx_path,
        read_only=False,
        data_only=False,
    )

    index = ProductIndex()
    skipped = 0
    processed_sheets = 0

    photo_column_index = _column_letter_to_index(photo_column)

    try:
        for sheet_name in workbook.sheetnames:
            if sheet_name not in sheets:
                continue

            processed_sheets += 1
            worksheet = workbook[sheet_name]

            for embedded_image in worksheet._images:
                anchor = getattr(embedded_image, "anchor", None)
                anchor_from = getattr(anchor, "_from", None)

                if anchor_from is None:
                    continue

                if anchor_from.col != photo_column_index:
                    continue

                row_number = anchor_from.row + 1

                raw_code = worksheet[
                    f"{code_column}{row_number}"
                ].value

                # Если в указанном столбце кода нет, пробуем найти код
                # в любой ячейке слева от фотографии.
                if not is_product_code(raw_code):
                    raw_code = None

                    for column_index in range(
                        photo_column_index - 1,
                        -1,
                        -1,
                    ):
                        value = worksheet.cell(
                            row=row_number,
                            column=column_index + 1,
                        ).value

                        if is_product_code(value):
                            raw_code = value
                            break

                if not is_product_code(raw_code):
                    skipped += 1
                    continue

                code = normalize_product_code(raw_code)
                image_bytes = embedded_image._data()

                with Image.open(
                    io.BytesIO(image_bytes)
                ) as opened_image:
                    image = opened_image.convert("RGB")
                    embedding = get_embedding(image)

                index.add(
                    embedding=embedding,
                    code=code,
                    sizes={},
                )

                print(
                    f"[{sheet_name}] строка {row_number}: "
                    f"код {code} — добавлен"
                )
    finally:
        workbook.close()

    print(
        f"\nГотово: обработано листов {processed_sheets}, "
        f"товаров в индексе {len(index.codes)}, "
        f"пропущено {skipped}"
    )

    index.save(str(output_path))

    return index


def _column_letter_to_index(letter: str) -> int:
    """
    Переводит букву столбца Excel в индекс с нуля.

    Примеры:
        A  -> 0
        F  -> 5
        AA -> 26
    """
    return column_index_from_string(
        letter.strip().upper()
    ) - 1


def load_sheets_set(
    path: str | Path = SHEETS_SET_PATH,
) -> set:
    """
    Загружает множество обрабатываемых листов.

    Если файл отсутствует, создаёт пустое множество.
    """
    path = Path(path)

    if not path.exists():
        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        with path.open("wb") as file:
            pickle.dump(set(), file)

        return set()

    with path.open("rb") as file:
        loaded = pickle.load(file)

    if not isinstance(loaded, set):
        raise ValueError(
            f"Файл {path} не содержит множество листов"
        )

    return {
        str(sheet).strip()
        for sheet in loaded
        if str(sheet).strip()
    }


def add_sheet(
    sheet: str,
    path: str | Path = SHEETS_SET_PATH,
) -> bool:
    """
    Добавляет лист в множество обрабатываемых листов.

    Возвращает:
        True  — лист добавлен;
        False — лист уже существовал или передано пустое название.
    """
    sheet = str(sheet).strip()

    if not sheet:
        return False

    path = Path(path)
    sheets = load_sheets_set(path)
    was_added = sheet not in sheets

    sheets.add(sheet)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with path.open("wb") as file:
        pickle.dump(sheets, file)

    return was_added


if __name__ == "__main__":
    sheets_to_process = load_sheets_set()

    if not sheets_to_process:
        raise RuntimeError(
            "Список листов пуст. "
            "Сначала добавьте листы через команду /add_sheet."
        )

    download_with_photos(
        xlsx_path=DEFAULT_XLSX_PATH,
        sheets=sheets_to_process,
        output_path=DEFAULT_INDEX_PATH,
    )

def get_product_image_by_code(
    product_code: str,
    xlsx_path: str | Path = DEFAULT_XLSX_PATH,
    sheets: set[str] | None = None,
    photo_column: str | None = "E",
) -> Image.Image | None:
    """
    Возвращает фотографию товара по его коду из локального XLSX-файла.

    Поиск выполняется следующим образом:

    1. Код товара ищется во всех ячейках выбранных листов.
    2. После нахождения кода ищется изображение, закреплённое
       за той же строкой.
    3. Если photo_column указан, берётся только изображение
       из этого столбца.
    4. Если photo_column=None, возвращается первое изображение,
       закреплённое за строкой товара.

    :param product_code: Код товара.
    :param xlsx_path: Путь к локальному XLSX-файлу с фотографиями.
    :param sheets: Названия листов, в которых нужно искать товар. Если передан None, используются листы из sheets.dat.
    :param photo_column: Столбец с фотографиями товаров, например "E".

            Если в строке находятся и фотография товара,
            и изображение размерной сетки, рекомендуется обязательно
            указывать столбец фотографии товара.

            Если передать None, функция вернёт первое изображение
            из найденной строки.

    Возвращает:
        PIL.Image.Image:
            Независимую копию найденного изображения в режиме RGB.

        None:
            Код товара или фотография не найдены.

    Пример:
        image = get_product_image_by_code("#C03")

        if image is not None:
            image.save("product_C03.jpg")
    """
    requested_code = normalize_product_code(product_code)

    if not requested_code:
        return None

    xlsx_path = Path(xlsx_path)

    if not xlsx_path.exists():
        raise FileNotFoundError(
            f"XLSX-файл не найден: {xlsx_path}"
        )

    if sheets is None:
        sheets = load_sheets_set()

    if not sheets:
        return None

    expected_photo_column: int | None = None

    if photo_column is not None:
        expected_photo_column = _column_letter_to_index(
            photo_column
        )

    workbook = openpyxl.load_workbook(
        filename=xlsx_path,
        read_only=False,
        data_only=False,
    )

    try:
        for sheet_name in workbook.sheetnames:
            if sheet_name not in sheets:
                continue

            worksheet = workbook[sheet_name]

            # Сначала определяем строки, в которых находится код товара.
            product_rows: set[int] = set()

            for row in worksheet.iter_rows():
                for cell in row:
                    cell_code = normalize_product_code(
                        cell.value
                    )

                    if cell_code == requested_code:
                        product_rows.add(cell.row)
                        break

            if not product_rows:
                continue

            # Затем ищем изображение, закреплённое за одной
            # из найденных строк.
            for embedded_image in worksheet._images:
                anchor = getattr(
                    embedded_image,
                    "anchor",
                    None,
                )

                anchor_from = getattr(
                    anchor,
                    "_from",
                    None,
                )

                if anchor_from is None:
                    continue

                # anchor использует нумерацию с нуля.
                image_row = anchor_from.row + 1
                image_column = anchor_from.col

                if image_row not in product_rows:
                    continue

                if (
                    expected_photo_column is not None
                    and image_column != expected_photo_column
                ):
                    continue

                image_bytes = embedded_image._data()

                with Image.open(
                    io.BytesIO(image_bytes)
                ) as opened_image:
                    # copy() важен: после выхода из with исходный
                    # поток изображения будет закрыт.
                    product_image = opened_image.convert("RGB").copy()

                return product_image

        return None

    finally:
        workbook.close()