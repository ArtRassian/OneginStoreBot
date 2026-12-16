"""
Логика распознавания и обработки штрихкодов/QR-кодов на фотографиях.
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from typing import BinaryIO

import numpy as np
from PIL import Image, ImageFilter, ImageOps
from pyzbar import pyzbar
from pyzbar.pyzbar import ZBarSymbol

logger = logging.getLogger(__name__)

# Явный список типов. ZBarSymbol.NONE нельзя включать: для zbar это «все типы»,
# и исключения ниже перестали бы работать. DataBar на текстурах даёт ложные
# срабатывания и шум в stderr, а на складских этикетках не встречается.
_SYMBOLS = [
    ZBarSymbol.EAN13,
    ZBarSymbol.EAN8,
    ZBarSymbol.UPCA,
    ZBarSymbol.UPCE,
    ZBarSymbol.ISBN13,
    ZBarSymbol.ISBN10,
    ZBarSymbol.CODE128,
    ZBarSymbol.CODE39,
    ZBarSymbol.CODE93,
    ZBarSymbol.CODABAR,
    ZBarSymbol.I25,
    ZBarSymbol.QRCODE,
]

# Больше этого размера фото уменьшаем перед поиском кода (Telegram и так
# отдаёт фотографии не крупнее ~1280 px, это защита от больших файлов).
_MAX_SIDE = 1600


@dataclass(frozen=True, slots=True)
class DetectedCode:
    data: bytes
    type: str  # например, "QRCODE", "EAN13", "CODE128"

    @property
    def is_qr(self) -> bool:
        return self.type == "QRCODE"


def _scan_variants(image: Image.Image):
    """
    Варианты изображения для распознавания, от дешёвых к дорогим: на
    нечётких фото код часто находится только после смены масштаба или
    повышения резкости. Повороты проверены и не помогают, zbar сканирует
    строки и в горизонтальном, и в вертикальном направлении.
    """
    gray = ImageOps.autocontrast(image.convert("L"))
    width, height = gray.size

    yield gray
    yield gray.resize(
        (max(1, width // 2), max(1, height // 2)), Image.Resampling.LANCZOS
    )
    yield gray.resize(
        (int(width * 1.5), int(height * 1.5)), Image.Resampling.LANCZOS
    )
    yield gray.filter(ImageFilter.SHARPEN)


def find_code(image: Image.Image) -> DetectedCode | None:
    """Ищет штрихкод или QR-код на изображении. None, если кода нет."""
    if max(image.size) > _MAX_SIDE:
        image = image.copy()
        image.thumbnail((_MAX_SIDE, _MAX_SIDE))

    for variant in _scan_variants(image):
        for obj in pyzbar.decode(np.asarray(variant), symbols=_SYMBOLS):
            return DetectedCode(data=obj.data, type=obj.type)
    return None


def _open(source: bytes | bytearray | BinaryIO) -> Image.Image:
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    return Image.open(source)


def detect_code(image_bytes: bytes | bytearray | BinaryIO) -> DetectedCode | None:
    """То же, что find_code, но по байтам (или файловому объекту) изображения."""
    with _open(image_bytes) as image:
        return find_code(image)


def image_reader(image_bytes: bytes | bytearray | BinaryIO) -> bytes | None:
    """Читает данные, закодированные в штрихкоде/QR-коде на изображении. None, если код не найден."""
    code = detect_code(image_bytes)
    return code.data if code else None


def data_searcher(image: Image.Image) -> str | None:
    """Определяет тип штрихкода на изображении (например, 'QRCODE'). None, если код не найден."""
    code = find_code(image)
    return code.type if code else None


def barcode_processing(image_bytes: bytes, is_qr: bool | None = None) -> bytes:
    """
    Вырезает область со штрихкодом/QR-кодом и компонует её на белом фоне
    в соотношении 3:2 — чтобы получить аккуратное изображение для отправки
    (штрихкоды и QR-коды обрезаются по-разному, т.к. QR обычно снят повёрнутым).

    is_qr — если тип кода уже известен вызывающему, повторный поиск не нужен;
    None означает «определить самому».
    """
    with Image.open(io.BytesIO(image_bytes)) as img:
        if img.mode != 'RGB':
            img = img.convert('RGB')

        width, height = img.size

        if is_qr is None:
            is_qr = data_searcher(img) == "QRCODE"

        if is_qr:
            logger.debug("На фото найден QR-код, поворачиваю изображение")
            img = img.transpose(Image.Transpose.ROTATE_90)

            # Обрезаем область с контентом
            content_img = img.crop((
                height * 0.15,
                width * 0.2,
                height * 0.6,
                width * 0.8))

        else:
            # Определяем область со штрихкодом (центр изображения)
            content_top = max(0, int(height * 0.3))
            content_bottom = min(height, int(height * 0.6))

            # Обрезаем область с контентом
            content_img = img.crop((0, content_top, width, content_bottom))

        content_width, content_height = content_img.size

        # Рассчитываем целевую высоту для соотношения 3:2
        target_height = int(width * 2 / 3)

        # Создаем новое изображение с белым фоном
        result_img = Image.new('RGB', (width, target_height), (255, 255, 255))

        # Рассчитываем позицию для вставки контента (по центру)
        y_position = max(0, (target_height - content_height) // 2)

        # Вставляем обрезанное изображение с контентом
        result_img.paste(content_img, (0, y_position))

        # Конвертируем в bytes
        img_byte_arr = io.BytesIO()
        result_img.save(img_byte_arr, format='JPEG', quality=90)  # Используем JPEG для уменьшения размера
        return img_byte_arr.getvalue()
