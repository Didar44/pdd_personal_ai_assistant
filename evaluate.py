"""Оценка поиска и агента.

    python evaluate.py                      # абляция поиска на dev и holdout (без LLM, кроме эмбеддингов из кеша)
    python evaluate.py --agent 10           # + агент целиком на 10 новых вопросах holdout (с кешем ответов)
    python evaluate.py --judge 10           # + LLM-судья: модель без RAG против агента с RAG

Ответы модели кешируются в evaluation-runs/llm-cache.jsonl: при лимите бесплатных запросов прогон
можно продолжать по частям, уже полученные ответы повторно не запрашиваются.
"""
import argparse
import hashlib
import json
import math
import re
import statistics
import time
from collections import Counter
from datetime import datetime, timezone

from agent import CITATION, StudyAgent
from model import Embedder, ModelClient, ModelUnavailable
from pdd import ROOT, Corpus, load_jsonl

RUNS = ROOT / 'evaluation-runs'
CACHE = RUNS / 'llm-cache.jsonl'
# signs — вопросы о знаках и разметке (Приложения 1–2), составлены после их добавления в корпус.
SETS = {'dev': 'rag_test.jsonl', 'holdout': 'rag_holdout.jsonl', 'signs': 'rag_signs.jsonl'}
EMBED_MODEL = 'nvidia/nemotron-3.5-embed-1b:free'


class BaselineBM25:
    """Исходная версия поиска (до улучшений): префикс 5 букв для слов длиннее 6, без разбиения пунктов."""
    STOP_WORDS = set('или при это как где что кто для его она они когда если этот какой какие только нужно '
                     'должен можно надо пдд'.split())

    def __init__(self):
        self.rules = load_jsonl('pdd_rules.jsonl')
        self.index, self.frequency = [], Counter()
        for rule in self.rules:
            words = self.terms(f"{rule['chapter']} {rule['text']}")
            counts = Counter(words)
            self.index.append((rule, len(words), counts))
            self.frequency.update(counts.keys())
        self.average_length = sum(length for _, length, _ in self.index) / len(self.index)

    def terms(self, text):
        words = re.findall(r'[а-яa-z0-9]+', text.lower().replace('ё', 'е'))
        return [word[:5] if len(word) > 6 else word for word in words
                if (len(word) > 2 or word.isdecimal()) and word not in self.STOP_WORDS]

    def search(self, question, limit=5):
        words = sorted(set(self.terms(question)))
        ranked = []
        for rule, length, counts in self.index:
            score = 0.0
            normalization = 1.2 * (0.25 + 0.75 * length / self.average_length)
            for word in words:
                if counts[word]:
                    frequency = self.frequency[word]
                    idf = math.log1p((len(self.index) - frequency + 0.5) / (frequency + 0.5))
                    score += idf * counts[word] * 2.2 / (counts[word] + normalization)
            if score > 0:
                ranked.append((score, rule))
        ranked.sort(key=lambda match: match[0], reverse=True)
        return [rule for _, rule in ranked[:limit]]


def retrieval_metrics(tests, retrieved):
    metrics = {}
    for k in (1, 3, 5):
        hits = sum(bool(set(row['rule_ids']).intersection(found[:k])) for row, found in zip(tests, retrieved, strict=True))
        metrics[f'hit@{k}'] = round(hits / len(tests), 3)
    reciprocal = []
    for row, found in zip(tests, retrieved, strict=True):
        rank = next((index for index, key in enumerate(found) if key in row['rule_ids']), None)
        reciprocal.append(0 if rank is None else 1 / (rank + 1))
    metrics['mrr'] = round(sum(reciprocal) / len(tests), 3)
    return metrics


def check_tests(corpus, tests, name):
    if len({row['id'] for row in tests}) != len(tests) or any(
            not row['question'] or not row['reference_answer'] or not row['rule_ids']
            or any(key not in corpus.by_id for key in row['rule_ids']) for row in tests):
        raise ValueError(f'Проверьте вопросы набора {name} и ссылки на корпус.')


def retrieval_systems(embedder):
    # Строки 1–7 — поиск по основному тексту Правил (как до добавления приложений), строка 8 — с Приложениями 1–2.
    base = dict(appendices=False)
    systems = [
        ('0. Исходный BM25 (до улучшений)', lambda: BaselineBM25()),
        ('1. BM25 + лемматизация', lambda: Corpus(chunking=False, expansion=False, method='bm25', **base)),
        ('2. + разбиение пунктов на подпункты', lambda: Corpus(expansion=False, method='bm25', **base)),
        ('3. + тезаурус разговорных слов', lambda: Corpus(method='bm25', **base)),
        ('4. Символьные n-граммы (TF-IDF)', lambda: Corpus(method='char', **base)),
        ('5. Гибрид BM25 + n-граммы (RRF)', lambda: Corpus(method='hybrid', **base)),
        ('5+. Гибрид лексический + знаки и разметка', lambda: Corpus(method='hybrid')),
    ]
    if embedder:
        systems += [
            (f'6. Плотный поиск {embedder.model}', lambda: Corpus(method='dense', embedder=embedder, **base)),
            ('6a. Плотный поиск без разбиения', lambda: Corpus(method='dense', chunking=False, embedder=embedder, **base)),
            ('7. Гибрид BM25 + n-граммы + эмбеддинги', lambda: Corpus(method='hybrid', embedder=embedder, **base)),
            ('8. Итог: + знаки и разметка (Приложения 1–2)', lambda: Corpus(method='hybrid', embedder=embedder)),
        ]
    return systems


def evaluate_retrieval(embedder):
    corpus = Corpus()
    sets = {name: load_jsonl(filename) for name, filename in SETS.items()}
    for name, tests in sets.items():
        check_tests(corpus, tests, name)
    results, details = {}, {}
    if embedder:
        try:
            embedder.prefetch(row['question'] for tests in sets.values() for row in tests)
        except OSError as error:
            # Векторы уже кешированных вопросов останутся, недостающие отметятся пропуском в таблице.
            embedder.prefetch(row['question'] for name in ('dev', 'holdout') for row in sets[name])
            print('  эмбеддинги вопросов о знаках недоступны:', repr(error))
    for system_name, build in retrieval_systems(embedder):
        system = build()
        results[system_name] = {}
        for set_name, tests in sets.items():
            found = [[rule['id'] for rule in system.search(row['question'], 5)] for row in tests]
            if getattr(system, 'last_error', None):
                if system_name.startswith('8.') or set_name == 'signs':
                    # Новые векторы (приложения, вопросы о знаках) — это запросы к API; при суточном лимите
                    # ячейка остаётся пустой и заполнится при следующем прогоне.
                    print(f'  {system_name} / {set_name}: пропущено, плотный поиск недоступен: {system.last_error!r}')
                    results[system_name][set_name] = None
                    continue
                # Иначе гибрид тихо считался бы лексическим поиском и давал бы ложные цифры.
                raise RuntimeError(f'{system_name}: плотный поиск недоступен: {system.last_error!r}')
            results[system_name][set_name] = retrieval_metrics(tests, found)
            details.setdefault(set_name, {})[system_name] = found
        if all(value is None for value in results[system_name].values()):
            del results[system_name]
    return results, details, sets


# --- Ответы модели с кешем ----------------------------------------------------------------------
def cache_load():
    if not CACHE.is_file():
        return {}
    return {item['key']: item['value'] for item in map(json.loads, CACHE.read_text(encoding='utf-8').splitlines())}


def cache_put(cache, key, value):
    cache[key] = value
    RUNS.mkdir(exist_ok=True)
    with CACHE.open('a', encoding='utf-8', newline='\n') as file:
        file.write(json.dumps({'key': key, 'value': value}, ensure_ascii=False) + '\n')


def cache_key(*parts):
    return hashlib.sha1('\n'.join(parts).encode('utf-8')).hexdigest()


def limited(notice):
    return bool(notice) and ('лимит' in notice or '429' in notice)


def run_agent(agent, model, tests, limit, cache, waits=3, version='agent-v4'):
    rows, new_calls = [], 0
    for row in tests:
        key = cache_key(version, model.chat_model, row['question'])
        for attempt in range(waits + 1):
            if key in cache or new_calls >= limit:
                break
            calls = []
            original = model.agent_message

            def counted(*args, **kwargs):
                calls.append(1)
                return original(*args, **kwargs)

            model.agent_message = counted
            started = time.perf_counter()
            try:
                result = agent.run(row['question'], [], {})
            finally:
                model.agent_message = original
            if limited(result.get('notice')):
                # Ответ при лимите провайдера — локальный, его нельзя кешировать как ответ модели.
                print(f"  лимит на {row['id']}, жду минуту ({attempt + 1}/{waits})")
                if attempt < waits:
                    time.sleep(65)
                continue
            new_calls += 1
            if result.get('notice'):
                print('  уведомление:', result['notice'])
            cache_put(cache, key, {'text': result['text'], 'mode': result['mode'], 'notice': result.get('notice'),
                                   'sources': [rule['id'] for rule in result['sources']],
                                   'tools': result['tools'], 'model_calls': len(calls),
                                   'seconds': round(time.perf_counter() - started, 1)})
        if key not in cache:
            if new_calls >= limit:
                continue
            break
        rows.append({**row, 'agent': cache[key]})
    return rows


def agent_metrics(rows):
    if not rows:
        return {}
    llm = [row for row in rows if row['agent']['mode'] == 'llm']
    cited = [row for row in llm if row['agent']['sources']]
    precision = [len(set(row['agent']['sources']) & set(row['rule_ids'])) / len(row['agent']['sources']) for row in cited]
    return {
        'questions': len(rows),
        'llm_answer_rate': round(len(llm) / len(rows), 3),
        'fallback_rate': round(1 - len(llm) / len(rows), 3),
        'citation_hit_rate': round(sum(bool(set(r['agent']['sources']) & set(r['rule_ids'])) for r in cited) / len(cited), 3)
        if cited else None,
        'citation_precision': round(sum(precision) / len(precision), 3) if precision else None,
        'source_hit_rate_all': round(sum(bool(set(r['agent']['sources']) & set(r['rule_ids'])) for r in rows) / len(rows), 3),
        'median_seconds': statistics.median(row['agent']['seconds'] for row in rows),
        'mean_model_calls': round(statistics.mean(row['agent']['model_calls'] for row in rows), 2),
    }


JUDGE_PROMPT = ('Ты проверяешь ответы на вопросы по ПДД Казахстана. Сравни ответ с эталоном. '
                'Верни JSON {"score": 2|1|0, "reason": "..."}: 2 — ответ верен по сути и не противоречит эталону, '
                '1 — частично верен или неполон, 0 — неверен, противоречит эталону или уходит от ответа.')


def judge(model, cache, row, answer, label):
    key = cache_key('judge-v1', model.chat_model, label, row['question'], answer)
    if key not in cache:
        message = model.agent_message([{'role': 'system', 'content': JUDGE_PROMPT}, {'role': 'user', 'content': (
            f"Вопрос: {row['question']}\nЭталон: {row['reference_answer']}\nОтвет: {answer}")}], [])
        match = re.search(r'\{.*\}', message.get('content') or '', re.S)
        verdict = json.loads(match[0]) if match else {'score': None, 'reason': 'Судья вернул не JSON.'}
        cache_put(cache, key, verdict)
    return cache[key]


def run_judge(model, rows, limit, cache, waits=10):
    judged, calls, index = [], 0, 0
    while index < len(rows):
        row = rows[index]
        key = cache_key('llm-only-v1', model.chat_model, row['question'])
        try:
            if key not in cache:
                if calls >= limit:
                    break
                calls += 1
                cache_put(cache, key, model.answer(row['question']))
            verdicts = {}
            for label, answer in (('llm_only', cache[key]), ('agent_rag', row['agent']['text'])):
                if cache_key('judge-v1', model.chat_model, label, row['question'], answer) not in cache:
                    if calls >= limit:
                        raise StopIteration
                    calls += 1
                verdicts[label] = judge(model, cache, row, answer, label)
        except StopIteration:
            break
        except ModelUnavailable as error:
            if limited(str(error)) and waits > 0:
                # Повторяем тот же вопрос после минутного окна лимита.
                print('  лимит судьи, жду минуту')
                waits -= 1
                time.sleep(65)
                continue
            print('  модель недоступна:', error)
            break
        judged.append({'id': row['id'], 'question': row['question'], 'llm_only': cache[key], 'verdicts': verdicts})
        index += 1
    summary = {}
    gold = {row['id']: {key.removeprefix('pdd-ru-') for key in row['rule_ids']} for row in rows}
    agent_sources = {row['id']: {key.removeprefix('pdd-ru-') for key in row['agent']['sources']} for row in rows}
    for item in judged:
        # Номера пунктов, на которые ссылается ответ без RAG: «п. 10.2», «пункт 73».
        cited = set(re.findall(r'(?:\bп\.|\bпункт\w*)\s*(\d+(?:[.-]\d+)*)', item['llm_only'], re.I))
        item['llm_only_cited'] = sorted(cited)
        item['llm_only_citation_correct'] = bool(cited & gold[item['id']])
        item['agent_citation_correct'] = bool(agent_sources[item['id']] & gold[item['id']])
    for label in ('llm_only', 'agent_rag'):
        scores = [item['verdicts'][label]['score'] for item in judged if isinstance(item['verdicts'][label].get('score'), int)]
        summary[label] = {'n': len(scores), 'mean_score_0_2': round(statistics.mean(scores), 3) if scores else None,
                          'fully_correct': round(sum(score == 2 for score in scores) / len(scores), 3) if scores else None}
        field = 'llm_only_citation_correct' if label == 'llm_only' else 'agent_citation_correct'
        summary[label]['citation_correct'] = round(sum(item[field] for item in judged) / len(judged), 3) if judged else None
    return judged, summary


def print_table(results):
    print(f"{'Система':48}" + ''.join(f"{name + ' Hit@1/3/5':>20} {'MRR':>6}" for name in SETS))
    for name, sets in results.items():
        cells = ''.join((f"{sets[s]['hit@1']:.2f}/{sets[s]['hit@3']:.2f}/{sets[s]['hit@5']:.2f}".rjust(20) +
                         f" {sets[s]['mrr']:>6.3f}") if sets.get(s) else f"{'—':>20} {'—':>6}" for s in SETS)
        print(f'{name:48}{cells}')


def main():
    parser = argparse.ArgumentParser(description='Оценить поиск и агента по тестовым вопросам ПДД.')
    parser.add_argument('--no-embeddings', action='store_true', help='Не использовать плотный поиск.')
    parser.add_argument('--embed-model', help='Модель эмбеддингов (по умолчанию LLM_EMBED_MODEL).')
    parser.add_argument('--agent', type=int, default=0, help='Сколько новых вопросов holdout отправить агенту.')
    parser.add_argument('--judge', type=int, default=0, help='Сколько новых вызовов модели потратить на судью.')
    parser.add_argument('--agent-version', default='agent-v4',
                        help='Версия ответов агента в кеше: agent-v3 — до добавления знаков, agent-v4 — с ними.')
    args = parser.parse_args()

    model = ModelClient()
    embedder = None
    if not args.no_embeddings and (model.embed_key or model.local_provider):
        embedder = Embedder(model, args.embed_model or model.embedding_model or EMBED_MODEL, persist_queries=True,
                            timeout=120)
    results, details, sets = evaluate_retrieval(embedder)
    print_table(results)
    report = {'created': datetime.now(timezone.utc).isoformat(), 'embedding_model': embedder.model if embedder else None,
              'retrieval': results, 'retrieval_details': details}

    cache = cache_load()
    holdout = sets['holdout']
    if model.chat_model:
        agent = StudyAgent(Corpus(embedder=embedder), load_jsonl('practice_questions.jsonl'), model)
        rows = run_agent(agent, model, holdout, args.agent, cache, version=args.agent_version)
        report['chat_model'] = model.chat_model
        report['agent_version'] = args.agent_version
        report['agent'] = {'metrics': agent_metrics(rows), 'rows': rows}
        if rows:
            print('\nАгент:', json.dumps(report['agent']['metrics'], ensure_ascii=False))
        sign_rows = run_agent(agent, model, sets['signs'], args.agent, cache, version=args.agent_version)
        report['agent_signs'] = {'metrics': agent_metrics(sign_rows), 'rows': sign_rows}
        if sign_rows:
            print('Агент, знаки и разметка:', json.dumps(report['agent_signs']['metrics'], ensure_ascii=False))
        if rows:
            judged, summary = run_judge(model, rows, args.judge, cache)
            report['judge'] = {'summary': summary, 'rows': judged}
            if judged:
                print('Судья:', json.dumps(summary, ensure_ascii=False))

    RUNS.mkdir(exist_ok=True)
    output = RUNS / f"report-{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H-%M-%S')}.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (RUNS / 'latest.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'Отчёт: {output.relative_to(ROOT)}')


if __name__ == '__main__':
    main()
