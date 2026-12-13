"""Подбор гиперпараметров поиска только на dev-наборе: веса RRF и размер фрагмента.

    python tools/tune.py                       # модель эмбеддингов из LLM_EMBED_MODEL
    python tools/tune.py --embed-model baai/bge-m3

Holdout в подборе не участвует: его метрики печатаются только для справки после выбора.
Векторы берутся из кеша data/embeddings; новые фрагменты (при другом размере) вычисляются пакетами.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evaluate import EMBED_MODEL, SETS, retrieval_metrics  # noqa: E402
from model import Embedder, ModelClient  # noqa: E402
from pdd import Corpus, load_jsonl  # noqa: E402

WEIGHTS = [(1, 1, 1), (1, 1, 2), (1, 1, 3), (1, 1, 4), (0, 1, 2), (1, 0, 2), (1, 0, 3), (0, 1, 3), (0.5, 0.5, 2),
           (0, 0, 1)]
CHUNKS = [200, 300, 500, 900]


def score(corpus, tests):
    found = [[rule['id'] for rule in corpus.search(row['question'], 5)] for row in tests]
    if corpus.last_error:
        raise RuntimeError(f'Плотный поиск недоступен: {corpus.last_error!r}')
    return retrieval_metrics(tests, found)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--embed-model')
    parser.add_argument('--chunks', action='store_true', help='Перебрать размер фрагмента (нужны новые эмбеддинги).')
    args = parser.parse_args()
    client = ModelClient()
    embedder = Embedder(client, args.embed_model or client.embedding_model or EMBED_MODEL, persist_queries=True,
                        timeout=120)
    sets = {name: load_jsonl(filename) for name, filename in SETS.items()}
    embedder.prefetch(row['question'] for tests in sets.values() for row in tests)
    print('Эмбеддинги:', embedder.model)

    print('\nВеса RRF (bm25, char, dense), фрагмент 300:')
    best = None
    for weights in WEIGHTS:
        dev = score(Corpus(embedder=embedder, weights=weights), sets['dev'])
        print(f'  {weights}: dev MRR {dev["mrr"]:.3f}, Hit@1 {dev["hit@1"]:.2f}')
        if best is None or dev['mrr'] > best[1]['mrr']:
            best = (weights, dev)
    print('Лучшие на dev:', best[0])

    for size in CHUNKS if args.chunks else []:
        if size == CHUNKS[0]:
            print('\nРазмер фрагмента при выбранных весах:')
        corpus = Corpus(embedder=embedder, weights=best[0], chunk_chars=size)
        corpus.dense_scores('прогрев')  # векторы всех фрагментов одним пакетом
        dev = score(corpus, sets['dev'])
        print(f'  {size}: dev MRR {dev["mrr"]:.3f}, Hit@1 {dev["hit@1"]:.2f}')

    final = score(Corpus(embedder=embedder, weights=best[0]), sets['holdout'])
    print(f'\nСправочно holdout при выбранных весах: MRR {final["mrr"]:.3f}, Hit@1 {final["hit@1"]:.2f}')


if __name__ == '__main__':
    main()
