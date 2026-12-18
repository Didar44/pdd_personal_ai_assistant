"""Собирает evaluation.ipynb с выполненными ячейками и сохранёнными результатами.

    python evaluate.py              # обновить evaluation-runs/latest.json
    python tools/build_notebook.py  # пересобрать ноутбук

Ячейки выполняются здесь же (nbconvert не нужен); вывод и графики записываются в ноутбук, поэтому его можно
открыть и без запуска. В Jupyter ячейки выполняются обычным образом.
"""
import base64
import contextlib
import io
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

import matplotlib  # noqa: E402

matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402

cells = []


def md(text):
    cells.append(('markdown', text.strip()))


def code(text):
    cells.append(('code', text.strip()))


md("""
# ПДД Практика: оценка RAG и агента

Ноутбук воспроизводит результаты проекта: сравнение методов поиска (абляция), разбор ошибок поиска, оценку
агента целиком и сравнение «LLM без RAG» с «агентом с RAG». Числа читаются из `evaluation-runs/latest.json`
(его создаёт `python evaluate.py`), ответы модели — из кеша `evaluation-runs/llm-cache.jsonl`, поэтому ноутбук
не тратит запросы к API.

**Наборы вопросов**
- `dev` — 30 вопросов (`data/rag_test.jsonl`): на них подбирались размер фрагмента и веса RRF (`tools/tune.py`).
- `holdout` — 40 разговорных вопросов (`data/rag_holdout.jsonl`), написанных до доработки поиска; на них
  параметры не подбирались, но тезаурус доработан после просмотра их промахов.
- `fresh` — 40 новых вопросов (`data/rag_fresh.jsonl`) по 40 пунктам, которых нет в других наборах. Набор
  заморожен 18.12.2026 до последней настройки поиска и используется один раз, в разделе 5.
""")
code("""
import json, statistics
from collections import Counter
import pandas as pd
from pdd import APPENDIX_KINDS, Corpus, load_jsonl

corpus = Corpus()
chunk_lengths = [len(chunk['text']) for chunk in corpus.chunks]
main = [r for r in corpus.rules if 'kind' not in r]
signs = [r for r in corpus.rules if r.get('kind') in APPENDIX_KINDS]
admission = [r for r in corpus.rules if r.get('kind') in ('tech', 'fault', 'service')]
print(f"Пунктов основного текста: {len(main)}, глав: {len({r['chapter_number'] for r in main})}")
print(f"Записей о знаках и разметке (Приложения 1–2): {len(signs)}, "
      f"из них с описанием внешнего вида: {sum('appearance' in r for r in signs)}")
print(f"Допуск ТС к эксплуатации: {sum(r['kind'] == 'tech' for r in admission)} пунктов, "
      f"перечень неисправностей: {sum(r['kind'] == 'fault' for r in admission)} записей, перечень спецслужб: "
      f"{sum(r['kind'] == 'service' for r in admission)}")
if corpus.kazakh is not None:
    kazakh_kinds = Counter(r.get('kind', 'rule') for r in corpus.kazakh.rules)
    print(f"Официальный казахский текст: {kazakh_kinds['rule']} пунктов Правил (те же номера), "
          f"{sum(kazakh_kinds[k] for k in APPENDIX_KINDS)} записей о знаках и разметке, "
          f"{sum(kazakh_kinds[k] for k in ('tech', 'fault', 'service'))} о допуске ТС; "
          f"{len(corpus.kazakh.chunks)} фрагментов — отдельный индекс для вопросов на казахском")
lengths = [len(rule['text']) for rule in main]
print(f"Длина пункта: медиана {statistics.median(lengths):.0f}, максимум {max(lengths)} символов (п. 2 — определения)")
print(f"Фрагментов после разбиения: {len(corpus.chunks)}, медиана {statistics.median(chunk_lengths):.0f} символов")
print('Анализатор:', corpus.analyzer, '| веса RRF (bm25, char, dense):', tuple(corpus.weights.values()))
""")
md("""## 1. Абляция поиска
Строки 1–3 добавляют по одному приёму к BM25; строки 4–7 — отдельные методы и их сочетания по основному тексту
Правил. Строки 5+ и 8 — тот же поиск с Приложениями 1–2 (знаки и разметка). Набор `signs` — 24 вопроса о знаках
и разметке (по номеру, по названию, разговорные и описания фото); пустая ячейка означает, что эмбеддинги для неё
не удалось получить из-за суточного лимита API.""")
code("""
report = json.load(open('evaluation-runs/latest.json', encoding='utf-8'))
print('Модель эмбеддингов:', report['embedding_model'])
rows = []
for system, sets in report['retrieval'].items():
    row = {'Система': system}
    for name in ('dev', 'holdout', 'signs'):
        for metric in ('hit@1', 'hit@3', 'hit@5', 'mrr'):
            row[f'{name} {metric}'] = (sets.get(name) or {}).get(metric)
    rows.append(row)
table = pd.DataFrame(rows).set_index('Система')
pd.set_option('display.width', 200)
print(table.to_string())
""")
code("""
import matplotlib.pyplot as plt
names = [name.replace(' nvidia/nemotron-3.5-embed-1b:free', '') for name in table.index]
fig, ax = plt.subplots(figsize=(9, 5.4), dpi=110)
y = range(len(names))
height = 0.36
dev = ax.barh([i - height / 2 - 0.01 for i in y], table['dev mrr'], height=height, color='#257de0', label='dev (30)')
hold = ax.barh([i + height / 2 + 0.01 for i in y], table['holdout mrr'], height=height, color='#f47230',
               label='holdout (40)')
for bar in list(dev) + list(hold):
    ax.text(bar.get_width() + 0.01, bar.get_y() + bar.get_height() / 2, f'{bar.get_width():.2f}',
            va='center', fontsize=8, color='#444444')
ax.set_yticks(list(y), names, fontsize=9)
ax.invert_yaxis()
ax.set_xlim(0, 1.05)
ax.set_xlabel('MRR (чем больше, тем раньше в выдаче нужный пункт)', color='#444444')
ax.grid(axis='x', color='#e6e6e6', linewidth=0.8)
ax.set_axisbelow(True)
for side in ('top', 'right', 'left'):
    ax.spines[side].set_visible(False)
ax.spines['bottom'].set_color('#bbbbbb')
ax.tick_params(colors='#444444', length=0)
ax.legend(frameon=False, loc='lower left', bbox_to_anchor=(0, 1.0), ncol=2, fontsize=9)
ax.set_title('MRR поиска пункта ПДД по системам', loc='left', fontsize=12, pad=28)
plt.tight_layout()
plt.show()
""")
md("""
**Выводы по поиску**
- Исходный BM25 выглядел прилично на dev (MRR 0.75), но на разговорных вопросах holdout падал до 0.46: dev-вопросы
  писались с текстом Правил перед глазами и повторяли его слова.
- Лемматизация (pymorphy3) сама по себе не помогает: для этого корпуса важнее словообразование
  («обгон / обгонять»), чем словоизменение. Поэтому используется префикс леммы.
- Главный лексический выигрыш — **разбиение длинных пунктов на подпункты** (holdout MRR 0.45 → 0.69).
- **Эмбеддинги** дают наибольший прирост на перефразах; без разбиения пунктов они заметно хуже (строка 6a).
  Бесплатная `nemotron-3.5-embed-1b` почти не уступает платной `bge-m3` (holdout MRR 0.84 и 0.84 в чистом
  плотном поиске; гибрид с bge-m3 при весах 1:1:2 давал 0.87).
- Итоговый гибрид (BM25 + n-граммы + эмбеддинги, фрагменты по 300 символов) — лучший на dev. С локальной
  `bge-m3` веса RRF пересмотрены на dev (`qa/tune_fusion.py`): 1:1:5, эмбеддеру передаётся вопрос с расшифровкой
  разговорных слов из тезауруса, а если знакомых Правилам слов в вопросе меньше 30% (английский, казахский,
  латиница), учитывается только плотный поиск. Таблица выше посчитана командой до этой правки (1:1:3).
""")
md("""
**Знаки и разметка.** Без приложений поиск на вопросах о знаках почти ничего не находит: таких записей в корпусе
нет. После добавления 267 записей (знак, группа знаков, линия разметки или общие положения главы) вопросы о
знаках находят нужную запись, а метрики dev и holdout не меняются. Для вопросов без слов о знаках
(«знак», «разметка», «линия», форма и цвет) лексический поиск идёт по индексу основного текста, а записи
приложений в плотной выдаче получают вес 0.3.
""")
md("## 2. Разбор ошибок итогового поиска")
code("""
final = '7. Гибрид BM25 + n-граммы + эмбеддинги'
for set_name, filename in (('dev', 'rag_test.jsonl'), ('holdout', 'rag_holdout.jsonl')):
    tests = load_jsonl(filename)
    found = report['retrieval_details'][set_name][final]
    print(f'--- {set_name}: промахи Hit@1')
    for test, ids in zip(tests, found):
        if ids[0] not in test['rule_ids']:
            rank = next((i + 1 for i, key in enumerate(ids) if key in test['rule_ids']), None)
            print(f"{test['id']}: {test['question']}\\n    эталон {test['rule_ids']}, найдено {ids[:3]}, ранг эталона: {rank}")
""")
md("""
Типичные причины оставшихся промахов: соседние пункты одной главы с близкой лексикой (п. 73/74 о скорости,
п. 128/132 о фарах) и вопросы, на которые отвечают сразу несколько пунктов. Почти всегда эталон на 2–3 месте,
а модель получает топ-5 фрагментов, поэтому обычно всё равно находит ответ.
""")
md("## 3. Агент целиком (holdout, gpt-oss-120b через Groq)")
code("""
agent = report.get('agent', {})
print('Модель:', report.get('chat_model'))
print(json.dumps(agent.get('metrics'), ensure_ascii=False, indent=2))
for row in agent.get('rows', []):
    a = row['agent']
    print(f"{row['id']} [{a['mode']}, вызовов {a['model_calls']}, {a['seconds']} с] эталон {row['rule_ids']} → ссылки {a['sources']}")
""")
md("""
Схема retrieve-then-generate: найденные фрагменты передаются модели вместе с вопросом, поэтому обычно хватает
одного вызова. `citation_hit_rate` — доля ответов, где среди ссылок есть эталонный пункт; `citation_precision` —
доля ссылок, совпадающих с эталоном (вторая ссылка часто на смежный верный пункт). Эмбеддинги OpenRouter во время
прогона часто отвечали 429, поэтому часть ответов получена только с лексическим поиском — это нижняя оценка.

Оценка нашла ошибку: gpt-oss иногда пишет ссылку как `【pdd-ru-81】` или с невидимым символом нулевой ширины, и проверка
ссылок её не узнавала. После исправления верный пункт среди ссылок в 39 ответах из 40 (было 36).
""")
code("""
signs = report.get('agent_signs', {})
print('Агент на вопросах о знаках и разметке:')
print(json.dumps(signs.get('metrics'), ensure_ascii=False, indent=2))
for row in signs.get('rows', []):
    a = row['agent']
    print(f"{row['id']} [{row['style']}] эталон {row['rule_ids']} → ссылки {a['sources']}")
""")
md("## 4. LLM без RAG против агента с RAG")
code("""
judge = report.get('judge', {})
print(json.dumps(judge.get('summary'), ensure_ascii=False, indent=2))
for item in judge.get('rows', []):
    print(f"{item['id']}: без RAG ссылается на {item['llm_only_cited'] or 'ничего'}; "
          f"оценка судьи без RAG / с RAG: {item['verdicts']['llm_only'].get('score')} / {item['verdicts']['agent_rag'].get('score')}")
""")
md("""
**Главный вывод.** Без RAG модель полностью права примерно в половине ответов (оценка судьи 1.35 из 2) и **ни разу
не сослалась на верный пункт ПДД Казахстана**: ссылки, если есть, по нумерации ПДД РФ («п. 5.1», «п. 11.5»), в 5 ответах
упоминаются штрафы КоАП. Агент с RAG полностью прав в 85% ответов (1.85 из 2) и ссылается на верный проверенный пункт
в 39 из 40.

""")
md("""## 5. Новый тестовый набор: поиск запускается здесь же
Три системы на 40 вопросах `fresh`: BM25 (baseline трека E), лексический гибрид без эмбеддингов (запасной режим
приложения) и гибрид с `bge-m3` (локально через Ollama; если сервер не запущен, строка пропускается).
""")
code("""
import os, urllib.request
from rag import normalize, retrieve


def hits(corpus, tests):
    ranks = []
    for test in tests:
        ids = [source['id'] for source in retrieve(corpus, normalize(test['question']), original=test['question'])]
        ranks.append(next((i + 1 for i, key in enumerate(ids) if key in test['rule_ids']), None))
    n = len(ranks)
    return {'Hit@1': sum(r == 1 for r in ranks) / n, 'Hit@3': sum(bool(r) and r <= 3 for r in ranks) / n,
            'Hit@5': sum(r is not None for r in ranks) / n, 'MRR': sum(1 / r for r in ranks if r) / n}


def ollama_embedder():
    try:
        urllib.request.urlopen('http://127.0.0.1:11434/api/tags', timeout=2)
    except OSError:
        return None
    from model import Embedder, ModelClient
    os.environ.update(LLM_PROVIDER='openai', LLM_BASE_URL='http://127.0.0.1:11434/v1', LLM_EMBED_MODEL='bge-m3')
    return Embedder(ModelClient(), timeout=120)


fresh = load_jsonl('rag_fresh.jsonl')
systems = {'BM25 (baseline)': Corpus(method='bm25'), 'Гибрид без эмбеддингов': Corpus()}
embedder = ollama_embedder()
if embedder:
    systems['Гибрид + bge-m3 (итог)'] = Corpus(embedder=embedder)
else:
    print('Ollama не запущен: строка с bge-m3 пропущена (запустите `ollama serve` и `ollama pull bge-m3`).')
fresh_table = pd.DataFrame({name: hits(corpus, fresh) for name, corpus in systems.items()}).T.round(3)
print(fresh_table.to_string())
""")
md("""
**Допуск ТС и перечень неисправностей.** В корпус добавлены «Основные положения по допуску транспортных средств к
эксплуатации» и «Перечень неисправностей» (утверждены тем же приказом, что и Правила). 16 вопросов
`data/rag_admission.jsonl` написаны до подключения документа; до него Hit@5 был 0 — нужных записей не было.
После первого замера тезаурус дополнен разговорными словами («дворники», «резина», «техосмотр»), поэтому числа
ниже — не слепая оценка.
""")
code("""
admission = load_jsonl('rag_admission.jsonl')
print(pd.DataFrame({name: hits(corpus, admission) for name, corpus in systems.items()}).T.round(3).to_string())
""")
md("""
**Вопросы на казахском.** В корпус добавлен официальный казахский текст Правил, Приложений 1–2 и документов о допуске
ТС (тот же приказ, те же номера). Казахский вопрос — с буквами, которые есть только в казахском (ә, ғ, қ, ң, ө, ұ, ү, һ,
і), или без них и латиницей, по словам казахского текста — ищется по казахскому тексту; остальные — как раньше. Наборы
написаны до подключения текста: `rag_kazakh_dev.jsonl` (20 вопросов) — для выбора способа поиска, `rag_kazakh.jsonl`
(30 вопросов) — тест, прогнан один раз, `rag_kazakh_extra.jsonl` (20 вопросов) — знаки, разметка и неисправности.
«До» — тот же поиск без казахского индекса: вопрос на казахском ищется эмбеддингами по русскому тексту. Токенизатор здесь уже понимает казахские буквы, поэтому
лексическая строка «до» на тесте на один вопрос выше, чем на коде до изменений (Hit@5 0.233 против 0.200,
`qa/runs/corpus-before-kazakh.json`). Строки с bge-m3 совпадают. На наборе о знаках и допуске «до» здесь выше, чем на
коде до изменений (bge-m3 0.60 / 0.65 против 0.25 / 0.25, `qa/runs/corpus-original-code-kazakh-sets.json`):
казахские слова о знаках («белгі», «таңба») теперь включают и в русском индексе поиск по знакам.
""")
code("""
kazakh_sets = {'dev (20)': load_jsonl('rag_kazakh_dev.jsonl'), 'test (30)': load_jsonl('rag_kazakh.jsonl'),
               'знаки и допуск (20)': load_jsonl('rag_kazakh_extra.jsonl')}
kazakh_systems = {'Лексический гибрид, до': Corpus(kazakh=False), 'Лексический гибрид, после': Corpus()}
if embedder:
    kazakh_systems['Гибрид + bge-m3, до'] = Corpus(embedder=embedder, kazakh=False)
    kazakh_systems['Гибрид + bge-m3, после (итог)'] = Corpus(embedder=embedder)
rows = {}
for system, corpus in kazakh_systems.items():
    for set_name, tests in kazakh_sets.items():
        for metric, value in hits(corpus, tests).items():
            if metric != 'Hit@3':
                rows.setdefault(system, {})[f'{set_name} {metric}'] = value
print(pd.DataFrame(rows).T.round(3).to_string())
""")
md("""
На `fresh` настройки уже не подбирались, поэтому это самая честная оценка. 40 вопросов — это шаг 0.025 на вопрос:
разница в 1–2 вопроса между гибридами — шум, разница с BM25 — нет.

## 6. Устойчивость поиска к тому, как спрашивают ученики
Те же 40 вопросов holdout с искажениями (опечатки, капс, вводная фраза, латиница) и по 10 вопросов на английском
и казахском. Искажения детерминированы (seed 42).
""")
code("""
import random, re

holdout = load_jsonl('rag_holdout.jsonl')
rng = random.Random(42)
TRANSLIT = dict(zip('абвгдеёжзийклмнопрстуфхцчшщъыьэюя',
                    ['a', 'b', 'v', 'g', 'd', 'e', 'e', 'zh', 'z', 'i', 'y', 'k', 'l', 'm', 'n', 'o', 'p', 'r', 's',
                     't', 'u', 'f', 'h', 'ts', 'ch', 'sh', 'sch', '', 'y', '', 'e', 'yu', 'ya']))


def typos(text, count):
    words = text.split(' ')
    long_ones = [i for i, w in enumerate(words) if len(re.sub(r'\\W', '', w)) >= 5]
    for i in rng.sample(long_ones, min(count, len(long_ones))):
        w = words[i]
        j = rng.randrange(1, len(w) - 1)
        words[i] = w[:j] + w[j + 1] + w[j] + w[j + 2:]
    return ' '.join(words)


variants = {
    'как в наборе': lambda q: q,
    '2 опечатки': lambda q: typos(q, 2),
    'КАПС': str.upper,
    'вводная фраза': lambda q: 'слушай, у меня такой вопрос, сдаю на права через неделю: ' + q,
    'латиница': lambda q: ''.join(TRANSLIT.get(c, c) for c in q.lower()),
}
sets = {name: [{**t, 'question': fn(t['question'])} for t in holdout] for name, fn in variants.items()}
by_id = {t['id']: t for t in holdout}
ENGLISH = {'hold-01': 'What is the speed limit for a car in the city?', 'hold-04': 'Can I talk on the phone while driving?',
           'hold-09': 'Is overtaking allowed at a railway crossing?', 'hold-11': 'Can I stop on a bridge?',
           'hold-13': 'Can I park on the grass?', 'hold-15': 'What is overtaking according to the rules?',
           'hold-21': 'When should I turn on the hazard lights?',
           'hold-26': 'Can a car be towed on a rope in icy conditions?', 'hold-34': 'Can a 14 year old ride a moped?',
           'hold-39': 'Do I need to use the turn signal before turning?'}
KAZAKH = {'hold-01': 'Қалада жеңіл көлікпен қандай жылдамдықпен жүруге болады?',
          'hold-04': 'Көлік жүргізіп келе жатып телефонмен сөйлесуге бола ма?',
          'hold-09': 'Темір жол өткелінде басып озуға бола ма?', 'hold-11': 'Көпірдің үстінде тоқтауға бола ма?',
          'hold-13': 'Көгалға көлік қоюға бола ма?', 'hold-15': 'Ережелер бойынша басып озу деген не?',
          'hold-21': 'Апаттық дабылды қашан қосу керек?', 'hold-26': 'Көктайғақта көлікті трос арқылы сүйретуге бола ма?',
          'hold-34': '14 жастағы жасөспірім мопед жүргізе ала ма?', 'hold-39': 'Бұрылыс алдында бұрылыс шамын қосу керек пе?'}
sets['английский (10)'] = [{**by_id[k], 'question': q} for k, q in ENGLISH.items()]
sets['казахский (10)'] = [{**by_id[k], 'question': q} for k, q in KAZAKH.items()]
robust = pd.DataFrame({set_name: {system: hits(corpus, tests)['Hit@1'] for system, corpus in systems.items()
                                  if system != 'BM25 (baseline)'} for set_name, tests in sets.items()}).round(2)
print('Hit@1 на holdout с искажениями')
print(robust.to_string())
""")
md("""
Без эмбеддингов поиск по словам не понимает другой язык и латиницу (Hit@1 около 0), а опечатки и вводные фразы
заметно его роняют. Поэтому на демо приложение работает с `bge-m3`, а лексический гибрид — запасной режим.

## 7. Агент (трек F): 20 многошаговых задач
`python evaluate_agent.py --local` (или без `--local` с моделью из `.env`) запускает три варианта на
`data/agent_tasks.jsonl`: LLM без инструментов, агент без самопроверки и полный агент. Самопроверка — цикл в графе
LangGraph: если ответ о Правилах не ссылается ни на один найденный пункт, граф один раз возвращает его модели.
Ниже — сохранённый результат и трассы из `evaluation-runs/agent-*.md`.
""")
code("""
import glob
for path in sorted(glob.glob('evaluation-runs/agent-*.json')):
    result = json.load(open(path, encoding='utf-8'))
    print(path)
    print(pd.DataFrame(result['summary']).T[['solved', 'total', 'avg_steps', 'avg_llm_calls']].to_string(), '\\n')
""")
md("""## 8. Ограничения
- Наборы маленькие (30 + 40 вопросов); разница в 1 вопрос — это 2.5–3.3 п.п.
- Агент и судья оценены на всех 40 вопросах holdout; ответы в кеше, `evaluate.py` продолжает прогон с места остановки.
- LLM-судья — та же модель, что отвечает; эталоны короткие.
- Тезаурус и правило для вопросов-определений доработаны после просмотра промахов holdout (вклад тезауруса —
  строка 3 абляции).
- Корпус — Правила, Приложения 1–2 и допуск ТС на русском и казахском; штрафов (КоАП) нет. Казахские наборы
  маленькие (20, 30 и 20 вопросов) и не проверены носителем языка.
- Оценка агента в разделе 7 сделана локальной 7B-моделью: это нижняя оценка, на демо отвечает gpt-oss-120b.
""")


def main():
    namespace, shown, notebook_cells = {}, [], []

    def fake_show(*_, **__):
        buffer = io.BytesIO()
        plt.gcf().savefig(buffer, format='png', bbox_inches='tight')
        plt.close('all')
        shown.append(base64.b64encode(buffer.getvalue()).decode())

    plt.show = fake_show
    count = 0
    for kind, source in cells:
        if kind == 'markdown':
            notebook_cells.append({'cell_type': 'markdown', 'metadata': {}, 'source': source.splitlines(True)})
            continue
        count += 1
        output, shown[:] = io.StringIO(), []
        with contextlib.redirect_stdout(output):
            exec(compile(source, f'cell{count}', 'exec'), namespace)
        outputs = []
        if output.getvalue():
            outputs.append({'output_type': 'stream', 'name': 'stdout', 'text': output.getvalue().splitlines(True)})
        for png in shown:
            outputs.append({'output_type': 'display_data', 'metadata': {},
                            'data': {'image/png': png, 'text/plain': ['<Figure>']}})
        notebook_cells.append({'cell_type': 'code', 'execution_count': count, 'metadata': {},
                               'source': source.splitlines(True), 'outputs': outputs})
    notebook = {'cells': notebook_cells, 'nbformat': 4, 'nbformat_minor': 5,
                'metadata': {'kernelspec': {'display_name': 'Python 3', 'language': 'python', 'name': 'python3'},
                             'language_info': {'name': 'python'}}}
    (ROOT / 'evaluation.ipynb').write_text(json.dumps(notebook, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'Ноутбук пересобран: {count} ячеек кода.')


if __name__ == '__main__':
    main()
