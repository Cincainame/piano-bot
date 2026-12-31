"""Run with: python -m unittest discover tests

Uses an in-memory stand-in for Supabase, so the real database is never touched.
"""
import sys
import types
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "bot")]


class FakeQuery:
    def __init__(self, rows):
        self.rows, self.filters, self.new = rows, [], None
        self.pattern, self.changes, self.deleting = None, None, False

    def select(self, *_):
        return self

    def eq(self, key, value):
        self.filters.append((key, str(value)))
        return self

    def ilike(self, key, pattern):
        self.pattern = (key, pattern.strip("%").lower())
        return self

    def update(self, changes):
        self.changes = changes
        return self

    def delete(self):
        self.deleting = True
        return self

    def insert(self, row):
        self.new = row
        return self

    def upsert(self, rows):
        for row in rows:
            next(r for r in self.rows if r["id"] == row["id"]).update(row)
        return types.SimpleNamespace(execute=lambda: types.SimpleNamespace(data=rows))

    def execute(self):
        if self.new is not None:
            row = {**self.new, "id": len(self.rows) + 1}
            self.rows.append(row)
            return types.SimpleNamespace(data=[row])
        found = [r for r in self.rows if all(str(r[k]) == v for k, v in self.filters)]
        if self.pattern:
            key, text = self.pattern
            found = [r for r in found if text in r[key].lower()]
        if self.changes is not None:
            for r in found:
                r.update(self.changes)
        if self.deleting:
            self.rows[:] = [r for r in self.rows if r not in found]
        return types.SimpleNamespace(data=found)


class FakeSupabase:
    def __init__(self):
        self.tables = {}

    def table(self, name):
        return FakeQuery(self.tables.setdefault(name, []))


db = FakeSupabase()
sys.modules["app.services.supabase_client"] = types.SimpleNamespace(supabase=db)

import main as bot  # noqa: E402
from app.exceptions import AppError  # noqa: E402
from app.schemas import AbsenceCreate  # noqa: E402
from app.services import term as terms  # noqa: E402
from app.services.attendance import create_absence  # noqa: E402


class FakeMessage:
    sent = 0

    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **_):
        self.replies.append(text)
        FakeMessage.sent += 1
        return types.SimpleNamespace(message_id=FakeMessage.sent)


class TermRolloverTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        db.tables.clear()
        db.tables["student"] = [{
            "id": 1, "name": "Tara", "start_time": "11:00:00", "end_time": "11:45:00",
            "phone_no": "", "day_of_week": "Saturday",
        }]
        self.add_term(2026, [10, 11, 12])
        self.set_today(2026, 12, 22)

    def set_today(self, *ymd):
        class FakeDate(date):
            @classmethod
            def today(cls):
                return date(*ymd)
        patcher = patch.object(terms, "date", FakeDate)
        patcher.start()
        self.addCleanup(patcher.stop)

    def add_term(self, year, months):
        return db.table("term").insert({"student_id": 1, "year": year, "term": months}).execute().data[0]

    def saved_terms(self):
        return [(t["year"], t["term"]) for t in db.tables["term"]]

    def absent(self, *ymd):
        return create_absence(AbsenceCreate(student_id=1, absent_date=date(*ymd)))

    def make_two_pending(self):
        # Oct-Dec 2026 has 13 Saturdays, so 4 absences leave 9 of 11 lessons
        for day in (3, 10, 17, 24):
            self.absent(2026, 10, day)

    async def replace(self, *dates):
        args = {"replacements": [{"name": "Tara", "replacement_date": d} for d in dates]}
        summary = bot._pending_report_summary("report_replacement", args)
        before = self.saved_terms()
        message = FakeMessage()
        await bot._finalize_report(message, None, "report_replacement", args)
        return summary, before, message.replies

    def test_absence_next_term_creates_it_once(self):
        first, second = self.absent(2027, 1, 2), self.absent(2027, 1, 16)
        self.assertEqual(first["term_id"], 2)
        self.assertEqual(second["term_id"], 2)
        self.assertEqual(self.saved_terms(), [(2026, [10, 11, 12]), (2027, [1, 2, 3])])

    def test_absence_in_existing_term_after_next_one_exists(self):
        self.add_term(2027, [1, 2, 3])
        self.assertEqual(self.absent(2026, 12, 26)["term_id"], 1)

    def test_new_term_continues_from_last_end_not_current_month(self):
        self.set_today(2027, 2, 10)
        self.assertEqual(terms.get_current_term(1)["term"], [1, 2, 3])

    def test_long_gap_is_filled_back_to_back(self):
        self.set_today(2027, 8, 1)
        self.assertEqual(terms.get_current_term(1)["term"], [7, 8, 9])
        self.assertEqual(len(db.tables["term"]), 4)

    def test_term_crossing_new_year(self):
        db.tables["term"].clear()
        self.add_term(2026, [11, 12, 1])
        self.assertEqual(self.absent(2027, 1, 9)["term_id"], 1)
        self.assertEqual(self.absent(2027, 2, 6)["term_id"], 2)
        self.assertEqual(self.saved_terms()[1], (2027, [2, 3, 4]))

    def test_term_that_skips_december(self):
        db.tables["term"].clear()
        self.add_term(2026, [10, 11, 1])
        self.assertIn("(Oct, Nov, Jan)", bot.generate_student_schedule("Tara"))
        self.assertEqual(self.absent(2026, 12, 26)["term_id"], 1)
        self.assertEqual(self.absent(2027, 2, 6)["term_id"], 2)
        self.assertEqual(self.saved_terms()[1], (2027, [2, 3, 4]))

    async def test_replacement_before_first_term_counts_towards_it(self):
        db.tables["term"].clear()
        self.add_term(2027, [1, 2, 3])
        summary, _, _ = await self.replace("26-12-2026")
        self.assertIn("for Jan, Feb, Mar term", summary)
        self.assertEqual(db.tables["replacement"][0]["term_id"], 1)
        self.assertEqual(len(db.tables["term"]), 1)

    def test_bad_dates_are_rejected_without_creating_terms(self):
        for ymd in ((2036, 1, 5), (2027, 4, 3), (2026, 9, 5)):
            with self.assertRaises(AppError):
                self.absent(*ymd)
        self.assertEqual(len(db.tables["term"]), 1)

    def test_first_term_starts_this_month(self):
        db.tables["term"].clear()
        self.assertEqual(terms.get_current_term(1)["term"], [12, 1, 2])

    def test_schedule_stays_on_current_term(self):
        self.add_term(2027, [1, 2, 3])
        self.assertIn("(Oct, Nov, Dec)", bot.generate_student_schedule("Tara"))
        self.set_today(2027, 1, 1)
        self.assertIn("(Jan, Feb, Mar)", bot.generate_student_schedule("Tara"))

    async def test_replacements_clear_previous_term_first(self):
        self.make_two_pending()
        self.set_today(2027, 1, 5)
        summary, before, _ = await self.replace("10-01-2027", "17-01-2027", "24-01-2027")
        self.assertEqual(before, [(2026, [10, 11, 12])])  # summary saves nothing
        self.assertEqual(summary.count("for Oct, Nov, Dec term"), 2)
        self.assertEqual(summary.count("for Jan, Feb, Mar term"), 1)
        self.assertEqual([r["term_id"] for r in db.tables["replacement"]], [1, 1, 2])

    async def test_repeated_replacement_is_not_saved_twice(self):
        self.make_two_pending()
        self.set_today(2027, 1, 5)
        await self.replace("10-01-2027")
        await self.replace("17-01-2027")
        _, _, replies = await self.replace("10-01-2027")
        self.assertIn("already exists", replies[-1])
        self.assertEqual(len(db.tables["replacement"]), 2)

    def test_pending_list_includes_previous_term(self):
        self.make_two_pending()
        self.set_today(2027, 1, 5)
        self.assertEqual(
            bot.generate_pending_student_replacement_classes(),
            ["Tara (Oct, Nov, Dec): 2 pending"],
        )


if __name__ == "__main__":
    unittest.main()
