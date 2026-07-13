"""
Хендлер альбомов — нескольких фото, отправленных одним сообщением.

Если у альбома нет подписи, каждое фото просто отдаётся в handle_photo,
как если бы это были одиночные фото (обрезка штрихкода). Если подпись есть,
она разбирается на слова в поисках разметки размеров и складывается
в очередь карточек (storage.queue), которую дальше собирает и отправляет
команда /print (handlers/commands.py).
"""

from aiogram import Router, F, types
from aiogram_media_group import media_group_handler

from handlers.photo import handle_photo
from handlers.sizes import size_grid
from handlers.storage import queue

router = Router()


@router.message(F.media_group_id, F.content_type.in_({'photo'}))
@media_group_handler
async def album_handler(messages: list[types.Message]) -> None:
    # Альбом без подписи — просто прогоняем каждое фото через обрезку штрихкода,
    # как одиночные (вызов напрямую, а не через диспетчер)
    if all(m.caption is None for m in messages):
        for m in messages:
            await handle_photo(m)
        return

    # Берём текст подписи с первого фото в альбоме, у которого она вообще есть
    tex, t = None, None
    for m in messages:
        if m.caption is not None:
            tex = m.caption
            t = str(m.caption).lower().split()
            break

    # Формат подписи (по словам через пробел), если есть разметка размеров:
    #   [размеры с бирок вещи №1] напис [заявленный размер №1] [размеры с бирок вещи №2] напис [заявленный размер №2] ...
    # Слово "напис" — разделитель: всё, что шло перед ним и совпало со словом
    # из size_grid, — это размеры, найденные на бирках; слово сразу после него —
    # заявленный (реальный) размер вещи.
    if "напис" in t:
        size = []   # list[list[str]] — размеры с бирок, один список на вещь
        napis = []  # list[str] — заявленный размер каждой вещи
        ns = []
        for i in range(len(t)):
            if t[i] in size_grid:
                ns.append(t[i])
                continue
            if t[i] == "напис":
                size.append(ns)
                ns = []
                napis.append(t[i + 1])

        photo = [m.photo[-1].file_id for m in messages]
        queue.add((size, napis, tex, photo))
    else:
        # Подпись есть, но без разметки размеров — сохраняем как есть
        photo = [m.photo[-1].file_id for m in messages]
        queue.add([tex, photo])
