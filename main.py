import logging
import asyncio
import io

from pyzbar import pyzbar

import imageio.v2 as imageio
import numpy as np
from aiogram import Bot, Dispatcher, types, F
from aiogram.enums import ParseMode
from aiogram.types import BufferedInputFile
from aiogram.filters import Command
from aiogram_media_group import media_group_handler
from aiogram.utils.media_group import MediaGroupBuilder
from aiogram.client.default import DefaultBotProperties
from PIL import Image


logger = logging.getLogger(__name__)
# Test ip "8058533681:AAEhTclcmE4zii78oepoyGr5z_OMBWhrYik"
bot = Bot("8110402735:AAF1OH2TWQwNa1SRXwQpZm4bBhtWHMAWhHY"
    ,
    default = DefaultBotProperties(
        parse_mode=ParseMode.HTML
    )
)
dp = Dispatcher()
data = []
inp = 0
outp = 0

size_grid = ["6хл", "6xл", "6хl", "6xl", "5хл", "5xл", "5хl", "5xl","4хл", "4xл", "4хl", "4xl",
             "3хл", "3xл", "3хl", "3xl", "2хл", "2xл", "2хl", "2xl", "хл", "xл", "хl", "xl",
             "л", "l", "м", "m", "s", "с", "c", "хс", "xс", "хc", "xc", "хs", "xs",
             "2хс", "2xс", "2хc", "2xc", "2хs", "2xs", "3хс", "3xс", "3хc", "3xc", "3хs", "3xs",
             "4хс", "4xс", "4хc", "4xc", "4хs", "4xs", "5хс", "5xс", "5хc", "5xc", "5хs", "5xs",
             "6хс", "6xс", "6хc", "6xc", "6хs", "6xs"]

def image_reader(image_bytes: bytes) -> str:
    byte_image = imageio.imread(image_bytes, ".jpg")
    image_array = np.array(byte_image)
    for obj in pyzbar.decode(image_array):
        return obj.data
    return None



def data_searcher(image: Image.Image) -> str:
    image_array = np.array(image)
    for obj in pyzbar.decode(image_array):
        return obj.type
    return None


def normis_size(size: str) -> str:
    new_size = ""
    size = size.lower()
    if size in ["6хл", "6xл", "6хl", "6xl"]: new_size="6ХЛ"
    if size in ["5хл", "5xл", "5хl", "5xl"]: new_size="5ХЛ"
    if size in ["4хл", "4xл", "4хl", "4xl"]: new_size="4ХЛ"
    if size in ["3хл", "3xл", "3хl", "3xl"]: new_size="3ХЛ"
    if size in ["2хл", "2xл", "2хl", "2xl"]: new_size="2ХЛ"
    if size in ["хл", "xл", "хl", "xl"]: new_size="ХЛ"
    if size in ["л", "l"]: new_size="Л"
    if size in ["м", "m"]: new_size="M"
    if size in ["s", "с", "c"]: new_size="S"
    if size in ["хс", "xс", "хc", "xc", "хs", "xs"]: new_size="XS"
    if size in ["2хс", "2xс", "2хc", "2xc", "2хs", "2xs"]: new_size="2XS"
    if size in ["3хс", "3xс", "3хc", "3xc", "3хs", "3xs"]: new_size="3XS"
    if size in ["4хс", "4xс", "4хc", "4xc", "4хs", "4xs"]: new_size="4XS"
    if size in ["5хс", "5xс", "5хc", "5xc", "5хs", "5xs"]: new_size="5XS"
    if size in ["6хс", "6xс", "6хc", "6xc", "6хs", "6xs"]: new_size="6XS"
    return new_size


def barcode_processing(image_bytes: bytes) -> bytes:
    with Image.open(io.BytesIO(image_bytes)) as img:
        if img.mode != 'RGB':
            img = img.convert('RGB')

        width, height = img.size

        if data_searcher(img) == "QRCODE":
            print("QR!!!")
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


def malomerat(s2, s1):

    s1 = ["6ХЛ", "5ХЛ", "4ХЛ", "3ХЛ", "2ХЛ", "ХЛ", "Л", "M", "S", "XS", "2XS", "3XS", "4XS", "5XS", "6XS"].index(s1)
    s2 = ["6ХЛ", "5ХЛ", "4ХЛ", "3ХЛ", "2ХЛ", "ХЛ", "Л", "M", "S", "XS", "2XS", "3XS", "4XS", "5XS", "6XS"].index(s2)


    if s1 - s2 < 0:
        exuse = "(большемерят на размер)"
    elif s1 - s2 > 1:
        exuse = "(азиатская размерная сетка)"
    else:
        exuse = "(маломерят на размер)"
    return exuse


@dp.message(F.media_group_id, F.content_type.in_({'photo'}))
@media_group_handler
async def album_handler(messages: list[types.Message]):
    global inp
    if all(messages[i].caption is None for i in range(len(messages))):
        for i in messages:
            await handle_photo(i)
    else:
        for i in messages:
            if i.caption is not None:
                tex = i.caption
                t = str(i.caption).lower().split()
                break

        #Нахождение всех размеров
        size = []
        napis = []
        if "напис" in t:
            ns = []
            for i in range(len(t)):
                if t[i] in size_grid:
                    ns.append(t[i])
                    continue
                if t[i] == "напис":
                    size.append(ns)
                    ns = []
                    napis.append(t[i+1])

            photo = [phid.photo[-1].file_id for phid in messages]
            data.append((size, napis, tex, photo))
        else:
            photo = [phid.photo[-1].file_id for phid in messages]
            data.append([tex, photo])
        inp += 1


### База Данных [[размеры][Написы] "+Изнач текст" [ID фото]

@dp.message(Command("start"))
async def start_cmd(message: types.Message, ):
    await message.answer(f"Бот успешно работает на данный момент!")

@dp.message(Command("count"))
async def count_cmd(message: types.Message, ):
    global inp
    global outp
    global data
    await message.answer(f"С последней осечки введено <b>{inp}</b> карточек,\n"
                         f"Выведено <b>{outp}</b> карточек, \n"
                         f"В базе данных сейчас введено <b>{len(data)}</b> карточек")
    inp = 0
    outp = 0

@dp.message(Command("version"))
async def changelog(message: types.Message, ):
    await message.answer(f"V7.2 от 20.08.2025")

@dp.message(Command("delete_last_message"))
async def changelog(message: types.Message, ):
    global data
    album_builder = MediaGroupBuilder(caption="Сообщение с данными фотографиями успешно удаленно "
                                              "из базы данных, при возможности перешлите оригинал данный оригинал разработчикам")
    for ph in data[0][-1]:
        album_builder.add_photo(media=ph)

    await message.answer_media_group(media=album_builder.build())

    data.pop(0)


@dp.message(Command("clear"))
async def clear_data(message: types.Message):
    global data
    data = []
    await message.answer("База данных успешно очищена")

@dp.message(Command("print"))
async def output(message: types.Message):
    global data
    global outp

    if len(data) != 0:
        try:
            for response in data.copy():

                print(response)
                num_photo = 0
                barcode_data = None
                while barcode_data is None:
                    barcode = await bot.get_file(response[-1][num_photo])
                    barcode_bytes = await bot.download(barcode)
                    barcode_data = image_reader(barcode_bytes)
                    num_photo += 1
                    if num_photo == len(response[-1]):
                        break

                if barcode_data is not None:
                    # Удаляем из листа id фото со штрихкодом
                    response[-1].pop(num_photo-1)

                if len(response) == 2:

                    cap = " ".join(response[0])

                else:
                    cap = ""
                    # cap = response[2]
                    cap += "\n\n<code>Здравствуйте! Там если что, не пугайтесь"

                    for i in range(len(response[1])):
                        isp = [normis_size(response[1][i])]
                        for j in response[0][i]:
                            j = normis_size(j)
                            if j not in isp:
                                cap += (f", у  по биркам размер {normis_size(j)} написан, "
                                        f"но это {normis_size(response[1][i])} {malomerat(normis_size(j), normis_size(response[1][i]))}")
                                isp.append(j)

                    if cap.count(" у ") == 1:
                        cap = cap[:50] + cap[53:]

                    cap += "</code>"

                    cap = response[2] + cap



                if barcode_data is not None:
                    barcode_data = str(barcode_data)[2:-1]
                    if str(barcode_data[0]) not in "0123456789":
                        barcode_data = barcode_data[1:]
                    cap +=  f"\n\n<code>{barcode_data}</code>"

                album_builder = MediaGroupBuilder(caption=cap)
                for ph in response[-1]:
                    album_builder.add_photo(media=ph)

                await message.answer_media_group(media=album_builder.build())

                data.pop(0)
                outp += 1


        except Exception:
            print("Исполнение прервано по неизвестной причине")
            await message.answer("Исполнение прервано по неизвестной причине\n"
                                 "Попробуйте /print ещё раз; в случае если ошибка не проходит удалите первое в очереди"
                                 "сообщение с помощью /delete_last_message")
        finally: await count_cmd(message)



@dp.message(F.photo)
async def handle_photo(message: types.Message):
    try:
        file_id = message.photo[-1].file_id

        # Скачиваем файл
        file = await bot.get_file(file_id)
        image_bytes = await bot.download(file)

        # Обрабатываем изображение
        cropped_image = await asyncio.to_thread(barcode_processing, image_bytes.read())

        # Отправляем результат
        result_file = BufferedInputFile(cropped_image, filename="barcode_cropped.jpg")
        await message.answer_photo(result_file)

    except Exception as e:
        logger.error(f"Ошибка обработки изображения: {str(e)}", exc_info=True)
        await message.answer("⚠️ Произошла ошибка при обработке.")

async def main():
    logger.info("Бот запущен и готов к работе")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
