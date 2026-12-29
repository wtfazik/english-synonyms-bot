import json
import unittest

from app.schema import parse_result
from scripts.evaluate_200 import RU, EN, checks
from test_bot import DATA


class EvaluationHarnessTests(unittest.TestCase):
    def test_corpus_is_100_distinct_words_per_language(self):
        self.assertEqual(len(RU),100)
        self.assertEqual(len(EN),100)
        self.assertEqual(len(set(RU)),100)
        self.assertEqual(len(set(EN)),100)

    def test_flags_example_that_lacks_the_claimed_word(self):
        card=json.loads(json.dumps(DATA))
        card["words"][0]["en"]="stuffv"
        card["words"][0]["example"]["en"]="The room is stuffy."
        result=parse_result(json.dumps(card))
        self.assertIn("example_missing_word",checks(result,"цель"))


if __name__=="__main__":
    unittest.main()
