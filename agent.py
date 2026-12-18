"""Агент-репетитор по ПДД: LangGraph-маршрутизация между LLM с инструментами и локальным ответом."""
import json
import logging
import re
from collections import Counter
from functools import lru_cache
from typing import TypedDict

from model import ModelClient, ModelUnavailable
from pdd import KAZAKH, WORD, _morph, find_numbered, is_kazakh, terms
from quizgen import GENERATED_TOPICS
from rag import (EMERGENCY_SOURCE, FINE, FINE_NOTICE, RULE_NUMBER, TOPIC, VAGUE, crash_answer, extract_answer,
                 has_injuries, has_topic, injury_answer, is_crash, normalize, off_topic, retrieve)

try:
    from langgraph.graph import END, START, StateGraph
except ModuleNotFoundError as error:
    if error.name != 'langgraph':
        raise
    StateGraph = None

log = logging.getLogger('pdd.agent')
TOOL_LABELS = {
    'search_rules': 'Поиск по ПДД', 'get_rule': 'Найден пункт по номеру',
    'get_progress': 'Проверка прогресса', 'recommend_practice': 'Подбор задания',
    'review_mistakes': 'Разбор ошибок',
}
FOLLOWUP = re.compile(r'^(?:а если|если|а что|а как|а почему|почему|подробнее|объясни проще|а дальше|что дальше|'
                      r'пострадавших нет|никто не пострадал|нет пострадавших|а когда|а где|а можно)\b', re.I)
NO_INJURIES = re.compile(r'\b(?:нет пострадавших|пострадавших нет|никто не пострадал|без пострадавших|все целы)\b', re.I)
WANTS_PROGRESS = re.compile(r'\b(?:прогресс\w*|прогрес\w*|progress|statistics|stats|статистик\w*|слаб\w* тем\w*|результат\w*|успеваем\w*)\b')
WANTS_PRACTICE = re.compile(r'\b(?:задани\w*|тапсырма\w*|жаттығ\w*|tasks?|practice|quiz\w*|exercises?|задач\w*|потренир\w*|квиз\w*|тест\w*|упражнени\w*)\b')
SMALLTALK = re.compile(r'\b(?:привет\w*|здравств\w*|салам\w*|добрый (?:день|вечер|утро)|доброе утро|кто ты|'
                       r'что ты (?:такое|умеешь)|как тебя зовут|спасибо|благодарю|пока|хай|hello|hi)\b')
# Жалоба на ответ или уточнение без нового вопроса: «почему ты про пункт 20, я спрашивал о другом».
# Локальный режим не понимает такие реплики, поэтому честно об этом говорит, а не ищет по словам «пункт 20».
FEEDBACK = re.compile(r'(?:почему|зачем|с чего) (?:ты|вы|бот)\b|я (?:же )?(?:спрашивал\w*|спросил\w*|имел\w* в виду)|'
                      r'(?:вообще )?о другом|про другое|не (?:про|об?) (?:это|то)м?\b|не т(?:о|от|ак)\b|не понял\w*|не понимаешь|'
                      r'при ч[её]м (?:тут|здесь)|туп\w*|неправильн\w* ответ\w*|ответ не (?:тот|верн\w*)|ты ошиб\w*', re.I)
# An explicit request for a task from the trainer: «дай задание», «подбери похожую задачу», «хочу потренироваться».
ASKS_PRACTICE = re.compile(r'\b(?:(?:дай|дайте|подбери|подберите|предложи|выдай|хочу|нужн\w*|ещ[её]|нов\w*|похож\w*)'
                           r'\s+(?:\w+\s+){0,2}(?:задани|задач|упражнени|тест)\w*|потренир\w*)', re.I)
WANTS_REVIEW = re.compile(r'\b(?:разбер\w*|қате\w*|талда\w*|mistakes?|review\w*|разбор\w*|повтор\w*|где я ошиб\w*|мои ошибк\w*|ошибк\w*|ошибся|ошиблась)\b')
# Модели иногда ставят пробелы, Markdown или типографские дефисы: «[ pdd-ru-9 ]», «[**pdd-ru-2**]», «[pdd‑ru‑2]» — это тоже ссылки.
# Скобки бывают обычные и полноширинные (gpt-oss пишет 【pdd-ru-81】), внутри встречаются пробелы, жирный шрифт
# и невидимые символы нулевой ширины.
CITATION = re.compile(r'[\[【][\s*_\u200b-\u200d\u2060\ufeff]*'
                      r'(pdd[-‐-―−](?:(?:ru|kk)[-‐-―−]\d+(?:[-‐-―−]\d+)?|(?:kk[-‐-―−])?(?:sign|mark)[-‐-―−]\d+(?:\.\d+)*[а-я]?|'
                      r'(?:kk[-‐-―−])?(?:tech|fault)[-‐-―−]g?\d+|(?:kk[-‐-―−])?service[-‐-―−]list))'
                      r'[\s*_\u200b-\u200d\u2060\ufeff]*[\]】]')
DASHES = re.compile(r'[‐-―−]')
# Several citations in one pair of brackets: «[pdd-ru-78, pdd-ru-80]». CITATION knows only one id per bracket, so
# such a group reached the student as raw markup; split_citations turns it into «[pdd-ru-78] [pdd-ru-80]».
GROUPED = re.compile(r'[\[【]([^\[\]【】\n]{1,300})[\]】]')


def split_citations(text):
    def split(match):
        parts = [part.strip(' \t*_\u200b\u200c\u200d\u2060\ufeff') for part in re.split(r'[,;]', match[1])]
        if len(parts) < 2 or not all(re.match(r'pdd[-‐-―−]', part, re.I) for part in parts):
            return match[0]
        return ' '.join(f'[{part}]' for part in parts)
    return GROUPED.sub(split, text)
# A number with a unit in an answer: «50 км/ч», «100 м», «16 лет», «3,5 т», Kazakh «60 км/сағ», «16 жастан».
MEASURE = re.compile(r'(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(?:-\s*)?(?:км/ч\w*|км/сағ\w*|км\b|километр\w*|метр\w*|м\b|'
                     r'см\b|мм\b|кг\b|килограмм\w*|тонн\w*|т\b|лет\b|года?\b|жас\w*|час\w*|сағат\w*|минут\w*|'
                     r'мин\b|секунд\w*|сек\b|сут\w*)', re.I)
NUMBER = re.compile(r'(?<![\d.,])\d+(?:[.,]\d+)?')
# The Rules mostly spell numbers out: «ближе ста метров», «трех тысяч пятьсот килограмм», «жүз елу метр».
NUMERALS = dict(zip('один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать '
                    'четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать двадцать тридцать '
                    'сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто сто двести триста четыреста пятьсот '
                    'шестьсот семьсот восемьсот девятьсот тысяча'.split(),
                    [*range(1, 21), *range(30, 100, 10), *range(100, 1000, 100), 1000]))
NUMERALS.update(zip('бір екі үш төрт бес алты жеті сегіз тоғыз он жиырма отыз қырық елу алпыс жетпіс сексен тоқсан '
                    'жүз мың'.split(), [*range(1, 11), *range(20, 100, 10), 100, 1000]))
NUMERALS['полтора'] = 1.5
MULTIPLIERS = {'жүз': 100, 'тысяча': 1000, 'мың': 1000}
# The question asks for a quantity: speed, distance, age, time.
QUANTITY = re.compile(r'\b(?:скольк\w*|какой скорост\w*|какая скорост\w*|с какой скорост\w*|как\w* максимальн\w*|'
                      r'как\w* минимальн\w*|максимальн\w* скорост\w*|на каком расстояни\w*|как\w* расстояни\w*|'
                      r'как\w* дистанци\w*|с какого возраст\w*|с каких лет|неше|қанша|қандай жылдамдық\w*|'
                      r'жылдамдығ\w*|жылдамдықпен)', re.I)
# Words of the quantity itself: they match every speed line and say nothing about which line answers the question.
QUANTITY_WORDS = 'скорость расстояние дистанция возраст максимальный минимальный превышать более менее движение ' \
                 'транспортный средство разрешаться'
KAZAKH_QUANTITY_WORDS = 'жылдамдық жылдамдықпен қашықтық жастан артық аспайтын кемінде қозғалыс көлік құралдары'
# Вопросы тренажёра, сгенерированные моделью, получают id вида «gen-0123456789ab» (quizgen.generate);
# у StudyAgent нет доступа к их тексту, но прогресс/ошибки по ним всё равно должны засчитываться.
GENERATED_ID = re.compile(r'^gen-[0-9a-f]{12}$')
NO_MODEL_ANSWER = ('Языковая модель не дала ответа, поэтому показана выдержка из Правил. '
                   'Попробуйте задать вопрос ещё раз.')
MAX_MODEL_CALLS = 4
MAX_ANSWER_CHARS = 3500  # longer than any normal answer (they are under 2000 chars): only a looping model gets here
PASSAGE_LIMIT = 1500


def tool(name, description, fields):
    return {'type': 'function', 'function': {'name': name, 'description': description, 'parameters': {
        'type': 'object', 'properties': {field: {'type': 'string'} for field in fields},
        'required': fields,
    }}}


TOOLS = [
    tool('search_rules', 'Найти пункты Правил дорожного движения Казахстана по самостоятельному запросу. '
                         'Запрос формулируй словами Правил: «транспортное средство», «населенный пункт».', ['query']),
    tool('get_rule', 'Получить пункт ПДД по номеру («24», «54-1») или знак и разметку из приложений '
                     '(«знак 2.5», «разметка 1.14.1»).', ['number']),
    tool('get_progress', 'Посмотреть прогресс ученика: точность по темам, слабые темы, недавние ошибки.', []),
    tool('recommend_practice', 'Выбрать тренировочное задание по теме. Пустая тема означает подбор по слабым '
                               'темам и прошлым ошибкам ученика.', ['topic']),
    tool('review_mistakes', 'Получить задания, в которых ученик недавно ошибся, с правильным ответом, '
                            'объяснением и пунктами ПДД.', []),
]


class Turn(TypedDict, total=False):
    question: str
    query: str
    history: list
    progress: dict
    result: dict | None
    notice: str
    photo: str
    dense: str
    found: int        # how many passages the model got as context
    attempts: int     # self-check retries made
    hint: str         # self-check instruction for the retry
    previous: dict    # answer before the retry, kept if the retry fails
    checks: list      # number check problems of the last model answer


def cite(rule):
    """Как ссылка выглядит в ответе: «(п. 81)», «(знак 2.5)», «(разметка 1.14.1, 1.14.2)»."""
    label = rule.get('label') or f"п. {rule['rule_number']}"
    return label.replace(' ', '\u00a0', 1)


def compact(rule):
    """Фрагмент для модели: вместо всего пункта (п. 2 занимает 18 тыс. символов) только найденная часть."""
    item = {'id': rule['id'], 'rule_number': rule['rule_number'], 'chapter': rule['chapter'],
            'text': rule.get('passage', rule['text'])[:PASSAGE_LIMIT]}
    if rule.get('label'):
        item.update(label=rule['label'], name=rule.get('name', ''))
    return item


@lru_cache(maxsize=1)
def numeral_stems():
    """The genitive stems of Russian numerals, as in compounds: «шестнадцати» (-летний), «пяти», «ста»."""
    stems = {}
    for word, value in NUMERALS.items():
        parsed = _morph().parse(word)[0] if _morph() else None
        form = parsed.inflect({'gent'}) if parsed else None
        if form and not KAZAKH.search(word):
            stems[form.word.replace('ё', 'е')] = value
    return stems


def spelled_numbers(text):
    """Numbers written as words: «трех тысяч пятьсот» → 3500, «он бес» → 15."""
    morph, found, total, current = _morph(), set(), 0, 0
    for word in [*WORD.findall((text or '').lower().replace('ё', 'е')), '']:
        lemma = word if word in NUMERALS or not morph or not word else morph.parse(word)[0].normal_form
        value = NUMERALS.get(lemma)
        if value is None and morph and lemma.endswith(('летний', 'летие')):
            # «шестнадцатилетнего возраста» → 16.
            value = numeral_stems().get(lemma.rsplit('лет', 1)[0])
            if value is not None:
                found.add(value)
                value = None
        if value is None:
            if total or current:
                found.add(total + current)
            total = current = 0
        elif lemma in MULTIPLIERS:
            if value == 1000:
                total, current = total + (current or 1) * 1000, 0
            else:
                current = (current or 1) * value
        else:
            current += value
    return found


def numbers_in(text):
    values = {float(value.replace(',', '.')) for value in NUMBER.findall(text or '')} | spelled_numbers(text)
    # «3500 килограмм» is also «3,5 т», «1000 метров» — «1 км».
    return values | {value / 1000 for value in values if value >= 1000}


def common_terms(corpus, kazakh=False):
    """Words in more than a tenth of the rules («автомобиль», «дорога»): they do not tell one rule line from another."""
    cache = corpus.__dict__.setdefault('_common_terms', {})
    if kazakh not in cache:
        source = corpus.kazakh if kazakh else corpus
        mode = 'prefix' if kazakh else None
        frequency = Counter(term for rule in source.rules for term in set(terms(rule['text'], mode)))
        words = KAZAKH_QUANTITY_WORDS if kazakh else QUANTITY_WORDS
        cache[kazakh] = {term for term, count in frequency.items() if count > len(source.rules) / 10} | \
            set(terms(words, mode))
    return cache[kazakh]


def number_problems(question, text, cited, seen, context, allowed='', common=frozenset()):
    """What the number check finds wrong with an answer, given the passages the model saw.

    1. A number with a unit that no seen passage, the question or the conversation contains is made up.
    2. For a question about a quantity, a line with a number in a passage the answer does not cite, sharing a
       specific word with the question («50 км/ч - при буксировке»): the model answered from a neighbouring rule
       (t18: «60 км/ч … (п. 73)», while п. 75 sets 50 км/ч for towing).
    """
    problems = []
    known = numbers_in(allowed) | {112.0}
    for rule in seen:
        # Only what the model saw: the found passage, not the whole rule (п. 2 has almost any number).
        known |= numbers_in(rule.get('passage', rule.get('text', ''))[:PASSAGE_LIMIT])
    made_up = [match[0] for match in MEASURE.finditer(text) if float(match[1].replace(',', '.')) not in known]
    if made_up:
        problems.append(f"в ответе есть числа, которых нет в найденных пунктах: {', '.join(dict.fromkeys(made_up))}; "
                        'проверь их по пунктам и исправь или убери')
    if QUANTITY.search(question) and MEASURE.search(text):
        mode = 'prefix' if is_kazakh(question) else None
        asked = set(terms(question, mode)) - common
        # The line with numbers that fits the question best: the largest share of its specific words are the
        # question's («50 км/ч - при буксировке механических транспортных средств» for «с какой скоростью буксировать»).
        scored = []
        for rule in context:
            for line in rule.get('passage', rule['text']).splitlines():
                words = set(terms(line, mode)) - common
                shared = asked & words
                if MEASURE.search(line) and shared:
                    scored.append((len(shared) / len(words), rule['id'], line.strip()))
        best = max((score for score, _, _ in scored), default=0)
        lines = list(dict.fromkeys(f"[{key}] «{line[:200]}»" for score, key, line in scored
                                   if score == best and key not in cited))
        if lines and not any(score == best and key in cited for score, key, _ in scored):
            problems.append('к вопросу подходит строка найденного пункта, на который ответ не ссылается: ' +
                            '; '.join(lines[:2]) + '; проверь числа по этой строке и поставь ссылку на пункт')
    return problems


class StudyAgent:
    def __init__(self, corpus, practice, model: ModelClient, self_check=True):
        self.corpus = corpus
        self.self_check = self_check
        self.practice = practice
        self.by_id = {item['id']: item for item in practice}
        self.model = model
        # Кроме готовых тем добавляем темы, которые может выдать генератор (QuizGenerator.topic): иначе
        # progress/mistakes по сгенерированным вопросам профиль отбрасывал бы как «неизвестную тему».
        self.topics = {question['topic'] for question in practice} | GENERATED_TOPICS
        self.graph = None
        if StateGraph:
            graph = StateGraph(Turn)
            graph.add_node('local_tools', self.local_tools)
            graph.add_node('model_tools', self.model_tools)
            graph.add_conditional_edges(START, self.route, {'local': 'local_tools', 'model': 'model_tools'})
            graph.add_node('self_check', self.check_answer)
            graph.add_conditional_edges('model_tools', self.after_model,
                                        {'done': END, 'fallback': 'local_tools', 'retry': 'self_check'})
            # Loop: an answer about the Rules without a single verified citation goes back to the model once.
            graph.add_edge('self_check', 'model_tools')
            graph.add_edge('local_tools', END)
            self.graph = graph.compile()

    # --- Вход ---------------------------------------------------------------------------------
    def run(self, question, history, progress, mistakes=(), answered=(), photo=None):
        """photo — текстовое описание приложенного фото от модели зрения (см. ModelClient.describe_image)."""
        query = normalize(question)
        if FOLLOWUP.match(query) and not has_topic(query):
            previous = (normalize(message['content']) for message in reversed(history) if message['role'] == 'user')
            relevant = next((message for message in previous if has_topic(message) or not FOLLOWUP.match(message)), '')
            if relevant:
                # «Объясни проще» не добавляет смысла: ищем по предыдущему вопросу.
                query = f'{relevant}\n{query}' if set(terms(query)) - VAGUE else relevant
        state = {'question': question, 'query': query, 'history': history,
                 'progress': self.profile(progress, mistakes, answered)}
        if photo:
            # Ищем в ПДД по вопросу вместе с описанием фото: знаки, сигналы и обстановка становятся запросом.
            state.update(photo=photo, dense=f'{question}\n{photo}', query=normalize(f'{query}\n{photo}'))
        if self.graph:
            return self.graph.invoke(state)['result']
        if self.route(state) == 'model':
            state.update(self.model_tools(state))
            if self.after_model(state) == 'retry':
                state.update(self.check_answer(state))
                state.update(self.model_tools(state))
            if state['result']:
                return state['result']
        return self.local_tools(state)['result']

    def route(self, state):
        # Отвечает модель; локальный ответ — только если модель не настроена или вернула ошибку.
        return 'model' if self.model.chat_model else 'local'

    # --- Профиль ученика ----------------------------------------------------------------------
    def profile(self, progress, mistakes=(), answered=()):
        """Проверяет данные из браузера и строит профиль: точность по темам, слабые темы, ошибки."""
        topics = {}
        if isinstance(progress, dict):
            for topic in sorted(self.topics):
                value = progress.get(topic)
                if isinstance(value, dict):
                    right, total = value.get('right'), value.get('total')
                    if type(right) is int and type(total) is int and 0 <= right <= total <= 100_000:
                        topics[topic] = {'right': right, 'total': total}
        # Сгенерированных вопросов нет в self.by_id (StudyAgent не хранит их текст), но их id распознаём по
        # формату, чтобы не терять ошибки/прогресс ученика по ним как по «неизвестным» вопросам.
        clean = lambda items: list(dict.fromkeys(
            item for item in (items if isinstance(items, list) else [])[:50]
            if isinstance(item, str) and (item in self.by_id or GENERATED_ID.fullmatch(item))))
        mistakes, answered = clean(mistakes), clean(answered)
        weak = sorted((topic for topic, stats in topics.items() if stats['total'] and stats['right'] < stats['total']),
                      key=lambda topic: (topics[topic]['right'] / topics[topic]['total'], -topics[topic]['total']))
        return {'topics': topics, 'weak_topics': weak[:3], 'mistakes': mistakes[-10:], 'answered': answered}

    # Совместимость со старыми вызовами.
    def clean_progress(self, progress):
        return self.profile(progress)['topics']

    def profile_summary(self, profile):
        topics = profile['topics']
        total = sum(stats['total'] for stats in topics.values())
        if not total:
            return 'Ученик ещё не решал задания.'
        right = sum(stats['right'] for stats in topics.values())
        text = f'Ученик решил {total} заданий, верно {right} ({round(100 * right / total)}%).'
        if profile['weak_topics']:
            text += ' Слабые темы: ' + ', '.join(profile['weak_topics']) + '.'
        return text

    def recommend(self, topic, profile):
        requested = set(terms(topic))
        # Prefix stems overlap («свето» is in «Светофоры» and «Световые приборы и сигналы»): keep only the topics that
        # match best — most shared words, then the largest share of the topic's own words.
        overlap = {name: (len(requested & set(terms(name))), len(requested & set(terms(name))) / len(set(terms(name))))
                   for name in self.topics if requested & set(terms(name))}
        best = max(overlap.values(), default=None)
        topic_matches = {name for name, score in overlap.items() if score == best}
        if topic.strip() and not topic_matches:
            return None
        topics, mistakes, answered = profile['topics'], set(profile['mistakes']), set(profile['answered'])

        def priority(item):
            stats = topics.get(item['topic'], {'right': 0, 'total': 0})
            total = stats['total']
            error_rate = (total - stats['right']) / total if total else 0
            # Повтор ошибок, затем слабые темы, затем новые задания, затем совпадение слов с темой запроса.
            return (item['id'] in mistakes, error_rate, item['id'] not in answered, -total,
                    len(requested.intersection(terms(item['question']))))

        eligible = [item for item in self.practice if not topic_matches or item['topic'] in topic_matches]
        chosen = max(eligible, key=priority, default=None)
        return {key: chosen[key] for key in ('id', 'topic', 'question')} if chosen else None

    def review(self, profile):
        items = []
        for question_id in reversed(profile['mistakes'][-3:]):
            item = self.by_id.get(question_id)
            if not item:
                # Сгенерированный вопрос: формат id распознан, но текста/пояснения у агента нет, чтобы его разобрать.
                continue
            items.append({'id': item['id'], 'topic': item['topic'], 'question': item['question'],
                          'correct_answer': item['options'][item['correct_index']],
                          'explanation': item['explanation'],
                          'sources': [self.corpus.by_id[key] for key in item['rule_ids']]})
        return items

    # --- Инструменты --------------------------------------------------------------------------
    def execute(self, name, arguments, profile):
        if not isinstance(arguments, dict):
            raise ValueError('Нужен объект с аргументами инструмента.')
        if name == 'get_progress':
            # Сгенерированные вопросы прошли clean() по формату id, но их темы/текста у агента нет — пропускаем.
            return {'topics': profile['topics'], 'weak_topics': profile['weak_topics'],
                    'recent_mistakes': [{'id': key, 'topic': self.by_id[key]['topic']} for key in profile['mistakes']
                                        if key in self.by_id]}
        if name == 'recommend_practice':
            topic = arguments.get('topic', '')
            if not isinstance(topic, str) or len(topic) > 100:
                raise ValueError('Некорректная тема.')
            return {'practice': self.recommend(topic, profile)}
        if name == 'review_mistakes':
            return {'mistakes': self.review(profile)}
        if name == 'get_rule':
            number = arguments.get('number')
            if not isinstance(number, str) or len(number) > 40:
                raise ValueError('Некорректный номер пункта.')
            number = number.strip().lower()
            if re.fullmatch(r'\d+(?:-\d+)?', number):
                rule = self.corpus.by_id.get(f'pdd-ru-{number}')
            elif re.search(r'\d+\.\d+', number):
                rule = find_numbered(self.corpus, number if re.match(r'[а-я]', number) else f'знак {number}')
            else:
                raise ValueError('Некорректный номер пункта.')
            return {'sources': [{**rule, 'passage': rule['text']}] if rule else []}
        if name == 'search_rules':
            query = arguments.get('query')
            if not isinstance(query, str) or not 1 <= len(query.strip()) <= 1000:
                raise ValueError('Пустой или слишком длинный запрос.')
            return {'sources': retrieve(self.corpus, normalize(query))}
        raise ValueError('Неизвестный инструмент.')

    def for_model(self, result):
        """Результат инструмента в том виде, в котором его видит модель."""
        visible = dict(result)
        if 'sources' in visible:
            visible['sources'] = [compact(rule) for rule in visible['sources']]
        if 'mistakes' in visible:
            visible['mistakes'] = [{**item, 'sources': [compact(rule) for rule in item['sources']]}
                                   for item in visible['mistakes']]
        return visible

    def response(self, text, tools=(), sources=(), practice=None, mode='local'):
        return {'text': text, 'sources': list(sources), 'tools': [TOOL_LABELS[key] for key in tools],
                'practice': practice, 'mode': mode}

    # --- Локальный ответ ----------------------------------------------------------------------
    def local_tools(self, state):
        result = self.local_answer(state)
        notice = state.get('notice') or self.model.setup_notice
        if isinstance(notice, str) and notice:
            result['notice'] = notice
        return {'result': result}

    def local_answer(self, state):
        ask, query, profile = state['question'], state['query'], state['progress']
        if SMALLTALK.search(ask.lower()) and not has_topic(query) and not is_crash(query):
            return self.response('Привет! Я репетитор по ПДД Казахстана. Отвечаю на вопросы по Правилам со ссылками '
                                 'на пункты, подбираю задания по вашим слабым темам и разбираю ошибки. Спросите, '
                                 'например: «Что такое обгон?» или «Подбери задание».')
        # Если в реплике есть тема ПДД («не понял, можно ли обгонять на мосту?»), это вопрос, а не жалоба.
        if FEEDBACK.search(ask) and not TOPIC.search(ask) and not is_crash(query):
            reason = ('Сейчас языковая модель недоступна' + (f" ({state['notice'].split('.')[0]})" if state.get('notice') else '')
                      + ', поэтому я работаю в запасном режиме: ищу пункт ПДД по словам сообщения и показываю выдержку. '
                        'Такой режим не понимает уточнений и продолжения разговора.')
            return self.response(f'Извините, похоже, я ответил не на тот вопрос. {reason}\n\nНапишите вопрос целиком '
                                 'одним сообщением, например: «Можно ли поворачивать направо на красный свет?». '
                                 'Когда модель снова станет доступна, я смогу учитывать контекст беседы.')
        if is_crash(query):
            sources = self.execute('search_rules', {'query': query}, profile)['sources']
            text = injury_answer() if has_injuries(query) else crash_answer()
            if NO_INJURIES.search(ask):
                text = ('Если пострадавших нет и водители согласны в оценке обстоятельств ДТП, пункт 8 предусматривает '
                        'составление и подписание схемы и обращение в ближайшее подразделение полиции. Для случаев '
                        'упрощённого оформления действует исключение. Подходит ли оно для вашей ситуации, '
                        'можно проверить по условиям в памятке eGov.')
            return self.response(text, ['search_rules'], [*sources, EMERGENCY_SOURCE])
        lowered = ask.lower()
        wants_progress = bool(WANTS_PROGRESS.search(lowered))
        wants_practice = bool(WANTS_PRACTICE.search(lowered))
        wants_review = bool(WANTS_REVIEW.search(lowered)) and not has_topic(query)
        if wants_review and profile['mistakes']:
            items = self.execute('review_mistakes', {}, profile)['mistakes']
            lines = [f"«{item['question']}»\nПравильно: {item['correct_answer']}. {item['explanation']}" for item in items]
            sources = list({rule['id']: rule for item in items for rule in item['sources']}.values())
            return self.response('Разберём ваши недавние ошибки.\n\n' + '\n\n'.join(lines), ['review_mistakes'], sources)
        if wants_review or ((wants_practice or wants_progress) and (not has_topic(query) or wants_practice)):
            actions = ['get_progress']
            text = self.profile_summary(profile)
            if wants_progress and profile['topics']:
                text += '\n' + '\n'.join(f"{name}: {stats['right']} из {stats['total']}"
                                         for name, stats in profile['topics'].items())
            practice = None
            if wants_practice or wants_review:
                actions.append('recommend_practice')
                theme = ' '.join(topic for topic in sorted(self.topics) if set(terms(topic)).intersection(terms(ask)))
                practice = self.execute('recommend_practice', {'topic': theme}, profile)['practice']
                if practice:
                    text += f"\n\nЗадание по теме «{practice['topic']}»\n{practice['question']}"
            return self.response(text, actions, practice=practice)
        if not has_topic(query) and off_topic(self.corpus, query):
            # Without the model the nearest rule would be shown for anything («напиши стих» → п. 12).
            return self.response('Я отвечаю на вопросы по Правилам дорожного движения Казахстана, подбираю задания и '
                                 'разбираю ошибки. Спросите, например: «Можно ли обгонять на мосту?»')
        numbers = RULE_NUMBER.findall(query)
        # One rule number → get_rule; several («пункт 24 и пункт 81») → retrieve returns all of them.
        name = 'get_rule' if len(numbers) == 1 else 'search_rules'
        arguments = {'number': numbers[0]} if len(numbers) == 1 else {'query': query}
        sources = self.execute(name, arguments, profile)['sources']
        text = extract_answer(query, sources)
        if FINE.search(query) and sources:
            text = f'{FINE_NOTICE}\n\n{text}'
        return self.response(text, [name], sources[:3])

    # --- Ответ модели с инструментами ---------------------------------------------------------
    def model_tools(self, state):
        update = self.ask_model(state)
        if state.get('previous') and not update['result']:
            # The self-check retry failed: the first answer is still better than the local excerpt.
            update = {'result': state['previous'], 'found': state.get('found', 0)}
        result = update['result']
        if self.self_check and state.get('attempts') and result and result.get('mode') == 'llm' and \
                ASKS_PRACTICE.search(state['question']) and not result.get('practice'):
            # Even after the retry the model gave no task from the trainer: pick one here, as the local mode does.
            ask = state['question'].lower()
            theme = ' '.join(topic for topic in sorted(self.topics) if set(terms(topic)).intersection(terms(ask)))
            practice = self.execute('recommend_practice', {'topic': theme}, state['progress'])['practice']
            if practice:
                update['result'] = {**result, 'practice': practice,
                                    'tools': result['tools'] + [TOOL_LABELS['recommend_practice']],
                                    'text': f"{result['text']}\n\nЗадание из тренажёра по теме «{practice['topic']}» — ниже."}
        return update

    def ask_model(self, state):
        try:
            result = self.run_model(state)
        except ModelUnavailable as error:
            log.warning('Модель недоступна: %s', error)
            return {'result': None, 'notice': str(error), 'checks': []}
        except Exception:  # noqa: BLE001 — any SDK/provider failure must end in an answer, not a broken request
            log.exception('Ошибка при ответе модели, показан локальный ответ')
            return {'result': None, 'notice': NO_MODEL_ANSWER, 'checks': []}
        if not result:
            # Empty reply, endless tool calls or too many calls at once: the user must know why the answer is short.
            return {'result': None, 'notice': NO_MODEL_ANSWER, 'checks': []}
        found, checks = result.pop('found', 0), result.pop('checks', [])
        return {'result': result, 'found': found, 'checks': checks}

    def problems(self, state):
        """What the self-check finds wrong with the model's answer."""
        result, found = state.get('result') or {}, []
        if result.get('mode') != 'llm':
            return found
        if state.get('found') and not result.get('sources'):
            # The model had passages from the Rules but cited none of them: the claim is unverified.
            found.append('в ответе нет ни одной ссылки на найденные пункты; ответь только по ним и поставь ссылки '
                         '[id] после утверждений, а если ответа в них нет, прямо скажи об этом')
        if ASKS_PRACTICE.search(state['question']) and not result.get('practice'):
            # The model wrote its own exam question (with a made-up «correct answer») instead of taking one from the trainer.
            found.append('ученик просил задание, а инструмент recommend_practice не вызван; не придумывай задания и '
                         'ответы к ним сам — вызови recommend_practice и не раскрывай ответ')
        # Numbers: made up ones, or an answer from a neighbouring rule while a found line fits the question.
        found.extend(state.get('checks') or [])
        return found

    def after_model(self, state):
        if not state.get('result'):
            return 'fallback'
        if self.self_check and not state.get('attempts') and self.problems(state):
            return 'retry'
        return 'done'

    def check_answer(self, state):
        problems = self.problems(state)
        log.info('Самопроверка: %s — повторный запрос к модели', '; '.join(problems))
        return {'attempts': state.get('attempts', 0) + 1, 'previous': state['result'], 'result': None,
                'hint': 'Проверка ответа: ' + '; '.join(problems) + '.'}

    def instructions(self, profile):
        return ('Ты репетитор по ПДД Казахстана для подготовки к теоретическому экзамену. Ответь на последнее '
                'сообщение; если пользователь сменил тему, не связывай вопрос с предыдущим. '
                'На приветствие или вопрос «кто ты» кратко представься и скажи, чем можешь помочь: ответить по '
                'Правилам, подобрать задание, разобрать ошибки. '
                'Для вопроса о правилах система уже нашла пункты в базе (сообщение «Найденные пункты ПДД»). Отвечай по '
                'ним и ставь ссылки в квадратных скобках с id найденной записи после утверждений: [pdd-ru-24], '
                '[pdd-sign-2.5] для знака, [pdd-mark-1.1] для разметки, [pdd-tech-14] и [pdd-fault-19] для допуска '
                'ТС к эксплуатации и перечня неисправностей, [pdd-kk-24], [pdd-kk-sign-2.5], [pdd-kk-fault-19] для '
                'официального казахского текста тех же документов (те же номера). Знаки и разметка — это Приложения 1 и 2 к Правилам, '
                'допуск ТС и неисправности утверждены тем же приказом. Если найденные пункты не подходят, вызови '
                'search_rules с запросом словами Правил или get_rule по номеру. Сохраняй условия и исключения. Если '
                'ответа в Правилах нет (например, о штрафах), прямо скажи об этом. Не '
                'добавляй сведений, которых нет в найденных пунктах: штрафов, статей законов, номеров подпунктов. '
                'Для прогресса, заданий и разбора ошибок используй инструменты; задания бери только из '
                'recommend_practice, своих не придумывай. Не раскрывай ответ на ещё не решённое тренировочное '
                'задание. Отвечай кратко, на языке '
                f'пользователя. Профиль ученика: {self.profile_summary(profile)} Если вопрос касается слабой темы, '
                'коротко предложи потренироваться на ней.')

    def context_sources(self, state):
        """Поиск до вызова модели: найденные фрагменты сразу передаются ей как контекст (retrieve-then-generate)."""
        query, ask = state.get('query') or normalize(state['question']), state['question'].lower()
        if SMALLTALK.search(ask) and not has_topic(query) and not state.get('photo'):
            return []
        if (WANTS_PROGRESS.search(ask) or WANTS_PRACTICE.search(ask) or WANTS_REVIEW.search(ask)) and not has_topic(query):
            return []
        # Эмбеддинг строится по исходному вопросу; для уточнений («а если…») — по запросу с контекстом.
        original = state.get('dense') or (state['question'] if query == normalize(state['question']) else None)
        return retrieve(self.corpus, query, original=original)

    def run_model(self, state):
        profile = state['progress']
        context = self.context_sources(state)
        sources = {rule['id']: rule for rule in context}
        messages = [{'role': 'system', 'content': self.instructions(profile)}, *state['history']]
        if context:
            found = json.dumps([compact(rule) for rule in context], ensure_ascii=False)
            messages.append({'role': 'system', 'content': f'Найденные пункты ПДД по последнему вопросу: {found}'})
        if state.get('photo'):
            messages.append({'role': 'system', 'content': (
                'Пользователь приложил фото. Описание фото, сделанное моделью зрения (может быть неточным): '
                f'{state["photo"]}\nОтвечай на вопрос с учётом этого фото. Если на фото нет дорожной обстановки, '
                'знаков или экзаменационного вопроса, скажи об этом. Знак определяй, сравнивая описание фото со строкой '
                '«Как выглядит» у найденных знаков: назови знак с номером и ссылкой, только если описание совпадает '
                'по форме, цвету и символу. Если совпадения нет или описание неполное, скажи, что знак не удалось '
                'опознать уверенно, и не выдумывай название.')})
        if is_kazakh(state['question']):
            # Passages are often Russian, and then the model answered a Kazakh question in Russian.
            messages.append({'role': 'system', 'content': 'Пользователь пишет на казахском языке. Ответь только на '
                             'казахском языке, даже если найденные пункты на русском; ссылки [id] ставь как обычно.'})
        messages.append({'role': 'user', 'content': state['question']})
        if state.get('hint'):
            messages.append({'role': 'system', 'content': state['hint']})
        used, practice = (['search_rules'] if context else []), None
        for step in range(MAX_MODEL_CALLS):
            final_step = step == MAX_MODEL_CALLS - 1
            if final_step and step:
                # Без этого gpt-oss на Groq пытается вызвать инструмент, которого уже нет, и получает ошибку 400.
                messages.append({'role': 'system', 'content': 'Инструменты больше недоступны. Ответь сейчас по уже '
                                 'найденным пунктам; если их не хватает, прямо скажи об этом.'})
            message = self.model.agent_message(messages, [] if final_step else TOOLS)
            calls = message.get('tool_calls')
            if calls:
                if final_step or not isinstance(calls, list) or len(calls) > 4:
                    return None
                messages.append(message.get('native_message') or
                                {'role': 'assistant', 'content': message.get('content'), 'tool_calls': calls})
                for call in calls:
                    function = call['function']
                    name = function['name']
                    try:
                        arguments = function['arguments']
                        result = self.execute(name, json.loads(arguments) if isinstance(arguments, str) else arguments,
                                              profile)
                    except (ValueError, TypeError):
                        result = {'error': 'Инструмент не смог обработать аргументы.'}
                    else:
                        used.append(name)
                        sources.update((rule['id'], rule) for rule in result.get('sources', []))
                        for item in result.get('mistakes', []):
                            sources.update((rule['id'], rule) for rule in item['sources'])
                        practice = result.get('practice') or practice
                    messages.append({'role': 'tool', 'tool_call_id': call['id'],
                                     'content': json.dumps(self.for_model(result), ensure_ascii=False)})
                continue
            text = message.get('content')
            if not isinstance(text, str) or not text.strip():
                return None
            text = CITATION.sub(lambda match: f"[{DASHES.sub('-', match[1])}]", split_citations(text))
            citations = list(dict.fromkeys(CITATION.findall(text)))
            verified = [key for key in citations if key in sources]
            if len(verified) < len(citations):
                # Ссылку на пункт, которого нет среди найденных, не показываем: ученик не должен получить ложную норму.
                log.info('Удалены неподтверждённые ссылки: %s', sorted(set(citations) - set(verified)))
            text = CITATION.sub(lambda match: f"({cite(sources[match[1]])})" if match[1] in sources else '\0',
                                text)
            # A removed citation takes a following «и» / «,» with it when another citation comes next:
            # «можно [pdd-ru-999] и [pdd-ru-81]» → «можно (п. 81)», not «можно  и (п. 81)».
            text = re.sub(r'\0(?:[ \t]*(?:,|и|или)(?=[ \t]*\())?', '', text)
            text = re.sub(r'[ \t]{2,}', ' ', text)
            text = re.sub(r'[ \t]+\n', '\n', text)
            text = re.sub(r'[ \t]+([.,;:])', r'\1', text).strip()
            if len(text) > MAX_ANSWER_CHARS:
                # A looping model fills the chat with repeats; cut at the last sentence end within the limit.
                cut = text[:MAX_ANSWER_CHARS]
                end = max(cut.rfind('. '), cut.rfind('.\n'), cut.rfind('\n\n'))
                text = (cut[:end + 1] if end > MAX_ANSWER_CHARS // 2 else cut).rstrip() + ' …'
            query = state.get('query') or normalize(state['question'])
            if is_crash(query) and has_injuries(query) and '112' not in text[:200]:
                text = f'Сразу звоните 112 — скорая помощь и полиция.\n\n{text}'
            kazakh = is_kazakh(state['question']) and getattr(self.corpus, 'kazakh', None) is not None
            # Numbers the model was given: the question, the conversation, the passages, tool results, the profile.
            # Native SDK messages (LangChain AIMessage) are objects, not dicts.
            said = ' '.join(str((item.get('content') if isinstance(item, dict) else getattr(item, 'content', '')) or '')
                            for item in messages)
            checks = number_problems(state['question'], text, set(verified), list(sources.values()), context, said,
                                     common_terms(self.corpus, kazakh)) if self.self_check else []
            return {**self.response(text, used, [sources[key] for key in verified], practice, 'llm'),
                    'found': len(context), 'checks': checks}
        return None
