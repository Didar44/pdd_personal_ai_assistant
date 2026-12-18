import base64
import binascii
import json
import logging
import os
import re
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from urllib.parse import urlsplit

from model import IMAGE_TYPES, Embedder, ModelClient, ModelUnavailable
from agent import StudyAgent
from pdd import Corpus, ROOT, load_jsonl
from quizgen import ROUND_SIZE, QuizGenerator

ASSETS = {
    '/': ('index.html', 'text/html'),
    '/app.js': ('app.js', 'text/javascript'),
    '/i18n.js': ('i18n.js', 'text/javascript'),
    '/style.css': ('style.css', 'text/css'),
}
# Модули фронтенда (public/js/*.js): белый список по regexp, а не по имени файла, чтобы не редактировать
# ASSETS при каждом новом модуле. Без вложенных папок и без «..» — путь не может выйти за пределы public/js.
JS_MODULE = re.compile(r'^/js/[A-Za-z0-9_-]+\.js$')


# Браузер сжимает фото до 1600 px, так что обычно это 200–600 КБ; 4 МБ — предел Groq для фото в base64.
MAX_IMAGE_BYTES = 4 * 1024 * 1024
PHOTO_QUESTION = 'Что на фото и что об этом говорят ПДД?'


def parse_image(value):
    """Проверяет data URL фото из браузера; возвращает его или None, если фото не приложено."""
    if value in (None, ''):
        return None
    if not isinstance(value, str):
        raise ValueError('Некорректное фото.')
    header, comma, encoded = value.partition(',')
    kind = header.removeprefix('data:').removesuffix(';base64')
    if not comma or not header.startswith('data:') or not header.endswith(';base64') or kind not in IMAGE_TYPES:
        raise ValueError('Поддерживаются фото в форматах JPEG, PNG и WebP.')
    try:
        size = len(base64.b64decode(encoded, validate=True))
    except binascii.Error as error:
        raise ValueError('Фото повреждено, попробуйте загрузить его ещё раз.') from error
    if not 0 < size <= MAX_IMAGE_BYTES:
        raise ValueError('Фото слишком большое: максимум 4 МБ.')
    return value


class LocalHTTPServer(ThreadingHTTPServer):
    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_corpus(model):
    # Плотный поиск включается при заданном LLM_EMBED_MODEL; векторы корпуса берутся из кеша data/embeddings.
    embedder = Embedder(model, timeout=10) if model.embedding_model else None
    if embedder:
        warm_up(model)
    return Corpus(embedder=embedder)


def warm_up(model):
    """Loads a local embedding model in the background, so the first question does not hit the 10 s timeout.

    A cold Ollama load takes longer than that, and the first search would silently fall back to lexical.
    Only for a local server: a cloud provider gains nothing and would spend a request of the user's limit.
    """
    if urlsplit(model.embed_url).hostname not in {'localhost', '127.0.0.1', '::1'}:
        return None

    def run():
        try:
            model.embed(['прогрев'], model.embedding_model, timeout=300)
        except Exception as error:  # noqa: BLE001 — a failed warm-up must never stop the server
            logging.getLogger('pdd.search').warning('Прогрев эмбеддингов не удался: %r', error)

    thread = Thread(target=run, name='embed-warm-up', daemon=True)
    thread.start()
    return thread


def build_server(host='127.0.0.1', port=None):
    model = ModelClient()
    corpus = make_corpus(model)
    practice = load_jsonl('practice_questions.jsonl')
    quiz = {item['id']: item for item in practice}
    agent = StudyAgent(corpus, practice, model)
    generator = QuizGenerator(corpus, practice)
    settings_file = ROOT / '.env'
    settings_lock = Lock()

    def settings_version():
        try:
            return settings_file.stat().st_mtime_ns
        except FileNotFoundError:
            return None

    version = settings_version()

    def current_agent():
        nonlocal agent, version
        with settings_lock:
            changed = settings_version()
            if changed != version:
                client = ModelClient()
                agent = StudyAgent(make_corpus(client), practice, client)
                version = changed
            return agent

    class Handler(BaseHTTPRequestHandler):
        # A client that announces more bytes than it sends must not hold a server thread forever.
        timeout = 15

        def send_content(self, status, content_type, body):
            self.send_response(status)
            self.send_header('Content-Type', f'{content_type}; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, status, value):
            self.send_content(status, 'application/json', json.dumps(value, ensure_ascii=False).encode('utf-8'))

        def do_GET(self):
            path = urlsplit(self.path).path
            if path in ASSETS:
                filename, content_type = ASSETS[path]
                self.send_content(200, content_type, (ROOT / 'public' / filename).read_bytes())
            elif JS_MODULE.fullmatch(path):
                try:
                    self.send_content(200, 'text/javascript', (ROOT / 'public' / path.lstrip('/')).read_bytes())
                except OSError:
                    self.send_json(404, {'error': 'Страница не найдена.'})
            elif path == '/api/practice':
                self.send_json(200, [{key: item[key] for key in ('id', 'topic', 'question', 'options', 'rule_ids')}
                                     for item in practice])
            elif path == '/api/topics':
                # Полный список тем (готовые задачи + темы, которые может выдать генератор): нужен
                # дашборду для расчёта «охвата тем» и разделу «Тренировка по темам».
                self.send_json(200, sorted(agent.topics))
            elif path == '/api/signs/flashcards':
                # Знаки, для которых есть описание внешнего вида (31 шт.) — для текстовых флеш-карточек
                # в Центре визуального распознавания. Картинок знаков в проекте нет (см. collect.py),
                # поэтому карточки построены на описании, а не на фото.
                self.send_json(200, [{'id': rule['id'], 'numbers': rule['numbers'], 'name': rule['name'],
                                      'appearance': rule['appearance']}
                                     for rule in corpus.rules if rule.get('kind') == 'sign' and 'appearance' in rule])
            else:
                self.send_json(404, {'error': 'Страница не найдена.'})

        def do_POST(self):
            path = urlsplit(self.path).path
            if path not in {'/api/chat', '/api/ask', '/api/grade', '/api/practice/new'}:
                return self.send_json(404, {'error': 'Страница не найдена.'})
            try:
                size = int(self.headers.get('Content-Length', '0'))
                # Запрос с фото крупнее: base64 добавляет к размеру файла треть.
                limit = 6 * 1024 * 1024 if path == '/api/chat' else 16384
                if size > limit:
                    self.discard_body(size)
                    return self.send_json(400, {'error': 'Запрос слишком большой: фото должно быть не больше 4 МБ.'})
                if size <= 0:
                    raise ValueError('Invalid body size')
                self.connection.settimeout(3)  # a pause of 3 s inside a body means the rest will not come
                body = self.rfile.read(size)
                if len(body) < size:
                    raise ValueError('Body shorter than Content-Length')
                data = json.loads(body)
                if not isinstance(data, dict):
                    raise ValueError('Body must be an object')
            except TimeoutError:
                # Content-Length больше, чем клиент прислал: отвечаем, а не ждём недостающие байты.
                self.close_connection = True
                return self.send_json(400, {'error': 'Некорректный запрос.'})
            except (ValueError, UnicodeError):
                return self.send_json(400, {'error': 'Некорректный запрос.'})
            if path in {'/api/chat', '/api/ask'}:
                return self.ask(data)
            if path == '/api/practice/new':
                return self.new_practice(data)
            return self.grade(data)

        def discard_body(self, size):
            """Reads an oversized body before answering: otherwise the browser sees a dropped connection, not the error."""
            self.close_connection = True
            left = min(size, 64 * 1024 * 1024)
            try:
                while left > 0:
                    chunk = self.rfile.read(min(left, 1024 * 1024))
                    if not chunk:
                        break
                    left -= len(chunk)
            except OSError:
                pass

        def ask(self, data):
            try:
                image = parse_image(data.get('image'))
            except ValueError as error:
                return self.send_json(400, {'error': str(error)})
            question = data.get('question')
            if image and isinstance(question, str) and not question.strip():
                question = PHOTO_QUESTION
            if not isinstance(question, str) or not 1 <= len(question.strip()) <= 500:
                return self.send_json(400, {'error': 'Введите вопрос длиной от 1 до 500 символов.'})
            history = data.get('history', [])
            if not isinstance(history, list) or len(history) > 8 or any(
                    not isinstance(item, dict) or item.get('role') not in ('user', 'assistant')
                    or not isinstance(item.get('content'), str) or not 1 <= len(item['content'].strip()) <= 500
                    for item in history):
                return self.send_json(400, {'error': 'Некорректная история чата.'})
            messages = [{'role': item['role'], 'content': item['content'].strip()} for item in history]
            agent = current_agent()
            photo = None
            if image:
                try:
                    photo = agent.model.describe_image(image, question.strip())
                except ModelUnavailable as error:
                    return self.send_json(502, {'error': str(error)})
            result = agent.run(question.strip(), messages, data.get('progress', {}),
                               data.get('mistakes', []), data.get('answered', []), photo=photo)
            if photo:
                result = {**result, 'photo': photo}
            return self.send_json(200, result)

        def new_practice(self, data):
            """Новый раунд тренажёра: модель составляет вопросы по пунктам, которых ученик ещё не встречал.

            count и topic — для Центра тренировок (Быстрая тренировка/Тренировка по темам): ограничивают
            размер набора и тему пунктов. rule_id — для «Создать вопрос по этому пункту» в чате (Фаза 7):
            один вопрос по конкретному процитированному пункту вместо подбора по теме. Без всего этого
            раунд как раньше — по всем темам, ROUND_SIZE вопросов."""
            exclude = data.get('exclude', [])
            lang = data.get('lang', 'ru')
            count = data.get('count', ROUND_SIZE)
            topic = data.get('topic') or None
            rule_id = data.get('rule_id') or None
            if (not isinstance(exclude, list) or len(exclude) > 500 or lang not in {'ru', 'kk', 'en'}
                    or type(count) is not int or count not in {5, 10, 20}
                    or (topic is not None and (not isinstance(topic, str) or len(topic) > 100))
                    or (rule_id is not None and (not isinstance(rule_id, str) or len(rule_id) > 60))):
                return self.send_json(400, {'error': 'Некорректный запрос.'})
            try:
                questions = generator.generate(current_agent().model, exclude, lang, count, topic=topic, rule_id=rule_id)
            except ModelUnavailable as error:
                return self.send_json(502, {'error': str(error)})
            except ValueError as error:
                return self.send_json(400, {'error': str(error)})
            return self.send_json(200, [{key: item[key] for key in ('id', 'topic', 'question', 'options', 'rule_ids')}
                                        for item in questions])

        def grade(self, data):
            question_id = data.get('id')
            item = (quiz.get(question_id) or generator.items.get(question_id)) if isinstance(question_id, str) else None
            choice = data.get('choice')
            if not item or type(choice) is not int or not 0 <= choice < len(item['options']):
                return self.send_json(400, {'error': 'Выберите один из предложенных вариантов.'})
            return self.send_json(200, {
                'correct': choice == item['correct_index'], 'correctIndex': item['correct_index'],
                'explanation': item['explanation'], 'sources': [corpus.by_id[key] for key in item['rule_ids']],
            })

    return LocalHTTPServer((host, model.port if port is None else port), Handler)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    try:
        # На хостинге (Render) сервер должен слушать все адреса: HOST=0.0.0.0; локально — только этот компьютер.
        server = build_server(host=os.environ.get('HOST', '127.0.0.1'))
    except OSError as error:
        if getattr(error, 'winerror', None) == 10048 or error.errno in (48, 98):
            raise SystemExit('Порт уже занят: скорее всего, сервер ПДД Практика уже запущен в другом окне. '
                             'Закройте его (Ctrl+C) или откройте http://127.0.0.1:8012/ в браузере.')
        raise
    with server:
        print(f'ПДД Практика: http://127.0.0.1:{server.server_port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
