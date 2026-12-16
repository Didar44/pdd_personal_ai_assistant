import json
import unittest
from unittest.mock import Mock

from model import ModelUnavailable
from pdd import Corpus, load_jsonl
from quizgen import QuizGenerator


class QuizGeneratorTopicTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus = Corpus()
        cls.practice = load_jsonl('practice_questions.jsonl')

    def generator(self):
        return QuizGenerator(self.corpus, self.practice)

    def test_pick_rules_restricts_to_requested_topic(self):
        generator = self.generator()
        import random
        rng = random.Random(1)
        picked = generator.pick_rules(exclude=set(), count=5, rng=rng, topic='Обгон')
        self.assertTrue(picked)
        for rule_id in picked:
            rule = self.corpus.by_id[rule_id]
            self.assertEqual(generator.topic(rule), 'Обгон')

    def test_pick_rules_unknown_topic_returns_nothing(self):
        generator = self.generator()
        import random
        picked = generator.pick_rules(exclude=set(), count=5, rng=random.Random(1), topic='Совершенно несуществующая тема')
        self.assertEqual(picked, [])

    def test_generate_rejects_unknown_topic_before_calling_model(self):
        generator = self.generator()
        model = Mock(chat_model='simulation')
        with self.assertRaises(ValueError):
            generator.generate(model, topic='Совершенно несуществующая тема', seed=1)
        model.agent_message.assert_not_called()

    def test_generate_with_topic_only_uses_that_topics_rules(self):
        generator = self.generator()
        model = Mock(chat_model='simulation')

        def fake_message(messages, tools, max_tokens=None):
            user_text = messages[-1]['content']
            count = user_text.count('[')
            questions = [{'source': index + 1, 'question': f'Вопрос номер {index + 1} по теме?',
                         'options': ['Верно', 'Неверно', 'Тоже неверно'], 'correct_index': 0,
                         'explanation': 'Потому что так написано в пункте.'} for index in range(count)]
            return {'content': json.dumps({'questions': questions})}

        model.agent_message.side_effect = fake_message
        questions = generator.generate(model, lang='ru', count=5, seed=1, topic='Обгон')
        self.assertTrue(questions)
        for item in questions:
            rule = self.corpus.by_id[item['rule_ids'][0]]
            self.assertEqual(generator.topic(rule), 'Обгон')

    def test_generate_without_model_raises_model_unavailable(self):
        generator = self.generator()
        model = Mock(chat_model=None, setup_notice=None)
        with self.assertRaises(ModelUnavailable):
            generator.generate(model, topic='Обгон')

    def test_generate_with_rule_id_asks_about_that_rule_only(self):
        generator = self.generator()
        model = Mock(chat_model='simulation')
        model.agent_message.return_value = {'content': json.dumps({'questions': [
            {'source': 1, 'question': 'Вопрос про конкретный пункт целиком?',
             'options': ['Верно', 'Неверно', 'Тоже неверно'], 'correct_index': 0, 'explanation': 'Так написано в пункте.'},
        ]})}
        # count остаётся большим (по умолчанию ROUND_SIZE=10), но реально запрашивается только 1 пункт:
        # до исправления порога «слишком мало вопросов» сравнивался с count, а не с picked, и 1 < 10
        # ошибочно считалось провалом даже при stoprocentnom успехе.
        questions = generator.generate(model, rule_id='pdd-ru-81', seed=1)
        self.assertEqual(len(questions), 1)
        self.assertEqual(questions[0]['rule_ids'], ['pdd-ru-81'])

    def test_generate_with_unknown_rule_id_raises_before_calling_model(self):
        generator = self.generator()
        model = Mock(chat_model='simulation')
        with self.assertRaises(ValueError):
            generator.generate(model, rule_id='pdd-ru-does-not-exist', seed=1)
        model.agent_message.assert_not_called()

    def test_small_topic_pool_with_full_success_does_not_raise(self):
        # Регрессия: раунд с маленьким пулом (меньше count) и 100%-ным успехом не должен считаться
        # «слишком малым» только потому, что count был запрошен больше, чем доступно пунктов.
        generator = self.generator()
        model = Mock(chat_model='simulation')

        def fake_message(messages, tools, max_tokens=None):
            user_text = messages[-1]['content']
            count = user_text.count('[')
            questions = [{'source': index + 1, 'question': f'Вопрос номер {index + 1}?',
                         'options': ['Верно', 'Неверно', 'Тоже неверно'], 'correct_index': 0,
                         'explanation': 'Пояснение.'} for index in range(count)]
            return {'content': json.dumps({'questions': questions})}

        model.agent_message.side_effect = fake_message
        # Запрашиваем заведомо больше вопросов, чем в этой теме реально есть пунктов.
        questions = generator.generate(model, lang='ru', count=20, seed=1, topic='Буксировка и перевозки')
        self.assertTrue(questions)
        self.assertLess(len(questions), 20)


if __name__ == '__main__':
    unittest.main()
