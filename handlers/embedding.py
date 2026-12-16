"""
Получение эмбеддингов изображений и поиск похожих товаров.

SQLite хранит товары постоянно.
FAISS загружает эмбеддинги из SQLite в оперативную память
для быстрого поиска по фотографии.
"""

from __future__ import annotations

import asyncio
import html
import io
import logging
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

import faiss
import numpy as np
import torch
import open_clip
from aiogram import types
from aiogram.types import FSInputFile
from PIL import Image

from handlers.telegram_io import call_with_retry

if TYPE_CHECKING:
    from handlers.database import Product, ProductRepository


logger = logging.getLogger(__name__)


MODEL_NAME = "hf-hub:HopitAI/moda-fashion-deepfashion2"
EMBEDDING_DIM = 768

DEVICE = torch.device(
    "cuda" if torch.cuda.is_available() else "cpu"
)

_model = None
_preprocess = None
_model_lock = threading.Lock()


def _load_model():
    """
    Лениво загружает модель. Блокировка защищает от двойной загрузки,
    если несколько потоков одновременно обратятся к модели в первый раз.
    """
    global _model, _preprocess

    if _model is None or _preprocess is None:
        with _model_lock:
            if _model is None or _preprocess is None:
                logger.info("Загрузка модели %s на %s", MODEL_NAME, DEVICE)
                model, _, preprocess = (
                    open_clip.create_model_and_transforms(
                        MODEL_NAME
                    )
                )

                _model = model.to(DEVICE).eval()
                _preprocess = preprocess

    return _model, _preprocess


@torch.inference_mode()
def get_embedding(
    image: Image.Image,
) -> np.ndarray:
    model, preprocess = _load_model()

    if image.mode != "RGB":
        image = image.convert("RGB")

    tensor = (
        preprocess(image)
        .unsqueeze(0)
        .to(DEVICE)
    )

    embedding = model.encode_image(
        tensor,
        normalize=True,
    )

    return (
        embedding[0]
        .cpu()
        .numpy()
        .astype(np.float32)
    )


@dataclass(slots=True)
class ProductMatch:
    """
    Результат поиска похожего товара.
    """

    product: Product
    similarity: float


def prepare_embedding(
    embedding: np.ndarray,
    expected_dimension: int = EMBEDDING_DIM,
) -> np.ndarray:
    """
    Проверяет и L2-нормализует эмбеддинг.
    """
    prepared = np.asarray(
        embedding,
        dtype=np.float32,
    ).reshape(-1)

    if prepared.shape != (expected_dimension,):
        raise ValueError(
            "Неверная размерность эмбеддинга: "
            f"ожидалась ({expected_dimension},), "
            f"получена {prepared.shape}"
        )

    if not np.all(np.isfinite(prepared)):
        raise ValueError(
            "Эмбеддинг содержит NaN или бесконечность"
        )

    norm = float(np.linalg.norm(prepared))

    if norm == 0:
        raise ValueError(
            "Получен нулевой эмбеддинг"
        )

    prepared /= norm

    return np.ascontiguousarray(
        prepared,
        dtype=np.float32,
    )


class ProductSearchIndex:
    """
    FAISS-индекс товаров, загружаемый из SQLite.

    SQLite является постоянным хранилищем.
    FAISS используется только для быстрого поиска.
    """

    def __init__(
        self,
        repository: ProductRepository,
        dimension: int = EMBEDDING_DIM,
    ) -> None:
        self.repository = repository
        self.dimension = dimension

        # Индекс и список кодов хранятся одним кортежем, который подменяется
        # целиком: поиск в одном потоке никогда не увидит индекс от одной
        # версии базы и коды от другой, даже если параллельно идёт rebuild().
        self._state: tuple[faiss.Index, list[str]] = (
            faiss.IndexFlatIP(dimension),
            [],
        )

    @property
    def index(self) -> faiss.Index:
        return self._state[0]

    @property
    def codes(self) -> list[str]:
        return self._state[1]

    def __len__(self) -> int:
        return int(self._state[0].ntotal)

    def rebuild(self) -> int:
        """
        Перестраивает FAISS-индекс из SQLite.

        Новый индекс собирается отдельно и подменяет старый одним
        присваиванием, поэтому поиск продолжает работать во время пересборки.
        """
        new_index = faiss.IndexFlatIP(self.dimension)
        new_codes: list[str] = []
        embeddings: list[np.ndarray] = []

        for product in self.repository.iter_all():
            if product.embedding is None:
                continue

            try:
                prepared = prepare_embedding(
                    embedding=product.embedding,
                    expected_dimension=self.dimension,
                )
            except ValueError:
                logger.warning(
                    "Пропущен некорректный эмбеддинг товара %s",
                    product.code,
                )
                continue

            embeddings.append(prepared)
            new_codes.append(product.code)

        if embeddings:
            new_index.add(np.stack(embeddings).astype(np.float32, copy=False))

        self._state = (new_index, new_codes)

        logger.debug(
            "FAISS-индекс построен: %d товаров",
            len(new_codes),
        )

        return len(new_codes)

    def search_by_embedding(
        self,
        embedding: np.ndarray,
        top_k: int = 1,
        minimum_similarity: float | None = None,
    ) -> list:
        """
        Ищет товары по готовому эмбеддингу.
        """
        if top_k <= 0:
            return []

        index, codes = self._state

        if index.ntotal == 0:
            return []

        prepared = prepare_embedding(
            embedding=embedding,
            expected_dimension=self.dimension,
        )

        result_count = min(
            top_k,
            int(index.ntotal),
        )

        scores, positions = index.search(
            prepared.reshape(1, -1),
            result_count,
        )

        results: list[ProductMatch] = []

        for position, score in zip(
            positions[0],
            scores[0],
        ):
            position = int(position)
            score = float(score)

            if position < 0:
                continue

            if position >= len(codes):
                continue

            if (
                minimum_similarity is not None
                and score < minimum_similarity
            ):
                continue

            code = codes[position]
            product = self.repository.get(code)

            if product is None:
                logger.warning(
                    "Товар %s есть в FAISS, "
                    "но отсутствует в SQLite",
                    code,
                )
                continue

            results.append(
                ProductMatch(
                    product=product,
                    similarity=score,
                )
            )

        return results

    def search_by_image(
        self,
        image: Image.Image,
        top_k: int = 1,
        minimum_similarity: float | None = None,
    ) -> list:
        """
        Вычисляет эмбеддинг изображения и ищет похожие товары.
        """
        embedding = get_embedding(image)

        return self.search_by_embedding(
            embedding=embedding,
            top_k=top_k,
            minimum_similarity=minimum_similarity,
        )


def image_from_bytes(image_bytes: bytes) -> Image.Image:
    """
    Открывает изображение из байтов и приводит его к RGB.
    """
    if not image_bytes:
        raise ValueError(
            "Получен пустой файл изображения"
        )

    with Image.open(
        io.BytesIO(image_bytes)
    ) as source_image:
        return source_image.convert("RGB").copy()


async def telegram_photo_to_pil(
    message: types.Message,
) -> Image.Image:
    """
    Скачивает фотографию из Telegram.
    """
    if not message.photo:
        raise ValueError(
            "Сообщение не содержит фотографии"
        )

    downloaded = await message.bot.download(
        message.photo[-1].file_id
    )

    if downloaded is None:
        raise RuntimeError(
            "Telegram не вернул фотографию"
        )

    return await asyncio.to_thread(
        image_from_bytes,
        downloaded.read(),
    )


async def search_product_by_telegram_photo(
    message: types.Message,
    search_index: ProductSearchIndex,
    minimum_similarity: float | None = None,
) -> ProductMatch | None:
    """
    Возвращает наиболее похожий товар по фотографии Telegram.
    """
    image = await telegram_photo_to_pil(
        message
    )

    results = await asyncio.to_thread(
        search_index.search_by_image,
        image,
        1,
        minimum_similarity,
    )

    if not results:
        return None

    return results[0]


async def resend_photo_with_product_code(
    message: types.Message,
    product_code: str,
) -> None:
    """
    Повторно отправляет исходную фотографию.

    Первая строка подписи содержит найденный код.
    Исходная подпись пользователя сохраняется ниже.
    """
    original_caption = (
        message.caption or ""
    ).strip()

    caption = (
        f"<code>{html.escape(product_code)}</code>"
    )

    if original_caption:
        caption += (
            "\n"
            + html.escape(original_caption)
        )

    await call_with_retry(
        lambda: message.answer_photo(
            photo=message.photo[-1].file_id,
            caption=caption,
        ),
        description="отправка фото с кодом товара",
    )


async def send_product_card(
    message: types.Message,
    match: ProductMatch,
    show_similarity: bool = True,
) -> None:
    """
    Отправляет карточку найденного товара.
    """
    product = match.product
    caption = product.card_text

    if show_similarity:
        caption += (
            "\n\n<b>Схожесть:</b> "
            f"{match.similarity:.1%}"
        )

    if (
        product.image_path is None
        or not product.image_path.is_file()
    ):
        await call_with_retry(
            lambda: message.answer(caption),
            description="отправка карточки товара",
        )
        return

    await call_with_retry(
        lambda: message.answer_photo(
            photo=FSInputFile(
                product.image_path
            ),
            caption=caption,
        ),
        description="отправка карточки товара",
    )

async def search_products_by_telegram_photo(
    message: types.Message,
    search_index: ProductSearchIndex,
    top_k: int,
    minimum_similarity: float | None = None,
) -> list:
    """
    Возвращает несколько наиболее похожих товаров
    в порядке убывания схожести.
    """
    image = await telegram_photo_to_pil(message)

    return await asyncio.to_thread(
        search_index.search_by_image,
        image,
        top_k,
        minimum_similarity,
    )

def preload_model() -> None:
    """
    Заранее загружает модель в память, чтобы первый запрос
    пользователя не ждал инициализации модели.
    """
    _load_model()
    logger.info("Модель эмбеддингов загружена и готова")