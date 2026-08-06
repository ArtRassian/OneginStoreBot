"""
Модуль для векторного поиска похожих товаров по фотографии.

Используется модель DINOv2 (facebook/dinov2-base) для получения
эмбеддингов изображений и FAISS для поиска похожих товаров.

Структура ProductIndex:

    index.codes[position]
        Код товара, например #C03.

    index.sizes[position]
        Остатки этого товара по размерам, например:

        {
            "S": 3,
            "M": 1,
            "L": 0,
        }

    index.index
        FAISS-индекс, в котором вектор с той же позицией относится
        к index.codes[position] и index.sizes[position].

Установка зависимостей:

    pip install faiss-cpu transformers torch pillow --break-system-packages
"""

from __future__ import annotations

import pickle
from pathlib import Path
from typing import Any

import faiss
import numpy as np
import torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModel


MODEL_NAME = "facebook/dinov2-base"
EMBEDDING_DIM = 768

DEVICE = torch.device(
    "cuda" if torch.cuda.is_available() else "cpu"
)

# Модель и процессор загружаются только при первом вызове get_embedding().
# Благодаря этому импорт handlers.embedding сам по себе не запускает
# тяжёлую загрузку DINOv2.
_processor: Any | None = None
_model: Any | None = None


def normalize_product_code(value: object) -> str:
    """
    Нормализует код товара.

    Примеры:
        "#C03"   -> "#C03"
        " #c03 " -> "#C03"
        "C03"    -> "#C03"

    Пустое значение превращается в пустую строку.

    Функция продублирована здесь намеренно, чтобы ProductIndex можно было
    использовать независимо от excel_reader.py и не создавать циклический
    импорт между handlers.embedding и handlers.excel_reader.
    """
    if value is None:
        return ""

    code = str(value).strip().upper()

    if not code:
        return ""

    if not code.startswith("#"):
        code = f"#{code}"

    return code


def _load_model() -> tuple[Any, Any]:
    """
    Загружает процессор и модель DINOv2 при первом обращении.

    При последующих вызовах возвращает уже загруженные объекты.
    """
    global _processor, _model

    if _processor is None:
        _processor = AutoImageProcessor.from_pretrained(
            MODEL_NAME
        )

    if _model is None:
        _model = AutoModel.from_pretrained(MODEL_NAME)
        _model = _model.to(DEVICE)
        _model.eval()

    return _processor, _model


@torch.inference_mode()
def get_embedding(image: Image.Image) -> np.ndarray:
    """
    Вычисляет L2-нормализованный эмбеддинг изображения.

    Возвращает:
        np.ndarray формы (768,) с типом float32.

    В асинхронном обработчике эту функцию следует вызывать через:

        embedding = await asyncio.to_thread(
            get_embedding,
            image,
        )
    """
    if not isinstance(image, Image.Image):
        raise TypeError(
            "get_embedding() ожидает объект PIL.Image.Image"
        )

    processor, model = _load_model()

    if image.mode != "RGB":
        image = image.convert("RGB")

    inputs = processor(
        images=image,
        return_tensors="pt",
    )

    # Не полагаемся на BatchFeature.to(), а переносим каждый tensor
    # отдельно — это устойчивее между версиями transformers.
    inputs = {
        name: tensor.to(DEVICE)
        for name, tensor in inputs.items()
    }

    outputs = model(**inputs)

    # CLS-токен последнего слоя используется как представление
    # изображения целиком.
    embedding = (
        outputs
        .last_hidden_state[:, 0, :]
        .detach()
        .cpu()
        .numpy()[0]
    )

    norm = float(np.linalg.norm(embedding))

    if not np.isfinite(norm) or norm == 0:
        raise ValueError(
            "DINOv2 вернула некорректный или нулевой эмбеддинг"
        )

    embedding = embedding / norm

    return np.asarray(
        embedding,
        dtype=np.float32,
    )


def _prepare_embedding(
    embedding: np.ndarray,
    expected_dimension: int,
) -> np.ndarray:
    """
    Проверяет и подготавливает эмбеддинг для FAISS.

    Результат всегда имеет:
        - форму (expected_dimension,);
        - тип float32;
        - L2-норму 1.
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
            "Эмбеддинг содержит NaN или бесконечные значения"
        )

    norm = float(np.linalg.norm(prepared))

    if norm == 0:
        raise ValueError(
            "Нельзя добавить или найти нулевой эмбеддинг"
        )

    # Нормализация нужна для того, чтобы inner product в IndexFlatIP
    # соответствовал косинусной близости.
    prepared = prepared / norm

    return np.ascontiguousarray(
        prepared,
        dtype=np.float32,
    )


def _normalize_sizes(
    sizes: dict[str, int] | None,
) -> dict[str, int]:
    """
    Нормализует словарь остатков.

    Некорректные значения пропускаются, отрицательные количества
    превращаются в 0.
    """
    if not sizes:
        return {}

    result: dict[str, int] = {}

    for raw_size, raw_quantity in sizes.items():
        size = str(raw_size).strip()

        if not size:
            continue

        try:
            quantity = int(raw_quantity)
        except (TypeError, ValueError):
            continue

        result[size] = max(quantity, 0)

    return result


class ProductIndex:
    """
    FAISS-индекс товаров.

    Для каждого вектора с позицией i существуют параллельные значения:

        self.codes[i]
        self.sizes[i]

    Эмбеддинги нормализуются, поэтому IndexFlatIP возвращает
    косинусную близость.
    """

    def __init__(self, dim: int = EMBEDDING_DIM):
        if dim <= 0:
            raise ValueError(
                "Размерность индекса должна быть положительной"
            )

        self.index = faiss.IndexFlatIP(dim)
        self.codes: list[str] = []
        self.sizes: list[dict[str, int]] = []

    @property
    def dimension(self) -> int:
        """
        Размерность эмбеддингов в FAISS-индексе.
        """
        return int(self.index.d)

    def __len__(self) -> int:
        """
        Количество векторов товаров в индексе.
        """
        return int(self.index.ntotal)

    def __bool__(self) -> bool:
        """
        True, если индекс содержит хотя бы один товар.
        """
        return self.index.ntotal > 0

    def _validate_structure(self) -> None:
        """
        Проверяет, что FAISS-индекс, коды и остатки согласованы.
        """
        vector_count = int(self.index.ntotal)
        code_count = len(self.codes)
        sizes_count = len(self.sizes)

        if vector_count != code_count:
            raise ValueError(
                "Повреждена структура ProductIndex: "
                f"в FAISS находится {vector_count} векторов, "
                f"а кодов — {code_count}"
            )

        if code_count != sizes_count:
            raise ValueError(
                "Повреждена структура ProductIndex: "
                f"кодов — {code_count}, "
                f"словарей остатков — {sizes_count}"
            )

    def add(
        self,
        embedding: np.ndarray,
        code: str,
        sizes: dict[str, int] | None = None,
    ) -> None:
        """
        Добавляет один вектор товара в индекс.

        Один и тот же код разрешено добавлять несколько раз — например,
        если у товара несколько фотографий. Каждый вектор будет храниться
        отдельно, но код у векторов может совпадать.
        """
        normalized_code = normalize_product_code(code)

        if not normalized_code:
            raise ValueError(
                "Нельзя добавить товар с пустым кодом"
            )

        prepared_embedding = _prepare_embedding(
            embedding=embedding,
            expected_dimension=self.dimension,
        )

        normalized_sizes = _normalize_sizes(sizes)

        self.index.add(
            prepared_embedding.reshape(1, -1)
        )
        self.codes.append(normalized_code)
        self.sizes.append(normalized_sizes)

        self._validate_structure()

    def get_list_by_photo(
        self,
        embedding: np.ndarray,
        top_k: int = 3,
    ) -> list[tuple[str, float]]:
        """
        Возвращает список похожих товаров:

            [
                ("#C03", 0.91),
                ("#C04", 0.86),
                ("#A12", 0.72),
            ]

        Результат отсортирован FAISS по убыванию близости.

        Если один товар имеет несколько фотографий, одинаковый код может
        встретиться несколько раз. Чтобы получить только уникальные коды,
        используйте get_unique_list_by_photo().
        """
        if top_k <= 0 or self.index.ntotal == 0:
            return []

        self._validate_structure()

        prepared_embedding = _prepare_embedding(
            embedding=embedding,
            expected_dimension=self.dimension,
        )

        result_count = min(
            int(top_k),
            int(self.index.ntotal),
        )

        scores, positions = self.index.search(
            prepared_embedding.reshape(1, -1),
            result_count,
        )

        result: list[tuple[str, float]] = []

        for position, score in zip(
            positions[0],
            scores[0],
        ):
            if position == -1:
                continue

            result.append(
                (
                    self.codes[int(position)],
                    float(score),
                )
            )

        return result

    def get_unique_list_by_photo(
        self,
        embedding: np.ndarray,
        top_k: int = 3,
    ) -> list[tuple[str, float]]:
        """
        Возвращает похожие товары без повторяющихся кодов.

        Если один код имеет несколько фотографий, для этого кода
        сохраняется максимальная найденная оценка близости.
        """
        if top_k <= 0 or self.index.ntotal == 0:
            return []

        self._validate_structure()

        prepared_embedding = _prepare_embedding(
            embedding=embedding,
            expected_dimension=self.dimension,
        )

        # Для получения top_k уникальных кодов ищем по всем векторам,
        # так как первые несколько результатов могут относиться
        # к разным фотографиям одного товара.
        scores, positions = self.index.search(
            prepared_embedding.reshape(1, -1),
            int(self.index.ntotal),
        )

        best_scores_by_code: dict[str, float] = {}

        for position, score in zip(
            positions[0],
            scores[0],
        ):
            if position == -1:
                continue

            code = self.codes[int(position)]
            numeric_score = float(score)

            previous_score = best_scores_by_code.get(code)

            if (
                previous_score is None
                or numeric_score > previous_score
            ):
                best_scores_by_code[code] = numeric_score

        sorted_results = sorted(
            best_scores_by_code.items(),
            key=lambda item: item[1],
            reverse=True,
        )

        return sorted_results[:top_k]

    def find_positions_by_code(
        self,
        code: str,
    ) -> list:
        """
        Возвращает все позиции указанного кода.

        Несколько позиций возможны, если в FAISS добавлено несколько
        фотографий одного товара.
        """
        normalized_code = normalize_product_code(code)

        if not normalized_code:
            return []

        return [
            position
            for position, stored_code in enumerate(self.codes)
            if normalize_product_code(stored_code) == normalized_code
        ]

    def contains_code(self, code: str) -> bool:
        """
        Проверяет наличие кода в индексе.
        """
        return bool(self.find_positions_by_code(code))

    def get_sizes_by_code(
        self,
        code: str,
        only_available: bool = True,
    ) -> dict[str, int] | None:
        """
        Возвращает остатки товара по коду.

        Если один код добавлен несколько раз, остатки одинаковых размеров
        не суммируются между фотографиями. Для каждого размера берётся
        максимальное значение среди позиций этого кода.

        Это предотвращает удвоение остатков, когда один товар представлен
        несколькими фотографиями.

        Возвращает:
            dict — товар найден;
            {}   — товар найден, но остатков нет;
            None — код не найден.
        """
        positions = self.find_positions_by_code(code)

        if not positions:
            return None

        merged_sizes: dict[str, int] = {}

        for position in positions:
            if position >= len(self.sizes):
                continue

            current_sizes = self.sizes[position] or {}

            for raw_size, raw_quantity in current_sizes.items():
                size = str(raw_size).strip()

                if not size:
                    continue

                try:
                    quantity = int(raw_quantity)
                except (TypeError, ValueError):
                    continue

                quantity = max(quantity, 0)

                if only_available and quantity <= 0:
                    continue

                # Один и тот же остаток может быть записан у нескольких
                # фотографий товара. Поэтому используем максимальное
                # значение, а не сумму.
                merged_sizes[size] = max(
                    merged_sizes.get(size, 0),
                    quantity,
                )

        return merged_sizes

    def count_available_sizes_by_code(
        self,
        code: str,
    ) -> int | None:
        """
        Возвращает количество различных размеров в наличии.

        Например:

            {
                "S": 3,
                "M": 0,
                "L": 2,
            }

        Результат:
            2

        Возвращает None, если код не найден.
        """
        sizes = self.get_sizes_by_code(
            code=code,
            only_available=True,
        )

        if sizes is None:
            return None

        return len(sizes)

    def set_sizes_by_code(
        self,
        code: str,
        sizes: dict[str, int],
    ) -> int:
        """
        Обновляет остатки у всех векторов указанного кода.

        Если у товара несколько фотографий, остатки обновятся у каждой
        соответствующей позиции.

        Возвращает количество обновлённых позиций.
        """
        positions = self.find_positions_by_code(code)

        if not positions:
            return 0

        normalized_sizes = _normalize_sizes(sizes)

        for position in positions:
            self.sizes[position] = dict(normalized_sizes)

        return len(positions)

    def iter_unique_products(
        self,
        only_available: bool = False,
    ):
        """
        Перебирает все уникальные коды товаров.

        Возвращает пары:

            (код, остатки)

        Пример:

            for code, sizes in index.iter_unique_products():
                print(code, sizes)
        """
        seen_codes: set[str] = set()

        for stored_code in self.codes:
            code = normalize_product_code(stored_code)

            if not code or code in seen_codes:
                continue

            seen_codes.add(code)

            sizes = self.get_sizes_by_code(
                code=code,
                only_available=True,
            )

            if sizes is None:
                sizes = {}

            if only_available and not sizes:
                continue

            yield code, sizes

    def save(
        self,
        path: str | Path,
    ) -> None:
        """
        Сохраняет индекс в два файла:

            <path>.faiss
            <path>.codes.pkl

        Например:

            index.save("data/products_index")

        создаст:

            data/products_index.faiss
            data/products_index.codes.pkl
        """
        self._validate_structure()

        path = Path(path)
        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        faiss_path = str(path) + ".faiss"
        metadata_path = str(path) + ".codes.pkl"

        faiss.write_index(
            self.index,
            faiss_path,
        )

        metadata = {
            "version": 2,
            "dimension": self.dimension,
            "codes": self.codes,
            "sizes": self.sizes,
            "model_name": MODEL_NAME,
        }

        with open(metadata_path, "wb") as file:
            pickle.dump(
                metadata,
                file,
                protocol=pickle.HIGHEST_PROTOCOL,
            )

    @classmethod
    def load(
        cls,
        path: str | Path,
        dim: int = EMBEDDING_DIM,
    ) -> "ProductIndex":
        """
        Загружает ранее сохранённый индекс.

        Поддерживает старые файлы, в которых отсутствует поле sizes.
        В этом случае для каждого кода создаётся пустой словарь остатков.
        """
        path = Path(path)

        faiss_path = Path(str(path) + ".faiss")
        metadata_path = Path(
            str(path) + ".codes.pkl"
        )

        if not faiss_path.exists():
            raise FileNotFoundError(
                f"FAISS-индекс не найден: {faiss_path}"
            )

        if not metadata_path.exists():
            raise FileNotFoundError(
                f"Файл кодов не найден: {metadata_path}"
            )

        faiss_index = faiss.read_index(
            str(faiss_path)
        )

        with open(metadata_path, "rb") as file:
            metadata = pickle.load(file)

        if not isinstance(metadata, dict):
            raise ValueError(
                "Файл метаданных индекса имеет неверный формат"
            )

        actual_dimension = int(faiss_index.d)

        # Параметр dim оставлен для совместимости со старым кодом.
        # Размерность фактически определяется из загруженного FAISS.
        if dim != actual_dimension:
            dim = actual_dimension

        obj = cls(dim)
        obj.index = faiss_index

        raw_codes = metadata.get("codes", [])

        if not isinstance(raw_codes, list):
            raise ValueError(
                "Поле codes в файле индекса должно быть списком"
            )

        obj.codes = [
            normalize_product_code(code)
            for code in raw_codes
        ]

        raw_sizes = metadata.get("sizes")

        if not isinstance(raw_sizes, list):
            # Поддержка старого формата без sizes.
            obj.sizes = [
                {}
                for _ in obj.codes
            ]
        else:
            obj.sizes = []

            for item in raw_sizes:
                if isinstance(item, dict):
                    obj.sizes.append(
                        _normalize_sizes(item)
                    )
                else:
                    obj.sizes.append({})

        # Старый или повреждённый файл может содержать другое
        # количество словарей остатков.
        if len(obj.sizes) < len(obj.codes):
            obj.sizes.extend(
                {}
                for _ in range(
                    len(obj.codes) - len(obj.sizes)
                )
            )
        elif len(obj.sizes) > len(obj.codes):
            obj.sizes = obj.sizes[
                :len(obj.codes)
            ]

        obj._validate_structure()

        return obj

    @classmethod
    def load_or_create(
        cls,
        path: str | Path,
        dim: int = EMBEDDING_DIM,
    ) -> "ProductIndex":
        """
        Загружает индекс, если оба его файла существуют.

        Если индекс ещё не создан, возвращает новый пустой ProductIndex.
        """
        path = Path(path)

        faiss_path = Path(str(path) + ".faiss")
        metadata_path = Path(
            str(path) + ".codes.pkl"
        )

        if faiss_path.exists() and metadata_path.exists():
            return cls.load(
                path=path,
                dim=dim,
            )

        return cls(dim=dim)