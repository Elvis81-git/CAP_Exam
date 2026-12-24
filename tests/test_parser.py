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


class RadicalBraceTests(unittest.TestCase):
    def test_radical_lost_flagged(self):
        # Regression: 115 CAP math Q3, √ is a vector drawing and
        # extracts as nothing: "若 √504 的最簡根式為 a√b" -> "a b".
        q = {"question": "若 504 的最簡根式為 a b,則 a + b 之值為何?",
             "groupStem": "",
             "options": {"A": "13", "B": "19", "C": "20", "D": "50"},
             "sourcePages": [2]}
        self.assertIn("garbled_text_crop_likely", u.quality_flags(q, {}))

    def test_radical_present_not_flagged(self):
        q = {"question": "若 √504 的最簡根式為 a√b,則 a + b 之值為何?",
             "groupStem": "",
             "options": {"A": "13", "B": "19", "C": "20", "D": "50"},
             "sourcePages": [2]}
        self.assertNotIn("garbled_text_crop_likely",
                         u.quality_flags(q, {}))

    def test_system_brace_lost_flagged(self):
        # Regression: 115 CAP math Q1, { is a vector drawing; the
        # two equations run together without the brace.
        q = {"question": "解二元一次聯立方程式 x + 2y = 5 "
                         "2x − 2y = 1 ,得 x 值為何?",
             "groupStem": "",
             "options": {"A": "-4", "B": "-2", "C": "2", "D": "4"},
             "sourcePages": [2]}
        self.assertIn("garbled_text_crop_likely", u.quality_flags(q, {}))

    def test_system_brace_present_not_flagged(self):
        q = {"question": "若二元一次聯立方程式 { 7x − 3y = 8 "
                         "3x − y = 8 的解為 x = a , y = b,"
                         "則 a + b 之值為何?",
             "groupStem": "",
             "options": {"A": "24", "B": "0", "C": "-4", "D": "-8"},
             "sourcePages": [2]}
        self.assertNotIn("garbled_text_crop_likely",
                         u.quality_flags(q, {}))

    def test_radical_brace_drawing_spans_flagged(self):
        # Synthetic PDF: radical = filled check glyph + vinculum
        # stroke; brace = tall narrow filled glyph. Neither is in
        # the text layer, so only the drawings reveal them.
        import tempfile
        import fitz
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "exam.pdf"
            doc = fitz.open()
            doc.new_page()  # cover
            page = doc.new_page()
            page.insert_text((55, 80), "1. Radical question 504")
            # radical glyph ~7x12pt at (150,68)-(157,80) + vinculum
            shape = page.new_shape()
            shape.draw_polyline([fitz.Point(150, 76), fitz.Point(153, 80),
                                 fitz.Point(157, 68), fitz.Point(156, 68),
                                 fitz.Point(153, 78), fitz.Point(151, 75),
                                 fitz.Point(150, 76)])
            shape.finish(fill=(0, 0, 0), closePath=True)
            shape.commit()
            page.draw_line(fitz.Point(157, 68), fitz.Point(180, 68))
            page.insert_text((55, 110), "(A) 13 (B) 19 (C) 20 (D) 50")
            page.insert_text((55, 160), "2. System question")
            # brace glyph ~5x34pt at (150,146)-(155,180), many items
            pts = [fitz.Point(154, 146 + 3 * i) if i % 2
                   else fitz.Point(150, 146 + 3 * i) for i in range(12)]
            shape = page.new_shape()
            shape.draw_polyline(pts + [fitz.Point(155, 180),
                                       fitz.Point(155, 146),
                                       fitz.Point(154, 146)])
            shape.finish(fill=(0, 0, 0), closePath=True)
            shape.commit()
            page.insert_text((55, 210), "(A) -4 (B) -2 (C) 2 (D) 4")
            page.insert_text((55, 260), "3. Plain question")
            page.insert_text((55, 290),
                             "(A) one (B) two (C) three (D) four")
            doc.save(pdf)
            doc.close()
            pages = u.pdf_pages(pdf)
            self.assertTrue(any(p["radicalSpans"] for p in pages))
            self.assertTrue(any(p["braceSpans"] for p in pages))
            questions = [
                {"number": 1, "question": "Radical question 504",
                 "options": {"A": "13", "B": "19", "C": "20", "D": "50"},
                 "sourcePages": [2], "qualityFlags": []},
                {"number": 2, "question": "System question",
                 "options": {"A": "-4", "B": "-2", "C": "2", "D": "4"},
                 "sourcePages": [2], "qualityFlags": []},
                {"number": 3, "question": "Plain question",
                 "options": {"A": "one", "B": "two", "C": "three",
                             "D": "four"},
                 "sourcePages": [2], "qualityFlags": []},
            ]
            u.flag_script_questions(pdf, pages, questions)
            self.assertIn("radical_crop_likely",
                          questions[0]["qualityFlags"])
            self.assertIn("brace_crop_likely",
                          questions[1]["qualityFlags"])
            self.assertEqual(questions[2]["qualityFlags"], [])


class GeminiFixRoundTests(unittest.TestCase):
    def test_control_chars_stripped(self):
        self.assertEqual(u.clean("甲\u001b乙\x1f丙"), "甲乙丙")

    def test_unit_exponent_restored(self):
        # 114-sci Q11 option D
        self.assertEqual(u.restore_scripts("30 g/cm3"),
                         "30 g/cm<sup>3</sup>")

    def test_page_number_leakage_cleaned(self):
        self.assertEqual(u.clean_leakage("Parents.\n5"), "Parents.")
        self.assertEqual(u.clean_leakage("英國\n13"), "英國")
        self.assertEqual(
            u.clean_leakage("the skirt is too long.\n3\n"
                            "聽力試題播音完畢"), "the skirt is too long.")

    def test_next_group_leakage_cleaned(self):
        self.assertEqual(
            u.clean_leakage("丁\n請閱讀以下短文,並回答38~39題:"),
            "丁")

    def test_exotic_garble_flagged(self):
        q = {"question": "這首詩中盆栽的態度? ࣶ Ӫ࣐ࣶȂуθញሴ࣐ᅗཏ યӶೞߴៗޠๆጣ",
             "groupStem": "",
             "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"},
             "sourcePages": [2]}
        self.assertTrue(u._is_garbled(q))

    def test_side_box_flagged(self):
        # 115-chi Q4 two-column box interleaving
        q = {"question": "根據右列資料判斷,鬲最可能屬於下列哪一種造字法則?",
             "groupStem": "",
             "options": {"A": "象形", "B": "指事", "C": "會意", "D": "形聲"},
             "sourcePages": [2]}
        self.assertTrue(u._is_garbled(q))

    def test_fraction_flattened_flagged(self):
        q = {"question": "算式 [ -5 - (-11) ] ÷ ( 3 2 × 4 ) 之值為何?",
             "groupStem": "",
             "options": {"A": "1", "B": "16", "C": "-8 3", "D": "-128"},
             "sourcePages": [2]}
        self.assertTrue(u._is_garbled(q))

    def test_circled_missing_flagged(self):
        q = {"question": "有的女性使用算法與算法算出的理想體重會相同",
             "groupStem": "",
             "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"},
             "sourcePages": [2]}
        self.assertTrue(u._is_garbled(q))


class GeminiFixRound2Tests(unittest.TestCase):
    def test_pua_stripped(self):
        self.assertEqual(u.clean("甲\uf026乙"), "甲 乙")

    def test_glued_group_announcement_cleaned(self):
        self.assertEqual(
            u.clean_leakage(
                "讚賞路傍草隨遇而安,高門茅舍皆可生長"
                "以下是兩篇內容相關的短文,請閱讀並回答47~48題:"),
            "讚賞路傍草隨遇而安,高門茅舍皆可生長")

    def test_engr_range_marker_cleaned(self):
        self.assertEqual(
            u.clean_leakage("I want to go out with her that day. "
                            "likely 可能 (28-31)"),
            "I want to go out with her that day.")

    def test_long_d_passage_truncated_equal_length(self):
        q, opts, _ = u.split_options(
            "題幹 (A)謹慎執著,步步為營 (B)強調電子資訊發展方向"
            " (C)強調知識分子應負起責任 (D)圖己之樂,不恤民生"
            "三十年前,一個年輕人離開故鄉,開始創造自己的前途。"
            "少小離家,雲山蒼蒼,心裡難免有幾分惶恐。他動身的"
            "第一站,是去拜訪本族的族長,請求指點。老族長說了"
            "許多話,年輕人一一記在心裡,不敢或忘,日後果然"
            "憑著這些話走遍天下,無往不利,終於衣錦還鄉。"
            "鄉人爭相前來道賀,老族長早已不在人世,年輕人"
            "在族長墓前長跪不起,感念當年的指點之恩。")
        self.assertLess(len(opts["D"]), 40)
        self.assertTrue(opts["D"].startswith("圖己之樂"))

    def test_long_d_leak_flagged(self):
        q = {"question": "下列何者正確?", "groupStem": "",
             "options": {"A": "甲甲甲", "B": "乙乙乙", "C": "丙丙丙",
                         "D": "丁丁丁" + "選文" * 80},
             "sourcePages": [2]}
        self.assertTrue(u._is_garbled(q))

    def test_fraction_probability_flagged(self):
        q = {"question": "兩人從同一節車廂上車的機率為何?",
             "groupStem": "",
             "options": {"A": "1 2", "B": "1 5", "C": "1 10",
                         "D": "1 25"},
             "sourcePages": [3]}
        self.assertTrue(u._is_garbled(q))

    def test_missing_poem_flagged(self):
        q = {"question": "這首詩中「盆栽」對生活的態度,"
                         "與下列何者最接近?",
             "groupStem": "",
             "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"},
             "sourcePages": [3]}
        self.assertTrue(u._is_garbled(q))


if __name__ == "__main__":
    unittest.main()


class TestBlankAndMissingPassage(unittest.TestCase):
    def test_english_blank_restored(self):
        # 115-engr Q1/Q4: blank is ideographic-space run + underline.
        self.assertEqual(
            u.clean("wearing\u2006\u3000\u3000\u3000\u2006."),
            "wearing ____ .")
        self.assertEqual(
            u.clean("health, \u2006\u3000\u3000\u3000\u2006?"),
            "health, ____ ?")
    def test_paragraph_indent_not_blank(self):
        self.assertEqual(u.clean("\n\u3000\u3000早在史前時代"),
                         "早在史前時代")
    def test_empty_quotes_flagged(self):
        # 115-soc Q10: check/cross/circle glyphs lost.
        q = {"question": "每一道試題都畫上「 」,但卻是拿到零分",
             "groupStem": "",
             "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"}}
        self.assertTrue(u._is_garbled(q))
    def test_empty_quotes_reference_not_flagged(self):
        q = {"question": "下列文句「」中的字,何者讀音正確?",
             "groupStem": "",
             "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"}}
        self.assertFalse(u._is_garbled(q))
    def test_missing_boxed_passage_flagged(self):
        # 115-chi Q8 / 115-sci Q2.
        for stem in ("根據資料,下列關於《第十二夜》的推論,何者最恰當?",
                     "下列為某種物質的介紹: 上述中的「它」應屬於何種物質?"):
            q = {"question": stem, "groupStem": "",
                 "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"}}
            self.assertTrue(u._is_garbled(q), stem)
    def test_footnote_gloss_cut_from_option(self):
        # 115-chi Q10 D.
        _q, opts, _f = u.split_options(
            "題幹 (A)行書 (B)草書 (C)楷書 (D)隸書 \uf026 1.古文:上古的文字")
        self.assertEqual(opts["D"], "隸書")
    def test_broadcast_end_and_table_leak_cleaned(self):
        # 104-engl Q21 C / 112-soc Q24 D.
        self.assertEqual(
            u.clean_leakage("Slow Dance.\n聽力試題播音結束\n4 聽力"),
            "Slow Dance.")
        self.assertEqual(
            u.clean_leakage("由行政院院長提請總統任命\n6 70,000"),
            "由行政院院長提請總統任命")
    def test_last_option_page_number_cleaned(self):
        # 109-engr Q27 D / 113-engl Q13 C / 115-chi Q25 D.
        _q, opts, _f = u.split_options(
            "題幹 (A)甲 (B)乙 (C)丙 "
            "(D)A business that is popular across the country. 7")
        self.assertEqual(
            opts["D"], "A business that is popular across the country.")
        _q, opts, _f = u.split_options(
            "題幹 (A)甲 (B)乙 (C)皆以當季食材入詩,強調美好事物稍縱即逝 6",
            3)
        self.assertEqual(opts["C"], "皆以當季食材入詩,強調美好事物稍縱即逝")
    def test_paren_exponent_restored(self):
        # 113-math Q10.
        self.assertEqual(
            u.restore_scripts("5x ( 5x −2 ) − 4( 5x −2 )2 的因式分解"),
            "5x ( 5x −2 ) − 4( 5x −2 )<sup>2</sup> 的因式分解")
    def test_footnote_gloss_flagged_crop(self):
        # 104-chi Q27 B numbered gloss / 104-soc Q58 A book-icon gloss.
        for opts in (
                {"A": "甲", "B": "讚許後生可畏 1.蓰:音ㄒㄧˇ,五倍",
                 "C": "丙", "D": "丁"},
                {"A": "落磯山脈 & 落磯山脈=洛磯山脈", "B": "安地斯山脈",
                 "C": "阿帕拉契山脈", "D": "喀爾巴阡山脈"}):
            q = {"question": "下列敘述何者正確?", "groupStem": "",
                 "options": opts}
            self.assertTrue(u._is_garbled(q), opts)
    def test_english_ampersand_not_flagged(self):
        q = {"question": "What can we learn about Habibi & Hawara?",
             "groupStem": "",
             "options": {"A": "Brothers & Sisters", "B": "乙",
                         "C": "丙", "D": "丁"}}
        self.assertFalse(u._is_garbled(q))
    def test_figure_garble_and_abs_flagged(self):
        # 114-chi Q7 / 106-math Q1.
        q = {"question": "Ĵ Ĵ\nij IJ\nij IJ\n根據甲、乙二圖,下列敘述何者最恰當?",
             "groupStem": "",
             "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"}}
        self.assertTrue(u._is_garbled(q))
        q = {"question": "算式(−2) × −5 − −3 之值為何?",
             "groupStem": "",
             "options": {"A": "13", "B": "7", "C": "−13", "D": "−7"}}
        self.assertTrue(u._is_garbled(q))
    def test_picture_word_flags_crop(self):
        q = {"question": "Look at the picture. They are wearing ____ .",
             "groupStem": "", "sourcePages": [2],
             "options": {"A": "caps", "B": "glasses",
                         "C": "jackets", "D": "pants"}}
        self.assertIn("figure_or_table_reference",
                      u.quality_flags(q, {}))
