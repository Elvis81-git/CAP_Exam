import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import update_exams as u

class TestClean(unittest.TestCase):
    def test_circled_preserved(self):
        self.assertEqual(u.clean("上述①甲公司、②乙公司"), "上述①甲公司、②乙公司")
    def test_fullwidth_normalized(self):
        self.assertIn("ABC", u.clean("ＡＢＣ"))

class TestSplitOptions(unittest.TestCase):
    def test_four_options(self):
        q, opts, found = u.split_options("題幹 (A)甲 ( B )乙 ( C )丙 (D)丁")
        self.assertEqual(opts, {"A": "甲", "B": "乙", "C": "丙", "D": "丁"})
    def test_three_options_listening(self):
        q, opts, found = u.split_options("(A) one (B) two (C) three", 3)
        self.assertEqual(sorted(opts), ["A", "B", "C"])

class TestGarbled(unittest.TestCase):
    def test_duplicate_options(self):
        q = {"question": "x", "options": {"A": "2", "B": "2", "C": "1", "D": "3"}}
        self.assertTrue(u._is_garbled(q))
    def test_normal(self):
        q = {"question": "下列何者正確？",
             "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"}}
        self.assertFalse(u._is_garbled(q))

class TestValidate(unittest.TestCase):
    def test_listening_needs_audio(self):
        exam = {"examType": "listening", "expectedQuestions": 1,
                "questions": [{"number": 1, "question": "聽",
                               "options": {"A": "", "B": "", "C": ""},
                               "answer": "A"}]}
        self.assertTrue(any("audio" in p for p in u.validate_exam(exam)))
    def test_nonchoice_excluded(self):
        exam = {"examType": "multiple_choice", "expectedQuestions": 1,
                "questions": [
                    {"number": 1, "question": "q", "answer": "B",
                     "options": {"A": "1", "B": "2", "C": "3", "D": "4"}},
                    {"number": 101, "question": "非選", "answer": "",
                     "options": {}, "nonChoice": True}]}
        self.assertEqual(u.validate_exam(exam), [])

class TestDiscoverLabels(unittest.TestCase):
    def test_subjects(self):
        self.assertEqual(sorted(u.SUBJECTS),
                         ["chi", "engl", "engr", "math", "sci", "soc"])

if __name__ == "__main__":
    unittest.main()
