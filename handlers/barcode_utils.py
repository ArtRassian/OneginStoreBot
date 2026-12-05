"""
Логика распознавания и обработки штрихкодов/QR-кодов на фотографиях.
"""

import io
import logging

import imageio.v2 as imageio
import numpy as np
from pyzbar import pyzbar
from PIL import Image

logger = logging.getLogger(__name__)


def image_reader(image_bytes: bytes) -> bytes | None:
    """Читает данные, закодированные в штрихкоде/QR-коде на изображении. None, если код не найден."""
    byte_image = imageio.imread(image_bytes, ".jpg")
    image_array = np.array(byte_image)
    for obj in pyzbar.decode(image_array):
        return obj.data
    return None


def data_searcher(image: Image.Image) -> str | None:
    """Определяет тип штрихкода на изображении (например, 'QRCODE'). None, если код не найден."""
    image_array = np.array(image)
    for obj in pyzbar.decode(image_array):
        return obj.type
    return None


def barcode_processing(image_bytes: bytes) -> bytes:
    """
    Вырезает область со штрихкодом/QR-кодом и компонует её на белом фоне
    в соотношении 3:2 — чтобы получить аккуратное изображение для отправки
    (штрихкоды и QR-коды обрезаются по-разному, т.к. QR обычно снят повёрнутым).
    """
    with Image.open(io.BytesIO(image_bytes)) as img:
        if img.mode != 'RGB':
            img = img.convert('RGB')

        width, height = img.size

        if data_searcher(img) == "QRCODE":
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
