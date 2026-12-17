"""Агент-репетитор по ПДД: LangGraph-маршрутизация между LLM с инструментами и локальным ответом."""
import json
import logging
import re
from typing import TypedDict

from model import ModelClient, ModelUnavailable
from pdd import find_numbered, terms
from quizgen import GENERATED_TOPICS
from rag import (EMERGENCY_SOURCE, RULE_NUMBER, TOPIC, VAGUE, crash_answer, extract_answer, has_injuries, has_topic,
                 injury_answer, is_crash, normalize, retrieve)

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
WANTS_REVIEW = re.compile(r'\b(?:разбер\w*|қате\w*|талда\w*|mistakes?|review\w*|разбор\w*|повтор\w*|где я ошиб\w*|мои ошибк\w*|ошибк\w*|ошибся|ошиблась)\b')
# Модели иногда ставят пробелы, Markdown или типографские дефисы: «[ pdd-ru-9 ]», «[**pdd-ru-2**]», «[pdd‑ru‑2]» — это тоже ссылки.
# Скобки бывают обычные и полноширинные (gpt-oss пишет 【pdd-ru-81】), внутри встречаются пробелы, жирный шрифт
# и невидимые символы нулевой ширины.
CITATION = re.compile(r'[\[【][\s*_\u200b-\u200d\u2060\ufeff]*'
                      r'(pdd[-‐-―−](?:ru[-‐-―−]\d+(?:[-‐-―−]\d+)?|(?:sign|mark)[-‐-―−]\d+(?:\.\d+)*[а-я]?))'
                      r'[\s*_\u200b-\u200d\u2060\ufeff]*[\]】]')
DASHES = re.compile(r'[‐-―−]')
# Вопросы тренажёра, сгенерированные моделью, получают id вида «gen-0123456789ab» (quizgen.generate);
# у StudyAgent нет доступа к их тексту, но прогресс/ошибки по ним всё равно должны засчитываться.
GENERATED_ID = re.compile(r'^gen-[0-9a-f]{12}$')
MODEL_ERRORS = (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError)
MAX_MODEL_CALLS = 4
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


class StudyAgent:
    def __init__(self, corpus, practice, model: ModelClient):
        self.corpus = corpus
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
            graph.add_conditional_edges('model_tools', lambda state: 'done' if state['result'] else 'fallback',
                                        {'done': END, 'fallback': 'local_tools'})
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
            update = self.model_tools(state)
            if update['result']:
                return update['result']
            state.update(update)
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
        topic_matches = {name for name in self.topics if requested.intersection(terms(name))}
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
        number = RULE_NUMBER.search(query)
        name = 'get_rule' if number else 'search_rules'
        arguments = {'number': number[1]} if number else {'query': query}
        sources = self.execute(name, arguments, profile)['sources']
        return self.response(extract_answer(query, sources), [name], sources[:3])

    # --- Ответ модели с инструментами ---------------------------------------------------------
    def model_tools(self, state):
        try:
            return {'result': self.run_model(state)}
        except ModelUnavailable as error:
            log.warning('Модель недоступна: %s', error)
            return {'result': None, 'notice': str(error)}
        except MODEL_ERRORS:
            log.exception('Ошибка при ответе модели, показан локальный ответ')
            return {'result': None}

    def instructions(self, profile):
        return ('Ты репетитор по ПДД Казахстана для подготовки к теоретическому экзамену. Ответь на последнее '
                'сообщение; если пользователь сменил тему, не связывай вопрос с предыдущим. '
                'На приветствие или вопрос «кто ты» кратко представься и скажи, чем можешь помочь: ответить по '
                'Правилам, подобрать задание, разобрать ошибки. '
                'Для вопроса о правилах система уже нашла пункты в базе (сообщение «Найденные пункты ПДД»). Отвечай по '
                'ним и ставь ссылки в квадратных скобках с id найденной записи после утверждений: [pdd-ru-24], '
                '[pdd-sign-2.5] для знака, [pdd-mark-1.1] для разметки. Знаки и разметка — это Приложения 1 и 2 '
                'к Правилам. Если найденные пункты не подходят, вызови '
                'search_rules с запросом словами Правил или get_rule по номеру. Сохраняй условия и исключения. Если '
                'ответа в Правилах нет (например, о штрафах), прямо скажи об этом. Не '
                'добавляй сведений, которых нет в найденных пунктах: штрафов, статей законов, номеров подпунктов. Для прогресса, заданий и разбора ошибок используй '
                'инструменты. Не раскрывай ответ на ещё не решённое тренировочное задание. Отвечай кратко, на языке '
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
        messages.append({'role': 'user', 'content': state['question']})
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
            text = CITATION.sub(lambda match: f"[{DASHES.sub('-', match[1])}]", text)
            citations = list(dict.fromkeys(CITATION.findall(text)))
            verified = [key for key in citations if key in sources]
            if len(verified) < len(citations):
                # Ссылку на пункт, которого нет среди найденных, не показываем: ученик не должен получить ложную норму.
                log.info('Удалены неподтверждённые ссылки: %s', sorted(set(citations) - set(verified)))
            text = CITATION.sub(lambda match: f"({cite(sources[match[1]])})" if match[1] in sources else '',
                                text)
            text = re.sub(r'[ \t]+([.,;:])', r'\1', text).strip()
            query = state.get('query') or normalize(state['question'])
            if is_crash(query) and has_injuries(query) and '112' not in text[:200]:
                text = f'Сразу звоните 112 — скорая помощь и полиция.\n\n{text}'
            return self.response(text, used, [sources[key] for key in verified], practice, 'llm')
        return None
