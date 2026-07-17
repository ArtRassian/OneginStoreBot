"""
Модуль для векторного поиска похожих товаров по фото.

Используется модель DINOv2 (facebook/dinov2-base) для получения эмбеддинга
изображения и FAISS для быстрого поиска ближайшего соседа среди товаров каталога.

Установка зависимостей:
    pip install faiss-cpu transformers torch pillow --break-system-packages
"""

import pickle

import faiss
import numpy as np
import torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModel

MODEL_NAME = "facebook/dinov2-base"  # эмбеддинг размерности 748 (можно попробовать 300 если будет долго)
EMBEDDING_DIM = 748

_device = "cuda" if torch.cuda.is_available() else "cpu"
_processor = AutoImageProcessor.from_pretrained(MODEL_NAME)
_model = AutoModel.from_pretrained(MODEL_NAME).to(_device).eval()


@torch.no_grad()
def get_embedding(image: Image.Image) -> np.ndarray:
    """
    Считает L2-нормализованный вектор эмбеддинга изображения.
    Синхронная и относительно тяжёлая функция — в асинхронном коде
    вызывать через asyncio.to_thread(get_embedding, image).
    """
    if image.mode != "RGB":
        image = image.convert("RGB")

    inputs = _processor(images=image, return_tensors="pt").to(_device)
    outputs = _model(**inputs)

    # CLS-токен последнего слоя — стандартное представление всего изображения в DINOv2
    embedding = outputs.last_hidden_state[:, 0, :].cpu().numpy()[0]
    embedding = embedding / np.linalg.norm(embedding)
    return embedding.astype("float32")


class ProductIndex:
    """
    FAISS-индекс: эмбеддинг -> код товара.
    Так как эмбеддинги нормализованы, inner product = косинусная схожесть (от -1 до 1,
    на практике для похожих вещей обычно 0.6-0.95+).
    """

    def __init__(self, dim: int = EMBEDDING_DIM):
        self.index = faiss.IndexFlatIP(dim)
        self.codes: list[str] = []  # параллельный список кодов товаров, i-й код = i-й вектор в индексе
        self.sizes: list[dict[str, int]] = []
        #TODO: Добавить дополнительную информацию с тегами

    def add(self, embedding: np.ndarray, code: str, sizes: dict[str, int]) -> None:
        self.index.add(embedding.reshape(1, -1))
        self.codes.append(code)
        self.sizes.append(sizes)

    def search(self, embedding: np.ndarray, top_k: int = 3) -> list[tuple[str, float]]:
        """Возвращает [(код_товара, оценка_схожести), ...] отсортированные по убыванию схожести."""
        if self.index.ntotal == 0:
            return []
        scores, idxs = self.index.search(embedding.reshape(1, -1), min(top_k, self.index.ntotal))
        return [(self.codes[i], float(s)) for i, s in zip(idxs[0], scores[0]) if i != -1]

    def save(self, path: str) -> None:
        faiss.write_index(self.index, path + ".faiss")
        with open(path + ".codes.pkl", "wb") as f:
            pickle.dump(self.codes, f)

    @classmethod
    def load(cls, path: str, dim: int = EMBEDDING_DIM) -> "ProductIndex":
        obj = cls(dim)
        obj.index = faiss.read_index(path + ".faiss")
        with open(path + ".codes.pkl", "rb") as f:
            obj.codes = pickle.load(f)
        return obj
