import base64
import hashlib
import json
import logging
import math
import os
import re
import site
import time
from array import array
from functools import cached_property
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pdd import ROOT

if (ROOT / '.deps').is_dir():
    site.addsitedir(str(ROOT / '.deps'))

OPENAI_URL = 'https://api.openai.com/v1'
OPENROUTER_URL = 'https://openrouter.ai/api/v1'
GROQ_URL = 'https://api.groq.com/openai/v1'
GROQ_DEFAULT_MODEL = 'openai/gpt-oss-120b'
# gpt-oss понимает только текст; фото описывает отдельная мультимодальная модель Groq.
GROQ_VISION_MODEL = 'qwen/qwen3.8-27b'
IMAGE_TYPES = ('image/jpeg', 'image/png', 'image/webp')
VISION_PROMPT = (
    'Ты помогаешь ученику готовиться к экзамену по ПДД Казахстана. Опиши по-русски, что на изображении важно для '
    'правил дорожного движения: дорожные знаки (форма, цвет, символ, надписи), сигналы светофора и '
    'регулировщика, разметку, расположение транспорта и пешеходов, погодные условия. Если на изображении вопрос '
    'экзаменационного билета, перепиши вопрос и все варианты ответа дословно и опиши картинку билета. Описывай '
    'только то, что видно: не называй номера знаков, не объясняй их значение, не отвечай на вопрос и не давай '
    'советов. Пиши обычным текстом без Markdown, не больше 100 слов. Если на изображении нет ничего, связанного '
    'с дорогой, так и скажи одной фразой.')
OPENROUTER_DEFAULT_MODEL = 'nvidia/nemotron-3-ultra-550b-a55b:free'
GEMINI_DEFAULT_MODEL = 'gemini-3.5-flash-lite'
# OpenAI-совместимый адрес Gemini API: через него идут эмбеддинги (/embeddings).
GEMINI_OPENAI_URL = 'https://generativelanguage.googleapis.com/v1beta/openai'
GEMINI_EMBED_MODEL = 'gemini-embedding-001'
EMBED_CACHE = ROOT / 'data' / 'embeddings'
log = logging.getLogger('pdd')


class ModelUnavailable(OSError):
    """A provider error with a safe message for the chat UI."""


def google_error_notice(error):
    while error:
        status = getattr(error, 'code', None) or getattr(error, 'status_code', None)
        message = str(getattr(error, 'message', '')).lower()
        if status == 403 and ('free tier is not available' in message or 'set up billing' in message):
            return ('Google Gemini отклонил генерацию (403). Для проекта ключа недоступен бесплатный тариф. '
                    'Используйте ключ проекта с доступом к Gemini API или подключите биллинг в Google AI Studio.')
        if status in (401, 403):
            return f'Google Gemini отклонил генерацию ({status}). Проверьте доступ проекта к Gemini API.'
        if status == 429:
            return 'Google Gemini сообщил о превышении квоты (429). Проверьте лимит проекта или повторите позже.'
        error = error.__cause__ or error.__context__
    return 'Google Gemini сейчас недоступен. Показан локальный ответ по ПДД.'


def groq_error_notice(error):
    status = getattr(error, 'status_code', None)
    if status in (401, 403):
        return f'Groq отклонил запрос ({status}). Проверьте GROQ_API_KEY и доступ к модели в console.groq.com.'
    if status == 429:
        return 'Groq сообщил о лимите запросов (429). Показан локальный ответ по ПДД.'
    if status == 404:
        return 'Groq не нашёл модель (404). Проверьте GROQ_CHAT_MODEL.'
    return 'Groq сейчас недоступен. Показан локальный ответ по ПДД.'


def openrouter_error_notice(error):
    status = getattr(error, 'status_code', None)
    if status in (401, 403):
        return f'OpenRouter отклонил запрос ({status}). Проверьте ключ и доступ к модели в OpenRouter.'
    if status == 429:
        return 'OpenRouter сообщил о лимите запросов (429). Показан локальный ответ по ПДД.'
    return 'OpenRouter сейчас недоступен. Показан локальный ответ по ПДД.'


class ModelClient:
    def __init__(self):
        keys = {'LLM_PROVIDER', 'LLM_CHAT_MODEL', 'LLM_EMBED_MODEL', 'LLM_BASE_URL', 'LLM_API_KEY', 'OPENAI_API_KEY',
                'OPENROUTER_API_KEY', 'OPENROUTER_CHAT_MODEL', 'GROQ_API_KEY', 'GROQ_CHAT_MODEL', 'GROQ_VISION_MODEL',
                'GOOGLE_API_KEY', 'GEMINI_API_KEY', 'GOOGLE_CHAT_MODEL', 'LANGSMITH_API_KEY',
                'LANGCHAIN_API_KEY', 'LANGSMITH_TRACING', 'LANGSMITH_PROJECT', 'PORT'}
        settings = {}
        env_file = ROOT / '.env'
        if env_file.is_file():
            for line in env_file.read_text(encoding='utf-8-sig').splitlines():
                key, equals, value = line.partition('=')
                if equals and key.strip() in keys:
                    settings[key.strip()] = value.strip().strip('"\'')
        settings.update({key: os.environ[key] for key in keys if key in os.environ})
        self.base_url = (settings.get('LLM_BASE_URL') or OPENAI_URL).rstrip('/')
        self.api_key = settings.get('LLM_API_KEY')
        if not self.api_key and self.base_url == OPENAI_URL:
            self.api_key = settings.get('OPENAI_API_KEY')
        self.local_provider = urlsplit(self.base_url).hostname in {'localhost', '127.0.0.1', '::1'}
        self.trace_key = settings.get('LANGSMITH_API_KEY') or settings.get('LANGCHAIN_API_KEY')
        self.trace_enabled = bool(self.trace_key and settings.get('LANGSMITH_TRACING', '').lower() == 'true')
        self.trace_project = settings.get('LANGSMITH_PROJECT') or 'pdd-practice'
        self.google_api_key = settings.get('GOOGLE_API_KEY') or settings.get('GEMINI_API_KEY')
        self.openrouter_api_key = settings.get('OPENROUTER_API_KEY')
        self.groq_api_key = settings.get('GROQ_API_KEY')
        if not self.openrouter_api_key and self.base_url == OPENROUTER_URL:
            self.openrouter_api_key = self.api_key
        self.provider = (settings.get('LLM_PROVIDER') or
                         ('openrouter' if self.openrouter_api_key else 'google' if self.google_api_key else 'openai')).lower()
        self.chat_model = None
        self.setup_notice = None
        if self.provider == 'groq':
            if self.groq_api_key:
                self.chat_model = settings.get('GROQ_CHAT_MODEL') or GROQ_DEFAULT_MODEL
            else:
                self.setup_notice = 'Для подключения Groq укажите GROQ_API_KEY в файле .env.'
        elif self.provider == 'openrouter':
            if self.openrouter_api_key:
                self.chat_model = settings.get('OPENROUTER_CHAT_MODEL') or OPENROUTER_DEFAULT_MODEL
            else:
                self.setup_notice = 'Для подключения Nemotron укажите OPENROUTER_API_KEY в файле .env.'
        elif self.provider == 'google':
            if self.google_api_key:
                self.chat_model = settings.get('GOOGLE_CHAT_MODEL') or GEMINI_DEFAULT_MODEL
            else:
                self.setup_notice = 'Для подключения Gemini укажите GOOGLE_API_KEY в файле .env.'
        elif self.provider == 'openai' and (self.local_provider or (self.api_key and self.api_key != self.trace_key)):
            self.chat_model = settings.get('LLM_CHAT_MODEL') or ('gpt-5-mini' if self.base_url == OPENAI_URL else None)
        self.embedding_model = settings.get('LLM_EMBED_MODEL')
        # Эмбеддинги выбираются по имени модели: «vendor/model» — OpenRouter, «gemini-…» — Google,
        # иначе LLM_BASE_URL. У Groq эмбеддингов нет, поэтому при нём векторы считает другой провайдер.
        if self.provider == 'google' and self.google_api_key and (not self.embedding_model or '/' in self.embedding_model):
            self.embedding_model = GEMINI_EMBED_MODEL
        model = self.embedding_model or ''
        if '/' in model and self.openrouter_api_key:
            self.embed_url, self.embed_key = OPENROUTER_URL, self.openrouter_api_key
        elif model.startswith(('gemini-', 'text-embedding-0')) and self.google_api_key:
            self.embed_url, self.embed_key = GEMINI_OPENAI_URL, self.google_api_key
        else:
            self.embed_url, self.embed_key = self.base_url, self.api_key
        self.port = int(settings.get('PORT') or '8012')
        self.vision_model = (settings.get('GROQ_VISION_MODEL') or GROQ_VISION_MODEL) if self.groq_api_key else None

    def describe_image(self, data_url, question=''):
        """Текстовое описание фото: дальше оно идёт в поиск по ПДД и в контекст основной модели."""
        if not self.vision_model:
            raise ModelUnavailable('Чтобы бот понимал фото, укажите GROQ_API_KEY в файле .env.')
        content = [{'type': 'text', 'text': f'{VISION_PROMPT}\nВопрос ученика: {question}'},
                   {'type': 'image_url', 'image_url': {'url': data_url}}]
        payload = {'model': self.vision_model, 'max_tokens': 500, 'temperature': 0,
                   'messages': [{'role': 'user', 'content': content}]}
        for attempt in range(2):
            try:
                reply = self.request('chat/completions', payload, GROQ_URL, self.groq_api_key, timeout=45)
                break
            except HTTPError as error:
                if error.code == 429 and attempt == 0:
                    time.sleep(4)
                    continue
                log.warning('Модель зрения отклонила фото: HTTP %s', error.code)
                raise ModelUnavailable({
                    400: 'Модель не смогла открыть фото. Попробуйте другое изображение (JPEG или PNG).',
                    401: 'Groq отклонил запрос (401). Проверьте GROQ_API_KEY.',
                    404: 'Groq не нашёл модель для фото (404). Проверьте GROQ_VISION_MODEL в .env.',
                    413: 'Фото слишком большое для модели. Попробуйте снимок поменьше.',
                    429: 'Groq сообщил о лимите запросов (429). Отправьте фото чуть позже.',
                }.get(error.code, f'Модель, которая распознаёт фото, вернула ошибку ({error.code}).')) from error
            except (URLError, TimeoutError, OSError) as error:
                raise ModelUnavailable('Не удалось связаться с моделью, которая распознаёт фото.') from error
        text = str(reply['choices'][0]['message'].get('content') or '')
        text = re.sub(r'<think>.*?</think>', '', text, flags=re.S).strip()
        if not text:
            raise ModelUnavailable('Модель не смогла описать фото.')
        return text[:1500]

    @cached_property
    def chat_client(self):
        if self.provider == 'openrouter':
            from langchain_openrouter import ChatOpenRouter

            return ChatOpenRouter(model=self.chat_model, api_key=self.openrouter_api_key, base_url=OPENROUTER_URL,
                                  timeout=20_000, max_retries=0, max_tokens=800)
        if self.provider == 'groq':
            from langchain_openai import ChatOpenAI

            # gpt-oss spends part of the limit on reasoning, so it is higher than OpenRouter's 800.
            return ChatOpenAI(model=self.chat_model, base_url=GROQ_URL, api_key=self.groq_api_key, timeout=30,
                              max_retries=0, use_responses_api=False, max_tokens=2048)
        if self.provider == 'google':
            from langchain_google_genai import ChatGoogleGenerativeAI

            return ChatGoogleGenerativeAI(model=self.chat_model, api_key=self.google_api_key, vertexai=False,
                                          timeout=12, max_retries=0, max_output_tokens=2048)
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=self.chat_model, base_url=self.base_url, api_key=self.api_key or 'local',
                          timeout=12, max_retries=0, use_responses_api=False, max_tokens=2048)

    @cached_property
    def trace_client(self):
        from langsmith import Client

        return Client(api_key=self.trace_key)

    def request(self, path, payload, base_url=None, api_key=None, timeout=60):
        headers = {'Content-Type': 'application/json', 'User-Agent': 'pdd-practice'}
        api_key = self.api_key if api_key is None else api_key
        if api_key:
            headers['Authorization'] = f'Bearer {api_key}'
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        request = Request(f'{base_url or self.base_url}/{path}', data=body, headers=headers)
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)

    def answer(self, question, context=()):
        if context:
            messages = [{
                'role': 'system',
                'content': 'Объясняй ПДД Казахстана по выдержкам. Если сведений не хватает, сообщи об этом. '
                           'Указывай номер пункта, сохраняй условия и исключения. Не добавляй ссылки.'
            }, {
                'role': 'system',
                'content': '\n\n'.join(f"Пункт {rule['rule_number']}. {rule['text']}" for rule in context)
            }]
        else:
            messages = [{'role': 'system', 'content': 'Кратко ответь по ПДД Казахстана. Если не уверен, скажи об этом.'}]
        messages.append({'role': 'user', 'content': question})
        content = self.agent_message(messages, [])['content']
        if not isinstance(content, str) or not content.strip():
            raise ValueError('Модель вернула пустой ответ.')
        return content.strip()

    def agent_message(self, messages, tools, max_tokens=None):
        try:
            from langchain_core.messages import convert_to_openai_messages
            from langsmith import tracing_context
            from httpx import HTTPError

            if self.provider == 'openrouter':
                from openrouter.errors import OpenRouterError

                provider_errors = (OpenRouterError, HTTPError)
            elif self.provider == 'google':
                from google.genai.errors import APIError
                from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError

                provider_errors = (APIError, ChatGoogleGenerativeAIError, HTTPError)
            else:
                from openai import OpenAIError

                provider_errors = (OpenAIError, HTTPError)
        except ImportError as error:
            raise ModelUnavailable('Установите зависимости из requirements-agent.txt.') from error
        try:
            with tracing_context(enabled=self.trace_enabled, client=self.trace_client if self.trace_enabled else None,
                                 project_name=self.trace_project):
                client = self.chat_client
                if max_tokens:
                    # Длинные ответы (например, набор новых задач) не помещаются в обычный лимит OpenRouter.
                    field = 'max_output_tokens' if self.provider == 'google' else 'max_tokens'
                    client = client.model_copy(update={field: max_tokens})
                client = client.bind_tools(tools, tool_choice='auto') if tools else client
                try:
                    reply = client.invoke(messages)
                except provider_errors as error:
                    # Поминутный лимит бесплатных моделей часто снимается через несколько секунд: один повтор.
                    if (getattr(error, 'status_code', None) or getattr(error, 'code', None)) != 429:
                        raise
                    # Groq пишет, сколько ждать («try again in 6.8s»): лимит токенов в минуту снимается быстро.
                    wait = re.search(r'try again in ([\d.]+)s', str(error))
                    time.sleep(min(float(wait[1]) + 0.5, 15) if wait else 4)
                    reply = client.invoke(messages)
        except provider_errors as error:
            notice = 'Не удалось получить ответ модели.'
            if self.provider == 'openrouter':
                notice = openrouter_error_notice(error)
            elif self.provider == 'groq':
                notice = groq_error_notice(error)
            elif self.provider == 'google':
                notice = google_error_notice(error)
            raise ModelUnavailable(notice) from error
        message = convert_to_openai_messages(reply)
        if self.provider in {'google', 'openrouter'}:
            message['content'] = str(reply.text)
            # Keep the provider's reasoning metadata for the next tool turn.
            message['native_message'] = reply
        return message

    def embed(self, texts, model=None, timeout=60):
        vectors = []
        # Крупные пакеты экономят запросы: у бесплатных моделей лимит считается в запросах, а не в текстах.
        # Gemini принимает до 100 текстов в одном запросе.
        for start in range(0, len(texts), 100):
            batch = texts[start:start + 100]
            response = self.request('embeddings', {'model': model or self.embedding_model, 'input': batch},
                                    self.embed_url, self.embed_key, timeout)
            entries = sorted(response['data'], key=lambda item: item['index'])
            if [item['index'] for item in entries] != list(range(len(batch))):
                raise ValueError('Ответ модели не соответствует отправленным текстам.')
            for entry in entries:
                vector = entry['embedding']
                length = math.hypot(*vector)
                if not length or not math.isfinite(length):
                    raise ValueError('Модель вернула некорректный вектор.')
                vectors.append([value / length for value in vector])
        return vectors

    def embedding_search(self, rules, questions, limit=5):
        vectors = self.embed([f"{rule['chapter']}\n{rule['text']}" for rule in rules])
        results = []
        for query in self.embed(questions):
            scores = [sum(a * b for a, b in zip(vector, query, strict=True)) for vector in vectors]
            ranked = sorted(range(len(rules)), key=scores.__getitem__, reverse=True)
            results.append([rules[index] for index in ranked[:limit]])
        return results


class Embedder:
    """Эмбеддинги с кешем: векторы фрагментов корпуса хранятся в data/embeddings, чтобы не пересчитывать их."""

    def __init__(self, client, model=None, persist_queries=False, timeout=60):
        self.client, self.model = client, model or client.embedding_model
        self.persist_queries, self.timeout = persist_queries, timeout
        self.path = EMBED_CACHE / (self.model.replace('/', '__').replace(':', '_') + '.jsonl')
        self.cache = {}
        if self.path.is_file():
            for line in self.path.read_text(encoding='utf-8').splitlines():
                item = json.loads(line)
                self.cache[item['h']] = array('f', base64.b64decode(item['v'])).tolist()

    def key(self, text):
        return hashlib.sha1(f'{self.model}\n{text}'.encode('utf-8')).hexdigest()

    def _embed(self, texts, persist):
        missing = list(dict.fromkeys(text for text in texts if self.key(text) not in self.cache))
        if missing:
            vectors = self.client.embed(missing, self.model, self.timeout)
            lines = []
            for text, vector in zip(missing, vectors, strict=True):
                self.cache[self.key(text)] = vector
                if persist:
                    packed = base64.b64encode(array('f', vector).tobytes()).decode('ascii')
                    lines.append(json.dumps({'h': self.key(text), 'v': packed}) + '\n')
            if lines:
                EMBED_CACHE.mkdir(parents=True, exist_ok=True)
                with self.path.open('a', encoding='utf-8', newline='\n') as file:
                    file.writelines(lines)
        return [self.cache[self.key(text)] for text in texts]

    def embed_documents(self, texts):
        return self._embed(texts, persist=True)

    def prefetch(self, texts):
        """Векторы для набора запросов одним пакетом (для оценки): потом embed_query берёт их из кеша."""
        self._embed(list(texts), persist=self.persist_queries)

    def embed_query(self, text):
        return self._embed([text], persist=self.persist_queries)[0]
