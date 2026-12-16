"""
Хендлер альбомов — нескольких фото, отправленных одним сообщением.

Если ни у одного фото нет подписи, каждое фото просто отдаётся в handle_photo,
как если бы это были одиночные фото (обрезка штрихкода).

Если подпись есть, сообщение рассматривается как «отправная карточка»:
для каждого фото ищется штрихкод/QR. Такое фото только обрезается (поиск по
базе для него не выполняется). Для остальных фото ищется похожий товар, код
товара добавляется в подпись, а затем отдельным альбомом отправляются
карточки найденных товаров.
"""

from __future__ import annotations

import asyncio
import logging

from aiogram import F, Router, types
from aiogram.types import BufferedInputFile, FSInputFile
from aiogram.utils.media_group import MediaGroupBuilder
from aiogram_media_group import media_group_handler

from handlers.embedding import ProductMatch
from handlers.photo import (
    crop_barcode,
    detect_code_safe,
    find_most_similar_product_by_bytes,
    handle_photo,
)
from handlers.telegram_io import (
    FAILED_REACTION,
    PROCESSED_REACTION,
    answer_with_retry,
    call_with_retry,
    download_photo,
    react,
)

router = Router()
logger = logging.getLogger(__name__)


async def _answer_photos(
    message: types.Message,
    photos: list[BufferedInputFile | FSInputFile],
    caption: str,
) -> None:
    """
    Отправляет фото альбомом. Telegram требует от 2 до 10 элементов
    в альбоме, поэтому одно фото уходит обычным сообщением.
    """
    if not photos:
        if caption:
            await answer_with_retry(message, caption)
        return

    if len(photos) == 1:
        await call_with_retry(
            lambda: message.answer_photo(photos[0], caption=caption),
            description="отправка фото",
        )
        return

    album_builder = MediaGroupBuilder(caption=caption)
    for photo in photos:
        album_builder.add_photo(media=photo)

    await call_with_retry(
        lambda: message.answer_media_group(media=album_builder.build()),
        description="отправка альбома",
    )


@router.message(F.media_group_id, F.content_type.in_({"photo"}))
@media_group_handler
async def album_handler(messages: list[types.Message]) -> None:
    messages = sorted(messages, key=lambda m: m.message_id)

    # Альбом без подписи — просто прогоняем каждое фото через обрезку штрихкода,
    # как одиночные (вызов напрямую, а не через диспетчер).
    if all(m.caption is None for m in messages):
        for m in messages:
            await handle_photo(m)
        return

    try:
        # Альбом с подписью — собираем «карточку отправки»: находим товар
        # по каждому фото (кроме фото со штрихкодом) и пересобираем
        # медиагруппу с новой подписью.
        original_caption = next(
            (m.caption for m in reversed(messages) if m.caption),
            None,
        )

        # Скачиваем все фото параллельно. Одна сетевая ошибка не должна
        # ронять весь альбом: собираем результаты вместе с исключениями
        # и обрабатываем то, что скачалось.
        download_results = await asyncio.gather(
            *(download_photo(m) for m in messages),
            return_exceptions=True,
        )

        codes_caption = ""
        product_matches: list[ProductMatch] = []
        # Что отправим обратно в альбоме: штрихкоды обрезаны, остальное как есть.
        outgoing_photos: list[bytes] = []

        for position, (single_message, result) in enumerate(
            zip(messages, download_results),
            start=1,
        ):
            if isinstance(result, BaseException):
                logger.warning(
                    "Альбом: фото %d из %d не скачалось: %r",
                    position,
                    len(messages),
                    result,
                )
                await react(single_message, FAILED_REACTION)
                continue

            photo_bytes = result

            try:
                code = await detect_code_safe(photo_bytes)

                if code is not None:
                    logger.info(
                        "Альбом: фото %d из %d — %s, только обрезка",
                        position,
                        len(messages),
                        code.type,
                    )
                    outgoing_photos.append(await crop_barcode(photo_bytes, code))
                else:
                    outgoing_photos.append(photo_bytes)

                    product_match = await find_most_similar_product_by_bytes(
                        photo_bytes
                    )

                    if product_match is None:
                        logger.warning(
                            "Альбом: для фото %d из %d похожий товар не найден",
                            position,
                            len(messages),
                        )
                    else:
                        codes_caption += f"{product_match.product.code}\n"
                        product_matches.append(product_match)

            except Exception:
                logger.exception(
                    "Альбом: фото %d из %d не обработано",
                    position,
                    len(messages),
                )
                await react(single_message, FAILED_REACTION)
            else:
                await react(single_message, PROCESSED_REACTION)

        full_caption = (
            f"{codes_caption}{original_caption}"
            if original_caption
            else codes_caption
        )

        await _answer_photos(
            messages[0],
            [BufferedInputFile(ph, filename="photo.jpg") for ph in outgoing_photos],
            full_caption,
        )

        # Отчёт о найденных вещах.
        report_caption = ""
        report_photos: list[FSInputFile] = []

        for product_match in product_matches:
            product = product_match.product
            report_caption += (
                f"{product.card_text}; "
                f"<b>Схожесть:</b> {product_match.similarity:.1%}\n"
            )
            if product.image_path is not None:
                report_photos.append(FSInputFile(product.image_path))

        if product_matches:
            await _answer_photos(messages[0], report_photos, report_caption)

        logger.info(
            "Альбом обработан: фото %d, найдено товаров %d",
            len(messages),
            len(product_matches),
        )

    except Exception:
        logger.exception("Не удалось обработать альбом")
        try:
            await answer_with_retry(
                messages[0],
                "Не удалось обработать альбом.",
            )
        except Exception:
            logger.exception("Не удалось отправить сообщение об ошибке")
