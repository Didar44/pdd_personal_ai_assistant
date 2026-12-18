"""Корпус ПДД и гибридный поиск: BM25 по леммам, TF-IDF по символьным n-граммам, эмбеддинги и RRF."""
import json
import logging
import math
import re
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# Kazakh letters are part of words: without them «қиылыс» would be cut to «иылыс». Russian text has none of them.
KAZAKH_LETTERS = 'әғқңөұүһі'
WORD = re.compile(rf'[а-я{KAZAKH_LETTERS}a-z0-9]+')
KAZAKH = re.compile(rf'[{KAZAKH_LETTERS}]', re.I)
STOP_WORDS = set('''или при это как где что кто для его она они когда если этот какой какие только нужно должен можно
надо пдд так такой такое такая также тоже чем мне меня мой моя был была было быть есть ещё еще уже вот там тут
по правилам правило правила ли же бы не нет да на за до от из под над про без вас вам ваш она оно они чтобы
сколько почему зачем значит означает считается делать'''.split())
# «знак 2.5», «табличка 7.13», «разметка 1.14.1», «линия 1.1» — запись Приложения 1 или 2 по номеру.
SIGN_QUERY = re.compile(r'\b(знак\w*|табличк\w*|разметк\w*|лини\w*)\s*(?:№\s*)?(\d+\.\d+(?:\.\d+)?[а-я]?)')
# Kazakh puts the number first: «2.5 белгісі», «7.21 тақтайшасы», «1.1 таңбасы», «1.1 сызығы».
SIGN_QUERY_KK = re.compile(r'(?<![\d.])(\d+\.\d+(?:\.\d+)?)\s*(белгі\w*|тақтайша\w*|кесте\w*|таңба\w*|сызы[қғ]\w*)')
# Вопрос о знаке или разметке (словами, номером или по виду, как в описании фото).
SIGN_INTENT = re.compile(r'\b(?:знак(?:и|а|ов|ом|у|ами|ах)?\b(?!\s+аварийн)|табличк\w*|разметк\w*|(?<!стоп-)лини[яиюей]\w*|сплошн\w*|прерывист\w*|зебр\w*|'
                         r'треугольн\w*|круг\w*|ромб\w*|квадрат\w*|прямоугольн\w*|восьмиуголь\w*|кайм\w*|'
                         r'надпис\w*|стрелк\w*|кирпич\w*|stop|стоп(?![-\w])|'
                         # Kazakh: белгі (but not «белгіленген» — «established»), тақтайша, таңба, сызық, кірпіш.
                         r'белгі(?!ле[нуй])\w*|тақтайша\w*|таңба\w*|сызы[қғ]\w*|кірпіш\w*)', re.I)
SUBITEM = re.compile(r'^\d+(?:-\d+)?\)\s')
# Записи Приложений 1–2: без слов о знаках они уступают пунктам Правил (вес appendix_weight).
APPENDIX_KINDS = ('sign', 'mark', 'sign-note', 'mark-note')
# «пункт 24», «п. 168-1». A dotted number («пункт 10.2») is Russian-style numbering, not a rule of this corpus.
RULE_NUMBER = re.compile(r'\b(?:пункт[а-я]*|п\.)\s*(\d+(?:-\d+)?)(?![.,]?\d)', re.I)
DEFINITION = re.compile(r'^(\d+(?:-\d+)?)\)\s*(.+?)\s+[-–—]\s+')
DEFINITION_QUERY = re.compile(r'\b(?:что такое|что значит|что означает|что называется|кто такой|кто такая|кто считается|'
                              r'что понимается под|определени\w*|термин\w*|понятие|отличает\w*|разниц\w*)\b')
# Разговорные слова и их формулировки в тексте Правил.
THESAURUS = {
    'аварийка': 'аварийная световая сигнализация', 'аварийку': 'аварийная световая сигнализация',
    'поворотник': 'световой указатель поворота', 'поворотники': 'световой указатель поворота',
    'назад': 'задний ход', 'задом': 'задний ход', 'встречка': 'встречное движение', 'встречку': 'встречное движение',
    'встречки': 'встречное движение', 'выпивший': 'опьянение', 'пьяный': 'опьянение', 'выпившим': 'опьянение',
    'трос': 'гибкая сцепка буксировка', 'тросе': 'гибкая сцепка буксировка', 'гололед': 'гололедица',
    'максималка': 'максимальная скорость', 'двор': 'жилая зона дворовая территория', 'дворе': 'жилая зона дворовая территория',
    'мигалка': 'проблесковый маячок', 'мигалкой': 'проблесковый маячок', 'скорая': 'специальный звуковой сигнал маячок',
    'зебра': 'пешеходный переход', 'зебре': 'пешеходный переход', 'зебру': 'пешеходный переход',
    'парковаться': 'стоянка', 'парковка': 'стоянка', 'припарковаться': 'стоянка', 'права': 'водительское удостоверение',
    'город': 'населенный пункт', 'городу': 'населенный пункт', 'городе': 'населенный пункт',
    'трасса': 'вне населенного пункта', 'трассе': 'вне населенного пункта', 'загородом': 'вне населенного пункта',
    'сигналить': 'звуковой сигнал', 'бибикать': 'звуковой сигнал', 'велик': 'велосипед', 'самокат': 'электрический самокат',
    'электросамокат': 'электрический самокат', 'электросамокате': 'электрический самокат',
    'грузовик': 'грузовой автомобиль', 'грузовика': 'грузовой автомобиль', 'ослепили': 'ослепление',
    'заглох': 'вынужденная остановка', 'заглохла': 'вынужденная остановка', 'легковушка': 'легковой автомобиль',
    'легковушке': 'легковой автомобиль', 'тачка': 'автомобиль', 'дтп': 'дорожно-транспортное происшествие',
    'авария': 'дорожно-транспортное происшествие', 'аварию': 'дорожно-транспортное происшествие',
    'пристегиваться': 'ремень безопасности пристегнутый',
    'рельсы': 'железнодорожные пути переезд', 'путях': 'железнодорожные пути переезд',
    # Допуск ТС и перечень неисправностей: разговорные слова → термины документа (добавлены вместе с ним).
    'дворники': 'стеклоочистители', 'дворников': 'стеклоочистители', 'лобовое': 'ветровое стекло',
    'лобовом': 'ветровое стекло', 'лобового': 'ветровое стекло', 'техосмотр': 'обязательный технический осмотр',
    'техосмотра': 'обязательный технический осмотр', 'учет': 'зарегистрированы регистрационные',
    'страховка': 'обязательное страхование ответственности', 'страховки': 'обязательное страхование ответственности',
    'огпо': 'обязательное страхование ответственности', 'резина': 'шины', 'резину': 'шины', 'резиной': 'шины',
    'лысая': 'остаточная высота рисунка протектора', 'лысой': 'остаточная высота рисунка протектора',
    'глушитель': 'система выпуска отработавших газов', 'мигалку': 'проблесковый маячок',
    'сирена': 'специальные звуковые сигналы', 'сирену': 'специальные звуковые сигналы',
    # Знаки по виду и в просторечии (описание фото от модели зрения тоже попадает сюда).
    'кирпич': 'въезд запрещен', 'кирпичом': 'въезд запрещен', 'stop': 'движение без остановки запрещено стоп-линия', 'восьмиугольник': 'движение без остановки запрещено',
    'восьмиугольный': 'движение без остановки запрещено', 'восьмиугольная': 'движение без остановки запрещено',
    'ромб': 'главная дорога', 'ромбом': 'главная дорога', 'перевернутый': 'уступите дорогу',
    'перевернутым': 'уступите дорогу', 'перевернутом': 'уступите дорогу',
    # Вопрос о смысле сигнала отвечается перечнями «сигналы … имеют следующие значения».
    'значит': 'значения', 'означает': 'значения', 'значат': 'значения', 'означают': 'значения',
}


def load_jsonl(filename):
    contents = (ROOT / 'data' / filename).read_text(encoding='utf-8')
    return [json.loads(line) for line in contents.splitlines() if line.strip()]


@lru_cache(maxsize=1)
def _morph():
    try:
        import pymorphy3
        return pymorphy3.MorphAnalyzer()
    except ImportError:
        return None


@lru_cache(maxsize=1)
def _snowball():
    try:
        import snowballstemmer
        return snowballstemmer.stemmer('russian')
    except ImportError:
        return None


@lru_cache(maxsize=200_000)
def normalize_word(word, mode='lemma'):
    """Приводит слово к нормальной форме: лемма, основа Snowball или префикс из 5 букв."""
    if word.isdecimal() or not re.search('[а-я]', word):
        return word
    if mode in ('lemma', 'lemma_prefix') and _morph():
        lemma = _morph().parse(word)[0].normal_form.replace('ё', 'е')
        # Префикс леммы склеивает однокоренные слова разных частей речи: обгон / обгонять.
        return lemma[:5] if mode == 'lemma_prefix' and len(lemma) > 5 else lemma
    if mode in ('lemma', 'snowball') and _snowball():
        return _snowball().stemWord(word)
    return word[:5] if len(word) > 5 else word


# Kazakh is often typed without its letters («кимге жол беру керек») or in Latin («kimge zhol beru kerek»).
# Words are compared by a skeleton that drops what such typing loses: қ = к, і = и = ы, ұ = ү = у, я = иа …
SKELETON = str.maketrans({'ә': 'а', 'ғ': 'г', 'қ': 'к', 'ң': 'н', 'ө': 'о', 'ұ': 'у', 'ү': 'у', 'һ': 'х', 'і': 'и',
                          'ы': 'и', 'й': 'и', 'э': 'е', 'ё': 'ио', 'ю': 'иу', 'я': 'иа', 'ц': 'тс', 'щ': 'ш',
                          'ъ': '', 'ь': ''})
LATIN = (('shch', 'ш'), ('sh', 'ш'), ('ch', 'ч'), ('zh', 'ж'), ('kh', 'х'), ('gh', 'г'), ('ng', 'н'), ('ts', 'тс'),
         ('a', 'а'), ('b', 'б'), ('c', 'с'), ('d', 'д'), ('e', 'е'), ('f', 'ф'), ('g', 'г'), ('h', 'х'), ('i', 'и'),
         ('j', 'ж'), ('k', 'к'), ('l', 'л'), ('m', 'м'), ('n', 'н'), ('o', 'о'), ('p', 'п'), ('q', 'к'), ('r', 'р'),
         ('s', 'с'), ('t', 'т'), ('u', 'у'), ('v', 'в'), ('w', 'у'), ('x', 'х'), ('y', 'и'), ('z', 'з'), ('á', 'а'),
         ('ǵ', 'г'), ('ı', 'и'), ('ń', 'н'), ('ó', 'о'), ('ú', 'у'), ('ý', 'у'), ('ä', 'а'), ('ö', 'о'), ('ü', 'у'),
         ('ç', 'ч'), ('ş', 'ш'))
# Question and everyday words that the text of the Rules lacks.
KAZAKH_EVERYDAY = ('неше қанша кімге кім қандай қайда қашан неге деген бола болады болама ма ме ба бе па пе керек '
                   'бар жоқ рұқсат маған саған мен сен біз сіз менің сенің жүргізуге жүргізу жастан жылдамдық '
                   'жылдамдықпен айыппұл көлік көлікті машина машинаны жолда жолға тоқтауға тұраққа қоюға '
                   'бере ала алады алама бермеу жазып айтып түсіндір көмектес').split()
LATIN_WORD = re.compile(r'[a-záǵıńóúýäöüçş]+')


RUSSIAN_LATIN = (('shch', 'щ'), ('sch', 'щ'), ('yo', 'ё'), ('yu', 'ю'), ('ya', 'я'), ('zh', 'ж'), ('kh', 'х'),
                 ('ts', 'ц'), ('ch', 'ч'), ('sh', 'ш'), *zip('abvgdezijklmnoprstufhcwxq', 'абвгдезийклмнопрстуфхцвхк'))


def russian_known(token):
    """pymorphy knows the word as Russian; a Latin word is tried as Russian transliteration («mozhno» → «можно»)."""
    morph = _morph()
    if not morph:
        return False
    if re.search('[а-я]', token):
        return morph.word_is_known(token)
    if not LATIN_WORD.fullmatch(token):
        return False
    for y in ('ы', 'й'):  # «y» is «ы» in «tolko golovnoy» → «й» after a vowel, «ы» elsewhere: try both
        word = token
        for latin, cyrillic in RUSSIAN_LATIN:
            word = word.replace(latin, cyrillic)
        word = re.sub(r'(?<=[аеиоуыэюяё])y', 'й', word).replace('y', y)
        if morph.word_is_known(word):
            return True
    return False


def skeleton(word):
    word = word.lower()
    if LATIN_WORD.fullmatch(word):
        for latin, cyrillic in LATIN:
            word = word.replace(latin, cyrillic)
    return word.replace('ё', 'е').translate(SKELETON)


@lru_cache(maxsize=1)
def kazakh_words():
    """Skeleton → the most frequent word of the official Kazakh text with it («кимге» → «кімге»)."""
    path = ROOT / 'data' / 'pdd_rules_kk.jsonl'
    if not path.is_file():
        return {}
    counts = Counter(WORD.findall(path.read_text(encoding='utf-8').lower())) + Counter(KAZAKH_EVERYDAY)
    words = {}
    for word, _ in counts.most_common():
        if not word.isdecimal() and re.search('[а-я]', word):
            words.setdefault(skeleton(word), word)
    return words


@lru_cache(maxsize=1)
def kazakh_prefixes():
    return {key[:5] for key in kazakh_words() if len(key) >= 5}


@lru_cache(maxsize=1024)
def kazakh_query(text):
    """The question in Kazakh letters if it is Kazakh, else None.

    With Kazakh letters the question is returned as is. Without them a word counts as Kazakh when its skeleton is a
    word of the official Kazakh text and pymorphy does not know it as Russian («керек», «жол»); words of both
    languages («беру», «не») count for neither. Two Kazakh words, or one in a short question with no Russian word,
    make the question Kazakh, and its words get their letters back from the Kazakh text.
    """
    text = text or ''
    if KAZAKH.search(text):
        return text
    words = kazakh_words()
    if not words:
        return None
    tokens = re.findall(r'[а-яёa-záǵıńóúýäöüçş]+', text.lower())
    kazakh = russian = 0
    for token in tokens:
        key = skeleton(token)
        known = russian_known(token)
        # An inflected form the text lacks («жастан» for «жасқа») is matched by its first five letters.
        if (key in words and len(key) > 2 or len(key) > 5 and key[:5] in kazakh_prefixes()) and not known:
            kazakh += 1
        elif known and key not in words and token not in STOP_WORDS:
            russian += 1
    if not (kazakh >= 2 and kazakh > russian or kazakh == 1 and not russian and len(tokens) <= 3):
        return None
    # Latin words the text lacks are still written in Cyrillic: the Kazakh index and embeddings expect it.
    return re.sub(r'[а-яёa-záǵıńóúýäöüçş]+', lambda match: words.get(skeleton(match[0])) or (
        skeleton(match[0]) if LATIN_WORD.fullmatch(match[0].lower()) else match[0]), text, flags=re.I)


def is_kazakh(text):
    """A Kazakh question: with Kazakh letters («бағдаршам деген не?»), without them or in Latin (kazakh_query)."""
    return kazakh_query(text or '') is not None


def best_mode():
    return 'lemma_prefix' if _morph() else 'prefix'


def terms(text, mode=None):
    mode = mode or best_mode()
    words = WORD.findall(text.lower().replace('ё', 'е'))
    result = []
    for word in words:
        if word in STOP_WORDS or not (len(word) > 2 or word.isdecimal()):
            continue
        normal = normalize_word(word, mode)
        if normal not in STOP_WORDS:
            result.append(normal)
    return result


def expand(question):
    """Добавляет к запросу формулировки Правил для разговорных слов."""
    words = WORD.findall(question.lower().replace('ё', 'е'))
    extra = [THESAURUS[word] for word in words if word in THESAURUS]
    return f"{question} {' '.join(extra)}" if extra else question


def char_ngrams(text, low=3, high=5):
    grams = Counter()
    for word in WORD.findall(text.lower().replace('ё', 'е')):
        if len(word) < 3 or word in STOP_WORDS:
            continue
        padded = f' {word} '
        for size in range(low, high + 1):
            for start in range(max(1, len(padded) - size + 1)):
                grams[padded[start:start + size]] += 1
    return grams


def chunk_rule(rule, max_chars=300):
    """Делит длинный пункт на подпункты. Вводная строка с двоеточием добавляется к каждому подпункту."""
    text = rule['text']
    if len(text) <= max_chars:
        return [text]
    lines = text.splitlines()
    header = lines[0] if lines[0].rstrip().endswith(':') else ''
    body = lines[1:] if header else lines
    units, current = [], []
    for line in body:
        if current and (SUBITEM.match(line) or not SUBITEM.match(current[0])):
            units.append('\n'.join(current))
            current = []
        current.append(line)
    if current:
        units.append('\n'.join(current))
    chunks, buffer = [], ''
    for unit in units:
        # Определения из п. 2 остаются отдельными фрагментами, короткие подпункты других пунктов склеиваются.
        if buffer and (rule['rule_number'] == '2' or len(buffer) + len(unit) > max_chars):
            chunks.append(buffer)
            buffer = ''
        buffer = f'{buffer}\n{unit}' if buffer else unit
    if buffer:
        chunks.append(buffer)
    return [f'{header}\n{chunk}' if header else chunk for chunk in chunks]


def load_signs(filename='pdd_signs.jsonl'):
    """Знаки и разметка (Приложения 1 и 2). К знакам добавляется описание внешнего вида для поиска по фото.

    The descriptions are Russian, as the vision model's photo descriptions: the Kazakh signs get none.
    """
    path = ROOT / 'data' / 'sign_appearance.json'
    looks = json.loads(path.read_text(encoding='utf-8')) if path.is_file() and filename == 'pdd_signs.jsonl' else {}
    signs = []
    for sign in load_jsonl(filename):
        look = next((looks[number] for number in sign.get('numbers', []) if number in looks), None) \
            if sign['kind'] == 'sign' else None
        if look:
            sign = {**sign, 'appearance': look,
                    'text': f"{sign['text']}\nКак выглядит (описание составителей, не текст Правил): {look}."}
        signs.append(sign)
    return signs


def find_numbered(corpus, question):
    """Запись о знаке или разметке, номер которой назван в вопросе: «знак 2.5», «разметка 1.14.1»."""
    match = SIGN_QUERY.search(question.lower())
    if match:
        kind, number = 'mark' if match[1].startswith(('разметк', 'лини')) else 'sign', match[2]
    else:
        match = SIGN_QUERY_KK.search(question.lower())
        if not match:
            return None
        kind, number = 'mark' if match[2].startswith(('таңба', 'сызы')) else 'sign', match[1]
    return corpus.by_number.get((kind, number)) if hasattr(corpus, 'by_number') else None


def find_named(corpus, question):
    """Знаки, названные в вопросе в кавычках: «Главная дорога», "Остановка запрещена"."""
    names = getattr(corpus, 'by_name', {})
    quoted = re.findall(r'[«"“]([^»"”]{3,80})[»"”]', question)
    return [names[key] for key in (name.lower().replace('ё', 'е').strip() for name in quoted) if key in names]


def rrf(rankings, k=60, weights=None):
    """Reciprocal Rank Fusion: объединяет ранжированные списки ID."""
    scores = defaultdict(float)
    for index, ranking in enumerate(rankings):
        weight = weights[index] if weights else 1.0
        for rank, key in enumerate(ranking):
            scores[key] += weight / (k + rank + 1)
    return sorted(scores, key=scores.get, reverse=True)


class Corpus:
    """Индекс фрагментов пунктов ПДД.

    method: 'bm25' (лексический), 'char' (символьные n-граммы), 'hybrid' (RRF лексических и, если задан
    embedder, плотного поиска). Параметры analyzer, chunking и expansion нужны для абляций в evaluate.py.
    """

    # Chosen on dev questions only (rag_test + rag_signs with typos, upper case, chatty prefix, translit, English,
    # Kazakh): lower-casing the embedder query did not help; dense-only below 30% known words fixed Kazakh/English;
    # the embedder also gets the thesaurus expansion («трос» → «гибкая сцепка буксировка»).
    dense_lower = 'caps'  # lower-case only questions typed in CAPS: on dev this fixed CAPS and hurt nothing else
    dense_only_below = 0.3
    dense_expand = True

    def __init__(self, analyzer=None, chunking=True, expansion=True, method='hybrid', embedder=None,
                 k1=1.5, b=0.75, weights=(1.0, 1.0, 5.0), chunk_chars=300, appendices=True, appendix_weight=0.3,
                 admission=True, kazakh=True, rules_file='pdd_rules.jsonl'):
        self.rules = load_jsonl(rules_file)
        # The same documents in Kazakh: pdd_rules_kk.jsonl → pdd_admission_kk.jsonl, pdd_signs_kk.jsonl.
        suffix = rules_file[len('pdd_rules'):]
        # Допуск ТС к эксплуатации и перечень неисправностей (тот же приказ № 534) ищутся как основной текст:
        # вопрос «можно ли ездить с лысой резиной» не о знаках, и эти записи не должны уступать пунктам Правил.
        if admission and (ROOT / 'data' / f'pdd_admission{suffix}').is_file():
            self.rules += load_jsonl(f'pdd_admission{suffix}')
        # Лексический индекс только по основному тексту: для вопросов не о знаках статистики BM25 и TF-IDF
        # остаются такими же, как без приложений. Фрагменты основного текста идут первыми, номера совпадают.
        self.main = None
        if appendices and (ROOT / 'data' / f'pdd_signs{suffix}').is_file():
            self.main = Corpus(analyzer, chunking, expansion, method, None, k1, b, weights, chunk_chars,
                               appendices=False, admission=admission, kazakh=False, rules_file=rules_file)
            self.rules += load_signs(f'pdd_signs{suffix}')
        self.by_id = {rule['id']: rule for rule in self.rules}
        self.appendix_weight = appendix_weight
        self.by_number = {}
        for rule in self.rules:
            for number in rule.get('numbers', []):
                self.by_number.setdefault((rule['kind'], number), rule)
        self.by_name = {rule['name'].lower().replace('ё', 'е'): rule for rule in self.rules
                        if rule.get('kind') == 'sign' and rule.get('name')}
        self.analyzer = analyzer or best_mode()
        self.chunking, self.expansion, self.method = chunking, expansion, method
        self.embedder, self.k1, self.b = embedder, k1, b
        self.weights = dict(zip(('bm25', 'char', 'dense'), weights))
        self.chunks = []
        for rule in self.rules:
            parts = chunk_rule(rule, chunk_chars) if chunking else [rule['text']]
            for position, text in enumerate(parts):
                body = text.split('\n', 1)[-1]
                definition = DEFINITION.match(body) if rule['rule_number'] == '2' else None
                self.chunks.append({
                    'rule_id': rule['id'], 'position': position, 'text': text,
                    'term': definition[2].lower().replace('ё', 'е') if definition else None,
                })
        self._build_bm25()
        self._build_char()
        self._vectors = None
        self.last_error = None
        # The official Kazakh text of the Rules (same numbers): a question in Kazakh is searched there. Words are cut to
        # 5-letter prefixes (pymorphy knows only Russian); the Russian thesaurus does not apply.
        self.kazakh = None
        if kazakh and rules_file == 'pdd_rules.jsonl' and (ROOT / 'data' / 'pdd_rules_kk.jsonl').is_file():
            self.kazakh = Corpus('prefix', chunking, False, method, embedder, k1, b, weights, chunk_chars,
                                 appendices=appendices, appendix_weight=appendix_weight, admission=admission,
                                 kazakh=False, rules_file='pdd_rules_kk.jsonl')
            # With embeddings, only they rank the Kazakh text: on the Kazakh dev set (data/rag_kazakh_dev.jsonl,
            # qa/kazakh_variants.py) prefix-based lexical rankings added noise (Hit@1 0.70 hybrid vs 0.80 dense).
            # Without embeddings the lexical rankings remain the fallback.
            self.kazakh.dense_only_below = float('inf')
            self.kazakh.dense_expand = False

    # --- BM25 ---------------------------------------------------------------------------------
    def _build_bm25(self):
        self.postings = []
        self.frequency = Counter()
        for chunk in self.chunks:
            rule = self.by_id[chunk['rule_id']]
            words = terms(f"{rule['chapter']} {chunk['text']}", self.analyzer)
            counts = Counter(words)
            self.postings.append((len(words), counts))
            self.frequency.update(counts.keys())
        self.average_length = sum(length for length, _ in self.postings) / len(self.postings)

    def bm25_scores(self, query):
        words = set(terms(query, self.analyzer))
        size = len(self.postings)
        scores = []
        for length, counts in self.postings:
            score = 0.0
            norm = self.k1 * (1 - self.b + self.b * length / self.average_length)
            for word in words:
                count = counts.get(word)
                if count:
                    frequency = self.frequency[word]
                    idf = math.log1p((size - frequency + 0.5) / (frequency + 0.5))
                    score += idf * count * (self.k1 + 1) / (count + norm)
            scores.append(score)
        return scores

    # --- TF-IDF по символьным n-граммам -------------------------------------------------------
    def _build_char(self):
        grams = [char_ngrams(f"{self.by_id[c['rule_id']]['chapter']} {c['text']}") for c in self.chunks]
        document_frequency = Counter()
        for counts in grams:
            document_frequency.update(counts.keys())
        size = len(grams)
        self.char_idf = {gram: math.log((1 + size) / (1 + df)) + 1 for gram, df in document_frequency.items()}
        self.char_vectors = [self._char_vector(counts) for counts in grams]

    def _char_vector(self, counts):
        vector = {gram: (1 + math.log(count)) * self.char_idf.get(gram, 0) for gram, count in counts.items()}
        length = math.sqrt(sum(value * value for value in vector.values())) or 1
        return {gram: value / length for gram, value in vector.items() if value}

    def char_scores(self, query):
        vector = self._char_vector(char_ngrams(query))
        return [sum(weight * document.get(gram, 0) for gram, weight in vector.items())
                for document in self.char_vectors]

    # --- Плотный поиск ------------------------------------------------------------------------
    def dense_scores(self, query):
        if self._vectors is None:
            self._vectors = self.embedder.embed_documents([self.document_text(c) for c in self.chunks])
        query_vector = self.embedder.embed_query(query)
        return [sum(a * b for a, b in zip(vector, query_vector)) for vector in self._vectors]

    def document_text(self, chunk):
        return f"{self.by_id[chunk['rule_id']]['chapter']}\n{chunk['text']}"

    def known_share(self, question):
        """Share of the question's words that occur in the Rules: ~1 for Russian, ~0 for English, Kazakh, translit."""
        if getattr(self, 'vocabulary', None) is None:
            self.vocabulary = {term for chunk in self.chunks for term in terms(chunk['text'], self.analyzer)}
            self.vocabulary |= set(terms(' '.join(THESAURUS), self.analyzer))
        words = list(dict.fromkeys(terms(question, self.analyzer)))
        return sum(word in self.vocabulary for word in words) / len(words) if words else 1.0

    # --- Ранжирование -------------------------------------------------------------------------
    def rank_chunks(self, scores):
        order = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
        return [index for index in order if scores[index] > 0]

    def to_rules(self, chunk_order, limit):
        seen, result = set(), []
        for index in chunk_order:
            chunk = self.chunks[index]
            if chunk['rule_id'] in seen:
                continue
            seen.add(chunk['rule_id'])
            result.append((chunk['rule_id'], index))
            if len(result) == limit:
                break
        return result

    def definition_chunks(self, query):
        """Для вопросов-определений находит фрагменты п. 2, термин которых совпадает с леммами запроса."""
        match = DEFINITION_QUERY.search(query.lower())
        if not match:
            return []
        # Полные леммы: префиксы склеили бы «светофор» и «светоотражающий».
        mode = 'lemma' if self.analyzer.startswith('lemma') else self.analyzer
        service = set(terms('отличаться разница термин определение понятие правило называться пониматься', mode))
        wanted = set(terms(query, mode)) - service
        # Words before «что такое …» («слушай, сдаю на права через неделю: …») are not part of the question.
        tail = set(terms(query[match.start():], mode)) - service
        hits = []
        for index, chunk in enumerate(self.chunks):
            if chunk['term']:
                # Термин должен целиком встретиться в вопросе; пояснение в скобках не учитывается.
                term = set(terms(re.sub(r'\(.*?\)', ' ', chunk['term']), mode))
                # Термин покрывает хотя бы половину значимых слов: «жест регулировщика» — не вопрос об определении.
                if term and term <= wanted and 2 * len(term) >= min(len(wanted), len(tail) or len(wanted)):
                    hits.append((len(term), -len(chunk['term']), index))
        return [index for *_, index in sorted(hits, reverse=True)]

    def search_passages(self, question, limit=5, dense_query=None):
        """Возвращает до limit пунктов вида {**rule, 'passage': фрагмент, на который пришёлся поиск}.

        dense_query — текст для эмбеддинга (вопрос как его ввёл пользователь); лексика ищет по question.
        """
        kazakh = kazakh_query(question) if self.kazakh is not None else None
        if kazakh is not None:
            self.kazakh.last_error = self.last_error
            # Kazakh typed without its letters is searched with them restored: the index has the official spelling.
            dense = kazakh_query(dense_query) or dense_query if dense_query else None
            found = self.kazakh.search_passages(kazakh, limit, dense if dense_query else None)
            self.last_error = self.kazakh.last_error  # a dense failure must be visible on the main corpus too
            return found
        query = expand(question) if self.expansion else question
        explicit = RULE_NUMBER.findall(question)
        about_signs = bool(SIGN_INTENT.search(question))
        lexical = self if about_signs or self.main is None else self.main
        rankings, weights = [], []
        if self.method in ('bm25', 'hybrid') and (self.method != 'hybrid' or self.weights['bm25']):
            rankings.append(lexical.rank_chunks(lexical.bm25_scores(query)))
            weights.append(self.weights['bm25'])
        if self.method in ('char', 'hybrid') and (self.method != 'hybrid' or self.weights['char']):
            rankings.append(lexical.rank_chunks(lexical.char_scores(query)))
            weights.append(self.weights['char'])
        if self.method in ('dense', 'hybrid') and self.embedder:
            try:
                text = dense_query or question
                if self.dense_lower is True or (self.dense_lower == 'caps' and text.isupper()):
                    text = text.lower()
                text = expand(text) if self.dense_expand else text
                rankings.append(self.rank_chunks(self.dense_scores(text)))
                weights.append(self.weights['dense'])
                if self.method == 'hybrid' and self.known_share(question) < self.dense_only_below:
                    # Lexical rankings of a question in another language or script are noise: trust the embeddings.
                    rankings, weights = rankings[-1:], weights[-1:]
            except Exception as error:  # noqa: BLE001 — any embedder failure: fall back to lexical, never fail the search
                # Без эмбеддингов поиск остаётся лексическим, но причина должна быть видна в журнале сервера.
                if repr(error) != repr(self.last_error):
                    logging.getLogger('pdd.search').warning('Плотный поиск недоступен, используется лексический: %r', error)
                self.last_error = error
        order = rankings[0] if len(rankings) == 1 else rrf(rankings, weights=weights)
        if self.main is not None and not about_signs:
            # Без слов о знаках и разметке записи приложений уступают пунктам Правил (вес подобран на dev).
            score = {index: 1 / (61 + rank) * (self.appendix_weight if self.by_id[self.chunks[index]['rule_id']].get('kind')
                                               in APPENDIX_KINDS else 1.0) for rank, index in enumerate(order)}
            order = sorted(order, key=score.get, reverse=True)
        definitions = self.definition_chunks(question)
        if definitions:
            order = definitions[:1] + [index for index in order if index != definitions[0]]
        numbered = find_numbered(self, question)
        wanted = [numbered['id']] if numbered else [f'pdd-ru-{number}' for number in explicit]
        wanted += [rule['id'] for rule in find_named(self, question)]
        first = [i for key in dict.fromkeys(wanted) if key in self.by_id
                 for i, c in enumerate(self.chunks) if c['rule_id'] == key]
        if first:
            order = first + [index for index in order if index not in first]
        return [{**self.by_id[rule_id], 'passage': self.chunks[index]['text']}
                for rule_id, index in self.to_rules(order, limit)]

    def search(self, question, limit=5, dense_query=None):
        return self.search_passages(question, limit, dense_query)
