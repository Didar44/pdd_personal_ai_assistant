import argparse
import hashlib
import json
import re
from datetime import date
from html import unescape
from pathlib import Path

from pdd import ROOT

SOURCE_URL = 'https://old.adilet.zan.kz/rus/docs/V2300033003'
SOURCE_DIR = ROOT / 'data' / 'source'
SNAPSHOT = SOURCE_DIR / 'adilet-534-ru.html'
MANIFEST = SOURCE_DIR / 'manifest.json'


def plain_text(fragment):
    text = unescape(re.sub(r'<[^>]*>', ' ', fragment))
    text = re.sub(r'\s+', ' ', text).strip()
    return re.sub(r' +([,.;:])', r'\1', text)


def extract_rules(html, snapshot_date):
    start = re.search(r'<h3\b[^>]*>\s*Правила дорожного движения\s*</h3>', html, re.I)
    end = html.find('Приложение 1 к Правилам<br>', start.end()) if start else -1
    if end < 0:
        raise ValueError('В документе не найдены границы основного текста Правил.')

    rules = []
    chapter = current = None
    block = r'<(h3|p)\b([^>]*)>(.*?)</\1>'
    for tag, attributes, body in re.findall(block, html[start.end():end], re.I | re.S):
        if re.search(r'''\bclass=["'][^"']*\bnote\b''', attributes, re.I):
            continue
        text = plain_text(body)
        if tag.lower() == 'h3':
            chapter = re.fullmatch(r'Глава\s+(\d+)\.\s+(.+)', text)
            current = None
            continue
        if not chapter or not text or text.startswith('Сноска.'):
            continue
        numbered = re.fullmatch(r'(\d+(?:-\d+)?)\.\s+(.+)', text)
        if numbered:
            number, content = numbered.groups()
            current = None
            if re.match(r'Исключ[её]н', content):
                continue
            anchor = re.search(r'''\bid=["']([^"']+)["']''', attributes)
            current = {
                'id': f'pdd-ru-{number}',
                'chapter_number': int(chapter[1]),
                'chapter': chapter[2],
                'rule_number': number,
                'language': 'ru',
                'text': content,
                'source_url': f'{SOURCE_URL}#{anchor[1]}' if anchor else SOURCE_URL,
                'snapshot_date': snapshot_date,
            }
            rules.append(current)
        elif current and not re.search(r'Приложение\s+1 к Правилам', text):
            current['text'] += '\n' + text

    if len(rules) < 50 or len({rule['id'] for rule in rules}) != len(rules):
        raise ValueError('Корпус слишком мал или содержит повторяющиеся номера. Проверьте HTML.')
    return rules


# --- Приложения 1 и 2: дорожные знаки и разметка ------------------------------------------------
SIGN_NUMBER = r'\d+\.\d+(?:\.\d+)?[а-я]?'
# Абзац о знаке или линии разметки: «2.5 "…"», «1.11.1, 1.11.2 "…"», «1.4.1 - 1.4.6 "…"», «1.14.1, 1.14.2 ("зебра") - …».
ENTRY = re.compile(rf'^({SIGN_NUMBER}(?:\s*(?:,|-|–|и)\s*{SIGN_NUMBER})*)\.?\s*(?=["“«(\-–]|$)')
# (вид, начало приложения, конец текстовой части, подпись для одного номера, для нескольких)
APPENDICES = (('sign', 'Приложение 1 к Правилам<br>', 'Рис. 2', 'знак', 'знаки'),
              ('mark', 'Приложение 2 к Правилам', 'Рисунок 3', 'разметка', 'разметка'))


def sign_numbers(lead, text=''):
    """Номера из начала абзаца и из пар «4.1.2 "Движение направо"»; диапазон 1.4.1 - 1.4.6 разворачивается."""
    numbers = []
    for part in re.split(r'\s*(?:,|\bи\b)\s*', lead):
        span = re.fullmatch(rf'(\d+(?:\.\d+)*)\.(\d+)\s*[-–]\s*(\d+(?:\.\d+)*)\.(\d+)', part.strip())
        if span and span[1] == span[3]:
            numbers += [f'{span[1]}.{n}' for n in range(int(span[2]), int(span[4]) + 1)]
        else:
            numbers += re.findall(SIGN_NUMBER, part)
    numbers += re.findall(rf'({SIGN_NUMBER})\s*"', text)
    return list(dict.fromkeys(numbers))


def extract_appendices(html, snapshot_date):
    """Знаки (Приложение 1) и разметка (Приложение 2): запись на знак или линию плюс общие положения каждой главы.

    Абзац без номера дописывается к предыдущей записи, если продолжает её (строчная буква, двоеточие в конце
    предыдущего абзаца, «Знак разрешает…»), или к знаку, с номера которого начинается («Знак 2.5 может быть…»).
    Остальные абзацы главы — общие положения («Линии 1.1 - 1.3 пересекать запрещается»).
    """
    entries = []
    for kind, start_marker, end_marker, one, many in APPENDICES:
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
            if not text or text.startswith(('Сноска.', 'Примечание. Нумерация')):
                continue
            anchor = re.search(r'''\bid=["']([^"']+)["']''', attributes)
            url = f'{SOURCE_URL}#{anchor[1]}' if anchor else SOURCE_URL
            if tag.lower() == 'h3':
                heading = re.fullmatch(r'Глава\s+(\d+)\.\s+(.+)', text)
                chapter = (int(heading[1]), heading[2].rstrip('.')) if heading else None
                notes = previous = None
                last_text = ''
                continue
            if not chapter:
                continue
            common = {'appendix': appendix, 'chapter_number': chapter[0],
                      'chapter': f'Приложение {appendix}. {chapter[1]}', 'language': 'ru',
                      'source_url': url, 'snapshot_date': snapshot_date}
            lead = ENTRY.match(text)
            mentioned = re.match(rf'(?:Знак|Табличка)\s+({SIGN_NUMBER})(?!\s*(?:,|-|–|и)\s*\d)', text)
            if lead and lead[1].split(',')[0].split()[0] in by_number and previous:
                # Номер уже описан выше: это пункт перечня («3.1 - 3.3, 3.19 - на маршрутные…»), а не новый знак.
                target = previous
                target['text'] += '\n' + text
            elif lead:
                numbers = sign_numbers(lead[1], text)
                target = by_number.get(numbers[0])
                if target is None:
                    single = re.fullmatch(SIGN_NUMBER, lead[1].strip())
                    name = re.search(r'["“«]([^"”»]+)["”»]', text)
                    target = {'id': f'pdd-{kind}-{numbers[0]}', 'kind': kind, **common,
                              'rule_number': lead[1].strip(), 'numbers': numbers,
                              'label': f'{one} {numbers[0]}' if len(numbers) == 1 else
                                       f'{many} {numbers[0]}–{numbers[-1]}' if single else f'{many} {lead[1].strip()}',
                              'name': name[1].strip() if name else '', 'text': text}
                    for number in numbers:
                        by_number.setdefault(number, target)
                    entries.append(target)
                else:
                    target['text'] += '\n' + text
            elif previous and (text[0].islower() or last_text.endswith(':') or re.match(r'Знак\s+[а-я]', text)):
                target = previous
                target['text'] += '\n' + text
            elif mentioned and mentioned[1] in by_number:
                target = by_number[mentioned[1]]
                target['text'] += '\n' + text
            elif notes is None:
                target = notes = {'id': f'pdd-{kind}-{chapter[0]}', 'kind': f'{kind}-note', **common,
                                  'rule_number': f'гл. {chapter[0]}', 'numbers': [],
                                  'label': f'прил. {appendix}, гл. {chapter[0]}', 'name': 'Общие положения',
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


def main():
    parser = argparse.ArgumentParser(description='Собрать корпус ПДД из HTML-снимка «Әділет».')
    parser.add_argument('source_file', type=Path, nargs='?')
    parser.add_argument('snapshot_date', type=date.fromisoformat, nargs='?')
    args = parser.parse_args()
    if bool(args.source_file) != bool(args.snapshot_date):
        parser.error('Укажите и HTML-файл, и дату получения снимка.')
    original = (args.source_file or SNAPSHOT).read_bytes()
    snapshot_date = (args.snapshot_date.isoformat() if args.source_file else
                     json.loads(MANIFEST.read_text(encoding='utf-8'))['snapshot_date'])
    rules = extract_rules(original.decode('utf-8-sig'), snapshot_date)
    if args.source_file:
        SOURCE_DIR.mkdir(parents=True, exist_ok=True)
        SNAPSHOT.write_bytes(original)
    manifest = {'source_url': SOURCE_URL, 'snapshot_date': snapshot_date,
                'sha256': hashlib.sha256(original).hexdigest(), 'rules': len(rules)}
    signs = extract_appendices(original.decode('utf-8-sig'), snapshot_date)
    manifest['signs_and_markings'] = len(signs)
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    for name, items in (('pdd_rules.jsonl', rules), ('pdd_signs.jsonl', signs)):
        lines = ''.join(json.dumps(item, ensure_ascii=False, separators=(',', ':')) + '\n' for item in items)
        (ROOT / 'data' / name).write_text(lines, encoding='utf-8', newline='\n')
    print(f'Собрано {len(rules)} пунктов из {len({rule["chapter_number"] for rule in rules})} глав '
          f'и {len(signs)} записей о знаках и разметке (Приложения 1 и 2).')


if __name__ == '__main__':
    main()
