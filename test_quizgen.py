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


if __name__ == '__main__':
    unittest.main()
