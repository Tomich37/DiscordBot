"""Локальный поиск по документации и запуск графа через MCP."""

import argparse
from pathlib import Path
import site
import sys
from tempfile import NamedTemporaryFile


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "graphify-out"
VECTOR_INDEX = OUTPUT / "docs-vectors.npz"
MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
CHUNK_SIZE = 650

# Инструменты индекса устанавливаются отдельно от зависимостей бота.
sys.path.insert(0, str(OUTPUT / "tools"))
site.addsitedir(str(OUTPUT / "tools"))


def document_chunks():
    paths = [
        ROOT / "README.md",
        ROOT / "docker-compose.yml",
        ROOT / "requirements.txt",
        *sorted((ROOT / ".github" / "workflows").glob("*.y*ml")),
    ]
    for path in paths:
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            continue
        name = path.relative_to(ROOT).as_posix()
        start = 1
        lines = []
        size = 0
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if lines and (size + len(line) > CHUNK_SIZE or line.startswith("## ")):
                yield name, start, "\n".join(lines)
                lines, size, start = [], 0, number
            lines.append(line)
            size += len(line) + 1
        if lines:
            yield name, start, "\n".join(lines)


def embedding_model(allow_download=False):
    from fastembed import TextEmbedding

    return TextEmbedding(
        model_name=MODEL,
        cache_dir=str(OUTPUT / "models"),
        local_files_only=not allow_download,
        threads=2,
    )


def build_vectors(allow_download):
    import numpy as np

    chunks = [(path, line, text.rstrip()) for path, line, text in document_chunks() if text.strip()]
    if not chunks:
        raise ValueError("Не найдены документы для индексации.")

    # При перемещении строк сохраняем вектор, если текст и путь не изменились.
    cached = {}
    if VECTOR_INDEX.exists():
        with np.load(VECTOR_INDEX, allow_pickle=False) as index:
            if index["model"].item() == MODEL:
                cached.update(zip(zip(index["paths"], index["texts"]), index["vectors"]))

    keys = [(path, text) for path, _, text in chunks]
    missing = list(dict.fromkeys(key for key in keys if key not in cached))
    if missing:
        passages = [f"{path}\n{text}" for path, text in missing]
        cached.update(zip(missing, embedding_model(allow_download).embed(passages), strict=True))

    # Публикуем индекс целиком, чтобы параллельный поиск видел готовый файл.
    OUTPUT.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=OUTPUT, suffix=".npz", delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        np.savez_compressed(
            temp_path,
            model=MODEL,
            paths=[path for path, _, _ in chunks],
            lines=[line for _, line, _ in chunks],
            texts=[text for _, _, text in chunks],
            vectors=np.stack([cached[key] for key in keys]),
        )
        temp_path.replace(VECTOR_INDEX)
    finally:
        temp_path.unlink(missing_ok=True)
    print(f"Векторный индекс: {len(chunks)} фрагментов, новых векторов: {len(missing)}.")


def search_vectors(question, limit):
    import numpy as np

    if not VECTOR_INDEX.exists():
        raise ValueError("Сначала создайте векторный индекс командой build --download.")
    with np.load(VECTOR_INDEX, allow_pickle=False) as index:
        if index["model"].item() != MODEL:
            raise ValueError("Модель изменилась. Обновите индекс командой build --download.")
        vectors = index["vectors"]
        query = next(embedding_model().embed([question]))
        scores = (vectors @ query) / (np.linalg.norm(vectors, axis=1) * np.linalg.norm(query))
        paths, lines, texts = index["paths"], index["lines"], index["texts"]
    for position in np.argsort(-scores)[:limit]:
        print(f"{paths[position]}:{lines[position]} ({scores[position]:.3f})")
        print(f"{texts[position]}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="Обновить векторный индекс")
    build.add_argument("--download", action="store_true", help="Разрешить загрузку модели")
    search = commands.add_parser("search", help="Найти фрагменты документации")
    search.add_argument("question")
    search.add_argument("--limit", type=int, default=3, choices=range(1, 21))
    commands.add_parser("serve", help="Запустить сервер Graphify для Codex")
    args = parser.parse_args()

    try:
        if args.command == "serve":
            from graphify.serve import serve

            serve(str(OUTPUT / "graph.json"))
        elif args.command == "build":
            build_vectors(args.download)
        else:
            if not args.question.strip():
                raise ValueError("Введите запрос для поиска.")
            search_vectors(args.question, args.limit)
    except (ImportError, OSError, ValueError) as exc:
        parser.exit(1, f"Ошибка индекса проекта: {exc}\n")


if __name__ == "__main__":
    main()
