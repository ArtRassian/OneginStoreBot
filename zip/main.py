"""
Точка входа: создаёт Bot и Dispatcher, подключает роутеры со всеми хендлерами
и запускает polling.
"""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from config import BOT_TOKEN
from handlers.album import router as album_router
from handlers.commands import router as commands_router
from handlers.photo import router as photo_router

logger = logging.getLogger(__name__)

bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()

# ВАЖНО: порядок include_router() имеет значение и менять его нельзя просто так.
# aiogram отдаёт апдейт первому роутеру, чьи фильтры подошли, и на этом
# останавливается. Фото внутри альбома формально подходят и под F.photo из
# photo_router — поэтому album_router обязан идти РАНЬШЕ photo_router,
# иначе одиночный обработчик перехватит фото из альбома до того, как до него
# дойдёт групповая обработка подписи с размерами.
dp.include_router(album_router)
dp.include_router(commands_router)
dp.include_router(photo_router)


async def main() -> None:
    logger.info("Бот запущен и готов к работе")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
