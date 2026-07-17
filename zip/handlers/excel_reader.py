"""
Строит векторный индекс товаров из Excel-таблицы с фото и кодами.

ВАЖНО: этот скрипт написан под самый частый случай — фото ВСТАВЛЕНЫ прямо
в ячейки Excel (Insert -> Picture), а рядом в той же строке лежит код товара.
Если у тебя фото хранятся не так (например, пути к файлам на диске, или ссылки),
структура будет другая — смотри блок "альтернатива" внизу файла.

Установка:
    pip install openpyxl pillow --break-system-packages
"""

import io

import pickle

from pathlib import Path

import openpyxl
from PIL import Image
from openpyxl.worksheet import cell_watch

sheets_path = "data/sheets.dat"

from embedding import ProductIndex, get_embedding


def build_index_from_excel(
    xlsx_path: str,
    code_column: str = "A",
    output_path: str = "products_index",
) -> ProductIndex:
    """
    xlsx_path:   путь к твоей Excel-таблице
    code_column: буква столбца, где лежит код товара (в той же строке, что и картинка)
    output_path: префикс файлов индекса (products_index.faiss / products_index.codes.pkl)
    """

    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb.active

    index = ProductIndex()
    skipped = 0

    # openpyxl хранит все вставленные картинки листа в ws._images.
    # У каждой картинки есть anchor с привязкой к ячейке — по нему узнаём строку,
    # а значит и код товара в той же строке.
    for img in ws._images:
        row = img.anchor._from.row + 1  # openpyxl anchor нумерует строки с 0
        code = ws[f"{code_column}{row}"].value

        if code is None:
            skipped += 1
            continue

        image_bytes = img._data()  # сырые байты картинки
        pil_image = Image.open(io.BytesIO(image_bytes))

        embedding = get_embedding(pil_image)
        index.add(embedding, str(code))
        print(f"Строка {row}: код {code} — добавлен")

    print(f"\nГотово: {len(index.codes)} товаров в индексе, пропущено (нет кода) {skipped}")
    index.save(output_path)
    return index


def Sheets_load(sheets_path: str | Path) -> set[str]:
    """
    Возвращает множество названий листов, которые будут использоваться в обработке таблицы.
    Если файл ещё не существует — создаёт его с пустым множеством внутри и возвращает set().
    """
    sheets_path = Path(sheets_path)

    if not sheets_path.exists():
        sheets_path.parent.mkdir(parents=True, exist_ok=True)
        with open(sheets_path, "wb") as f:
            pickle.dump(set(), f)
        return set()

    with open(sheets_path, "rb") as f:
        return pickle.load(f)

def Sheets_write(sheet: str, sheets_path: str | Path) -> None:
    """
    Добавляет название нового листа в множество обрабатываемых листов.
    :param sheet: название нового листа
    """
    sheets = Sheets_load(sheets_path)
    sheets.add(sheet)
    with open(sheets_path, "wb") as f:
        pickle.dump(sheets, f)


if __name__ == "__main__":
    build_index_from_excel("catalog.xlsx", code_column="A")
