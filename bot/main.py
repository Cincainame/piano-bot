import os
import sys
from pathlib import Path

from dotenv import load_dotenv
import requests

from short_notice import generate_short_notice_text

# bot/main.py mixes package imports (from app...) with bare imports
# (roster_logic, config, gemini_helpers...). For `from app...` to resolve, the
# project root must be on sys.path; for the bare imports, bot/ must be. Python
# only adds the script's own directory automatically, so bootstrap both. Lets
# the bot run via `python bot/main.py`, `python -m bot.main`, or `python main.py`
# from inside bot/.
_THIS_DIR = str(Path(__file__).resolve().parent)
_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
for _p in (_PROJECT_ROOT, _THIS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import calendar
import logging
import json
import random
from datetime import date
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, ApplicationHandlerStop, MessageHandler, CallbackQueryHandler, TypeHandler, filters, ContextTypes
from app.exceptions import AppError
from app.services.term import (
    find_adjacent_term,
    find_term_by_month,
    get_current_term,
    get_or_create_term_for_date,
    get_previous_term,
    get_terms,
    plan_waive,
    preview_term_for_date,
    term_months,
    waive_month,
)
from app.services.students import get_all_students, get_student_by_name
from app.services.attendance import get_absent_dates, get_replacement_dates
from app.services import attendance as attendance_services
from app.schemas import AbsenceCreate, ReplacementCreate
import roster_logic
import urllib.parse
from schedule_logic import build_full_schedule, find_pending_replacements, month_num_to_str
from gemini_helpers import route_text, route_text_with_context, route_audio
from config import ALLOWED_USER_IDS, PONDERING_LIST, TELEGRAM_BOT_TOKEN
from short_io_api_client import AuthenticatedClient
from short_io_api_client.api.link_management import post_links
from short_io_api_client.models import PostLinksBody

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # INFO logs request URLs, which contain the bot token
logger = logging.getLogger(__name__)

PENDING_ACTION_KEY = "pending_action"
ADD_STUDENT_CONFIRM_CALLBACK = "add_student_confirm"
ADD_STUDENT_EDIT_CALLBACK = "add_student_edit"
ADD_STUDENT_CANCEL_CALLBACK = "add_student_cancel"
REPORT_CONFIRM_CALLBACK = "report_confirm"
REPORT_CANCEL_CALLBACK = "report_cancel"
CONFIRMATION_INTENTS = ("report_teacher_absence", "report_absence", "report_replacement", "teacher_absence_short_notice", "get_all_student_schedules", "delete_attendance_record", "edit_attendance_record", "waive_month_for_students")

YEAR = date.today().year
load_dotenv(override=True)

client = AuthenticatedClient(
    base_url="https://api.short.io",
    token=os.environ.get("SHORT_IO_API_KEY"),
    prefix="",
)

def shorten_shortiourl(url: str) -> str:
    result = post_links.sync(
        client=client,
        body=PostLinksBody(
            original_url=url,
            domain="arapiano.s.gy"
        ),
    )
    return result.additional_properties.get("shortURL", url)  # fallback to original if API fails


def build_wa_link(parent_number: str, message: str) -> str:
    shortened_message = shorten_shortiourl(f"https://wa.me/{parent_number}?text={urllib.parse.quote(message)}")
    return shortened_message


def _get_pending_action(context: ContextTypes.DEFAULT_TYPE):
    return context.user_data.get(PENDING_ACTION_KEY)


def _clear_pending_action(context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop(PENDING_ACTION_KEY, None)


def _set_pending_action(context: ContextTypes.DEFAULT_TYPE, intent: str, args: dict, prompt):
    context.user_data[PENDING_ACTION_KEY] = {
        "intent": intent,
        "args": args,
        "stage": "awaiting_confirmation",
        "message_id": prompt.message_id,  # so buttons on an older prompt can't confirm this one
    }


def _pending_add_student_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Confirm ✅", callback_data=ADD_STUDENT_CONFIRM_CALLBACK),
            InlineKeyboardButton("Edit ✏️", callback_data=ADD_STUDENT_EDIT_CALLBACK),
            InlineKeyboardButton("Cancel ❌", callback_data=ADD_STUDENT_CANCEL_CALLBACK),
        ]
    ])


def _pending_add_student_context(pending: dict) -> str:
    return (
        "You are revising a pending Telegram action.\n"
        "Current intent: add_student_to_student_roster\n"
        f"Current args: {json.dumps(pending.get('args', {}), ensure_ascii=False)}\n\n"
        "The user will now describe only the change they want, for example:\n"
        "- change the name to Jayson\n"
        "- change the time to 6pm-6:30pm\n\n"
        "Update the current action using the user's correction. Keep all fields that are not mentioned unchanged."
    )


def _pending_add_student_summary(args: dict) -> str:
    return (
        "You sure this correct ah:\n"
        f"• name: {args.get('name')}\n"
        f"• start time: {args.get('start_time')}\n"
        f"• end time: {args.get('end_time')}"
    )


async def _prompt_add_student_confirmation(message, context: ContextTypes.DEFAULT_TYPE, args: dict):
    prompt = await message.reply_text(
        _pending_add_student_summary(args) + "\n\nWhat would you like to do next?",
        reply_markup=_pending_add_student_keyboard(),
    )
    _set_pending_action(context, "add_student_to_student_roster", args, prompt)


def _report_confirmation_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Confirm ✅", callback_data=REPORT_CONFIRM_CALLBACK),
            InlineKeyboardButton("Cancel ❌", callback_data=REPORT_CANCEL_CALLBACK),
        ]
    ])

def _replacement_summary_lines(replacements: list[dict]) -> list[str]:
    """One line per replacement, showing the term it will count towards."""
    lines = []
    planned = {}  # term id -> replacements already listed above for that term
    for r in replacements:
        line = f"• {r['name']} replacement on {r['replacement_date']}"
        try:
            student = get_student_by_name(r["name"])
            day = _to_yyyymmdd_date(r["replacement_date"])
            term = _previous_term_with_pending(student, day, planned)
            if term:
                planned[term["id"]] = planned.get(term["id"], 0) + 1
            else:
                term = preview_term_for_date(student.id, day, allow_upcoming=True)
            lines.append(f"{line} (for {_term_label(term)} term)")
        except AppError as e:
            lines.append(f"{line} ⚠️ {e.detail}")
        except ValueError:
            lines.append(f"{line} ⚠️ couldn't read this date")
    return lines


def _waive_summary_lines(waives: list[dict]) -> list[str]:
    """What each waive changes, term by term."""
    lines = []
    planned = {}  # student id -> terms after the waives already listed above
    for w in waives:
        line = f"• Waive {calendar.month_name[w['month']]} for {w['name']}"
        try:
            student = get_student_by_name(w["name"])
            before = planned.get(student.id) or get_terms(student.id)
            after = plan_waive(before, w["month"], w.get("year"))
        except AppError as e:
            lines.append(f"{line} ⚠️ {e.detail}")
            continue
        planned[student.id] = after
        lines.append(f"{line}:")
        for i, new in enumerate(after):
            old = before[i] if i < len(before) else None
            if old == new:
                continue
            if old is None:
                lines.append(f"   new term {_term_label_with_year(new)}")
            elif old["term"] == new["term"]:
                lines.append(f"   {_term_label_with_year(new)} (months stay the same)")
            else:
                lines.append(f"   {_term_label_with_year(old)} → {_term_label_with_year(new)}")
    return lines


def _pending_report_summary(intent: str, args: dict) -> str:
    if intent == "report_teacher_absence":
        # One entry marks EVERY student absent on that date — compact summary, no name list
        n = len(get_all_students())
        lines = [f"• All {n} students absent on {a}" for a in args["absences"]]
    elif intent == "teacher_absence_short_notice":
        absent_dates = ", ".join([a for a in args["absences"]])

        lines = [f"• Writing notice for teacher absent on {absent_dates}",
                f"• Next class on {args['next_class_date']}",
                f"• Reason: {args.get('absent_reason', 'No reason provided')}",
                f"• All {len(get_all_students())} students will be marked absent on {absent_dates}",
                ]
    elif intent == "report_absence":
        lines = [f"• {a['name']} absent on {a['absent_date']}" for a in args["absences"]]
    elif intent == "get_all_student_schedules":
        n = len(get_all_students())
        return f"You sure you want to send schedules to all {n} students?"
    elif intent == "delete_attendance_record":
        lines = [f"• Delete {_record_line(r)}" for r in args["records"]]
    elif intent == "edit_attendance_record":
        lines = [f"• Move {_record_line(r)}" for r in args["records"]]
    elif intent == "waive_month_for_students":
        lines = _waive_summary_lines(args["waives"])
    else:  # report_replacement
        lines = _replacement_summary_lines(args["replacements"])
    return "You sure this correct ah:\n" + "\n".join(lines)


async def _prompt_report_confirmation(message, context: ContextTypes.DEFAULT_TYPE, intent: str, args: dict):
    prompt = await message.reply_text(
        _pending_report_summary(intent, args) + "\n\nWhat would you like to do next?",
        reply_markup=_report_confirmation_keyboard(),
    )
    _set_pending_action(context, intent, args, prompt)


def _record_line(r: dict) -> str:
    line = f"{r['name']}'s {r['record_type']} on {r['date']}"
    return f"{line} → {r['new_date']}" if "new_date" in r else line


def _record_absence(student, absent_date: str) -> str:
    """Save one absence and return the line to show the user."""
    try:
        record = AbsenceCreate(
            student_id=student.id,
            absent_date=_to_yyyymmdd_date(absent_date),
        )
        created = attendance_services.create_absence(record)
        return f"✅ Recorded {student.name} absent on {absent_date} (term {created.get('term_id', '?')})."
    except AppError as e:
        # 400 duplicate absence or no term — user-facing, not a crash
        return f"⚠️ {student.name}: {e.detail}"
    except ValueError:
        return f"⚠️ {student.name}: couldn't read date '{absent_date}' — expected dd-mm or dd-mm-yyyy (e.g. 04-07 or 04-07-2026)."


async def _finalize_report(message, context: ContextTypes.DEFAULT_TYPE, intent: str, args: dict):
    """Runs the actual record-creation loops (moved out of dispatch) once the
    user taps Confirm on a pending report action."""
    if intent == "report_teacher_absence":
        all_students = get_all_students()
        await message.reply_text(f"Processing absence report for {len(all_students)}...")
        for absent_date in args["absences"]:
            for student in all_students:
                await message.reply_text(_record_absence(student, absent_date))
        await message.reply_text("All done! 🥳")
    elif intent == "report_absence":
        await message.reply_text(f"Processing absence report for {len(args['absences'])} students...")
        for absence in args["absences"]:
            student_name = absence["name"]
            absent_date = absence["absent_date"]
            try:
                student = get_student_by_name(student_name)

                record = AbsenceCreate(
                    student_id=student.id,
                    absent_date=_to_yyyymmdd_date(absent_date),
                )
                created = attendance_services.create_absence(record)
                await message.reply_text(
                    f"✅ Recorded {student_name} absent on {absent_date} "
                    f"(term {created.get('term_id', '?')})."
                )
            except AppError as e:
                # 404 student not found / 400 duplicate absence or no term — user-facing, not a crash
                await message.reply_text(f"⚠️ {student_name}: {e.detail}")
            except ValueError:
                await message.reply_text(
                    f"⚠️ {student_name}: couldn't read date '{absent_date}' — expected dd-mm or dd-mm-yyyy (e.g. 04-07 or 04-07-2026)."
                )
    elif intent == "get_all_student_schedules":
        students = get_all_students()
        await message.reply_text(f"Generating all student schedules for {len(students)} students...")
        for student in students:
            text = generate_student_schedule(student.name)
            await send_draft(message, student.name, text)
        await message.reply_text("All done! 🥳")
    elif intent == "teacher_absence_short_notice":
        await message.reply_text(f"Processing teacher short notice absence report...")
        students = get_all_students()
        absent_reason = args.get("absent_reason", "")
        text = generate_short_notice_text(args["absences"], args["next_class_date"], absent_reason)
        # Save first, so the schedules below leave the cancelled dates out
        for absent_date in args["absences"]:
            await message.reply_text("\n".join(_record_absence(s, absent_date) for s in students))
        full_reply_text = ""
        for student in students:
            student_schedule = generate_student_schedule(student.name)  # rebuild schedule for each student
            short_notice_link = build_wa_link(student.phone_no, text)
            student_schedule_link = build_wa_link(student.phone_no, student_schedule)
            full_reply_text += f"To {student.name}:\n   - Schedule: {student_schedule_link}\n   - Notice: {short_notice_link}\n"
        await message.reply_text(full_reply_text)
    elif intent == "waive_month_for_students":
        for w in args["waives"]:
            try:
                student = get_student_by_name(w["name"])
                waive_month(student.id, w["month"], w.get("year"))
                await message.reply_text(f"✅ Waived {calendar.month_name[w['month']]} for {student.name}.")
            except AppError as e:
                await message.reply_text(f"⚠️ {w['name']}: {e.detail}")
    elif intent in ("delete_attendance_record", "edit_attendance_record"):
        records = []
        for r in args["records"]:
            names = [s.name for s in get_all_students()] if r["name"] == "everyone" else [r["name"]]
            records += [{**r, "name": name} for name in names]
        for r in records:
            try:
                student = get_student_by_name(r["name"])
                day = _to_yyyymmdd_date(r["date"])
                if intent == "delete_attendance_record":
                    attendance_services.delete_record(r["record_type"], student.id, day)
                    await message.reply_text(f"✅ Deleted {_record_line(r)}.")
                else:
                    attendance_services.change_record_date(
                        r["record_type"], student.id, day, _to_yyyymmdd_date(r["new_date"])
                    )
                    await message.reply_text(f"✅ Moved {_record_line(r)}.")
            except AppError as e:
                await message.reply_text(f"⚠️ {r['name']}: {e.detail}")
            except ValueError:
                await message.reply_text(f"⚠️ Couldn't read the date in {_record_line(r)} — expected dd-mm-yyyy.")
    elif intent == "report_replacement":
        await message.reply_text(f"Processing replacement report for {len(args['replacements'])} students...")
        for replacement in args["replacements"]:
            student_name = replacement["name"]
            replacement_date = replacement["replacement_date"]
            try:
                student = get_student_by_name(student_name)

                day = _to_yyyymmdd_date(replacement_date)
                # Replacements can be taken early, before the term they count towards starts
                term = _previous_term_with_pending(student, day) or get_or_create_term_for_date(
                    student.id, day, allow_upcoming=True
                )
                record = ReplacementCreate(
                    student_id=student.id,
                    term_id=term["id"],
                    replacement_date=day,
                )
                created = attendance_services.create_replacement(record)
                await message.reply_text(
                    f"✅ Recorded {student_name} replacement on {replacement_date} "
                    f"(term {created.get('term_id', '?')})."
                )
            except AppError as e:
                # 404 student not found / 400 duplicate replacement or no term — user-facing, not a crash
                await message.reply_text(f"⚠️ {student_name}: {e.detail}")
            except ValueError:
                await message.reply_text(
                    f"⚠️ {student_name}: couldn't read date '{replacement_date}' — expected dd-mm or dd-mm-yyyy (e.g. 04-07 or 04-07-2026)."
                )


async def _finalize_add_student(message, context: ContextTypes.DEFAULT_TYPE, args: dict):
    roster_logic.add_student_to_student_roster(
        name=args["name"],
        start_time=args["start_time"],
        end_time=args["end_time"],
    )
    await message.reply_text(f"Added {args['name']} to the roster.")
    await message.reply_text(f"Updated roster:\n{roster_logic.timetable_to_text()}")

async def send_draft(message, student_name: str, schedule_text: str):
    student = get_student_by_name(student_name)  # raises AppError if not found
    wa_link = build_wa_link(student.phone_no, schedule_text)
    await message.reply_text(f"{schedule_text}\n\n👉 Tap to open & send: {wa_link}")

def _to_yyyymmdd_date(raw: str) -> date:
    """Gemini returns dd-mm-yyyy (or dd-mm); the API's AbsenceBase needs a full
    date. Assume the current year when no year is given."""
    parts = raw.strip().split("-")
    if len(parts) == 3:
        day, month, year = parts
        return date(int(year), int(month), int(day))
    if len(parts) == 2:
        day, month = parts
        return date(date.today().year, int(month), int(day))
    raise ValueError(f"Invalid date format: {raw}")

def _term_label(term: dict) -> str:
    return ", ".join(month_num_to_str[m] for m in term["term"])

def _term_label_with_year(term: dict) -> str:
    # The year goes with the last month: "Nov, Dec, Jan 2027"
    return f"{_term_label(term)} {term_months(term)[-1][0]}"

def _build_term_schedule(student, term: dict) -> str:
    return build_full_schedule(
        name=student.name,
        start_time=student.start_time,
        end_time=student.end_time,
        term=term["term"],
        absent_list=get_absent_dates(student.id, term["id"]),
        replace_list=get_replacement_dates(student.id, term["id"]),
        term_year=term["year"],
        day_of_week=student.day_of_week,
        waive_months=term.get("waive_months"),
    )

def _count_pending(student, term: dict) -> int:
    return find_pending_replacements(_build_term_schedule(student, term))[1]

def _previous_term_with_pending(student, day: date, planned: dict | None = None) -> dict | None:
    """The term before the one covering `day`, if it still has a class to
    replace. `planned` counts unsaved replacements already meant for a term."""
    previous = get_previous_term(student.id, preview_term_for_date(student.id, day, allow_upcoming=True))
    if previous and _count_pending(student, previous) > (planned or {}).get(previous["id"], 0):
        return previous
    return None

def generate_student_schedule(studentName: str) -> str:
    student = get_student_by_name(studentName.strip())
    return _build_term_schedule(student, get_current_term(student.id))

def generate_pending_student_replacement_classes() -> list[str]:
    pending_replacement_info = []
    for student in get_all_students():
        current = get_current_term(student.id)
        for term in (get_previous_term(student.id, current), current):
            pending = _count_pending(student, term) if term else 0
            if pending > 0:
                pending_replacement_info.append(
                    f"{student.name} ({_term_label(term)}): {pending} pending"
                )

    return pending_replacement_info

def _find_missing_args(value, path: str = "") -> list[str]:
    missing: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            sub_path = f"{path}.{k}" if path else k
            missing.extend(_find_missing_args(v, sub_path))
    elif isinstance(value, list):
        if len(value) == 0:
            missing.append(path)
        else:
            for i, item in enumerate(value):
                missing.extend(_find_missing_args(item, f"{path}[{i}]"))
    elif value is None or value == "None" or value == "":
        missing.append(path)
    return missing

async def dispatch(update: Update, context: ContextTypes.DEFAULT_TYPE, intent, args):
    # await update.message.reply_text(f"Intent: {intent}, args: {args}")

    args = args or {}  # route returns (None, None) when nothing matched — keeps the None-intent branch below reachable
    if intent is None:
        clarification = args.get("message")
        if clarification:
            await update.message.reply_text(clarification)
        else:
            await update.message.reply_text(
                "Sorry, I didn't catch a clear request. Try:\n"
                "• \"Show me Emmett's schedule\"\n"
                "• \"Edelle can't come 19 August\""
            )
        return
    missing = _find_missing_args(args)
    if missing:
        await update.message.reply_text(
            "\n".join(f"⚠️ Missing required argument: {key}" for key in missing)
        )
        return
    match intent:
        case "get_student_roster":
            roster = roster_logic.timetable_to_text()
            await update.message.reply_text(f"Current student roster:\n{roster}")
        case "get_current_pending_replacements_for_student":
            await update.message.reply_text("Finding which students have pending replacement classes to do...")
            pending_replacements = generate_pending_student_replacement_classes()
            if pending_replacements:
                reply_text = "PENDING REPLACEMENT CLASSES:\n" + "=" * 30 + "\n" + "\n".join(pending_replacements)
                await update.message.reply_text(reply_text)
            else:
                await update.message.reply_text("No students have pending replacement classes.")
        case "add_student_to_student_roster":
            await _prompt_add_student_confirmation(update.message, context, args)
        case _ if intent in CONFIRMATION_INTENTS:
            await _prompt_report_confirmation(update.message, context, intent, args)
        case "get_full_schedule_for_student":
            text = generate_student_schedule(args["name"])
            await send_draft(update.message, args["name"], text)
        case "get_schedule_for_term":
            student = get_student_by_name(args["name"])
            if "relative" in args:
                current, term = find_adjacent_term(student.id, args["relative"])
                not_found = (
                    f"{student.name}'s current term is {_term_label_with_year(current)}, "
                    f"and nothing is saved {'before' if args['relative'] == 'previous' else 'after'} it."
                )
            elif "month" in args:
                month = f"{month_num_to_str[args['month']]} {args.get('year', '')}".strip()
                not_found = f"{student.name} has no saved term covering {month}."
                term = find_term_by_month(student.id, args["month"], args.get("year"))
            else:
                raise AppError(400, "Which term? Tell me a month, or say previous or next term.")
            if not term:
                raise AppError(404, not_found)
            # The schedule text has no year, so say which one this is
            await update.message.reply_text(f"{student.name}'s {_term_label(term)} term (starts {term['year']}):")
            await send_draft(update.message, student.name, _build_term_schedule(student, term))
        case _:
            await update.message.reply_text(f"⚠️ I don't know how to handle '{intent}' yet.")

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        pending_action = _get_pending_action(context)
        if pending_action:
            if pending_action.get("stage") == "editing":
                intent, args = route_text_with_context(
                    update.message.text,
                    _pending_add_student_context(pending_action),
                )

                if intent != "add_student_to_student_roster" or not args:
                    await update.message.reply_text(
                        "I couldn't understand that change. Try something like:\n"
                        '• "change the name to Jayson"\n'
                        '• "change the time to 6pm-6:30pm"'
                    )
                    return

                cleaned_args = {
                    k: v for k, v in args.items()
                    if v is not None and v != "None" and v != ""
                }
                merged_args = {**pending_action.get("args", {}), **cleaned_args}
                await _prompt_add_student_confirmation(update.message, context, merged_args)
                return

            await update.message.reply_text(
                "Please use the buttons below to confirm or cancel this pending action."
            )
            return

        intent, args = route_text(update.message.text)
        await dispatch(update, context, intent, args)
    except (AppError, ValueError) as e:
        await update.message.reply_text(f"⚠️ {e}")  # e.g. student not found
    except Exception:
        logger.exception("handle_text failed")
        await update.message.reply_text("⚠️ Something went wrong on my end — try rephrasing?")

async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        pending_action = _get_pending_action(context)
        if pending_action and pending_action["stage"] == "awaiting_confirmation":
            await update.message.reply_text(
                "Please use the buttons above to confirm or cancel the pending action, then send this again."
            )
            return

        await update.message.reply_text(PONDERING_LIST[random.randint(0, len(PONDERING_LIST) - 1)]) 
        voice_file = await update.message.voice.get_file()
        audio_bytes = await voice_file.download_as_bytearray()
        intent, args = route_audio(bytes(audio_bytes))
        await dispatch(update, context, intent, args)
    except (AppError, ValueError) as e:
        await update.message.reply_text(f"⚠️ {e}")
    except Exception:
        logger.exception("handle_voice failed")
        await update.message.reply_text("⚠️ Couldn't process that voice note — try again?")
        
async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is None:
        return

    pending_action = _get_pending_action(context)
    if not pending_action or query.message.message_id != pending_action["message_id"]:
        await query.answer("This request is no longer pending.", show_alert=True)
        return

    if query.data == ADD_STUDENT_CONFIRM_CALLBACK:
        _clear_pending_action(context)
        await query.answer()
        await query.message.edit_reply_markup(reply_markup=None)
        try:
            await _finalize_add_student(query.message, context, pending_action["args"])
        except (AppError, ValueError) as e:
            await query.message.reply_text(f"⚠️ {e}")
        return

    if query.data == ADD_STUDENT_EDIT_CALLBACK:
        pending_action["stage"] = "editing"
        context.user_data[PENDING_ACTION_KEY] = pending_action
        await query.answer()
        await query.message.edit_reply_markup(reply_markup=None)
        await query.message.reply_text(
            "What would you like to change?\n"
            'You can say something like "change the name to Jayson" or '
            '"change the time to 6pm-6:30pm".'
        )
        return

    if query.data == ADD_STUDENT_CANCEL_CALLBACK:
        _clear_pending_action(context)
        await query.answer()
        await query.message.edit_reply_markup(reply_markup=None)
        await query.message.reply_text("Cancelled.")
        return

    if query.data == REPORT_CONFIRM_CALLBACK:
        intent = pending_action.get("intent")
        if intent not in CONFIRMATION_INTENTS:
            await query.answer("This button doesn't match the pending action.", show_alert=True)
            return
        _clear_pending_action(context)
        await query.answer()
        await query.message.edit_reply_markup(reply_markup=None)
        try:
            await _finalize_report(query.message, context, intent, pending_action["args"])
        except (AppError, ValueError) as e:
            await query.message.reply_text(f"⚠️ {e}")
        return

    if query.data == REPORT_CANCEL_CALLBACK:
        _clear_pending_action(context)
        await query.answer()
        await query.message.edit_reply_markup(reply_markup=None)
        await query.message.reply_text("Cancelled. Nothing was recorded.")
        return

    await query.answer("Unknown action.", show_alert=True)
        
# Global safety net — catches anything that slips past the try/excepts above
async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.exception("Unhandled exception", exc_info=context.error)
    # effective_message also covers button taps, where update.message is None
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text("⚠️ Unexpected error — I've logged it, please try again.")

async def block_strangers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Runs before every other handler and stops anyone not in ALLOWED_USER_IDS."""
    user = update.effective_user
    if user and user.id in ALLOWED_USER_IDS:
        return
    if user and update.message:
        await update.message.reply_text(f"⛔ This bot is private. Your Telegram ID is {user.id}.")
    raise ApplicationHandlerStop

def main():
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(TypeHandler(Update, block_strangers), group=-1)
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & filters.VOICE, handle_voice))
    app.add_handler(CallbackQueryHandler(handle_callback_query))
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_error_handler(global_error_handler)
    app.run_polling()

if __name__ == "__main__":
    main()