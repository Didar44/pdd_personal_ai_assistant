"""Новые задачи для тренажёра: модель составляет вопросы по случайным пунктам ПДД из корпуса.

Каждый раунд берёт пункты, которые ученик ещё не встречал (браузер присылает их id), поэтому вопросы
не повторяются. Правильный ответ хранится только на сервере, как и у готовых задач из practice_questions.jsonl.
"""
import json
import logging
import random
import re
import uuid
from threading import Lock

from model import ModelUnavailable
from pdd import ROOT

log = logging.getLogger(__name__)

STORE = ROOT / 'data' / 'generated_questions.jsonl'
LANGUAGES = {'ru': 'русском', 'kk': 'казахском', 'en': 'английском'}
ROUND_SIZE = 10
MIN_PASSAGE = 160
MAX_PASSAGE = 900

# Короткие названия тем для всех 27 глав Правил. Темы готовых задач берутся из practice_questions.jsonl
# (topic_of_chapter, см. ниже) и имеют приоритет; этот словарь — полный запасной вариант на случай, если
# у главы нет готовых задач, чтобы ни одна глава не превращалась в «тему» из сырого длинного названия.
SHORT_TOPICS = {
    'Общие положения': 'Общие положения',
    'Общие обязанности водителей': 'Обязанности водителей',
    'Обязанности пешеходов': 'Пешеходы и переходы',
    'Обязанности пассажиров': 'Обязанности пассажиров',
    'Сигналы светофора и регулировщика': 'Светофоры',
    'Применение специальных сигналов': 'Спецсигналы',
    'Применение аварийной сигнализации и знака аварийной остановки': 'Аварийные ситуации',
    'Маневрирование': 'Маневрирование',
    'Расположение транспортных средств на проезжей части дороги': 'Расположение на дороге',
    'Скорость движения': 'Скорость',
    'Обгон, встречный разъезд': 'Обгон',
    'Остановка и стоянка': 'Остановка и стоянка',
    'Проезд перекрестков': 'Перекрёстки',
    'Пешеходные переходы и остановки маршрутных транспортных средств': 'Пешеходы и переходы',
    'Движение через железнодорожные пути': 'Железнодорожные переезды',
    'Движение по автомагистралям': 'Автомагистрали',
    'Движение в жилых зонах': 'Жилые зоны',
    'Приоритет маршрутных транспортных средств': 'Маршрутный транспорт',
    'Пользование внешними световыми приборами и звуковыми сигналами': 'Световые приборы и сигналы',
    'Буксировка механических транспортных средств': 'Буксировка и перевозки',
    'Учебная езда': 'Учебная езда',
    'Перевозка пассажиров': 'Буксировка и перевозки',
    'Перевозка грузов': 'Буксировка и перевозки',
    'Дополнительные требования к движению электрических самокатов, велосипедов, малых электрических '
    'транспортных средств, гужевых повозок, а также прогону животных': 'Велосипеды и самокаты',
    'Обеспечение движения людей с нарушениями опорно-двигательного аппарата': 'Люди с инвалидностью',
    'Движение в транспортной колонне в условиях недостаточной видимости': 'Колонны и плохая видимость',
    'Дополнительные требования к движению беспилотных транспортных средств': 'Беспилотные автомобили',
}
# Полный перечень тем, которые может выдать генератор (кроме тех, что уже есть в practice_questions.jsonl):
# используется StudyAgent, чтобы не терять прогресс по темам сгенерированных вопросов как «неизвестную тему».
GENERATED_TOPICS = frozenset({'Дорожные знаки', 'Разметка', *SHORT_TOPICS.values()})


def extract_json(text):
    """Достаёт JSON из ответа модели: она иногда оборачивает его в ```json … ``` или добавляет пояснения."""
    text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text.strip())
    start = min((index for index in (text.find('{'), text.find('[')) if index >= 0), default=-1)
    if start < 0:
        raise ValueError('В ответе модели нет JSON.')
    value, _ = json.JSONDecoder().raw_decode(text[start:])
    return value


class QuizGenerator:
    def __init__(self, corpus, practice):
        self.corpus = corpus
        self.lock = Lock()
        self.topic_of_chapter = {}
        for item in practice:
            for rule_id in item['rule_ids']:
                rule = corpus.by_id.get(rule_id)
                if rule and 'kind' not in rule:
                    self.topic_of_chapter.setdefault(rule['chapter'], item['topic'])
        # Фрагменты для вопросов: основной текст Правил и описания знаков, без слишком коротких пунктов.
        self.passages = {}
        for index, chunk in enumerate(corpus.chunks):
            rule = corpus.by_id[chunk['rule_id']]
            if len(rule['text']) < MIN_PASSAGE:
                continue
            self.passages.setdefault(rule['id'], []).append(index)
        self.items = {}
        if STORE.is_file():
            for line in STORE.read_text(encoding='utf-8').splitlines():
                try:
                    item = json.loads(line)
                    self.items[item['id']] = item
                except (ValueError, KeyError):
                    continue

    def topic(self, rule):
        if rule.get('kind', '').startswith('sign'):
            return 'Дорожные знаки'
        if rule.get('kind', '').startswith('mark'):
            return 'Разметка'
        chapter = rule['chapter']
        return self.topic_of_chapter.get(chapter) or SHORT_TOPICS.get(chapter) or chapter

    def passage(self, rule_id, rng):
        """Случайный фрагмент пункта с соседним продолжением: длинные пункты дают разные вопросы."""
        indexes = self.passages[rule_id]
        start = rng.randrange(len(indexes))
        text = ''
        for index in indexes[start:]:
            if len(text) >= MAX_PASSAGE * 0.6:
                break
            text += ('\n' if text else '') + self.corpus.chunks[index]['text']
        return text[:MAX_PASSAGE]

    def pick_rules(self, exclude, count, rng, topic=None):
        """Пункты из разных глав, которых ученик ещё не видел; когда новые кончаются — любые.

        С указанной темой (Тренировка по темам) выбор идёт только из пунктов этой темы."""
        fresh = [rule_id for rule_id in self.passages if rule_id not in exclude]
        pool = fresh if len(fresh) >= count else list(self.passages)
        if topic:
            pool = [rule_id for rule_id in pool if self.topic(self.corpus.by_id[rule_id]) == topic]
            if not pool:
                # Тема не нашлась среди фрагментов (или их не осталось) — не повторяем весь корпус подряд.
                fresh_topic = [rule_id for rule_id in self.passages
                              if rule_id not in exclude and self.topic(self.corpus.by_id[rule_id]) == topic]
                pool = fresh_topic or [rule_id for rule_id in self.passages
                                       if self.topic(self.corpus.by_id[rule_id]) == topic]
            chosen = []
            options = list(pool)
            rng.shuffle(options)
            while len(chosen) < count and options:
                chosen.append(options.pop())
            return chosen
        by_chapter = {}
        for rule_id in pool:
            rule = self.corpus.by_id[rule_id]
            by_chapter.setdefault(self.topic(rule), []).append(rule_id)
        chapters = list(by_chapter)
        rng.shuffle(chapters)
        chosen = []
        while len(chosen) < count and chapters:
            for chapter in list(chapters):
                options = [rule_id for rule_id in by_chapter[chapter] if rule_id not in chosen]
                if not options:
                    chapters.remove(chapter)
                    continue
                chosen.append(rng.choice(options))
                if len(chosen) == count:
                    break
        return chosen

    def prompt(self, sources, lang):
        language = LANGUAGES.get(lang, LANGUAGES['ru'])
        blocks = '\n\n'.join(f'[{number}] {source["label"]}\n{source["text"]}'
                             for number, source in enumerate(sources, 1))
        return [{
            'role': 'system',
            'content': 'Ты составляешь экзаменационные вопросы по Правилам дорожного движения Республики Казахстан. '
                       'По каждому фрагменту составь ровно один вопрос с тремя вариантами ответа. Правильный ответ '
                       'должен прямо следовать из фрагмента; неправильные варианты — правдоподобные, но явно '
                       'противоречащие фрагменту. Спрашивай о практической ситуации или правиле водителя, а не о '
                       'номере пункта, главы или формулировке документа. Не используй варианты «все ответы верны» '
                       'или «нет правильного ответа». Все варианты одного стиля и примерно одной длины, чтобы '
                       'правильный не выделялся подробностью. Ничего не добавляй от себя: только то, что есть во '
                       'фрагменте. В пояснении не упоминай номера пунктов, глав и фрагментов: источник покажется '
                       'ученику отдельно. '
                       f'Пиши вопросы, варианты и пояснения на {language} языке. '
                       'Верни только JSON без Markdown: {"questions": [{"source": номер фрагмента, "question": "...", '
                       '"options": ["...", "...", "..."], "correct_index": 0, "explanation": "одно-два предложения '
                       'со ссылкой на смысл фрагмента"}]}.',
        }, {'role': 'user', 'content': blocks}]

    def validate(self, raw, sources, rng):
        items = raw.get('questions') if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            raise ValueError('Модель вернула вопросы в неожиданном формате.')
        result, used = [], set()
        for entry in items:
            if not isinstance(entry, dict):
                continue
            number, question = entry.get('source'), entry.get('question')
            options, correct = entry.get('options'), entry.get('correct_index')
            explanation = entry.get('explanation')
            if (type(number) is not int or not 1 <= number <= len(sources) or number in used
                    or not isinstance(question, str) or not 10 <= len(question.strip()) <= 400
                    or not isinstance(options, list) or not 3 <= len(options) <= 4
                    or not all(isinstance(option, str) and 1 <= len(option.strip()) <= 250 for option in options)
                    or len({option.strip().lower() for option in options}) != len(options)
                    or type(correct) is not int or not 0 <= correct < len(options)
                    or not isinstance(explanation, str) or not explanation.strip()):
                continue
            used.add(number)
            source = sources[number - 1]
            # Модели часто ставят правильный ответ первым: варианты перемешиваются на сервере.
            order = list(range(len(options)))
            rng.shuffle(order)
            result.append({
                'id': f'gen-{uuid.uuid4().hex[:12]}',
                'topic': source['topic'],
                'question': question.strip(),
                'options': [options[index].strip() for index in order],
                'correct_index': order.index(correct),
                'explanation': explanation.strip(),
                'rule_ids': [source['rule_id']],
            })
        return result

    def generate(self, model, exclude=(), lang='ru', count=ROUND_SIZE, seed=None, topic=None, rule_id=None):
        if not model.chat_model:
            raise ModelUnavailable(model.setup_notice or 'Для новых вопросов нужна языковая модель: '
                                                         'укажите ключ API в файле .env.')
        rng = random.Random(seed)
        exclude = {rule_id for rule_id in exclude if isinstance(rule_id, str)}
        if rule_id is not None:
            # Вопрос по конкретному пункту (например, по ссылке из ответа чата) — без подбора по теме.
            if rule_id not in self.passages:
                raise ValueError('По этому пункту нельзя составить вопрос.')
            picked = [rule_id]
        else:
            picked = self.pick_rules(exclude, count, rng, topic)
            if topic and not picked:
                raise ValueError(f'По теме «{topic}» не нашлось пунктов для вопросов.')
        sources = []
        for rule_id in picked:
            rule = self.corpus.by_id[rule_id]
            label = (f'Знак {rule["rule_number"]} «{rule.get("name", "")}»' if rule.get('kind') == 'sign'
                     else rule['chapter'] if rule.get('kind') else f'Пункт {rule["rule_number"]} · {rule["chapter"]}')
            sources.append({'rule_id': rule_id, 'topic': self.topic(rule), 'label': label,
                            'text': self.passage(rule_id, rng)})
        message = model.agent_message(self.prompt(sources, lang), [], max_tokens=6000)
        content = message.get('content')
        if isinstance(content, list):
            content = ''.join(part.get('text', '') if isinstance(part, dict) else str(part) for part in content)
        try:
            questions = self.validate(extract_json(content or ''), sources, rng)
        except ValueError as error:
            log.warning('Не удалось разобрать вопросы модели: %s', error)
            raise ModelUnavailable('Модель вернула вопросы в неожиданном формате. Попробуйте ещё раз.') from error
        # Порог — от того, сколько пунктов реально попало в запрос (picked), а не от изначально
        # запрошенного count: при фильтре по теме или по одному пункту пул может быть меньше count,
        # и тогда сравнение с count делало бы даже 100%-ный успех «слишком малым».
        if len(questions) < max(min(3, len(picked)), len(picked) // 2):
            raise ModelUnavailable('Модель составила слишком мало корректных вопросов. Попробуйте ещё раз.')
        with self.lock:
            for item in questions:
                self.items[item['id']] = item
            try:
                with STORE.open('a', encoding='utf-8', newline='\n') as file:
                    for item in questions:
                        file.write(json.dumps(item, ensure_ascii=False) + '\n')
            except OSError as error:
                log.warning('Не удалось сохранить новые вопросы: %s', error)
        return questions
