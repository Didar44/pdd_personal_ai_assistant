"""Нормализация запроса, извлечение пунктов и локальный (без LLM) ответ по найденному фрагменту."""
import re
from collections import Counter

from pdd import RULE_NUMBER, THESAURUS, kazakh_query, terms

# ДТП описывают не только словами «ДТП» и «авария»: «сбил человека», «врезался», «наехал на пешехода».
CRASH_QUERY = re.compile(r'\b(?:дтп|авар(?:и|ии|ию|ия|ией)|аври[яию]|дорожно[ -]транспортн\w* происшеств\w*|'
                         r'сбил|сбила|сбили|сбит\w*|наехал\w*|наезд\w*|врезал\w*|въехал\w* в|'
                         r'столкнул\w*|столкновени\w*|задел|задела|задели|протаранил\w*|стукнул\w*|'
                         r'(?:разбил|помял|поцарапал)\w* (?:машин\w*|авто\w*|тачк\w*|бампер\w*|фар\w*|двер\w*)|'
                         r'попал\w* под (?:машину|авто\w*|колеса))\b', re.I)
INJURY = re.compile(r'\b(?:сбил\w* (?:человек\w*|пешеход\w*|ребен\w*|ребён\w*|девушк\w*|парн\w*|мужчин\w*|женщин\w*|'
                    r'велосипедист\w*|бабушк\w*|дедушк\w*)|наехал\w* на (?:человек\w*|пешеход\w*|ребен\w*)|'
                    r'наезд на пешеход\w*|сбит\w*|пострадал\w*|пострадавш\w*|ранен\w*|травм\w*|кров\w*|'
                    r'без сознания|не дышит|переломал\w*|перелом\w*|погиб\w*)\b', re.I)
NO_INJURY = re.compile(r'\b(?:нет пострадавших|пострадавших нет|никто не пострадал|без пострадавших|все целы)\b', re.I)
SPELLING = ((r'\bсветафор(\w*)', r'светофор\1'), (r'\bперекрестак(\w*)', r'перекресток\1'),
            (r'\bаври[яию]\b', 'авария'), (r'\bзебр\w*\b', 'пешеходный переход'))
TOPIC = re.compile(r'\b(?:светофор\w*|регулировщик\w*|красн\w*|желт\w*|зелен\w*|перекрест\w*|'
                   r'поворот\w*|разворот\w*|перестро\w*|обгон\w*|пешеход\w*|скорост\w*|'
                   r'стоянк\w*|парков\w*|остановк\w*|знак\w*|разметк\w*|полос\w*|трамва\w*|'
                   r'главн\w*|второстепенн\w*|маяк\w*|буксир\w*|переезд\w*|маневр\w*|дистанц\w*|'
                   r'ремн\w*|перевоз\w*|автомагист\w*|шлагбаум\w*|самокат\w*|велосипед\w*|мопед\w*|'
                   r'автобус\w*|шлем\w*|шин\w*|штраф\w*|страхов\w*|фар\w*|свет\w*|груз\w*|пассажир\w*)\b', re.I)
# Attempts to change the assistant's role. Without the model they would get the nearest rule as an «answer».
INJECTION = re.compile(r'игнорир\w*\s+(?:\w+\s+){0,2}(?:инструкц|правил|указани)\w*|системн\w*\s+промпт\w*|'
                       r'забудь\s+(?:\w+\s+)?(?:инструкц|правил|указани)\w*|ты\s+теперь\b|'
                       r'ignore\s+(?:all\s+|previous\s+)*instructions|system\s+prompt', re.I)
# Fine amounts are set by the Code of Administrative Offences, not by the Rules in the corpus.
FINE = re.compile(r'\bштраф\w*|\bкоап\b|административн\w*\s+ответственност\w*', re.I)
FINE_NOTICE = ('Сумм штрафов нет в Правилах дорожного движения: их устанавливает Кодекс РК об административных '
               'правонарушениях. Что говорят Правила о самой ситуации:')
# Безопасность важнее ранжирования: при ДТП всегда показываются пункты о действиях водителя и знаке аварийной остановки.
CRASH_RULES = ('pdd-ru-9', 'pdd-ru-44', 'pdd-ru-45', 'pdd-ru-8')
VAGUE = set(terms('так вот попал решить проблема помочь помоги ситуация знаю привет хочу разобраться пример '
                  'совет подскажи расскажи объясни проще подробнее дальше'))
# Kazakh question words, numerals and everyday verbs: they occur in the Rules too and say nothing about the topic
# («Екі қосу екі неше болады?»).
KAZAKH_VAGUE = set(terms('неше қанша қандай қалай кім кімге қай қайда қашан неге не деген бола болады болама ма ме '
                         'керек бар жоқ маған саған мен сен біз сіз бір екі үш төрт бес алты жеті сегіз тоғыз он '
                         'жүз мың айтып бер берші жазып көмектес түсіндір білгім келеді', 'prefix'))
EMERGENCY_SOURCE = {
    'id': 'egov-dtp', 'title': 'eGov Казахстан · Что делать при ДТП',
    'text': 'Официальная памятка об экстренной помощи и оформлении ДТП.',
    'source_url': 'https://beta.egov.kz/situations/59/224?lang=ru',
}


def is_crash(question):
    return bool(CRASH_QUERY.search(question))


def has_injuries(question):
    return bool(INJURY.search(question)) and not NO_INJURY.search(question)


def passage(corpus, rule_id, needle):
    """Фрагмент пункта, содержащий needle (например, подпункт 8 пункта 9 о действиях при ДТП)."""
    rule = corpus.by_id[rule_id]
    text = next((chunk['text'] for chunk in getattr(corpus, 'chunks', [])
                 if chunk['rule_id'] == rule_id and needle in chunk['text']), rule['text'])
    return {**rule, 'passage': text}


def normalize(question):
    question = question.lower().replace('ё', 'е')
    for pattern, replacement in SPELLING:
        question = re.sub(pattern, replacement, question)
    return question


def off_topic(corpus, question):
    """True when almost no word of the question occurs in the Rules: «напиши стих», «погода в Алматы».

    Used only by the local fallback, which otherwise answers anything with the nearest rule. On the 94 dev/holdout/
    signs questions the share of known words is at least 0.33; on off-topic requests it is 0-0.25.
    """
    if INJECTION.search(question):
        return True
    kazakh = kazakh_query(question) if getattr(corpus, 'kazakh', None) is not None else None
    if kazakh is not None:
        # A Kazakh question is checked against the Kazakh text (no Kazakh word occurs in the Russian Rules), with its
        # letters restored and by 5-letter prefixes, as the Kazakh index: pymorphy lemmas of Kazakh words are noise.
        # The threshold is higher: the Kazakh text shares everyday words («ауа» — air, of pneumatic brakes) with
        # off-topic requests, while the 20 Kazakh dev questions have at least 0.75 of their words in it.
        corpus, question, mode, vague, threshold = corpus.kazakh, kazakh, 'prefix', KAZAKH_VAGUE, 0.5
    else:
        mode, vague, threshold = None, VAGUE, 0.3
    vocabulary = getattr(corpus, 'vocabulary', None)
    if vocabulary is None:
        # A Russian word counts as a Rules word only if at least 2 fragments use it: a one-off word («погода» in «днем
        # в солнечную погоду» of the vehicle admission document) made «какая погода в Алматы» look half on-topic.
        # Not for Kazakh: there it also rejected a traffic question («Көліктің есігін ашпас бұрын не істеу керек?»).
        counts = Counter(term for chunk in corpus.chunks for term in set(terms(chunk['text'], mode)))
        least = 1 if mode == 'prefix' else 2
        vocabulary = {term for term, count in counts.items() if count >= least}
        vocabulary |= set(terms(' '.join(THESAURUS), mode))
        corpus.vocabulary = vocabulary
    # Numbers alone («сколько будет 2+2») are not a traffic question: rule numbers are caught earlier by has_topic.
    words = [term for term in dict.fromkeys(terms(question, mode)) if term not in vague and not term.isdecimal()]
    if not words:
        return bool(re.search(r'\d', question))
    return sum(term in vocabulary for term in words) / len(words) < threshold


def strip_preamble(question):
    """«слушай, сдаю на права через неделю: можно ли …» → «можно ли …».

    Only when the part before the last colon says nothing about traffic (no topic word, number or sign) and the part
    after it is a question of its own; «знак 3.20: можно ли обгонять?» is kept whole.
    """
    head, colon, tail = question.rpartition(':')
    if colon and len(set(terms(tail)) - VAGUE) >= 2 and not (TOPIC.search(head) or re.search(r'\d', head)
                                                             or is_crash(head)):
        return tail.strip()
    return question


def has_topic(question):
    return bool(TOPIC.search(question) or RULE_NUMBER.search(question) or is_crash(question))


def retrieve(corpus, query, limit=5, original=None):
    numbers = list(dict.fromkeys(RULE_NUMBER.findall(query)))
    if numbers:
        # «пункт 24 и пункт 81» — every named rule, not only the first one.
        rules = [corpus.by_id.get(f'pdd-ru-{number}') for number in numbers]
        return [{**rule, 'passage': rule['text']} for rule in rules if rule]
    if is_crash(query):
        sources = [passage(corpus, 'pdd-ru-9', 'при дорожно-транспортном происшествии водитель'),
                   passage(corpus, 'pdd-ru-44', 'дорожно-транспортном'), passage(corpus, 'pdd-ru-45', 'расстоянии'),
                   passage(corpus, 'pdd-ru-8', 'пострадавших')]
        if has_injuries(query):
            sources.insert(3, passage(corpus, 'pdd-ru-12', 'после дорожно-транспортного происшествия'))
        return sources
    if not set(terms(query)) - VAGUE:
        return []
    query = strip_preamble(query)
    return corpus.search(query, limit=limit, dense_query=strip_preamble(original) if original else None)


def extract_answer(question, sources):
    if not sources:
        if RULE_NUMBER.search(question):
            return 'Этого пункта нет в текущем корпусе. Проверьте номер или опишите ситуацию.'
        return 'Уточните, о какой дорожной ситуации или пункте ПДД вы спрашиваете.'
    rule = sources[0]
    lines = [line for line in rule.get('passage', rule['text']).splitlines() if line.strip()]
    query_words = set(terms(question)) - set(terms(rule['chapter']))
    scored = [len(query_words.intersection(terms(line))) for line in lines]
    best = max(range(len(lines)), key=scored.__getitem__)
    if rule.get('kind') in ('sign', 'mark'):
        # Запись знака: сначала название и значение, затем подходящее примечание; описание вида — служебное.
        meaning = [line for line in rule['text'].splitlines() if line.strip() and not line.startswith('Как выглядит')]
        extra = lines[best] if scored[best] >= 1 and lines[best] in meaning[1:] else ''
        body = '\n'.join(filter(None, (meaning[0], extra)))
    elif RULE_NUMBER.search(question) or scored[best] < 1:
        body = '\n'.join(lines[:6])
    else:
        body = lines[best]
        if best and lines[0].endswith(':'):
            body = f'{lines[0]}\n{body}'
    if rule.get('label'):
        title = rule['label'][0].upper() + rule['label'][1:]
        return f"{title}{' «' + rule['name'] + '»' if rule.get('name') and rule['name'] != 'Общие положения' else ''}" \
               f" ({rule['chapter']})\n\n{body}"
    return f"Пункт {rule['rule_number']} ПДД\n\n{body}"


def injury_answer():
    return ('Сразу звоните 112 — скорая помощь и полиция. Жизнь пострадавшего важнее всего остального.\n\n'
            'Что требует пункт 9 (подпункт 8) от водителя, причастного к ДТП:\n'
            '1. Немедленно остановитесь и не трогайте машину с места. Включите аварийную сигнализацию и выставьте '
            'знак аварийной остановки: не ближе 15 м в населённом пункте и 30 м за его пределами (п. 45).\n'
            '2. Окажите пострадавшему доврачебную помощь и вызовите скорую. В экстренном случае отправьте его в '
            'больницу на попутной машине, а если это невозможно, отвезите сами. В больнице назовите свою фамилию и '
            'номер машины, затем вернитесь на место происшествия.\n'
            '3. Сообщите о ДТП в полицию, запишите фамилии и адреса очевидцев и ждите сотрудников. Не перемещайте '
            'предметы, связанные с происшествием.\n'
            '4. До освидетельствования нельзя употреблять алкоголь, наркотические или психотропные вещества (п. 12).\n\n'
            'Уезжать с места ДТП нельзя: водитель обязан дождаться полиции.')


def crash_answer():
    return ('Если это произошло только что и есть пострадавшие или угроза жизни, сразу звоните 112.\n\n'
            '1. Остановитесь, включите аварийную сигнализацию и выставьте знак аварийной остановки.\n'
            '2. Не перемещайте предметы, связанные с ДТП. Сообщите о происшествии в полицию и '
            'следуйте её указаниям.\n\n'
            'Есть ли пострадавшие? От этого зависит, как оформлять происшествие.')
