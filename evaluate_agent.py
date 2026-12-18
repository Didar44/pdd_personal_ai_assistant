"""Оценка агента (трек F) на 20 многошаговых задачах из data/agent_tasks.jsonl.

Три варианта на одних и тех же задачах:
  1. LLM без инструментов (baseline): та же модель, один вызов, без поиска и профиля ученика;
  2. агент без самопроверки (граф без цикла self_check);
  3. полный агент (с самопроверкой ссылок).
Метрики: доля решённых задач, среднее число шагов (вызовов инструментов) и вызовов LLM на задачу.
Полные трассы всех задач сохраняются; в отчёт попадают 3 трассы, одна из них неудачная.

Запуск:
  python evaluate_agent.py            # модель и ключи из .env (Groq / OpenRouter / Gemini)
  python evaluate_agent.py --local    # без облака: Ollama qwen7b-8k + bge-m3 (нужен запущенный Ollama)
Ответы кешируются в evaluation-runs/agent-cache.jsonl: повторный запуск спрашивает модель только о новых задачах.
"""
import argparse
import json
import os
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / 'evaluation-runs'
SETUPS = ('llm_no_tools', 'agent_no_self_check', 'agent_full')
TITLES = {'llm_no_tools': 'LLM без инструментов', 'agent_no_self_check': 'Агент, 5 инструментов, без самопроверки',
          'agent_full': 'Агент, 5 инструментов, с самопроверкой'}
BASELINE_PROMPT = ('Ты репетитор по ПДД Республики Казахстан. Ответь на последнее сообщение кратко, на языке '
                   'пользователя. Если знаешь номер пункта Правил, укажи его в виде «п. N».')


def check(task, result):
    """Проверка результата по описанию задачи. Возвращает список причин неудачи (пустой — задача решена)."""
    checks, text = task['checks'], result.get('text') or ''
    sources = {source['id'] for source in result.get('sources') or []}
    fails = [f'нет /{rx}/' for rx in checks.get('must', []) if not re.search(rx, text, re.I)]
    fails += [f'есть /{rx}/' for rx in checks.get('must_not', []) if re.search(rx, text, re.I)]
    for number in checks.get('cite', []):
        # Ссылка засчитывается и как найденный источник, и как «п. 81» в тексте (так может ответить baseline).
        if f'pdd-ru-{number}' not in sources and not re.search(rf'(?:\bп\.|пункт\w*)\s*{re.escape(number)}\b', text, re.I):
            fails.append(f'нет ссылки на п. {number}')
    if checks.get('no_sources') and sources:
        fails.append(f'лишние источники {sorted(sources)}')
    topics = checks.get('practice_topic')
    if topics and (result.get('practice') or {}).get('topic') not in topics:
        fails.append(f"задание не по теме {topics}: {(result.get('practice') or {}).get('topic')}")
    if result.get('error'):
        fails.append('ошибка: ' + result['error'].splitlines()[-1])
    return fails


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--local', action='store_true', help='Ollama qwen7b-8k + bge-m3 вместо облачных моделей.')
    parser.add_argument('--setups', default=','.join(SETUPS), help='Какие варианты запускать, через запятую.')
    parser.add_argument('--pause', type=float, default=0,
                        help='Пауза в секундах перед каждой новой задачей (бесплатный Groq ограничивает токены в минуту).')
    args = parser.parse_args()
    if args.local:
        for key in ('GROQ_API_KEY', 'OPENROUTER_API_KEY', 'GOOGLE_API_KEY', 'OPENAI_API_KEY', 'LLM_API_KEY'):
            os.environ[key] = ''
        os.environ.update(LLM_PROVIDER='openai', LLM_BASE_URL='http://127.0.0.1:11434/v1', LLM_EMBED_MODEL='bge-m3',
                          LLM_CHAT_MODEL='qwen7b-8k')

    from agent import StudyAgent
    from app import make_corpus
    from model import ModelClient
    from pdd import load_jsonl

    client = ModelClient()
    if not client.chat_model:
        raise SystemExit('Модель не настроена: задайте ключ в .env или запустите с --local.')
    if args.local:
        from langchain_openai import ChatOpenAI

        # 7B-модели на ноутбучной видеокарте нужно больше 12 с, которые проект даёт локальному серверу.
        client.__dict__['chat_client'] = ChatOpenAI(model=client.chat_model, base_url=client.base_url, api_key='local',
                                                    timeout=300, max_retries=0, use_responses_api=False,
                                                    max_tokens=2048)
    corpus, practice = make_corpus(client), load_jsonl('practice_questions.jsonl')
    if args.local and corpus.embedder:
        # On a 4 GB GPU Ollama swaps qwen and bge-m3, and loading a model takes longer than the app's 10 s.
        corpus.embedder.timeout = 300
    tasks = load_jsonl('agent_tasks.jsonl')
    trace, original_message = [], client.agent_message

    def counted_message(messages, tools, max_tokens=None):
        trace.append({'step': 'llm', 'tools_offered': len(tools)})
        reply = original_message(messages, tools, max_tokens)
        calls = reply.get('tool_calls') or []
        trace[-1]['reply'] = ([f"{c['function']['name']}({c['function']['arguments']})" for c in calls] if calls
                              else (reply.get('content') or '')[:200])
        return reply

    client.agent_message = counted_message

    def traced(agent):
        execute, context = agent.execute, agent.context_sources

        def traced_execute(name, arguments, profile):
            item = {'step': 'tool', 'name': name, 'arguments': arguments}
            trace.append(item)
            try:
                result = execute(name, arguments, profile)
            except Exception as error:
                item['error'] = repr(error)
                raise
            item['result'] = {key: ([s['id'] for s in value] if key == 'sources' else
                                    [m['id'] for m in value] if key == 'mistakes' else value)
                              for key, value in result.items() if key in ('sources', 'mistakes', 'weak_topics')}
            if result.get('practice'):
                item['result']['practice'] = result['practice'].get('id')
            return result

        def traced_context(state):
            found = context(state)
            if found:
                trace.append({'step': 'tool', 'name': 'search_rules', 'auto': True,
                              'arguments': {'query': state.get('query')}, 'result': {'sources': [s['id'] for s in found]}})
            return found

        agent.execute, agent.context_sources = traced_execute, traced_context
        return agent

    agents = {'agent_no_self_check': traced(StudyAgent(corpus, practice, client, self_check=False)),
              'agent_full': traced(StudyAgent(corpus, practice, client))}

    def run_baseline(task):
        messages = [{'role': 'system', 'content': BASELINE_PROMPT}, *task['history'],
                    {'role': 'user', 'content': task['task']}]
        return {'text': counted_message(messages, []).get('content') or '', 'sources': [], 'mode': 'llm'}

    RUNS.mkdir(exist_ok=True)
    cache_path = RUNS / 'agent-cache.jsonl'
    cache = {}
    if cache_path.exists():
        for line in cache_path.read_text(encoding='utf-8').splitlines():
            item = json.loads(line)
            cache[(item['model'], item['setup'], item['id'])] = item
    rows = []
    for setup in args.setups.split(','):
        for task in tasks:
            key = (client.chat_model, setup, task['id'])
            if key not in cache:
                time.sleep(args.pause)
                trace.clear()
                corpus.last_error = None  # the corpus logs a repeated failure only once: track it per task
                started = time.perf_counter()
                try:
                    result = (run_baseline(task) if setup == 'llm_no_tools' else
                              agents[setup].run(task['task'], task['history'], task['progress'], task['mistakes'], []))
                except Exception as error:  # noqa: BLE001 — a crash is a failed task, not a failed evaluation
                    result = {'error': f'{type(error).__name__}: {error}'}
                item = {'model': client.chat_model, 'setup': setup, 'id': task['id'],
                        'seconds': round(time.perf_counter() - started, 1), 'trace': list(trace),
                        'text': result.get('text'), 'mode': result.get('mode'), 'notice': result.get('notice'),
                        'error': result.get('error'),
                        'dense_error': repr(corpus.last_error) if corpus.last_error else None,
                        'sources': [{'id': s['id']} for s in result.get('sources') or []],
                        'practice': {k: v for k, v in (result.get('practice') or {}).items() if k in ('id', 'topic')}}
                with cache_path.open('a', encoding='utf-8') as file:
                    file.write(json.dumps(item, ensure_ascii=False) + '\n')
                cache[key] = item
                print(f"{setup:20} {task['id']} {item['seconds']:6.1f}s"
                      + (f" dense search failed: {item['dense_error']}" if item['dense_error'] else ''), flush=True)
            item = cache[key]
            fails = check(task, item)
            rows.append({**item, 'solved': not fails, 'fails': fails,
                         'steps': sum(step['step'] == 'tool' for step in item['trace']),
                         'llm_calls': sum(step['step'] == 'llm' for step in item['trace'])})

    lines = [f'# Оценка агента: {client.chat_model}, {len(tasks)} задач '
             f"({sum(len(t['expected_tools']) >= 2 for t in tasks)} требуют 2+ инструментов)", '',
             '| Вариант | Решено | Ср. шагов | Ср. вызовов LLM |', '|---|---|---|---|']
    summary = {}
    for setup in args.setups.split(','):
        part = [row for row in rows if row['setup'] == setup]
        solved = sum(row['solved'] for row in part)
        summary[setup] = {'solved': solved, 'total': len(part),
                          'avg_steps': round(sum(r['steps'] for r in part) / len(part), 2),
                          'avg_llm_calls': round(sum(r['llm_calls'] for r in part) / len(part), 2),
                          'solved_ids': [r['id'] for r in part if r['solved']]}
        lines.append(f"| {TITLES[setup]} | {solved} / {len(part)} | {summary[setup]['avg_steps']:.1f} | "
                     f"{summary[setup]['avg_llm_calls']:.1f} |")
    if {'agent_no_self_check', 'agent_full'} <= set(summary):
        gained = sorted(set(summary['agent_full']['solved_ids']) - set(summary['agent_no_self_check']['solved_ids']))
        lost = sorted(set(summary['agent_no_self_check']['solved_ids']) - set(summary['agent_full']['solved_ids']))
        lines += ['', f'Самопроверка исправила задачи: {gained or "нет"}; сломала: {lost or "нет"}.']
    degraded = [f"{row['setup']} {row['id']}" for row in rows if row.get('dense_error')]
    lines += ['', f"Задач, где плотный поиск не ответил и работал только лексический: {len(degraded)}"
              + (f" ({', '.join(degraded)})" if degraded else '') + '.']
    lines += ['', '## Неудачи', '']
    by_id = {task['id']: task for task in tasks}
    for row in rows:
        if not row['solved']:
            lines.append(f"- {TITLES[row['setup']]} · {row['id']} «{by_id[row['id']]['task']}»: {'; '.join(row['fails'])}")
    full = [row for row in rows if row['setup'] == 'agent_full']
    examples = [r for r in full if r['solved'] and r['steps'] >= 2][:2] + [r for r in full if not r['solved']][:1]
    lines += ['', '## Трассы (3 задачи, одна неудачная)', '']
    for row in examples:
        lines += [f"### {row['id']} — {'решена' if row['solved'] else 'не решена: ' + '; '.join(row['fails'])}",
                  f"Задача: {by_id[row['id']]['task']}", f"Правильно: {by_id[row['id']]['correct']}", '', '```']
        lines += [json.dumps(step, ensure_ascii=False) for step in row['trace']]
        lines += [f"ответ: {row['text']}", '```', '']
    report = '\n'.join(lines)
    name = f"agent-{re.sub(r'[^A-Za-z0-9.-]+', '_', client.chat_model)}"
    (RUNS / f'{name}.md').write_text(report, encoding='utf-8')
    (RUNS / f'{name}.json').write_text(json.dumps({'summary': summary, 'rows': rows}, ensure_ascii=False, indent=1),
                                       encoding='utf-8')
    print(report)


if __name__ == '__main__':
    main()
