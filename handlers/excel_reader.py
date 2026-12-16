from __future__ import annotations

import io
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import openpyxl
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from openpyxl.utils.cell import column_index_from_string
from PIL import Image
import logging

import config
from handlers.Sheets import Sheet, load_sheets_set
from handlers.embedding import get_embedding

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from handlers.database import ProductRepository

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

PRODUCT_IMAGES_DIR = config.DATA_DIR / "product_images"

logger = logging.getLogger(__name__)

@dataclass(slots=True)
class ProductStock:
    """
    Данные об остатках одного товара.
    """

    code: str
    sizes: dict[str, int]
    sheet_names: tuple[str, ...] = ()

    @property
    def get_info(self) -> str:
        """
        :return: 'Карточку' с информацией об товаре, например:
        #C03

        S: 0; M: 1; L: 4; XL: 0;
        """
        return f"{self.code}\n\n{self.get_str_sizes}"

    @property
    def get_str_sizes(self) -> str:
        """
        :return: Информацию об остатках в строчком виде
        S: 0; M: 1; L: 4; XL: 0;
        """
        text = ""
        for size in self.sizes.keys():
            text += f"{size}: {self.sizes.get(size)}; "
        return text

def normalize_product_code(value: str) -> str:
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

    code = code.replace(",", ".")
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
    sheet: Sheet,
    rows: list[list[Any]],
    product_row_index: int,
) -> ProductStock | None:
    """
    Разбирает строку товара.

    Первый размерный столбец берётся из sheet.size_column.
    Все столбцы правее него также рассматриваются как размерные.
    """
    row = rows[product_row_index]
    code_info = find_code_in_row(row)

    if code_info is None:
        return None

    _, code = code_info

    header_row = get_nearest_header_row(
        rows=rows,
        product_row_index=product_row_index,
        first_size_column=sheet.size_column,
    )

    if header_row is None:
        return ProductStock(
            code=code,
            sizes={},
            sheet_names=(sheet.name,),
        )

    sizes: dict[str, int] = {}

    maximum_column = max(
        len(header_row),
        len(row),
    )

    for column_index in range(
        sheet.size_column,
        maximum_column,
    ):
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

        if not normalize_text(header):
            continue

        parsed = parse_size_cell(
            header=header,
            cell_value=cell_value,
        )

        if parsed is None:
            continue

        size_name, quantity = parsed

        sizes[size_name] = (
            sizes.get(size_name, 0)
            + quantity
        )

    return ProductStock(
        code=code,
        sizes=sizes,
        sheet_names=(sheet.name,),
    )


def get_nearest_header_row(
    rows: list[list[Any]],
    product_row_index: int,
    first_size_column: int,
) -> list[Any] | None:
    """
    Ищет ближайшую предыдущую строку, в которой имеются заголовки
    размерных столбцов.

    Поиск начинается с first_size_column.
    """
    for row_index in range(
        product_row_index - 1,
        -1,
        -1,
    ):
        row = rows[row_index]

        if first_size_column >= len(row):
            continue

        has_size_headers = any(
            normalize_text(value)
            for value in row[first_size_column:]
        )

        if has_size_headers:
            return row

    return None



def iter_products_from_rows(
    sheet: Sheet,
    rows: list[list[Any]],
) -> Iterator:
    """
    Перебирает товары указанного листа.
    """
    for row_index, row in enumerate(rows):
        if find_code_in_row(row) is None:
            continue

        product = parse_product_row(
            sheet=sheet,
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
        scopes=config.SHEETS_API_SCOPES,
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
    spreadsheet_id: str = config.GOOGLE_SPREADSHEET_ID,
    sheets: set[Sheet] | None = None,
    credentials_path: str = config.GOOGLE_API_JSON,
) -> dict[Sheet, list[list[Any]]]:
    """
    Загружает значения всех указанных листов одним batchGet-запросом.

    В Google Sheets API передаются названия вкладок из sheet.name.
    Ключом результата остаётся объект Sheet, чтобы сохранить настройки
    photo_column и size_column.
    """
    if sheets is None:
        sheets = load_sheets_set()

    if not sheets:
        logger.debug("Список используемых столбцов пуст")
        return {}

    service = _build_sheets_service(
        credentials_path
    )

    ordered_sheets = sorted(
        sheets,
        key=lambda sheet: sheet.name,
    )

    ranges = [
        f"'{_escape_sheet_name(sheet.name)}'!"
        f"{SHEETS_READ_RANGE}"
        for sheet in ordered_sheets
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

    value_ranges = response.get(
        "valueRanges",
        [],
    )

    result: dict[
        Sheet,
        list[list[Any]],
    ] = {}

    for position, sheet in enumerate(
        ordered_sheets
    ):
        if position < len(value_ranges):
            rows = value_ranges[position].get(
                "values",
                [],
            )
        else:
            rows = []

        result[sheet] = rows

    return result


def iter_all_products(
    spreadsheet_id: str = config.GOOGLE_SPREADSHEET_ID,
    credentials_path: str = config.GOOGLE_API_JSON,
    merge_duplicates: bool = True,
) -> Iterator[ProductStock]:
    """
    Перебирает все товары на всех настроенных листах.

    Если merge_duplicates=True:
      - каждый артикул возвращается один раз;
      - остатки одинаковых размеров суммируются;
      - названия листов сохраняются без повторений.

    Если merge_duplicates=False:
      - каждая найденная строка товара возвращается отдельно.
    """

    rows_by_sheet = load_sheet_rows(
        spreadsheet_id=spreadsheet_id,
        credentials_path=credentials_path,
    )

    if not merge_duplicates:
        for sheet, rows in rows_by_sheet.items():
            yield from iter_products_from_rows(
                sheet=sheet,
                rows=rows,
            )

        return

    products_by_code: dict[str, ProductStock] = {}

    for sheet, rows in rows_by_sheet.items():
        for product in iter_products_from_rows(
            sheet=sheet,
            rows=rows,
        ):
            existing_product = products_by_code.get(
                product.code
            )

            if existing_product is None:
                products_by_code[product.code] = ProductStock(
                    code=product.code,
                    sizes=dict(product.sizes),
                    sheet_names=(sheet.name,),
                )
                continue

            merged_sizes = dict(
                existing_product.sizes
            )

            for size, quantity in product.sizes.items():
                merged_sizes[size] = (
                    merged_sizes.get(size, 0)
                    + quantity
                )

            merged_sheet_names = tuple(
                dict.fromkeys(
                    existing_product.sheet_names
                    + (sheet.name,)
                )
            )

            products_by_code[product.code] = ProductStock(
                code=product.code,
                sizes=merged_sizes,
                sheet_names=merged_sheet_names,
            )

    yield from products_by_code.values()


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


def _safe_image_filename(code: str) -> str:
    """
    #G6 -> G6.jpg
    """
    filename = code.lstrip("#")
    filename = re.sub(
        r"[^A-ZА-ЯЁ0-9._-]+",
        "_",
        filename,
        flags=re.IGNORECASE,
    )

    return f"{filename}.jpg"


def _find_code_in_xlsx_row(
    worksheet,
    row_number: int,
    preferred_end_column: int,
) -> str | None:
    # Сначала ищем слева от фотографии.
    for column_index in range(
        preferred_end_column - 1,
        -1,
        -1,
    ):
        value = worksheet.cell(
            row=row_number,
            column=column_index + 1,
        ).value

        if is_product_code(value):
            return normalize_product_code(value)

    # Затем ищем во всей строке.
    for cell in worksheet[row_number]:
        if is_product_code(cell.value):
            return normalize_product_code(cell.value)

    return None


def import_products_from_xlsx(
    repository: ProductRepository,
    xlsx_path: str | Path = config.DEFAULT_XLSX_PATH,
    sheets: set[Sheet] | None = None,
    images_directory: str | Path = PRODUCT_IMAGES_DIR,
    skip_existing: bool = True,
) -> int:
    """
    Извлекает фотографии из XLSX, считает эмбеддинги
    и сохраняет товары в SQLite.

    Существующие размеры не перезаписываются.

    Если skip_existing=True (по умолчанию), товары, чей код уже есть
    в БД, полностью пропускаются — фото не читается, эмбеддинг не
    считается, файл на диск не пишется.

    Возвращает количество импортированных товаров.
    """
    xlsx_path = Path(xlsx_path)
    images_directory = Path(images_directory)

    if not xlsx_path.exists():
        raise FileNotFoundError(
            f"XLSX не найден: {xlsx_path}"
        )

    if sheets is None:
        sheets = load_sheets_set()

    if not sheets:
        raise ValueError(
            "Список обрабатываемых листов пуст"
        )

    images_directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    sheets_by_name = {
        sheet.name: sheet
        for sheet in sheets
    }

    workbook = openpyxl.load_workbook(
        filename=xlsx_path,
        read_only=False,
        data_only=False,
    )

    imported = 0
    skipped = 0

    # Считаем существующие коды один раз, до всех циклов,
    # чтобы не дёргать SQLite на каждое фото.
    existing_codes: set[str] = (
        repository.get_all_codes() if skip_existing else set()
    )

    try:
        for sheet_name in workbook.sheetnames:
            sheet_config = sheets_by_name.get(
                sheet_name
            )

            if sheet_config is None:
                continue

            worksheet = workbook[sheet_name]

            logger.debug(
                "Импорт листа %s",
                sheet_name,
            )
            sheet_imported = 0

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

                if (
                    anchor_from.col
                    != sheet_config.photo_column
                ):
                    continue

                row_number = anchor_from.row + 1

                code = _find_code_in_xlsx_row(
                    worksheet=worksheet,
                    row_number=row_number,
                    preferred_end_column=(
                        sheet_config.photo_column
                    ),
                )

                if code is None:
                    logger.warning(
                        "[%s] строка %d: код не найден",
                        sheet_name,
                        row_number,
                    )
                    continue

                if skip_existing and code in existing_codes:
                    skipped += 1
                    # logger.debug(
                    #     "[%s] строка %d: %s уже есть в БД, пропуск",
                    #     sheet_name,
                    #     row_number,
                    #     code,
                    # )
                    continue

                try:
                    image_bytes = embedded_image._data()

                    with Image.open(
                        io.BytesIO(image_bytes)
                    ) as source_image:
                        product_image = (
                            source_image
                            .convert("RGB")
                            .copy()
                        )

                    image_path = (
                        images_directory
                        / _safe_image_filename(code)
                    )

                    product_image.save(
                        image_path,
                        format="JPEG",
                        quality=90,
                        optimize=True,
                    )

                    embedding = get_embedding(
                        product_image
                    )

                    repository.save_image_and_embedding(
                        code=code,
                        image_path=image_path,
                        embedding=embedding,
                    )

                    imported += 1
                    sheet_imported += 1

                    logger.debug(
                        "[%s] строка %d: %s импортирован",
                        sheet_name,
                        row_number,
                        code,
                    )

                except Exception:
                    logger.exception(
                        "[%s] строка %d: "
                        "ошибка импорта товара %s",
                        sheet_name,
                        row_number,
                        code,
                    )

            if sheet_imported:
                logger.info(
                    "[%s] новых товаров: %d",
                    sheet_name,
                    sheet_imported,
                )

    finally:
        workbook.close()

    logger.info(
        "Импорт завершён. Новых товаров: %d, пропущено (уже в БД): %d",
        imported,
        skipped,
    )

    return imported


def refresh_sizes_from_google(
    repository: ProductRepository,
    spreadsheet_id: str = config.GOOGLE_SPREADSHEET_ID,
    credentials_path: str = config.GOOGLE_API_JSON,
) -> tuple[int, int]:
    """
    Обновляет размеры существующих товаров из Google Sheets.

    Возвращает:
        (
            количество обновлённых товаров,
            количество кодов, которых пока нет в SQLite
        )
    """
    updated, missing_codes = repository.update_sizes_many(
        (product_stock.code, product_stock.sizes)
        for product_stock in iter_all_products(
            spreadsheet_id=spreadsheet_id,
            credentials_path=str(credentials_path),
            merge_duplicates=True,
        )
    )

    missing = len(missing_codes)

    if missing_codes:
        # Одно сообщение вместо сотен: полный список виден на уровне DEBUG.
        logger.warning(
            "В Google Sheets есть товары, которых нет в локальной БД: %d "
            "(например, %s)",
            missing,
            ", ".join(missing_codes[:5]),
        )
        logger.debug(
            "Все отсутствующие товары: %s",
            ", ".join(missing_codes),
        )

    logger.info(
        "Размеры обновлены: %d, отсутствуют в БД: %d",
        updated,
        missing,
    )

    return updated, missing


def update_database() -> None:
    """
    Обновляет базу в два независимых этапа:
      1. импорт новых товаров (фото и эмбеддинги) из локального XLSX;
      2. обновление остатков из Google Sheets.
    Сбой одного этапа не мешает второму.
    """
    # Импорт здесь, а не на уровне модуля: handlers.database сам импортирует
    # excel_reader, и на уровне модуля получился бы циклический импорт.
    from handlers.database import ProductRepository

    repository = ProductRepository(
        config.PRODUCTS_DATABASE_PATH
    )

    imported = 0
    updated = 0
    missing = 0

    try:
        imported = import_products_from_xlsx(
            repository=repository,
            xlsx_path=config.DEFAULT_XLSX_PATH,
        )
    except (FileNotFoundError, ValueError) as error:
        logger.warning(
            "Импорт из XLSX пропущен: %s",
            error,
        )
    except Exception:
        logger.exception(
            "Не удалось импортировать товары из XLSX"
        )

    if not Path(config.GOOGLE_API_JSON).is_file():
        logger.warning(
            "Нет файла ключа Google (%s), остатки не обновлены",
            Path(config.GOOGLE_API_JSON).name,
        )
    else:
        try:
            updated, missing = refresh_sizes_from_google(
                repository=repository,
            )
        except Exception as error:
            logger.warning(
                "Google Sheets недоступен, используются последние "
                "сохранённые остатки: %s: %.300s",
                type(error).__name__,
                error,
            )
            logger.debug("Подробности ошибки Google Sheets", exc_info=True)

    logger.info(
        "Обновление завершено: "
        "импортировано=%d, остатки=%d, отсутствуют=%d, всего=%d",
        imported,
        updated,
        missing,
        repository.count(),
    )


def update_stock_only() -> None:
    from handlers.database import ProductRepository

    repository = ProductRepository(
        config.PRODUCTS_DATABASE_PATH
    )

    try:
        updated, missing = refresh_sizes_from_google(
            repository=repository,
        )

        logger.info(
            "Остатки обновлены: %d, отсутствуют: %d",
            updated,
            missing,
        )
    except Exception:
        logger.exception(
            "Не удалось обновить остатки. "
            "Используются сохранённые данные."
        )


def get_unused_xlsx_sheets(
    xlsx_path: str | Path = config.DEFAULT_XLSX_PATH,
    sheets_path: str | Path = config.SHEETS_SET_PATH,
) -> list[str]:
    """
    Возвращает названия листов, которые есть в локальном XLSX,
    но отсутствуют в списке обрабатываемых листов.

    Листы возвращаются в том же порядке, в котором распLSX.
    """
    xlsx_path = Path(xlsx_path)

    if not xlsx_path.exists():
        raise FileNotFoundError(
            f"XLSX-файл не найден: {xlsx_path}"
        )

    configured_names = {
        sheet.name.strip()
        for sheet in load_sheets_set(sheets_path)
    }

    workbook = openpyxl.load_workbook(
        filename=xlsx_path,
        read_only=True,
        data_only=True,
    )

    try:
        return [
            sheet_name
            for sheet_name in workbook.sheetnames
            if sheet_name.strip() not in configured_names
        ]
    finally:
        workbook.close()


if __name__ == "__main__":
    sheets_to_process = load_sheets_set()

    if not sheets_to_process:
        raise RuntimeError(
            "Список листов пуст. "
            "Сначала добавьте листы через команду /add_sheet."
        )

