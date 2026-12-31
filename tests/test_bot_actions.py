"""Access control, confirm buttons, error replies, and editing/deleting records.

Run with: python -m unittest discover tests
"""
import logging
import types
import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from test_term_rollover import FakeMessage, bot, db

from app.exceptions import AppError
from app.services import attendance, students
from app.services import term as terms


class FakeDate(date):
    @classmethod
    def today(cls):
        return date(2026, 12, 1)


def tap(data, message_id):
    message = FakeMessage()
    message.message_id = message_id
    message.edit_reply_markup = AsyncMock()
    return types.SimpleNamespace(
        callback_query=types.SimpleNamespace(data=data, message=message, answer=AsyncMock())
    )


class BotActionsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        db.tables.clear()
        db.tables["student"] = [
            {"id": i, "name": name, "start_time": start, "end_time": end, "phone_no": "", "day_of_week": "Saturday"}
            for i, name, start, end in (
                (1, "Joanne", "11:00:00", "11:45:00"), (2, "Jo", "09:00:00", "09:30:00"),
            )
        ]
        for student_id in (1, 2):
            db.table("term").insert({"student_id": student_id, "year": 2026, "term": [10, 11, 12]}).execute()
        self.context = types.SimpleNamespace(user_data={}, error=None)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        for patcher in (
            patch.object(terms, "date", FakeDate),
            patch.object(bot, "build_wa_link", lambda number, message: message),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def saved(self, record_type):
        column = attendance.DATE_COLUMNS[record_type]
        return [(r["student_id"], r[column], r["term_id"]) for r in db.tables.get(record_type, [])]

    async def ask(self, intent, args):
        message = FakeMessage()
        await bot.dispatch(types.SimpleNamespace(message=message), self.context, intent, args)
        return message

    async def run_confirmed(self, intent, args):
        await self.ask(intent, args)
        update = tap(bot.REPORT_CONFIRM_CALLBACK, self.context.user_data[bot.PENDING_ACTION_KEY]["message_id"])
        await bot.handle_callback_query(update, self.context)
        return update.callback_query.message.replies

    # --- access ---

    async def test_only_allowed_users_get_through(self):
        def update(user_id):
            return types.SimpleNamespace(
                effective_user=types.SimpleNamespace(id=user_id), message=FakeMessage()
            )
        with patch.object(bot, "ALLOWED_USER_IDS", {7}):
            await bot.block_strangers(update(7), None)
            stranger = update(8)
            with self.assertRaises(bot.ApplicationHandlerStop):
                await bot.block_strangers(stranger, None)
        self.assertIn("8", stranger.message.replies[0])
        with patch.object(bot, "ALLOWED_USER_IDS", set()), self.assertRaises(bot.ApplicationHandlerStop):
            await bot.block_strangers(update(7), None)

    def test_bot_token_is_not_logged(self):
        self.assertGreater(logging.getLogger("httpx").getEffectiveLevel(), logging.INFO)

    # --- confirm buttons ---

    async def test_old_prompt_cannot_confirm_a_newer_request(self):
        for name, day in (("Jo", "05-12-2026"), ("Joanne", "12-12-2026")):
            await self.ask("report_absence", {"absences": [{"name": name, "absent_date": day}]})
        newest = self.context.user_data[bot.PENDING_ACTION_KEY]["message_id"]

        old = tap(bot.REPORT_CONFIRM_CALLBACK, newest - 1)
        await bot.handle_callback_query(old, self.context)
        self.assertEqual(self.saved("absence"), [])
        old.callback_query.answer.assert_awaited_once_with("This request is no longer pending.", show_alert=True)

        await bot.handle_callback_query(tap(bot.REPORT_CONFIRM_CALLBACK, newest), self.context)
        self.assertEqual(self.saved("absence"), [(1, "2026-12-12", 1)])

    async def test_voice_note_does_not_replace_a_pending_request(self):
        await self.ask("report_absence", {"absences": [{"name": "Jo", "absent_date": "05-12-2026"}]})
        before = dict(self.context.user_data[bot.PENDING_ACTION_KEY])
        message = FakeMessage()
        with patch.object(bot, "route_audio") as route_audio:
            await bot.handle_voice(types.SimpleNamespace(message=message), self.context)
        route_audio.assert_not_called()
        self.assertIn("confirm or cancel", message.replies[0])
        self.assertEqual(self.context.user_data[bot.PENDING_ACTION_KEY], before)

    async def test_failed_add_student_does_not_leave_the_bot_stuck(self):
        await self.ask("add_student_to_student_roster", {"name": "New", "start_time": "6 pm", "end_time": "7 pm"})
        update = tap(bot.ADD_STUDENT_CONFIRM_CALLBACK, self.context.user_data[bot.PENDING_ACTION_KEY]["message_id"])
        with patch.object(bot.roster_logic, "create_student", side_effect=AppError(400, "Insert failed")):
            await bot.handle_callback_query(update, self.context)
        self.assertEqual(update.callback_query.message.replies, ["⚠️ Insert failed"])
        self.assertEqual(self.context.user_data, {})

    # --- errors ---

    async def test_unknown_student_is_named_as_the_problem(self):
        message = FakeMessage()
        message.text = "show Zzz's schedule"
        with patch.object(bot, "route_text", return_value=("get_full_schedule_for_student", {"name": "Zzz"})):
            await bot.handle_text(types.SimpleNamespace(message=message), self.context)
        self.assertEqual(message.replies, ["⚠️ Student not found"])

    async def test_crash_after_a_button_tap_is_reported(self):
        update = bot.Update(update_id=1)
        message = FakeMessage()
        with patch.object(bot.Update, "effective_message", message):
            await bot.global_error_handler(update, self.context)
        self.assertIn("Unexpected error", message.replies[0])

    # --- viewing by term ---

    async def test_view_schedule_by_term(self):
        for year, months in ((2026, [1, 2, 3]), (2027, [1, 2, 3])):
            db.table("term").insert({"student_id": 1, "year": year, "term": months}).execute()
        db.table("absence").insert({"student_id": 1, "term_id": 4, "absent_date": "2027-01-02"}).execute()

        replies = (await self.ask("get_schedule_for_term", {"name": "Joanne", "month": 2})).replies
        self.assertIn("starts 2027", replies[0])  # no year given: the latest one
        self.assertIn("Absent Date - 02 January", replies[1])

        replies = (await self.ask("get_schedule_for_term", {"name": "Joanne", "month": 2, "year": 2026})).replies
        self.assertIn("starts 2026", replies[0])
        self.assertNotIn("Absent Date", replies[1])

    def test_find_term_that_crosses_new_year(self):
        db.tables["term"] = [{"id": 1, "student_id": 1, "year": 2026, "term": [11, 12, 1]}]
        for year in (None, 2027):
            self.assertEqual(terms.find_term_by_month(1, 1, year)["id"], 1)
        self.assertIsNone(terms.find_term_by_month(1, 1, 2026))

    async def test_view_previous_and_next_term(self):
        view = {"name": "Joanne", "relative": "next"}
        for relative, side in (("next", "after"), ("previous", "before")):
            with self.assertRaisesRegex(
                AppError, f"Joanne's current term is Oct, Nov, Dec 2026, and nothing is saved {side} it."
            ):
                await self.ask("get_schedule_for_term", {"name": "Joanne", "relative": relative})
        for year, months in ((2026, [7, 8, 9]), (2027, [1, 2, 3])):
            db.table("term").insert({"student_id": 1, "year": year, "term": months}).execute()
        self.assertIn("Jan, Feb, Mar", (await self.ask("get_schedule_for_term", view)).replies[0])
        view["relative"] = "previous"
        self.assertIn("Jul, Aug, Sep", (await self.ask("get_schedule_for_term", view)).replies[0])
        with self.assertRaisesRegex(AppError, "Which term"):
            await self.ask("get_schedule_for_term", {"name": "Joanne"})

    async def test_no_previous_term_when_current_crosses_new_year(self):
        db.tables["term"] = [{"id": 1, "student_id": 1, "year": 2026, "term": [11, 12, 1]}]
        with self.assertRaisesRegex(AppError, "current term is Nov, Dec, Jan 2027, and nothing is saved before it."):
            await self.ask("get_schedule_for_term", {"name": "Joanne", "relative": "previous"})

    async def test_viewing_a_missing_term_creates_nothing(self):
        with self.assertRaisesRegex(AppError, "Joanne has no saved term covering Jan 2027."):
            await self.ask("get_schedule_for_term", {"name": "Joanne", "month": 1, "year": 2027})
        self.assertEqual(len(db.tables["term"]), 2)

    # --- short notice ---

    async def test_short_notice_saves_absences_and_updates_schedule(self):
        args = {"absences": ["05-12-2026"], "next_class_date": "12-12-2026"}
        summary = (await self.ask("teacher_absence_short_notice", args)).replies[0]
        self.assertIn("All 2 students will be marked absent on 05-12-2026", summary)

        replies = await self.run_confirmed("teacher_absence_short_notice", args)
        self.assertEqual(self.saved("absence"), [(1, "2026-12-05", 1), (2, "2026-12-05", 2)])
        self.assertIn("Absent Date - 05 December", replies[-1])
        self.assertNotIn("- 05 December ✅", replies[-1])
        self.assertNotIn("- 05 December ⭐", replies[-1])

    async def test_short_notice_with_bad_date_saves_nothing(self):
        args = {"absences": ["05-12-2026"], "next_class_date": "next week"}
        replies = await self.run_confirmed("teacher_absence_short_notice", args)
        self.assertTrue(replies[-1].startswith("⚠️"))
        self.assertEqual(self.saved("absence"), [])

    # --- edit and delete ---

    async def test_delete_only_removes_the_named_record(self):
        for student_id, day in ((1, "2026-12-05"), (2, "2026-12-05"), (2, "2026-12-12")):
            db.table("absence").insert({"student_id": student_id, "term_id": student_id, "absent_date": day}).execute()
        record = {"record_type": "absence", "name": "Jo", "date": "05-12-2026"}
        replies = await self.run_confirmed("delete_attendance_record", {"records": [record]})
        self.assertEqual(replies, ["✅ Deleted Jo's absence on 05-12-2026."])
        self.assertEqual(self.saved("absence"), [(1, "2026-12-05", 1), (2, "2026-12-12", 2)])

        replies = await self.run_confirmed("delete_attendance_record", {"records": [record]})
        self.assertEqual(replies, ["⚠️ Jo: No absence recorded on 05-12-2026."])

    async def test_teacher_absence_can_be_undone_for_everyone(self):
        await self.run_confirmed("report_teacher_absence", {"absences": ["05-12-2026", "12-12-2026"]})
        await self.run_confirmed("delete_attendance_record", {"records": [
            {"record_type": "absence", "name": "everyone", "date": "05-12-2026"},
        ]})
        self.assertEqual(self.saved("absence"), [(1, "2026-12-12", 1), (2, "2026-12-12", 2)])

    async def test_moving_an_absence_moves_it_to_the_right_term(self):
        db.table("absence").insert({"student_id": 1, "term_id": 1, "absent_date": "2026-12-05"}).execute()
        await self.run_confirmed("edit_attendance_record", {"records": [
            {"record_type": "absence", "name": "Joanne", "date": "05-12-2026", "new_date": "09-01-2027"},
        ]})
        new_term = db.tables["term"][-1]
        self.assertEqual((new_term["year"], new_term["term"]), (2027, [1, 2, 3]))
        self.assertEqual(self.saved("absence"), [(1, "2027-01-09", new_term["id"])])

    async def test_moving_a_replacement_keeps_its_term(self):
        db.table("replacement").insert({"student_id": 1, "term_id": 1, "replacement_date": "2027-01-10"}).execute()
        await self.run_confirmed("edit_attendance_record", {"records": [
            {"record_type": "replacement", "name": "Joanne", "date": "10-01-2027", "new_date": "17-01-2027"},
        ]})
        self.assertEqual(self.saved("replacement"), [(1, "2027-01-17", 1)])

    def test_moving_onto_an_existing_date_is_rejected(self):
        for day in ("2026-12-05", "2026-12-12"):
            db.table("absence").insert({"student_id": 1, "term_id": 1, "absent_date": day}).execute()
        with self.assertRaises(AppError):
            attendance.change_record_date("absence", 1, date(2026, 12, 5), date(2026, 12, 12))
        self.assertEqual(len(self.saved("absence")), 2)

    def test_exact_name_wins_over_a_longer_match(self):
        self.assertEqual(students.get_student_by_name("Jo").id, 2)


if __name__ == "__main__":
    unittest.main()
