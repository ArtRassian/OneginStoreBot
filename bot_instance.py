# bot_instance.py — единственное место, где создаётся Bot
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
import config

bot = Bot(
    token=config.BOT_TOKEN,  # только из config/env, никогда не хардкодить
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)