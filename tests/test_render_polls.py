import json
import sys
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "renderers"))
import render_polls


class PollStateTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.add(
            "PollStartedRecordEvent", 10,
            pollId="p1",
            question="Звук настроен?",
            type="A/B",
            answers=json.dumps([
                {"id": 0, "key": "Да"},
                {"id": 1, "key": "Нет"},
            ]),
        )
        self.add("UserRespondedToPollRecordEvent", 12, pollId="p1",
                 userId="u1", answerId="0")
        self.add("UserRespondedToPollRecordEvent", 13, pollId="p1",
                 userId="u2", answerId="1")
        self.add("UserRespondedToPollRecordEvent", 20, pollId="p1",
                 userId="u3", answerId="0")
        self.add(
            "PollPublishedRecordEvent", 30,
            pollId="p1",
            question="Звук настроен?",
            answers=json.dumps([
                {"id": 0, "key": "Да", "numVotes": 2,
                 "isCorrectAnswer": True},
                {"id": 1, "key": "Нет", "numVotes": 1,
                 "isCorrectAnswer": False},
            ]),
            numRespondents="3",
            numResponders="3",
            isQuiz="true",
            showCorrectAnswer="true",
        )
        self.add(
            "PollStartedRecordEvent", 40,
            pollId="p2",
            question="Без голосов?",
            type="Y/N",
            answers=json.dumps([
                {"id": 0, "key": "Да"},
                {"id": 1, "key": "Нет"},
            ]),
        )
        self.add(
            "PollPublishedRecordEvent", 45,
            pollId="p2",
            question="Без голосов?",
            answers=json.dumps([
                {"id": 0, "key": "Да", "numVotes": 0,
                 "isCorrectAnswer": False},
                {"id": 1, "key": "Нет", "numVotes": 0,
                 "isCorrectAnswer": False},
            ]),
            numRespondents="0",
            numResponders="0",
            isQuiz="false",
            showCorrectAnswer="false",
        )
        self.add(
            "PollStartedRecordEvent", 60,
            pollId="p3",
            question="Отменённый опрос",
            type="Y/N",
            answers=json.dumps([
                {"id": 0, "key": "Да"},
                {"id": 1, "key": "Нет"},
            ]),
        )
        self.add("UserRespondedToPollRecordEvent", 61, pollId="p3",
                 userId="u1", answerId="0")
        self.add("PollStoppedRecordEvent", 64, pollId="p3")
        self.add(
            "PollStartedRecordEvent", 80,
            pollId="p4",
            question="Опрос без публикации",
            type="Y/N",
            answers=json.dumps([
                {"id": 0, "key": "Да"},
                {"id": 1, "key": "Нет"},
            ]),
        )
        self.add("UserRespondedToPollRecordEvent", 81, pollId="p4",
                 userId="u1", answerId="0")
        self.add("UserRespondedToPollRecordEvent", 100, pollId="p4",
                 userId="u2", answerId="0")
        self.polls = render_polls.parse_polls(self.events, 1_000_000)

    def add(self, name, t, **fields):
        event = ET.Element(
            "event",
            {"eventname": name, "timestamp": str(int(t * 1000))},
        )
        ET.SubElement(event, "timestampUTC").text = str(
            1_000_000 + int(t * 1000)
        )
        for key, value in fields.items():
            ET.SubElement(event, key).text = value
        self.events.append(event)

    def mode_at(self, t):
        poll, mode = render_polls.visible_poll(self.polls, t)
        return (poll["id"], mode) if poll else (None, None)

    def test_parser_builds_results_and_quiz_flag(self):
        first = self.polls[0]
        self.assertEqual(first["total_votes"], 3)
        self.assertTrue(first["is_quiz"])
        self.assertTrue(first["results"][0]["correct"])
        self.assertEqual(
            [poll["id"] for poll in self.polls], ["p1", "p2", "p3", "p4"],
        )

    def test_live_card_waits_for_first_vote_and_hides_without_activity(self):
        self.assertEqual(self.mode_at(9), (None, None))
        self.assertEqual(self.mode_at(11), (None, None))
        self.assertEqual(self.mode_at(12), ("p1", "active"))
        self.assertEqual(self.mode_at(24), ("p1", "active"))
        self.assertEqual(
            render_polls._active_respondents(self.polls[0], 12), 1,
        )
        self.assertEqual(
            render_polls._active_respondents(self.polls[0], 24), 3,
        )

    def test_final_results_are_shown_for_twelve_seconds(self):
        self.assertEqual(self.mode_at(30), ("p1", "final"))
        self.assertEqual(self.mode_at(42), ("p1", "final"))
        self.assertEqual(self.mode_at(43), (None, None))

    def test_zero_vote_and_stopped_polls_stay_hidden(self):
        self.assertEqual(self.mode_at(46), (None, None))
        self.assertEqual(self.mode_at(62), ("p3", "active"))
        self.assertEqual(self.mode_at(64), (None, None))

    def test_active_card_hides_after_inactivity_and_returns_on_vote(self):
        self.assertEqual(self.mode_at(95), ("p4", "active"))
        self.assertEqual(self.mode_at(97), (None, None))
        self.assertEqual(self.mode_at(101), ("p4", "active"))

    def test_poll_activity_preserves_card_windows(self):
        intervals = render_polls.activity_intervals(self.polls, 100)
        self.assertTrue(any(start <= 12 < end for start, end in intervals))
        self.assertTrue(any(start <= 31 < end for start, end in intervals))
        self.assertFalse(any(start <= 77 < end for start, end in intervals))


class _MeasureDraw:
    def textlength(self, text, font=None):
        return len(text) * 10


class PollOverlayLayoutTests(unittest.TestCase):
    def test_full_question_and_all_options_grow_the_card(self):
        draw = _MeasureDraw()
        fonts = {"poll_question": None}
        question = "Очень длинный вопрос про темп вебинара и сложность материала"
        options = [
            {"label": f"Вариант {index}", "votes": 0}
            for index in range(7)
        ]

        def height(value, rows):
            poll = {
                "question": value,
                "options": rows,
                "results": rows,
            }
            return render_polls.poll_panel_height(
                draw, poll, "active", fonts, 400,
            )

        self.assertGreater(
            height(question * 2, options),
            height(question, options),
        )
        self.assertGreater(
            height(question, options),
            height(question, options[:6]),
        )

    def test_question_wrap_has_no_ellipsis_without_a_line_limit(self):
        draw = _MeasureDraw()
        lines = render_polls._wrap_text(
            draw, "очень длинный вопрос " * 20, None, 200,
        )
        self.assertGreater(len(lines), 2)
        self.assertFalse(any("…" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
