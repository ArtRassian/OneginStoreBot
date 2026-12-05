from __future__ import annotations

import pickle

from dataclasses import dataclass
from pathlib import Path

import openpyxl
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

import config


@dataclass(slots=True)
class SheetsCheckResult:
    configured: list[str]
    unused_in_xlsx: list[str]
    unused_in_google: list[str]


@dataclass(slots=True)
class Sheet:

    name: str
    photo_column: int
    size_column: int

    def __post_init__(self) -> None:
        self.name = self.name.strip()

        if not self.name:
            raise ValueError("Название листа не может быть пустым")

        if self.photo_column < 0:
            raise ValueError(
                "Индекс столбца фотографии не может быть отрицательным"
            )

        if self.size_column < 0:
            raise ValueError(
                "Индекс первого столбца размеров не может быть отрицательным"
            )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Sheet):
            return NotImplemented

        return self.name == other.name

    def __hash__(self) -> int:
        return hash(self.name)


def load_sheets_set(
    path: str | Path = config.SHEETS_SET_PATH,
) -> set[Sheet]:
    path = Path(path)

    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)

        with path.open("wb") as file:
            pickle.dump(set(), file)

        return set()

    with path.open("rb") as file:
        loaded = pickle.load(file)

    if not isinstance(loaded, set):
        raise ValueError("Ожидался set")

    return {
        item
        for item in loaded
        if isinstance(item, Sheet)
    }


def add_sheet(
    sheet: Sheet,
    path: str | Path = config.SHEETS_SET_PATH,
) -> bool:
    if not isinstance(sheet, Sheet):
        raise TypeError(
            f"Ожидался Sheet, получен {type(sheet).__name__}"
        )

    path = Path(path)
    sheets = load_sheets_set(path)

    old_sheet = next(
        (
            item
            for item in sheets
            if item.name == sheet.name
        ),
        None,
    )

    was_added = old_sheet is None

    if old_sheet is not None:
        sheets.remove(old_sheet)

    # Только объект, без str().
    sheets.add(sheet)

    with path.open("wb") as file:
        pickle.dump(
            sheets,
            file,
            protocol=pickle.HIGHEST_PROTOCOL,
        )

    return was_added


def get_xlsx_sheet_names(
    xlsx_path: str | Path = config.DEFAULT_XLSX_PATH,
) -> set[str]:
    """
    Возвращает названия всех листов локального XLSX.
    """
    xlsx_path = Path(xlsx_path)

    if not xlsx_path.exists():
        raise FileNotFoundError(
            f"XLSX-файл не найден: {xlsx_path}"
        )

    workbook = openpyxl.load_workbook(
        filename=xlsx_path,
        read_only=True,
        data_only=True,
    )

    try:
        return set(workbook.sheetnames)
    finally:
        workbook.close()


def get_google_sheet_names(
    spreadsheet_id: str = config.GOOGLE_SPREADSHEET_ID,
    credentials_path: str | Path = config.GOOGLE_API_JSON,
) -> set[str]:
    """
    Возвращает названия всех листов Google-таблицы.
    """
    credentials = Credentials.from_service_account_file(
        str(credentials_path),
        scopes=config.SHEETS_API_SCOPES)

    service = build(
        "sheets",
        "v4",
        credentials=credentials,
        cache_discovery=False,
    )

    response = (
        service.spreadsheets()
        .get(
            spreadsheetId=spreadsheet_id,
            fields="sheets.properties.title",
        )
        .execute()
    )

    result: set[str] = set()

    for sheet in response.get("sheets", []):
        title = sheet.get("properties", {}).get("title")

        if title:
            result.add(title)

    return result


def check_sheets(
    xlsx_path: str | Path = config.DEFAULT_XLSX_PATH,
    spreadsheet_id: str = config.GOOGLE_SPREADSHEET_ID,
    credentials_path: str | Path = config.GOOGLE_API_JSON,
) -> SheetsCheckResult:
    configured_sheets = load_sheets_set()

    configured_names = {
        sheet.name
        for sheet in configured_sheets
    }

    xlsx_names = get_xlsx_sheet_names(
        xlsx_path=xlsx_path,
    )

    google_names = get_google_sheet_names(
        spreadsheet_id=spreadsheet_id,
        credentials_path=credentials_path,
    )

    return SheetsCheckResult(
        configured=sorted(
            (sheet.name for sheet in configured_sheets),
            key=str.casefold,
        ),
        unused_in_xlsx=sorted(
            xlsx_names - configured_names,
            key=str.casefold,
        ),
        unused_in_google=sorted(
            google_names - configured_names,
            key=str.casefold,
        ),
    )


def delete_sheet(
    sheet_name: str,
    path: str | Path = config.SHEETS_SET_PATH,
) -> bool:
    """
    Удаляет конфигурацию листа по названию.

    Возвращает True, если лист был найден и удалён.
    """
    sheet_name = sheet_name.strip()

    if not sheet_name:
        return False

    path = Path(path)
    sheets = load_sheets_set(path)

    target_sheet = next(
        (
            sheet
            for sheet in sheets
            if sheet.name.casefold() == sheet_name.casefold()
        ),
        None,
    )

    if target_sheet is None:
        return False

    sheets.remove(target_sheet)

    with path.open("wb") as file:
        pickle.dump(
            sheets,
            file,
            protocol=pickle.HIGHEST_PROTOCOL,
        )

    return True