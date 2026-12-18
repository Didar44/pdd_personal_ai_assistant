import argparse
import hashlib
import json
import re
from datetime import date
from html import unescape
from pathlib import Path

from pdd import ROOT

SOURCE_URL = 'https://old.adilet.zan.kz/rus/docs/V2300033003'
SOURCE_URL_KK = 'https://old.adilet.zan.kz/kaz/docs/V2300033003'
SOURCE_DIR = ROOT / 'data' / 'source'
SNAPSHOT = SOURCE_DIR / 'adilet-534-ru.html'
SNAPSHOT_KK = SOURCE_DIR / 'adilet-534-kk.html'
MANIFEST = SOURCE_DIR / 'manifest.json'

# The official Kazakh text of the same order has the same rule numbers; only the markup words differ.
LANGUAGES = {
    'ru': {'start': r'Правила дорожного движения', 'end': 'Приложение 1 к Правилам<br>',
           'chapter': r'Глава\s+(\d+)\.\s+(.+)', 'excluded': r'Исключ[её]н', 'footnote': 'Сноска.',
           'appendix': r'Приложение\s+1 к Правилам', 'url': SOURCE_URL},
    'kk': {'start': r'Жол жүрісі қағидалары', 'end': 'Жол жүрісі қағидаларына<br>1-қосымша',
           'chapter': r'(\d+)\s*-\s*тарау\.\s*(.+)', 'excluded': r'[Аа]лып тасталды', 'footnote': 'Ескерту.',
           'appendix': r'қағидаларына\s+1-қосымша', 'url': SOURCE_URL_KK},
}


def plain_text(fragment):
    text = unescape(re.sub(r'<[^>]*>', ' ', fragment))
    text = re.sub(r'\s+', ' ', text).strip()
    return re.sub(r' +([,.;:])', r'\1', text)


def extract_rules(html, snapshot_date, language='ru'):
    markup = LANGUAGES[language]
    start = re.search(rf'<h3\b[^>]*>\s*{markup["start"]}\s*</h3>', html, re.I)
    end = html.find(markup['end'], start.end()) if start else -1
    if end < 0:
        raise ValueError('В документе не найдены границы основного текста Правил.')

    rules = []
    chapter = current = None
    last = (0,)
    block = r'<(h3|p)\b([^>]*)>(.*?)</\1>'
    for tag, attributes, body in re.findall(block, html[start.end():end], re.I | re.S):
        if re.search(r'''\bclass=["'][^"']*\bnote\b''', attributes, re.I):
            continue
        text = plain_text(body)
        if tag.lower() == 'h3':
            chapter = re.fullmatch(markup['chapter'], text)
            current = None
            continue
        if not chapter or not text or text.startswith(markup['footnote']):
            continue
        numbered = re.fullmatch(r'(\d+(?:-\d+)?)\.\s+(.+)', text)
        order = tuple(int(part) for part in numbered[1].split('-')) if numbered else None
        if numbered and current and rules and order <= last:
            # Rule numbers only grow: «1. көлік құралдарына – 60 км» inside п. 73 of the Kazakh text is a
            # sub-item typed as «1.» instead of «1)», not rule 1.
            current['text'] += f'\n{numbered[1]}) {numbered[2]}'
            continue
        if numbered:
            number, content = numbered.groups()
            last = order
            current = None
            if re.match(markup['excluded'], content):
                continue
            anchor = re.search(r'''\bid=["']([^"']+)["']''', attributes)
            current = {
                'id': f'pdd-{language}-{number}',
                'chapter_number': int(chapter[1]),
                'chapter': chapter[2],
                'rule_number': number,
                'language': language,
                'text': content,
                'source_url': f'{markup["url"]}#{anchor[1]}' if anchor else markup['url'],
                'snapshot_date': snapshot_date,
            }
            rules.append(current)
        elif current and not re.search(markup['appendix'], text):
            current['text'] += '\n' + text

    if len(rules) < 50 or len({rule['id'] for rule in rules}) != len(rules):
        raise ValueError('Корпус слишком мал или содержит повторяющиеся номера. Проверьте HTML.')
    return rules


def extract_rules_kk(html, snapshot_date, russian):
    """The Kazakh text of the Rules: the same rule numbers as the Russian one, or the snapshots are of different editions."""
    rules = extract_rules(html, snapshot_date, 'kk')
    numbers, expected = [rule['rule_number'] for rule in rules], [rule['rule_number'] for rule in russian]
    if numbers != expected:
        missing, extra = sorted(set(expected) - set(numbers)), sorted(set(numbers) - set(expected))
        raise ValueError(f'Нумерация казахского текста не совпадает с русским: нет {missing}, лишние {extra}.')
    for rule in rules:
        # «23-тармақ» is how a rule is cited in Kazakh («п. 23» in Russian).
        rule['label'] = f"{rule['rule_number']}-тармақ"
    return rules


# --- Приложения 1 и 2: дорожные знаки и разметка ------------------------------------------------
SIGN_NUMBER = r'\d+\.\d+(?:\.\d+)?[а-я]?'
# Абзац о знаке или линии разметки: «2.5 "…"», «1.11.1, 1.11.2 "…"», «1.4.1 - 1.4.6 "…"», «1.14.1, 1.14.2 ("зебра") - …».
ENTRY = re.compile(rf'^({SIGN_NUMBER}(?:\.?\s*(?:,|-|–|и|және)\s*{SIGN_NUMBER})*)\.?\s*(?=["“«(\-–]|$)')
# Per language: (вид, начало приложения, конец текстовой части, подпись одного номера, нескольких), the chapter heading,
# paragraphs to skip, «Знак 2.5 может…» / «2.5 белгісі…» that continues a sign, and how labels are written.
APPENDIX_MARKUP = {
    'ru': {'appendices': (('sign', 'Приложение 1 к Правилам<br>', 'Рис. 2', 'знак', 'знаки'),
                          ('mark', 'Приложение 2 к Правилам', 'Рисунок 3', 'разметка', 'разметка')),
           'chapter': r'Глава\s+(\d+)\.\s+(.+)', 'skip': ('Сноска.', 'Примечание. Нумерация'),
           'mentioned': rf'(?:Знак|Табличка)\s+({SIGN_NUMBER})(?!\s*(?:,|-|–|и)\s*\d)',
           'continues': r'Знак\s+[а-я]', 'url': SOURCE_URL, 'prefix': 'pdd',
           'one': '{word} {first}', 'range': '{word} {first}–{last}', 'list': '{word} {lead}',
           'appendix': 'Приложение {appendix}. {name}', 'note': 'прил. {appendix}, гл. {chapter}',
           'note_number': 'гл. {chapter}', 'note_name': 'Общие положения'},
    'kk': {'appendices': (('sign', 'қағидаларына<br>1-қосымша', '2-сурет. ЖОЛ', 'белгісі', 'белгілері'),
                          ('mark', 'қағидаларына<br>2-қосымша', '3-сурет. ЖОЛ', 'таңбасы', 'таңбалары')),
           'chapter': r'(\d+)\s*-\s*тарау\.\s*(.+)', 'skip': ('Ескерту.', 'Ескертпе.'),
           'mentioned': rf'({SIGN_NUMBER})\s+(?:белгісі|тақтайшасы|кестесі)\b',
           'continues': r'Белгі\s+[а-яәғқңөұүһі]', 'url': SOURCE_URL_KK, 'prefix': 'pdd-kk',
           'one': '{first} {word}', 'range': '{first}–{last} {word}', 'list': '{lead} {word}',
           'appendix': '{appendix}-қосымша. {name}', 'note': '{appendix}-қосымша, {chapter}-тарау',
           'note_number': '{chapter}-тарау', 'note_name': 'Жалпы ережелер'},
}


def sign_numbers(lead, text=''):
    """Номера из начала абзаца и из пар «4.1.2 "Движение направо"»; диапазон 1.4.1 - 1.4.6 разворачивается."""
    numbers = []
    for part in re.split(r'\s*(?:,|\bи\b|\bжәне\b)\s*', lead):
        # «1.4.1 - 1.4.6»; the Kazakh text also writes «5.19.1. - 5.19.3.».
        span = re.fullmatch(rf'(\d+(?:\.\d+)*)\.(\d+)\.?\s*[-–]\s*(\d+(?:\.\d+)*)\.(\d+)\.?', part.strip())
        if span and span[1] == span[3]:
            numbers += [f'{span[1]}.{n}' for n in range(int(span[2]), int(span[4]) + 1)]
        else:
            numbers += re.findall(SIGN_NUMBER, part)
    numbers += re.findall(rf'({SIGN_NUMBER})\.?\s*"', text)  # «5.20.2. "Бағытты…"» in the Kazakh text
    return list(dict.fromkeys(numbers))


def extract_appendices(html, snapshot_date, language='ru'):
    """Знаки (Приложение 1) и разметка (Приложение 2): запись на знак или линию плюс общие положения каждой главы.

    Абзац без номера дописывается к предыдущей записи, если продолжает её (строчная буква, двоеточие в конце
    предыдущего абзаца, «Знак разрешает…»), или к знаку, с номера которого начинается («Знак 2.5 может быть…»).
    Остальные абзацы главы — общие положения («Линии 1.1 - 1.3 пересекать запрещается»).
    """
    markup, entries = APPENDIX_MARKUP[language], []
    for kind, start_marker, end_marker, one, many in markup['appendices']:
        start = html.find(start_marker)
        end = html.find(end_marker, start)
        if start < 0 or end < 0:
            raise ValueError(f'В документе не найдены границы приложения «{start_marker}».')
        appendix = 1 if kind == 'sign' else 2
        by_number, chapter, notes, previous, last_text = {}, None, None, None, ''
        for tag, attributes, body in re.findall(r'<(h3|p)\b([^>]*)>(.*?)</\1>', html[start:end], re.I | re.S):
            if re.search(r'''\bclass=["'][^"']*\bnote\b''', attributes, re.I):
                continue
            text = plain_text(body)
            if not text or text.startswith(markup['skip']):
                continue
            anchor = re.search(r'''\bid=["']([^"']+)["']''', attributes)
            url = f"{markup['url']}#{anchor[1]}" if anchor else markup['url']
            if tag.lower() == 'h3':
                heading = re.fullmatch(markup['chapter'], text)
                chapter = (int(heading[1]), heading[2].rstrip('.')) if heading else None
                notes = previous = None
                last_text = ''
                continue
            if not chapter:
                continue
            common = {'appendix': appendix, 'chapter_number': chapter[0],
                      'chapter': markup['appendix'].format(appendix=appendix, name=chapter[1]), 'language': language,
                      'source_url': url, 'snapshot_date': snapshot_date}
            lead = ENTRY.match(text)
            mentioned = re.match(markup['mentioned'], text)
            # Kazakh puts the number first: «1.1, 1.2, 1.5 - 1.3. ескерту белгілері … орнатылады», «7.21 кестесі …»
            # (the text calls a plate «кесте» there). Without a quoted name, and with the first number described above,
            # it is a statement about signs, not a sign of its own; «1.20 - 1.13 таңбасына жақындағаны…» is new mark 1.20.
            about = (markup['prefix'] == 'pdd-kk' and not re.search(r'["“«]', text[:80]) and
                     re.match(r'[\d.,\s\-–]+(?:және\s+[\d.]+\s*)?[а-яәғқңөұүһі \-]{0,40}?'
                              r'(?:белгі|таңба|тақтайша|кесте)', text))
            named = sign_numbers(re.match(r'[\d.,\s\-–]+(?:және\s+[\d.]+)?', text)[0]) if about else []
            about = about and bool(named) and named[0] in by_number
            if about and len(named) == 1 and named[0] in by_number:
                target = by_number[named[0]]
                target['text'] += '\n' + text
            elif about and notes is not None:
                target = notes
                notes['text'] += '\n' + text
            elif about:
                target = notes = {'id': f"{markup['prefix']}-{kind}-{chapter[0]}", 'kind': f'{kind}-note', **common,
                                  'rule_number': markup['note_number'].format(chapter=chapter[0]), 'numbers': [],
                                  'label': markup['note'].format(appendix=appendix, chapter=chapter[0]),
                                  'name': markup['note_name'], 'text': text}
                entries.append(notes)
            elif lead and lead[1].split(',')[0].split()[0] in by_number and previous:
                # Номер уже описан выше: это пункт перечня («3.1 - 3.3, 3.19 - на маршрутные…»), а не новый знак.
                target = previous
                target['text'] += '\n' + text
            elif lead:
                numbers = sign_numbers(lead[1], text)
                target = by_number.get(numbers[0])
                if target is None:
                    single = re.fullmatch(SIGN_NUMBER, lead[1].strip())
                    name = re.search(r'["“«]([^"”»]+)["”»]', text)
                    lead_text = re.sub(r'\.(?=\s*[-–,])', '', lead[1].strip())  # «5.19.1. - 5.19.3» → «5.19.1 - 5.19.3»
                    target = {'id': f"{markup['prefix']}-{kind}-{numbers[0]}", 'kind': kind, **common,
                              'rule_number': lead_text, 'numbers': numbers,
                              'label': markup['one'].format(word=one, first=numbers[0]) if len(numbers) == 1 else
                                       markup['range'].format(word=many, first=numbers[0], last=numbers[-1]) if single
                                       else markup['list'].format(word=many, lead=lead_text),
                              'name': name[1].strip() if name else '', 'text': text}
                    for number in numbers:
                        by_number.setdefault(number, target)
                    entries.append(target)
                else:
                    target['text'] += '\n' + text
            elif previous and (text[0].islower() or last_text.endswith(':') or re.match(markup['continues'], text)):
                target = previous
                target['text'] += '\n' + text
            elif mentioned and mentioned[1] in by_number:
                target = by_number[mentioned[1]]
                target['text'] += '\n' + text
            elif notes is None:
                target = notes = {'id': f"{markup['prefix']}-{kind}-{chapter[0]}", 'kind': f'{kind}-note', **common,
                                  'rule_number': markup['note_number'].format(chapter=chapter[0]), 'numbers': [],
                                  'label': markup['note'].format(appendix=appendix, chapter=chapter[0]),
                                  'name': markup['note_name'],
                                  'text': text}
                entries.append(notes)
            else:
                target = notes
                notes['text'] += '\n' + text
            previous, last_text = target, text
    ids = [entry['id'] for entry in entries]
    if len(entries) < 100 or len(ids) != len(set(ids)):
        raise ValueError('Знаков и разметки слишком мало или номера повторяются. Проверьте HTML.')
    return entries


# --- Основные положения по допуску ТС, перечень неисправностей и перечень спецслужб -----------------
# Три документа, утверждённые тем же приказом № 534, идут в том же HTML после Приложения 3.
# (вид, заголовок h3, с чего начинается заголовок, подпись для ссылки, название документа для поля chapter)
ADMISSION = (('tech', 'Основные положения по допуску', 'осн. положения о допуске ТС, п.',
              'Основные положения по допуску транспортных средств к эксплуатации'),
             ('fault', 'ПЕРЕЧЕНЬ неисправностей', 'перечень неисправностей, п.',
              'Перечень неисправностей, при которых запрещается эксплуатация транспортных средств'),
             ('service', 'Перечень оперативных и специальных служб', 'перечень спецслужб',
              'Перечень служб, транспорт которых оборудуется спецсигналами (мигалкой и сиреной)'))
ADMISSION_MARKUP = {
    'ru': {'documents': ADMISSION, 'start': 'Основные положения по допуску транспортных средств к эксплуатации</h3>',
           'end': 'Если Вы обнаружили на странице ошибку',
           'skip': ('Сноска.', 'Утвержден приказом', 'Приложение к Основным'), 'chapter': r'Глава\s+(\d+)\.\s+(.+)',
           'table': 'Таблица', 'url': SOURCE_URL, 'prefix': 'pdd', 'item': '{label} {number}',
           'chapter_title': '{title}. Глава {chapter}. {name}', 'chapter_number': 'гл. {chapter}',
           'chapter_label': 'перечень неисправностей, гл. {chapter}', 'list': 'перечень',
           'braking': '{name}, категория {category}: тормозной путь не более {distance} м, '
                      'установившееся замедление не менее {deceleration} м/с2'},
    'kk': {'documents': (('tech', 'Көлік құралдарын пайдалануға рұқсат беру', 'рұқсат беру ережелері',
                          'Көлік құралдарын пайдалануға рұқсат беру жөніндегі негізгі ережелер'),
                         ('fault', 'Көлік құралдарын пайдалануға тыйым салынатын', 'ақаулар тізбесі',
                          'Көлік құралдарын пайдалануға тыйым салынатын ақаулар мен жағдайлар тізбесі'),
                         ('service', 'Көлігі арнайы жарық', 'арнаулы қызметтер тізбесі',
                          'Көлігі арнайы жарық және дыбыс сигналдарымен жабдықталатын қызметтер тізбесі')),
           'start': 'Көлік құралдарын пайдалануға рұқсат беру жөніндегі негізгі ережелер</h3>', 'end': 'Егер Сіз',
           'skip': ('Ескерту.', 'Қазақстан Республикасының Ішкі істер министрі 2023',
                    'Көлік құралдарын пайдалануға рұқсат беру жөніндегі негізгі ережелерге қосымша'),
           'chapter': r'(\d+)\s*-\s*тарау\.\s*(.+)', 'table': 'Кесте', 'url': SOURCE_URL_KK, 'prefix': 'pdd-kk',
           'item': '{label}, {number}-тармақ', 'chapter_title': '{title}. {chapter}-тарау. {name}',
           'chapter_number': '{chapter}-тарау', 'chapter_label': 'ақаулар тізбесі, {chapter}-тарау',
           'list': 'тізбе',
           'braking': '{name}, {category} санаты: тежеу жолы {distance} м-ден артық емес, '
                      'белгіленген бәсеңдету {deceleration} м/с2-ден кем емес'},
}


def braking_table(cells, row_format=ADMISSION_MARKUP['ru']['braking']):
    """Ячейки таблицы норм торможения → строки «Грузовые автомобили, категория N1 N2, N3: тормозной путь не более
    18,3 м, установившееся замедление не менее 5,0 м/с2». Строка кончается парой чисел; название без пары чисел
    относится к следующим строкам («М2, М3» — продолжение пассажирских автомобилей)."""
    number = re.compile(r'\d+,\d+')
    rows, name, pending = [], '', []
    for cell in cells[4:]:  # первые четыре ячейки — заголовки столбцов
        pending.append(cell)
        if len(pending) >= 2 and number.fullmatch(pending[-1]) and number.fullmatch(pending[-2]):
            *labels, distance, deceleration = pending
            if len(labels) == 2:
                name = labels[0]
            category = labels[-1] if labels else ''
            rows.append(row_format.format(name=name, category=category, distance=distance,
                                          deceleration=deceleration))
            pending = []
    if not rows or pending:
        raise ValueError(f'Не удалось разобрать таблицу норм торможения: {cells}')
    return '\n'.join(rows)


def extract_admission(html, snapshot_date, language='ru'):
    """Записи о допуске ТС к эксплуатации: pdd-tech-N, pdd-fault-N (вступление главы — pdd-fault-gN) и
    pdd-service-list. Нумерованный абзац начинает запись; подпункты «1)» и абзацы без номера дописываются к ней."""
    markup = ADMISSION_MARKUP[language]
    start = html.find(markup['start'])
    start = html.rfind('<h3', 0, start)
    end = html.find(markup['end'], start)
    if start < 0 or end < 0:
        raise ValueError('В документе не найдены «Основные положения по допуску транспортных средств к эксплуатации».')
    entries, document, chapter, current = [], None, None, None
    for tag, attributes, body in re.findall(r'<(h3|p)\b([^>]*)>(.*?)</\1>', html[start:end], re.I | re.S):
        if re.search(r'''\bclass=["'][^"']*\bnote\b''', attributes, re.I):
            continue
        text = plain_text(body)
        if not text or text.startswith(markup['skip']):
            continue
        anchor = re.search(r'''\bid=["']([^"']+)["']''', attributes)
        url = f"{markup['url']}#{anchor[1]}" if anchor else markup['url']
        if tag.lower() == 'h3':
            found = next((item for item in markup['documents'] if text.startswith(item[1])), None)
            heading = re.fullmatch(markup['chapter'], text)
            if found:
                document, chapter, current = found, None, None
                if found[0] == 'service':
                    current = {'id': f"{markup['prefix']}-service-list", 'kind': 'service', 'chapter_number': 0,
                               'chapter': found[3], 'rule_number': markup['list'], 'numbers': [], 'label': found[2],
                               'name': '', 'language': language, 'text': '', 'source_url': url,
                               'snapshot_date': snapshot_date}
                    entries.append(current)
            elif heading and document:
                chapter, current = (int(heading[1]), heading[2]), None
            continue
        if not document:
            continue
        kind, label, title = document[0], document[2], document[3]
        numbered = re.fullmatch(r'(\d+)\.\s+(.+)', text)
        if kind == 'service':
            current['text'] = f"{current['text']}\n{text}" if current['text'] else text
        elif numbered:
            number = numbered[1]
            current = {'id': f"{markup['prefix']}-{kind}-{number}", 'kind': kind,
                       'chapter_number': chapter[0] if chapter else 0,
                       'chapter': markup['chapter_title'].format(title=title, chapter=chapter[0], name=chapter[1])
                       if chapter else title,
                       'rule_number': number, 'numbers': [], 'label': markup['item'].format(label=label, number=number),
                       'name': '', 'language': language, 'text': numbered[2], 'source_url': url,
                       'snapshot_date': snapshot_date}
            entries.append(current)
        elif current is None and kind == 'fault' and chapter:
            # Вступление главы до первого пункта: в главе 1 это нормы тормозного пути с таблицей.
            current = {'id': f"{markup['prefix']}-fault-g{chapter[0]}", 'kind': kind, 'chapter_number': chapter[0],
                       'chapter': markup['chapter_title'].format(title=title, chapter=chapter[0], name=chapter[1]),
                       'rule_number': markup['chapter_number'].format(chapter=chapter[0]), 'numbers': [],
                       'label': markup['chapter_label'].format(chapter=chapter[0]), 'name': '',
                       'language': language, 'text': text, 'source_url': url, 'snapshot_date': snapshot_date}
            entries.append(current)
        elif current is not None and (text == markup['table'] or current.get('_cells') is not None):
            # Таблица тормозного пути: каждая ячейка — отдельный абзац (4 заголовка, затем строки).
            current['_cells'] = [] if text == markup['table'] else current['_cells'] + [text]
        elif current is not None:
            current['text'] += '\n' + text
    for entry in entries:
        if entry.get('_cells') is not None:
            entry['text'] += '\n' + braking_table(entry.pop('_cells'), markup['braking'])
    ids = [entry['id'] for entry in entries]
    if len(entries) < 50 or len(ids) != len(set(ids)):
        raise ValueError('Пунктов о допуске ТС слишком мало или номера повторяются. Проверьте HTML.')
    return entries


def main():
    parser = argparse.ArgumentParser(description='Собрать корпус ПДД из HTML-снимка «Әділет».')
    parser.add_argument('source_file', type=Path, nargs='?')
    parser.add_argument('snapshot_date', type=date.fromisoformat, nargs='?')
    parser.add_argument('--kazakh', nargs=2, metavar=('HTML', 'DATE'),
                        help='Новый снимок казахского текста того же приказа и дата его получения.')
    args = parser.parse_args()
    if bool(args.source_file) != bool(args.snapshot_date):
        parser.error('Укажите и HTML-файл, и дату получения снимка.')
    previous = json.loads(MANIFEST.read_text(encoding='utf-8')) if MANIFEST.is_file() else {}
    original = (args.source_file or SNAPSHOT).read_bytes()
    snapshot_date = (args.snapshot_date.isoformat() if args.source_file else
                     json.loads(MANIFEST.read_text(encoding='utf-8'))['snapshot_date'])
    rules = extract_rules(original.decode('utf-8-sig'), snapshot_date)
    if args.source_file:
        SOURCE_DIR.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_bytes(original)
    # sha256 describes the snapshot as downloaded: a rebuild from the saved file keeps it (git may normalise line ends).
    sha256 = (hashlib.sha256(original).hexdigest() if args.source_file else
              json.loads(MANIFEST.read_text(encoding='utf-8'))['sha256'])
    manifest = {'source_url': SOURCE_URL, 'snapshot_date': snapshot_date, 'sha256': sha256, 'rules': len(rules)}
    signs = extract_appendices(original.decode('utf-8-sig'), snapshot_date)
    manifest['signs_and_markings'] = len(signs)
    admission = extract_admission(original.decode('utf-8-sig'), snapshot_date)
    manifest['vehicle_admission'] = len(admission)
    outputs = [('pdd_rules.jsonl', rules), ('pdd_signs.jsonl', signs), ('pdd_admission.jsonl', admission)]
    if args.kazakh or SNAPSHOT_KK.is_file():
        kazakh_file = Path(args.kazakh[0]) if args.kazakh else SNAPSHOT_KK
        kazakh_original = kazakh_file.read_bytes()
        kazakh_date = (date.fromisoformat(args.kazakh[1]).isoformat() if args.kazakh else
                       previous['kazakh']['snapshot_date'])
        kazakh_html = kazakh_original.decode('utf-8-sig')
        kazakh = extract_rules_kk(kazakh_html, kazakh_date, rules)
        kazakh_signs = extract_appendices(kazakh_html, kazakh_date, 'kk')
        kazakh_admission = extract_admission(kazakh_html, kazakh_date, 'kk')
        # The same documents in both languages: the Kazakh admission entries must have the Russian numbers.
        expected = {item['id'].replace('pdd-', 'pdd-kk-', 1) for item in admission}
        if {item['id'] for item in kazakh_admission} != expected:
            raise ValueError('Нумерация казахских положений о допуске ТС не совпадает с русской.')
        if args.kazakh:
            SNAPSHOT_KK.write_bytes(kazakh_original)
        manifest['kazakh'] = {'source_url': SOURCE_URL_KK, 'snapshot_date': kazakh_date,
                              'sha256': (hashlib.sha256(kazakh_original).hexdigest() if args.kazakh else
                                         previous['kazakh']['sha256']),
                              'rules': len(kazakh), 'signs_and_markings': len(kazakh_signs),
                              'vehicle_admission': len(kazakh_admission)}
        outputs += [('pdd_rules_kk.jsonl', kazakh), ('pdd_signs_kk.jsonl', kazakh_signs),
                    ('pdd_admission_kk.jsonl', kazakh_admission)]
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    for name, items in outputs:
        lines = ''.join(json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n' for item in items)
        (ROOT / 'data' / name).write_text(lines, encoding='utf-8', newline='\n')
    print(f'Собрано {len(rules)} пунктов из {len({rule["chapter_number"] for rule in rules})} глав '
          f'и {len(signs)} записей о знаках и разметке (Приложения 1 и 2), '
          f'{len(admission)} записей о допуске ТС и неисправностях'
          + (f", на казахском — {manifest['kazakh']['rules']} пунктов, {manifest['kazakh']['signs_and_markings']} "
             f"записей о знаках и разметке и {manifest['kazakh']['vehicle_admission']} о допуске ТС."
             if 'kazakh' in manifest else '.'))


if __name__ == '__main__':
    main()
