"""Waiving a month for a student.

Run with: python -m unittest discover tests
"""
import unittest

import test_bot_actions
from test_term_rollover import bot, db

from app.exceptions import AppError
from app.services.term import find_term_by_month, plan_waive, term_covers


def term(year, months, waived=(), **extra):
    return {"year": year, "term": list(months), "waive_months": list(waived), **extra}


class PlanWaiveTest(unittest.TestCase):
    def check(self, before, month, after, year=None):
        self.assertEqual(plan_waive(before, month, year), after)

    def test_each_position_in_the_term(self):
        later = term(2027, [1, 2, 3])
        for month in (10, 11, 12):
            months = [m for m in (10, 11, 12) if m != month] + [1]
            self.check([term(2026, [10, 11, 12]), later], month,
                       [term(2026, months, [month]), term(2027, [2, 3, 4])])

    def test_waiving_the_first_month_can_change_the_year(self):
        self.check([term(2026, [12, 1, 2])], 12, [term(2027, [1, 2, 3], [12])])

    def test_later_term_only(self):
        first = term(2026, [11, 12, 1])
        self.check([first, term(2027, [2, 3, 4])], 2, [first, term(2027, [3, 4, 5], [2])])

    def test_month_already_left_out_by_hand_only_gets_the_label(self):
        later = term(2027, [2, 3, 4])
        self.check([term(2026, [10, 11, 1]), later], 12, [term(2026, [10, 11, 1], [12]), later])
        self.check([term(2027, [1, 2, 3])], 12, [term(2027, [1, 2, 3], [12])])

    def test_month_left_out_by_hand_stays_out(self):
        self.check([term(2026, [10, 11, 1])], 11, [term(2026, [10, 1, 2], [11])])

    def test_several_waives_across_terms(self):
        terms = [term(2026, [10, 11, 12]), term(2027, [1, 2, 3])]
        terms = plan_waive(terms, 2)
        self.assertEqual(terms, [term(2026, [10, 11, 12]), term(2027, [1, 3, 4], [2])])
        terms = plan_waive(terms, 12)
        self.assertEqual(terms, [term(2026, [10, 11, 1], [12]), term(2027, [3, 4, 5], [2])])
        terms = plan_waive(terms, 1)  # February is waived, so the extra month is March
        self.assertEqual(terms, [term(2026, [10, 11, 3], [12, 1, 2]), term(2027, [4, 5, 6])])

    def test_term_that_is_not_saved_yet(self):
        saved = term(2027, [1, 2, 3])
        self.check([saved], 4, [saved, term(2027, [5, 6, 7], [4])])

    def test_latest_year_unless_one_is_given(self):
        old, new = term(2025, [10, 11, 12], id=1), term(2026, [10, 11, 12], id=2)
        self.assertEqual(plan_waive([old, new], 11)[0], old)
        self.assertEqual(plan_waive([old, new], 11, 2025)[0]["waive_months"], [11])

    def test_rejected(self):
        with self.assertRaisesRegex(AppError, "December is already waived"):
            plan_waive([term(2026, [10, 11, 1], [12])], 12)
        with self.assertRaisesRegex(AppError, "No term covers August 2030"):
            plan_waive([term(2026, [10, 11, 12])], 8, 2030)

    def test_waived_first_month_still_belongs_to_the_term(self):
        self.assertTrue(term_covers(term(2027, [1, 2, 3], [12]), (2026, 12)))
        self.assertFalse(term_covers(term(2027, [1, 2, 3], [12]), (2026, 11)))


class WaiveFlowTest(unittest.IsolatedAsyncioTestCase):
    # Borrowed one by one: importing or subclassing the class would run its tests again
    setUp = test_bot_actions.BotActionsTest.setUp
    ask = test_bot_actions.BotActionsTest.ask
    run_confirmed = test_bot_actions.BotActionsTest.run_confirmed
    saved = test_bot_actions.BotActionsTest.saved

    def set_terms(self, *terms):
        db.tables["term"] = [{"id": i, "student_id": 1, **t} for i, t in enumerate(terms, 1)]

    def add(self, table, column, *rows):
        for term_id, day in rows:
            db.table(table).insert({"student_id": 1, "term_id": term_id, column: day}).execute()

    def waive(self, *months):
        return {"waives": [{"name": "Joanne", "month": m} for m in months]}

    async def test_confirm_first_then_schedule_and_records_follow(self):
        self.set_terms(term(2026, [10, 11, 12]), term(2027, [1, 2, 3]))
        self.add("absence", "absent_date", (1, "2026-10-10"), (1, "2026-12-12"), (2, "2027-01-09"), (2, "2027-02-06"))
        self.add("replacement", "replacement_date", (1, "2026-12-20"))

        summary = (await self.ask("waive_month_for_students", self.waive(12))).replies[0]
        self.assertIn("Oct, Nov, Dec 2026 → Oct, Nov, Jan 2027", summary)
        self.assertIn("Jan, Feb, Mar 2027 → Feb, Mar, Apr 2027", summary)
        self.assertEqual(db.tables["term"][0]["term"], [10, 11, 12])  # nothing saved before Confirm

        self.assertEqual(await self.run_confirmed("waive_month_for_students", self.waive(12)),
                         ["✅ Waived December for Joanne."])
        self.assertEqual([(t["term"], t["waive_months"]) for t in db.tables["term"]],
                         [([10, 11, 1], [12]), ([2, 3, 4], [])])
        # Kept in the database; only January's moved, because January is now in the first term
        self.assertEqual(self.saved("absence"),
                         [(1, "2026-10-10", 1), (1, "2026-12-12", 1), (1, "2027-01-09", 1), (1, "2027-02-06", 2)])

        lines = bot.generate_student_schedule("Joanne").splitlines()
        self.assertIn("(Oct, Nov, Jan)", lines[0])
        self.assertEqual(lines[2:4], ["December waived", ""])
        text = "\n".join(lines)
        self.assertIn("Absent Date - 10 October", text)
        self.assertIn("Absent Date - 09 January", text)
        self.assertRegex(text, r"#\d+ - 20 December .* \(replacement\)")  # the class took place, so it stays
        self.assertNotIn("Absent Date - 12 December", text)

    async def test_no_waived_row_without_a_waive(self):
        self.set_terms(term(2026, [10, 11, 12]))
        self.assertNotIn("waived", bot.generate_student_schedule("Joanne"))

    async def test_label_only_is_explained_and_finds_its_records(self):
        self.set_terms(term(2027, [1, 2, 3]))
        self.add("absence", "absent_date", (1, "2026-12-05"))
        summary = (await self.ask("waive_month_for_students", self.waive(12))).replies[0]
        self.assertIn("Jan, Feb, Mar 2027 (months stay the same)", summary)
        await self.run_confirmed("waive_month_for_students", self.waive(12))
        self.assertEqual(self.saved("absence"), [(1, "2026-12-05", 1)])
        self.assertEqual(find_term_by_month(1, 12)["id"], 1)
        self.assertNotIn("Absent Date", bot.generate_student_schedule("Joanne"))

    async def test_two_waives_in_one_request(self):
        self.set_terms(term(2026, [10, 11, 12]))
        summary = (await self.ask("waive_month_for_students", self.waive(12, 1))).replies[0]
        self.assertIn("Oct, Nov, Jan 2027 → Oct, Nov, Feb 2027", summary)
        await self.run_confirmed("waive_month_for_students", self.waive(12, 1))
        self.assertEqual((db.tables["term"][0]["term"], db.tables["term"][0]["waive_months"]), ([10, 11, 2], [12, 1]))

    async def test_waiving_in_the_upcoming_term_saves_it(self):
        self.set_terms(term(2026, [10, 11, 12]))
        await self.run_confirmed("waive_month_for_students", self.waive(2))
        self.assertEqual([(t["year"], t["term"], t["waive_months"]) for t in db.tables["term"]],
                         [(2026, [10, 11, 12], []), (2027, [1, 3, 4], [2])])


if __name__ == "__main__":
    unittest.main()
