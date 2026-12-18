import base64
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import Mock, patch

from agent import CITATION, DASHES, StudyAgent, spelled_numbers
from model import ModelClient, ModelUnavailable, google_error_notice
from pdd import Corpus, load_jsonl


def tool_call(name, arguments, call_id='call_ag_test'):
    return {'tool_calls': [{'id': call_id, 'type': 'function',
                            'function': {'name': name, 'arguments': json.dumps(arguments)}}]}


class StudyAgentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus = Corpus()
        cls.practice = load_jsonl('practice_questions.jsonl')

    def agent(self, model=None):
        return StudyAgent(self.corpus, self.practice, model or Mock(chat_model=None))

    def test_crash_typo_and_followup(self):
        prompt = 'так вот попал аврию как можно решить проблему'
        first = self.agent().run(prompt, [], {})
        self.assertIn('112', first['text'])
        self.assertEqual([item['id'] for item in first['sources']],
                         ['pdd-ru-9', 'pdd-ru-44', 'pdd-ru-45', 'pdd-ru-8', 'egov-dtp'])
        second = self.agent().run('А если никто не пострадал?', [{'role': 'user', 'content': prompt}], {})
        self.assertIn('пункт 8', second['text'])

    def test_crash_described_without_word_dtp(self):
        for question in ('так сбил человека с авто что можно делать?', 'наехал на пешехода', 'сбили ребенка на зебре',
                         'у меня кровь, разбил машину'):
            with self.subTest(question=question):
                result = self.agent().run(question, [], {})
                self.assertEqual(result['mode'], 'local')
                self.assertTrue(result['text'].startswith('Сразу звоните 112'))
                self.assertIn('доврачебную помощь', result['text'])
                self.assertEqual(result['sources'][0]['id'], 'pdd-ru-9')
                self.assertIn('8) при дорожно-транспортном происшествии', result['sources'][0]['passage'])
        for question in ('врезался в машину впереди', 'стукнул машину на парковке'):
            with self.subTest(question=question):
                self.assertIn('Есть ли пострадавшие?', self.agent().run(question, [], {})['text'])
        calm = self.agent().run('помял бампер другому авто, все целы', [], {})
        self.assertIn('пункт 8', calm['text'])
        for question in ('Можно ли обгонять на переезде?', 'Можно ли стукнуть по рулю?'):
            with self.subTest(question=question):
                self.assertNotIn('112', self.agent().run(question, [], {})['text'])

    def test_new_topic_and_its_followup_do_not_reuse_crash(self):
        history = [{'role': 'user', 'content': 'Попал в аврию, что делать?'}]
        question = 'А что такое светафор?'
        switched = self.agent().run(question, history, {})
        self.assertIn('светофор', switched['text'].lower())
        # Lexical-only search: п. 23 and п. 28 of this chapter differ by ~0.001 and swap when the corpus grows
        # (hybrid search with bge-m3 puts п. 23 first); the point here is the chapter, not the crash rules.
        self.assertEqual(switched['sources'][0]['chapter'], 'Сигналы светофора и регулировщика')
        self.assertNotIn('112', switched['text'])
        history.append({'role': 'user', 'content': question})
        follow_up = self.agent().run('Объясни проще', history, {})
        self.assertEqual(follow_up['sources'][0]['id'], switched['sources'][0]['id'])
        red = self.agent().run('А что значит красный сигнал?', history, {})
        self.assertEqual(red['sources'][0]['id'], 'pdd-ru-24')
        self.assertIn('запрещает движение', red['text'])

    def test_practice_uses_progress_and_hides_key(self):
        result = self.agent().run('Покажи мой прогресс и подбери задание', [], {
            'Маневрирование': {'right': 0, 'total': 3}, 'Перекрёстки': {'right': 3, 'total': 3},
        })
        self.assertEqual(result['practice']['topic'], 'Маневрирование')
        self.assertNotIn('correct_index', result['practice'])
        self.assertEqual(len(result['tools']), 2)

    def test_definition_questions_use_term_passage(self):
        result = self.agent().run('Что такое обгон?', [], {})
        self.assertEqual(result['sources'][0]['id'], 'pdd-ru-2')
        self.assertIn('обгон - опережение', result['sources'][0]['passage'])
        self.assertLess(len(result['sources'][0]['passage']), 1000)
        gesture = self.agent().run('Что означает жест регулировщика руки в стороны?', [], {})
        self.assertEqual(gesture['sources'][0]['id'], 'pdd-ru-33')

    def test_review_mistakes_and_repeat_them_first(self):
        agent = self.agent()
        result = agent.run('Разбери мои ошибки', [], {'Обгон': {'right': 0, 'total': 1}}, ['practice-13'], ['practice-13'])
        self.assertIn('Правильно: Нельзя', result['text'])
        self.assertEqual([rule['id'] for rule in result['sources']], ['pdd-ru-81'])
        profile = agent.profile({'Обгон': {'right': 0, 'total': 1}, 'Скорость': {'right': 0, 'total': 2}},
                                ['practice-13'], ['practice-13', 'practice-10', 'practice-11'])
        self.assertEqual(profile['weak_topics'][0], 'Скорость')
        self.assertEqual(agent.recommend('', profile)['id'], 'practice-13')
        self.assertEqual(agent.recommend('скорость', profile)['id'], 'practice-12')
        empty = agent.run('Разбери мои ошибки', [], {}, [], [])
        self.assertNotIn('Правильно:', empty['text'])

    def test_profile_rejects_unknown_ids_and_reaches_model_prompt(self):
        agent = self.agent()
        profile = agent.profile({'Обгон': {'right': 1, 'total': 4}, 'Чужая тема': {'right': 0, 'total': 9}},
                                ['practice-13', 'evil', 5], 'not-a-list')
        self.assertEqual(profile['topics'], {'Обгон': {'right': 1, 'total': 4}})
        self.assertEqual(profile['mistakes'], ['practice-13'])
        self.assertIn('Слабые темы: Обгон', agent.instructions(profile))

    def test_model_sees_passage_not_whole_rule(self):
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [
            tool_call('search_rules', {'query': 'что такое обгон'}),
            {'content': 'Обгон — опережение с выездом из занимаемой полосы [pdd-ru-2].'},
        ]
        result = self.agent(model).run('Что такое обгон?', [], {})
        self.assertEqual(result['mode'], 'llm')
        tool_message = model.agent_message.call_args_list[1][0][0][-1]
        sent = json.loads(tool_message['content'])['sources']
        self.assertEqual(sent[0]['id'], 'pdd-ru-2')
        self.assertLess(len(sent[0]['text']), 1600)
        self.assertNotIn('passage', sent[0])

    def test_model_answers_smalltalk_and_gets_context_before_first_call(self):
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [{'content': 'Привет! Я репетитор по ПДД Казахстана.'}]
        hello = self.agent(model).run('просто привет кто ты спрашиваю', [], {})
        self.assertEqual((hello['mode'], hello['sources']), ('llm', []))
        self.assertEqual([message['role'] for message in model.agent_message.call_args[0][0]], ['system', 'user'])
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [{'content': 'Обгон запрещён на переездах [pdd-ru-81].'}]
        result = self.agent(model).run('Можно ли обгонять на переезде?', [], {})
        self.assertEqual(model.agent_message.call_count, 1)
        context = model.agent_message.call_args[0][0][1]
        self.assertIn('Найденные пункты ПДД', context['content'])
        self.assertIn('pdd-ru-81', context['content'])
        self.assertEqual((result['mode'], result['sources'][0]['id']), ('llm', 'pdd-ru-81'))
        self.assertIn('(п.\u00a081)', result['text'])

    def test_model_handles_crash_but_112_is_guaranteed(self):
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [{'content': 'Остановитесь и окажите помощь пострадавшему [pdd-ru-9].'}]
        result = self.agent(model).run('так сбил человека с авто что можно делать?', [], {})
        self.assertEqual(result['mode'], 'llm')
        self.assertTrue(result['text'].startswith('Сразу звоните 112'))
        self.assertEqual(result['sources'][0]['id'], 'pdd-ru-9')

    def test_direct_lookup_and_missing_rule(self):
        self.assertEqual(self.agent().run('Что означает пункт 24?', [], {})['sources'][0]['id'], 'pdd-ru-24')
        missing = self.agent().run('Пункт 9999', [], {})
        self.assertFalse(missing['sources'])
        self.assertIn('нет в текущем корпусе', missing['text'])

    def test_model_retries_empty_retrieval_and_uses_verified_source(self):
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [
            tool_call('search_rules', {'query': 'абракадабра'}, 'empty'),
            tool_call('get_rule', {'number': '24'}, 'source'),
            {'content': 'Мигающий жёлтый предупреждает об опасности [pdd-ru-24].'},
        ]
        result = self.agent(model).run('Что означает жёлтый мигающий?', [], {})
        self.assertEqual(result['mode'], 'llm')
        self.assertIn('(п.\u00a024)', result['text'])
        self.assertEqual([rule['id'] for rule in result['sources']], ['pdd-ru-24'])
        self.assertEqual(model.agent_message.call_count, 3)

    def test_self_check_retries_an_answer_without_citations_once(self):
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [{'content': 'Обгонять там нельзя.'},
                                           {'content': 'Обгон на переезде запрещён [pdd-ru-81].'}]
        result = self.agent(model).run('Можно ли обгонять на железнодорожном переезде?', [], {})
        self.assertEqual(model.agent_message.call_count, 2)
        sent = model.agent_message.call_args_list[1][0][0]
        self.assertTrue(any('Проверка ответа' in str(m.get('content')) for m in sent))
        self.assertEqual([rule['id'] for rule in result['sources']], ['pdd-ru-81'])
        # Retry failed: the first answer is kept instead of the local excerpt; no third call.
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [{'content': 'Обгонять там нельзя.'}, TimeoutError('Provider timed out')]
        result = self.agent(model).run('Можно ли обгонять на железнодорожном переезде?', [], {})
        self.assertEqual((result['mode'], result['text']), ('llm', 'Обгонять там нельзя.'))
        self.assertEqual(model.agent_message.call_count, 2)
        # Without the self-check (ablation) and for small talk there is no retry.
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [{'content': 'Обгонять там нельзя.'}]
        StudyAgent(self.corpus, self.practice, model, self_check=False).run('Можно ли обгонять на переезде?', [], {})
        model.agent_message.side_effect = [{'content': 'Привет! Я репетитор по ПДД.'}]
        self.agent(model).run('Привет', [], {})
        self.assertEqual(model.agent_message.call_count, 2)

    def test_self_check_compares_numbers_with_the_found_rules(self):
        def run(question, *replies):
            model = Mock(chat_model='simulation')
            model.agent_message.side_effect = [{'content': reply} for reply in replies]
            result = self.agent(model).run(question, [], {})
            hints = [m['content'] for m in model.agent_message.call_args_list[-1][0][0]
                     if 'Проверка ответа' in str(m.get('content'))]
            return result, model.agent_message.call_count, hints
        # t18: the answer cites the city limit while the found п. 75 sets 50 км/ч for towing.
        result, calls, hints = run('С какой скоростью можно буксировать машину?',
                                   'В населённом пункте не более 60 км/ч [pdd-ru-73].',
                                   'При буксировке — не более 50 км/ч [pdd-ru-75].')
        self.assertEqual(calls, 2)
        self.assertIn('[pdd-ru-75] «2) 50 км/ч - при буксировке', hints[0])
        self.assertEqual([rule['id'] for rule in result['sources']], ['pdd-ru-75'])
        # A made-up distance; the Rules spell «ближе ста метров», so 100 м is a known number.
        _, calls, hints = run('Можно ли обгонять перед железнодорожным переездом?',
                              'Нельзя ближе 150 м до переезда [pdd-ru-81].', 'Нельзя ближе 100 м [pdd-ru-81].')
        self.assertEqual(calls, 2)
        self.assertIn('150 м', hints[0])
        for question, reply in (('С какой скоростью можно буксировать машину?', 'Не более 50 км/ч [pdd-ru-75].'),
                                ('Можно ли обгонять перед железнодорожным переездом?',
                                 'Нельзя на переезде и ближе 100 метров перед ним [pdd-ru-81].')):
            with self.subTest(question=question):
                self.assertEqual(run(question, reply)[1], 1)
        self.assertEqual(spelled_numbers('трех тысяч пятьсот килограмм, ближе ста метров, жүз елу метр, он бес'),
                         {3500, 100, 150, 15})

    def test_requested_task_comes_from_the_trainer_not_from_the_model(self):
        made_up = {'content': 'Задание: на какой скорости можно обгонять? Правильный ответ: до 60 км/ч.'}
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [made_up, tool_call('recommend_practice', {'topic': 'Обгон'}),
                                           {'content': 'Вот задание по обгону.'}]
        result = self.agent(model).run('Дай задание по обгону', [], {})
        sent = model.agent_message.call_args_list[1][0][0]
        hints = [m['content'] for m in sent if 'Проверка ответа' in str(m.get('content'))]
        self.assertIn('recommend_practice', hints[0])
        self.assertEqual(result['practice']['topic'], 'Обгон')
        # The model ignores the retry too: the agent picks the task itself.
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [made_up, made_up]
        result = self.agent(model).run('Дай задание по обгону', [], {})
        self.assertEqual((result['mode'], result['practice']['topic']), ('llm', 'Обгон'))
        self.assertNotIn('correct_index', result['practice'])

    def test_unknown_citation_is_removed_and_provider_failure_uses_local_answer(self):
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [{'content': 'Красный запрещает движение [pdd-ru-24], штраф [pdd-ru-99].'}]
        result = self.agent(model).run('Расскажи про пункт 24', [], {})
        self.assertEqual(result['mode'], 'llm')
        self.assertNotIn('pdd-ru-99', result['text'])
        self.assertEqual([rule['id'] for rule in result['sources']], ['pdd-ru-24'])
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [TimeoutError('Provider timed out')]
        result = self.agent(model).run('Расскажи про пункт 24', [], {})
        self.assertEqual(result['mode'], 'local')
        self.assertEqual(result['sources'][0]['id'], 'pdd-ru-24')

    def test_gemini_billing_error_is_visible_without_provider_details(self):
        class GoogleError(Exception):
            code = 403
            message = 'The Gemini API free tier is not available for this project. Private provider detail.'

        model = Mock(chat_model='gemini-test')
        model.agent_message.side_effect = ModelUnavailable(google_error_notice(GoogleError()))
        result = self.agent(model).run('Что значит красный сигнал?', [], {})
        self.assertEqual(result['mode'], 'local')
        self.assertIn('недоступен бесплатный тариф', result['notice'])
        self.assertNotIn('Private provider detail', result['notice'])
        self.assertEqual(result['sources'][0]['id'], 'pdd-ru-24')

    def test_openrouter_selection_does_not_use_saved_google_key(self):
        with patch.dict(os.environ, {'LLM_PROVIDER': 'openrouter', 'GOOGLE_API_KEY': 'test-google',
                                     'OPENROUTER_API_KEY': '', 'LLM_BASE_URL': 'https://api.openai.com/v1'}):
            model = ModelClient()
            self.assertEqual(model.provider, 'openrouter')
            self.assertIsNone(model.chat_model)
            result = self.agent(model).run('Что значит красный сигнал?', [], {})
            self.assertIn('OPENROUTER_API_KEY', result['notice'])
            self.assertEqual(result['sources'][0]['id'], 'pdd-ru-24')

    def test_groq_selection_routes_embeddings_elsewhere(self):
        with patch.dict(os.environ, {'LLM_PROVIDER': 'groq', 'GROQ_API_KEY': 'gsk_test', 'GROQ_CHAT_MODEL': '',
                                     'OPENROUTER_API_KEY': 'sk-or-test',
                                     'LLM_EMBED_MODEL': 'nvidia/nemotron-3.5-embed-1b:free'}):
            model = ModelClient()
            self.assertEqual((model.provider, model.chat_model), ('groq', 'openai/gpt-oss-120b'))
            self.assertEqual((model.embed_url, model.embed_key), ('https://openrouter.ai/api/v1', 'sk-or-test'))
        with patch.dict(os.environ, {'LLM_PROVIDER': 'groq', 'GROQ_API_KEY': ''}):
            model = ModelClient()
            self.assertIsNone(model.chat_model)
            self.assertIn('GROQ_API_KEY', model.setup_notice)

    @unittest.skipUnless(find_spec('langchain_openai'), 'Requires langchain-openai')
    def test_langchain_adapters_exchange_tools_over_http(self):
        payloads = []

        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                payloads.append(payload)
                has_result = any(message['role'] == 'tool' for message in payload['messages'])
                if has_result:
                    message = {'content': 'Красный сигнал запрещает движение [pdd-ru-24].'}
                else:
                    message = tool_call('get_rule', {'number': '24'})
                    message['content'] = None
                data = json.dumps({'id': 'test-id', 'object': 'chat.completion', 'created': 1,
                                   'system_fingerprint': None,
                                   'model': 'test-model', 'choices': [{'index': 0,
                                   'finish_reason': 'stop' if has_result else 'tool_calls',
                                   'message': {'role': 'assistant', **message}}]}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(('127.0.0.1', 0), Provider) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                local_url = f'http://127.0.0.1:{server.server_port}/v1'
                with patch.dict(os.environ, {'LLM_BASE_URL': local_url, 'LLM_PROVIDER': 'openai',
                                           'LLM_CHAT_MODEL': 'test-model', 'LLM_API_KEY': '',
                                           'GOOGLE_API_KEY': '', 'GEMINI_API_KEY': '',
                                           'LANGSMITH_TRACING': 'false', 'NO_PROXY': '127.0.0.1'}):
                    result = self.agent(ModelClient()).run('Что значит красный сигнал?', [], {})
                if find_spec('langchain_openrouter'):
                    from langchain_openrouter import ChatOpenRouter

                    def local_openrouter(**kwargs):
                        kwargs['base_url'] = local_url
                        return ChatOpenRouter(**kwargs)

                    with patch.dict(os.environ, {'LLM_PROVIDER': 'openrouter', 'OPENROUTER_API_KEY': 'test-openrouter',
                                               'GOOGLE_API_KEY': 'test-google', 'LANGSMITH_TRACING': 'false',
                                               'NO_PROXY': '127.0.0.1'}):
                        with patch('langchain_openrouter.ChatOpenRouter', side_effect=local_openrouter):
                            router_agent = self.agent(ModelClient())
                            question = 'Что значит красный сигнал?'
                            router_result = router_agent.run_model({'question': question, 'history': [],
                                                                    'progress': router_agent.profile({})})
                    self.assertEqual(router_result['mode'], 'llm')
                    self.assertEqual(router_result['sources'][0]['id'], 'pdd-ru-24')
                    self.assertTrue(payloads[2]['model'].endswith(':free'))
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(result['mode'], 'llm')
        self.assertEqual(result['sources'][0]['id'], 'pdd-ru-24')
        self.assertEqual(len(payloads), 4 if find_spec('langchain_openrouter') else 2)
        self.assertTrue(payloads[0]['tools'])
        tool_result = next(message for message in payloads[1]['messages'] if message['role'] == 'tool')
        self.assertEqual(json.loads(tool_result['content'])['sources'][0]['id'], 'pdd-ru-24')

    @unittest.skipUnless(find_spec('langchain_google_genai'), 'Requires langchain-google-genai')
    def test_gemini_keeps_native_tool_call_and_returns_rag_answer(self):
        from langchain_google_genai import ChatGoogleGenerativeAI

        payloads = []
        signature = 'dGVzdC1zaWduYXR1cmU='

        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                payloads.append(payload)
                parts = [part for item in payload['contents'] for part in item['parts']]
                if any('functionResponse' in part for part in parts):
                    part = {'text': 'Красный запрещает движение [pdd-ru-24].'}
                    reason = 'STOP'
                else:
                    part = {'functionCall': {'name': 'get_rule', 'args': {'number': '24'}},
                            'thoughtSignature': signature}
                    reason = 'STOP'
                data = json.dumps({'candidates': [{'content': {'role': 'model', 'parts': [part]},
                                                    'finishReason': reason, 'index': 0}]}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(('127.0.0.1', 0), Provider) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def local_gemini(**kwargs):
                    return ChatGoogleGenerativeAI(base_url=f'http://127.0.0.1:{server.server_port}', **kwargs)

                with patch.dict(os.environ, {'LLM_PROVIDER': 'google', 'GOOGLE_API_KEY': 'test-only',
                                           'GOOGLE_CHAT_MODEL': 'gemini-3.5-flash-lite',
                                           'LANGSMITH_TRACING': 'false', 'NO_PROXY': '127.0.0.1'}):
                    with patch('langchain_google_genai.ChatGoogleGenerativeAI', side_effect=local_gemini):
                        result = self.agent(ModelClient()).run('Что значит красный сигнал?', [], {})
            finally:
                server.shutdown()
                thread.join()

        self.assertEqual(result['mode'], 'llm')
        self.assertEqual(result['sources'][0]['id'], 'pdd-ru-24')
        self.assertEqual(len(payloads), 2)
        parts = [part for item in payloads[1]['contents'] for part in item['parts']]
        self.assertTrue(any(part.get('thoughtSignature') == signature for part in parts))
        self.assertTrue(any('pdd-ru-24' in json.dumps(part['functionResponse'])
                            for part in parts if 'functionResponse' in part))

    def test_photo_description_drives_search_and_reaches_model(self):
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [{'content': 'Обгон на переезде запрещён [pdd-ru-81].'}]
        photo = 'На фото железнодорожный переезд без шлагбаума, впереди медленно едет грузовик.'
        result = self.agent(model).run('Можно ли здесь обгонять?', [], {}, photo=photo)
        messages = model.agent_message.call_args[0][0]
        self.assertTrue(any('pdd-ru-81' in message['content'] for message in messages if message['role'] == 'system'))
        self.assertTrue(any(photo in message['content'] for message in messages if message['role'] == 'system'))
        self.assertEqual(messages[-1], {'role': 'user', 'content': 'Можно ли здесь обгонять?'})
        self.assertEqual(result['sources'][0]['id'], 'pdd-ru-81')

    def test_photo_upload_is_validated(self):
        from app import parse_image
        png = 'data:image/png;base64,' + base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'0' * 64).decode()
        self.assertEqual(parse_image(png), png)
        self.assertIsNone(parse_image(None))
        for bad in ('data:text/html;base64,PGI+', 'data:image/png;base64,@@@', 'https://example.com/a.png', 42):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_image(bad)

    def test_citation_variants_from_models(self):
        # Модели пишут ссылки с пробелами, жирным шрифтом и неразрывными дефисами — все варианты должны распознаваться.
        text = 'а [pdd\u2011ru\u20112]. б [ pdd-ru-9 ] в [**pdd-ru-12-3**] г 【pdd-ru-81】 д [\u200bpdd-ru-145]'
        text = CITATION.sub(lambda match: f"[{DASHES.sub('-', match[1])}]", text)
        self.assertEqual(CITATION.findall(text), ['pdd-ru-2', 'pdd-ru-9', 'pdd-ru-12-3', 'pdd-ru-81', 'pdd-ru-145'])
        # Several ids in one pair of brackets (found by the final check: «[pdd-ru-78, pdd-ru-80]» reached the student).
        from agent import split_citations
        text = split_citations('а [pdd-ru-78, pdd-ru-80] б 【pdd-ru-2; **pdd-sign-2.5**】 в [см. выше, ниже]')
        self.assertEqual(text, 'а [pdd-ru-78] [pdd-ru-80] б [pdd-ru-2] [pdd-sign-2.5] в [см. выше, ниже]')
        self.assertEqual(CITATION.findall(text), ['pdd-ru-78', 'pdd-ru-80', 'pdd-ru-2', 'pdd-sign-2.5'])

    def test_appendix_signs_and_markings_are_parsed(self):
        from collect import extract_appendices
        html = (Path(__file__).parent / 'data' / 'source' / 'adilet-534-ru.html').read_text(encoding='utf-8')
        entries = {entry['id']: entry for entry in extract_appendices(html, '2026-12-12')}
        self.assertEqual(entries['pdd-sign-2.5']['name'], 'Движение без остановки запрещено')
        # Примечание «Знак 2.5 может быть установлен…» относится к самому знаку.
        self.assertIn('перед железнодорожным переездом', entries['pdd-sign-2.5']['text'])
        self.assertEqual(entries['pdd-sign-1.4.1']['numbers'], [f'1.4.{n}' for n in range(1, 7)])
        self.assertEqual(entries['pdd-sign-4.1.1']['label'], 'знаки 4.1.1–4.1.6')
        self.assertIn('Линии 1.1 - 1.3 пересекать запрещается', entries['pdd-mark-1']['text'])
        # Пункт перечня «3.1 - 3.3, … - на маршрутные…» — не описание знака 3.1.
        self.assertNotIn('маршрутные', entries['pdd-sign-3.1']['text'])

    def test_kazakh_text_has_the_russian_rule_numbers(self):
        from collect import extract_rules, extract_rules_kk
        source = Path(__file__).parent / 'data' / 'source'
        russian = extract_rules((source / 'adilet-534-ru.html').read_text(encoding='utf-8'), '2026-12-12')
        kazakh = extract_rules_kk((source / 'adilet-534-kk.html').read_text(encoding='utf-8'), '2026-12-18', russian)
        self.assertEqual([rule['rule_number'] for rule in kazakh], [rule['rule_number'] for rule in russian])
        rules = {rule['id']: rule for rule in kazakh}
        # In the Kazakh source the sub-items of п. 73 are typed «1.» instead of «1)»: they stay in п. 73.
        self.assertIn('1) көлік құралдарына – сағатына 60 километрден', rules['pdd-kk-73']['text'])
        self.assertEqual(rules['pdd-kk-73']['label'], '73-тармақ')
        self.assertFalse(any('Ескерту.' in rule['text'] for rule in kazakh))

    def test_kazakh_question_searches_the_kazakh_text_only(self):
        from pdd import is_kazakh, terms
        from rag import off_topic
        self.assertEqual(terms('Қиылыста кімге', 'prefix'), ['қиылы', 'кімге'])  # «қ» is part of the word
        self.assertTrue(is_kazakh('бағдаршам деген не'))
        self.assertFalse(is_kazakh('что такое светофор'))
        self.assertTrue(all(rule['id'].startswith('pdd-kk-') for rule in self.corpus.search('бағдаршам деген не')))
        self.assertFalse(any(rule['id'].startswith('pdd-kk-') for rule in self.corpus.search('что такое обгон')))
        # The fallback used to call every Kazakh question off-topic: no Kazakh word occurs in the Russian text.
        self.assertFalse(off_topic(self.corpus, 'мопед жүргізуге неше жастан рұқсат етіледі?'))
        self.assertTrue(off_topic(self.corpus, 'алматыда ауа райы қандай?'))

    def test_a_word_used_once_in_the_rules_does_not_make_a_request_on_topic(self):
        from rag import off_topic
        # «погода» occurs once, in the vehicle admission document; the request is still off-topic.
        for question in ('какая погода в Алматы', 'посоветуй фильм на вечер', 'помоги с домашкой по математике'):
            with self.subTest(question=question):
                self.assertTrue(off_topic(self.corpus, question))
        self.assertFalse(off_topic(self.corpus, 'можно ли ездить на лысой резине'))

    def test_kazakh_typed_without_its_letters_or_in_latin_is_kazakh(self):
        from pdd import kazakh_query
        from rag import off_topic
        self.assertEqual(kazakh_query('кимге жол беру керек'), 'кімге жол беру керек')
        self.assertEqual(kazakh_query('qiylysta kimge jol beru kerek'), 'қиылыста кімге жол беру керек')
        self.assertEqual(kazakh_query('Mopedti neshe jastan zhurgizuge bolady'), 'мопедті неше жастан жүргізуге болады')
        # Russian, also in Latin or with typos, and English stay Russian / English.
        for question in ('Можно ли обгонять на мосту?', 'mozhno li na elektrosamokate ekhat po trotuaru?',
                         'Мжоно ли обгонять на мсоту?', 'can I overtake on a bridge?', 'привет кто ты'):
            with self.subTest(question=question):
                self.assertIsNone(kazakh_query(question))
        self.assertTrue(all(rule['id'].startswith('pdd-kk-') for rule in self.corpus.search('багдаршам деген не')))
        # The local fallback checks a Kazakh request against the Kazakh text, by prefixes, without question words.
        for question in ('Маған өлең жазып бер', 'Маган олен жазып бер', 'Палау қалай пісіреді?'):
            with self.subTest(question=question):
                self.assertTrue(off_topic(self.corpus, question))
        self.assertFalse(off_topic(self.corpus, 'Баска коликти суйрегенде кандай жылдамдыкпен журуге болады?'))

    def test_kazakh_signs_and_admission_have_the_russian_numbers_and_are_found(self):
        from collect import extract_admission, extract_appendices
        source = Path(__file__).parent / 'data' / 'source'
        russian_html = (source / 'adilet-534-ru.html').read_text(encoding='utf-8')
        kazakh_html = (source / 'adilet-534-kk.html').read_text(encoding='utf-8')
        russian = {entry['id'] for entry in extract_appendices(russian_html, '2026-12-12')}
        kazakh = {entry['id'].replace('pdd-kk-', 'pdd-', 1): entry for entry in
                  extract_appendices(kazakh_html, '2026-12-18', 'kk')}
        # The two texts differ in a few numbers («3.17» for «3.17.1» in the Kazakh one), not more.
        self.assertGreaterEqual(len(russian & set(kazakh)), 265)
        self.assertEqual(kazakh['pdd-sign-2.5']['label'], '2.5 белгісі')
        self.assertEqual(kazakh['pdd-sign-5.19.1']['numbers'], ['5.19.1', '5.19.2', '5.19.3'])
        self.assertEqual({entry['id'].replace('pdd-', 'pdd-kk-', 1) for entry in extract_admission(russian_html, '')},
                         {entry['id'] for entry in extract_admission(kazakh_html, '', 'kk')})
        self.assertEqual(self.corpus.search('2.5 белгісі нені білдіреді?')[0]['id'], 'pdd-kk-sign-2.5')
        self.assertEqual(self.corpus.search('Протектор биіктігі қанша болса жеңіл көлікті пайдалануға болмайды?')[0]['id'],
                         'pdd-kk-fault-19')
        self.assertEqual(CITATION.findall('[pdd-kk-sign-2.5] [pdd-kk-fault-g1] [pdd-kk-service-list]'),
                         ['pdd-kk-sign-2.5', 'pdd-kk-fault-g1', 'pdd-kk-service-list'])

    def test_kazakh_question_gets_a_kazakh_answer_with_kazakh_citations(self):
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [{'content': 'Бағдаршам жол жүрісін реттейді [pdd-kk-23].'},
                                           {'content': 'Светофор регулирует движение [pdd-ru-23].'}]
        agent = self.agent(model)
        result = agent.run('бағдаршам деген не', [], {})
        self.assertIn('(23-тармақ)', result['text'])
        self.assertEqual(result['sources'][0]['id'], 'pdd-kk-23')
        messages = model.agent_message.call_args_list[0][0][0]
        self.assertTrue(any('Ответь только на казахском' in m['content'] for m in messages if m['role'] == 'system'))
        agent.run('что такое светофор', [], {})
        messages = model.agent_message.call_args_list[1][0][0]
        self.assertFalse(any('казахском' in m['content'] for m in messages if m['role'] == 'system'))

    def test_vehicle_admission_and_faults_are_parsed_searchable_and_cited(self):
        from collect import extract_admission
        html = (Path(__file__).parent / 'data' / 'source' / 'adilet-534-ru.html').read_text(encoding='utf-8')
        entries = {entry['id']: entry for entry in extract_admission(html, '2026-12-12')}
        self.assertEqual(sum(entry['kind'] == 'tech' for entry in entries.values()), 15)
        self.assertIn('менее 1,6 мм', entries['pdd-fault-19']['text'])
        # The braking table is one cell per paragraph in HTML; it becomes readable rows.
        self.assertIn('Легковые автомобили с прицепом, категория М1: тормозной путь не более 14,7 м',
                      entries['pdd-fault-g1']['text'])
        self.assertIn('Служба скорой медицинской помощи', entries['pdd-service-list']['text'])
        # Found by an ordinary (not sign) question, slang included, and cited with its own label.
        self.assertEqual(self.corpus.search('Какая минимальная глубина протектора у легковушки?')[0]['id'],
                         'pdd-fault-19')
        self.assertEqual(self.corpus.search('можно ли ездить если не работают дворники')[0]['id'], 'pdd-fault-17')
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [{'content': 'Нет, меньше 1,6 мм нельзя [pdd-fault-19].'}]
        result = self.agent(model).run('Какая минимальная глубина протектора у легковушки?', [], {})
        self.assertIn('(перечень\u00a0неисправностей, п. 19)', result['text'])
        text = 'а [pdd-tech-14] б [pdd-fault-g1] в 【pdd‑service‑list】'
        text = CITATION.sub(lambda match: f"[{DASHES.sub('-', match[1])}]", text)
        self.assertEqual(CITATION.findall(text), ['pdd-tech-14', 'pdd-fault-g1', 'pdd-service-list'])

    def test_embedding_warm_up_only_for_a_local_server_and_never_raises(self):
        from app import warm_up
        cloud = Mock(embed_url='https://openrouter.ai/api/v1', embedding_model='some/model')
        self.assertIsNone(warm_up(cloud))
        cloud.embed.assert_not_called()
        local = Mock(embed_url='http://127.0.0.1:11434/v1', embedding_model='bge-m3')
        local.embed.side_effect = TimeoutError('cold load')
        with self.assertLogs('pdd.search', 'WARNING'):
            warm_up(local).join(5)
        local.embed.assert_called_once_with(['прогрев'], 'bge-m3', timeout=300)

    def test_requested_topic_wins_over_a_similar_weak_topic(self):
        # «Светофоры» share the stem «свето» with «Световые приборы и сигналы» and are the student's weak topic.
        profile = {'topics': {'Светофоры': {'right': 0, 'total': 3}}, 'weak_topics': ['Светофоры'],
                   'mistakes': ['practice-01'], 'answered': ['practice-01']}
        agent = self.agent()
        self.assertEqual(agent.recommend('Световые приборы и сигналы', profile)['topic'], 'Световые приборы и сигналы')
        self.assertEqual(agent.recommend('светофор', profile)['topic'], 'Светофоры')

    def test_sign_found_by_number_by_slang_and_by_photo_description(self):
        for question, expected in (('Что означает знак 2.4?', 'pdd-sign-2.4'), ('что значит знак кирпич', 'pdd-sign-3.1'),
                                   ('Красный восьмиугольный знак с белой надписью STOP', 'pdd-sign-2.5'),
                                   ('Синий круглый знак с красной каймой и красным крестом', 'pdd-sign-3.27'),
                                   ('Можно ли пересекать разметку 1.1?', 'pdd-mark-1.1')):
            with self.subTest(question=question):
                self.assertEqual(self.corpus.search(question)[0]['id'], expected)
        # Вопросы не о знаках ищут по основному тексту так же, как без приложений.
        self.assertEqual(self.corpus.search('Горит красный, перед перекрёстком есть стоп-линия')[0]['id'], 'pdd-ru-98')

    def test_sign_citation_and_lookup(self):
        model = Mock(chat_model='simulation')
        model.agent_message.side_effect = [{'content': 'Это знак «Движение без остановки запрещено» [pdd-sign-2.5].'}]
        result = self.agent(model).run('Что означает знак 2.5?', [], {})
        self.assertIn('(знак 2.5)', result['text'])
        self.assertEqual(result['sources'][0]['id'], 'pdd-sign-2.5')
        found = self.agent().execute('get_rule', {'number': 'разметка 1.14.2'}, {})['sources']
        self.assertEqual(found[0]['id'], 'pdd-mark-1.14.1')


    def test_complaint_in_local_mode_is_not_treated_as_rule_question(self):
        # Реплика «почему ты про пункт 20, я спрашивал о другом» — не запрос пункта 20.
        history = [{'role': 'user', 'content': 'Когда можно ехать на жёлтый?'}]
        result = self.agent().run('почему ты сейчас мне отправляешь про пункт 20 если я спрашивал вообще о другом?',
                                  history, {})
        self.assertEqual(result['sources'], [])
        self.assertIn('Напишите вопрос целиком', result['text'])
        # С темой ПДД это вопрос, а не жалоба.
        self.assertTrue(self.agent().run('Не понял, можно ли обгонять на мосту?', [], {})['sources'])
        self.assertEqual(self.agent().run('Что говорит пункт 20?', [], {})['sources'][0]['id'], 'pdd-ru-20')

if __name__ == '__main__':
    unittest.main()
