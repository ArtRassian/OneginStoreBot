"""
Надёжные сетевые вызовы Telegram API.

Из-за нестабильного подключения (VPN) отдельные запросы к Telegram иногда
обрываются. Здесь собраны:
- повторные попытки с паузой для временных сетевых сбоев;
- реакции 👍/👎 как отметка «фото обработано / не обработано».

Реакция никогда не ломает обработку: если её не удалось поставить,
это только записывается в лог.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

import aiohttp
from aiogram import types
from aiogram.exceptions import (
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import ReactionTypeEmoji

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Обработано успешно / не удалось обработать.
PROCESSED_REACTION = "👍"
FAILED_REACTION = "👎"

RETRY_ATTEMPTS = 3
RETRY_BASE_DELAY = 1.0
RETRY_MAX_DELAY = 8.0
# Слишком долгий retry_after от Telegram не ждём целиком.
RETRY_AFTER_MAX_DELAY = 30.0

# Ошибки, после которых имеет смысл повторить запрос.
RETRYABLE_ERRORS = (
    TelegramNetworkError,
    TelegramServerError,
    asyncio.TimeoutError,
    aiohttp.ClientError,
    ConnectionError,
)


async def call_with_retry(
    operation: Callable[[], Awaitable[T]],
    *,
    description: str,
    attempts: int = RETRY_ATTEMPTS,
) -> T:
    """
    Выполняет сетевой вызов Telegram, повторяя его при временных сбоях.

    Пауза между попытками растёт экспоненциально (1 с, 2 с, 4 с...).
    Если Telegram просит подождать (retry_after), ждём указанное время,
    но не больше RETRY_AFTER_MAX_DELAY.
    """
    for attempt in range(1, attempts + 1):
        try:
            return await operation()

        except TelegramRetryAfter as error:
            if attempt == attempts:
                raise
            delay = min(float(error.retry_after), RETRY_AFTER_MAX_DELAY)
            logger.warning(
                "%s: Telegram просит подождать %.0f с "
                "(попытка %d из %d)",
                description,
                delay,
                attempt,
                attempts,
            )
            await asyncio.sleep(delay)

        except RETRYABLE_ERRORS:
            if attempt == attempts:
                raise
            delay = min(
                RETRY_BASE_DELAY * 2 ** (attempt - 1),
                RETRY_MAX_DELAY,
            )
            logger.warning(
                "%s: сетевой сбой, повтор через %.0f с "
                "(попытка %d из %d)",
                description,
                delay,
                attempt,
                attempts,
                exc_info=True,
            )
            await asyncio.sleep(delay)

    # Недостижимо: на последней попытке ошибка пробрасывается выше.
    raise RuntimeError(f"Не удалось выполнить: {description}")


async def download_photo(message: types.Message) -> bytes:
    """
    Скачивает фото из сообщения, повторяя попытку при обрыве связи.
    """
    downloaded = await call_with_retry(
        lambda: message.bot.download(message.photo[-1].file_id),
        description="скачивание фото",
    )

    if downloaded is None:
        raise RuntimeError("Telegram не вернул файл фотографии")

    return downloaded.read()


async def answer_with_retry(
    message: types.Message,
    text: str,
) -> None:
    """
    Отправляет текстовый ответ, повторяя попытку при обрыве связи.
    """
    await call_with_retry(
        lambda: message.answer(text),
        description="отправка сообщения",
    )


async def react(
    message: types.Message,
    emoji: str,
) -> None:
    """
    Ставит реакцию на сообщение.

    Любая ошибка (сеть, запрет реакций в чате) только логируется:
    отметка не должна ломать обработку фото.
    """
    try:
        await call_with_retry(
            lambda: message.react([ReactionTypeEmoji(emoji=emoji)]),
            description="установка реакции",
        )
    except Exception:
        logger.warning(
            "Не удалось поставить реакцию %s на сообщение %s",
            emoji,
            message.message_id,
            exc_info=True,
        )
