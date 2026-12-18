"""Лист для ручной проверки ответов (трек E): три системы на замороженном наборе data/rag_fresh.jsonl.

Системы: LLM без поиска (baseline), BM25 + LLM, гибрид с эмбеддингами + LLM (как в приложении).
Лист «слепой»: в evaluation-runs/manual_check.csv системы названы A/B/C в случайном для каждого вопроса порядке,
ключ — в evaluation-runs/manual_check_key.json. Оценка в колонке score: 2 — верно и полно, 1 — частично верно или
без важного условия, 0 — неверно или не по вопросу. После проверки: python make_manual_sheet.py --score

Запуск:
  python make_manual_sheet.py            # модель и ключи из .env
  python make_manual_sheet.py --local    # Ollama qwen7b-8k + bge-m3, без облака
"""
import argparse
import csv
import json
import os
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SHEET, KEY = ROOT / 'evaluation-runs' / 'manual_check.csv', ROOT / 'evaluation-runs' / 'manual_check_key.json'
CACHE = ROOT / 'evaluation-runs' / 'manual-answers.jsonl'
SYSTEMS = {'llm_only': 'LLM без поиска', 'bm25_llm': 'BM25 + LLM', 'hybrid_llm': 'Гибрид + bge-m3 + LLM'}
BASELINE_PROMPT = ('Ты репетитор по ПДД Республики Казахстан. Ответь на вопрос кратко. Если знаешь номер пункта '
                   'Правил, укажи его в виде «п. N».')


def score(sheet=SHEET):
    key = json.loads(KEY.read_text(encoding='utf-8'))
    with Path(sheet).open(encoding='utf-8-sig', newline='') as file:
        rows = list(csv.DictReader(file))
    totals = {name: [] for name in SYSTEMS}
    for row in rows:
        if row['score'].strip():
            totals[key[row['id']][row['system']]].append(int(row['score']))
    print('| Система | Проверено | Средняя оценка (0–2) | Полностью верно |\n|---|---|---|---|')
    for name, scores in totals.items():
        if scores:
            print(f'| {SYSTEMS[name]} | {len(scores)} | {sum(scores) / len(scores):.2f} | '
                  f'{sum(s == 2 for s in scores)} / {len(scores)} |')


def generate(local):
    if local:
        for name in ('GROQ_API_KEY', 'OPENROUTER_API_KEY', 'GOOGLE_API_KEY', 'OPENAI_API_KEY', 'LLM_API_KEY'):
            os.environ[name] = ''
        os.environ.update(LLM_PROVIDER='openai', LLM_BASE_URL='http://127.0.0.1:11434/v1', LLM_EMBED_MODEL='bge-m3',
                          LLM_CHAT_MODEL='qwen7b-8k')
    from agent import StudyAgent
    from model import Embedder, ModelClient
    from pdd import Corpus, load_jsonl

    client = ModelClient()
    if not client.chat_model:
        raise SystemExit('Модель не настроена: задайте ключ в .env или запустите с --local.')
    if local:
        from langchain_openai import ChatOpenAI

        client.__dict__['chat_client'] = ChatOpenAI(model=client.chat_model, base_url=client.base_url, api_key='local',
                                                    timeout=300, max_retries=0, use_responses_api=False,
                                                    max_tokens=2048)
    practice = load_jsonl('practice_questions.jsonl')
    # 300 s: on a 4 GB GPU Ollama swaps the chat model and bge-m3, and a model load can take minutes.
    embedder = Embedder(client, timeout=300) if client.embedding_model else None
    hybrid = Corpus(embedder=embedder)
    agents = {'bm25_llm': StudyAgent(Corpus(method='bm25'), practice, client),
              'hybrid_llm': StudyAgent(hybrid, practice, client)}
    cache = {}
    if CACHE.exists():
        for line in CACHE.read_text(encoding='utf-8').splitlines():
            item = json.loads(line)
            cache[(item['model'], item['system'], item['id'])] = item
    tests = load_jsonl('rag_fresh.jsonl')
    for test in tests:
        for system in SYSTEMS:
            if (client.chat_model, system, test['id']) in cache:
                continue
            if system == 'llm_only':
                reply = client.agent_message([{'role': 'system', 'content': BASELINE_PROMPT},
                                              {'role': 'user', 'content': test['question']}], [])
                answer, mode = reply.get('content') or '', 'llm'
            else:
                hybrid.last_error = None  # the corpus logs a repeated failure only once: check it per answer
                result = agents[system].run(test['question'], [], {})
                answer, mode = result['text'], result['mode']
                if system == 'hybrid_llm' and hybrid.last_error:
                    # A lexical-only answer would be scored as the hybrid: skip it, the next run retries it.
                    print(system, test['id'], 'dense search failed, not saved:', repr(hybrid.last_error), flush=True)
                    continue
            item = {'model': client.chat_model, 'system': system, 'id': test['id'], 'answer': answer, 'mode': mode}
            with CACHE.open('a', encoding='utf-8') as file:
                file.write(json.dumps(item, ensure_ascii=False) + '\n')
            cache[(client.chat_model, system, test['id'])] = item
            print(system, test['id'], mode, flush=True)
    missing = [(system, test['id']) for test in tests for system in SYSTEMS
               if (client.chat_model, system, test['id']) not in cache]
    if missing:
        raise SystemExit(f'Нет {len(missing)} ответов (сбой плотного поиска). Запустите скрипт ещё раз: {missing}')
    rng, key = random.Random(376), {}
    with SHEET.open('w', encoding='utf-8-sig', newline='') as file:
        writer = csv.writer(file)
        writer.writerow(['id', 'question', 'reference_answer', 'system', 'answer', 'score', 'comment'])
        for test in tests:
            order = list(SYSTEMS)
            rng.shuffle(order)
            key[test['id']] = dict(zip('ABC', order))
            for letter, system in zip('ABC', order):
                writer.writerow([test['id'], test['question'], test['reference_answer'], letter,
                                 cache[(client.chat_model, system, test['id'])]['answer'], '', ''])
    KEY.write_text(json.dumps(key, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'Лист: {SHEET} ({len(tests) * len(SYSTEMS)} ответов). Ключ: {KEY}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--local', action='store_true')
    parser.add_argument('--score', action='store_true', help='Посчитать итог по заполненному листу.')
    parser.add_argument('--sheet', default=SHEET, help='Файл с оценками (id, system, score), по умолчанию лист людей.')
    arguments = parser.parse_args()
    score(arguments.sheet) if arguments.score else generate(arguments.local)
