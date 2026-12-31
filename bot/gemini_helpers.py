from google import genai
from google.genai import types
from app.services.students import get_all_students
from config import GEMINI_API_KEY
from datetime import datetime

from prompt import SYSTEM_INSTRUCTION

client = genai.Client(api_key=GEMINI_API_KEY)

GEMINI_MODEL = "gemini-3.5-flash-lite"

# The tool `name` strings below are dispatched in bot/main.py (e.g.
# "get_student_roster", "add_student_to_student_roster"). Keep them in sync
# with the handlers there. The schema is built explicitly here — instead of
# deriving it from Python function stubs — so `name` can be enum-constrained
# to the live roster and the model can't hallucinate names like Jaryl->Jayden.


def _build_tools() -> types.Tool:
    """Build the function-calling schema, constraining `name` to the current
    roster via an enum.

    Rebuilt per request, so edits to data/student_roster.json take effect
    without a restart. If the roster can't be loaded (or is empty), `name`
    falls back to an unconstrained string so routing still works.

    add_student_to_student_roster deliberately keeps `name` as a free string —
    its purpose is to add a NEW student, so it must not be locked to names
    that already exist.
    """
    all_students = get_all_students()
    
    names = [student.name for student in all_students]

    # An empty enum would be rejected by the API; fall back to a plain string.
    name_schema = (
        types.Schema(type="STRING", enum=names) if names else types.Schema(type="STRING")
    )
    str_schema = types.Schema(type="STRING")

    absence_item = types.Schema(
        type="OBJECT",
        properties={"name": name_schema, "absent_date": str_schema},
        required=["name", "absent_date"],
    )
    
    replace_item = types.Schema(
        type="OBJECT",
        properties={"name": name_schema, "replacement_date": str_schema},
        required=["name", "replacement_date"],
    )

    record_type_schema = types.Schema(type="STRING", enum=["absence", "replacement"])
    # "everyone" is expanded to all students in bot/main.py
    record_name_schema = types.Schema(type="STRING", enum=[*names, "everyone"])

    return types.Tool(function_declarations=[
        types.FunctionDeclaration(
            name="get_student_roster",
            description="Get the current student roster or timetable schedule.",
            parameters=types.Schema(type="OBJECT", properties={}),
        ),
        types.FunctionDeclaration(
            name="get_all_student_schedules",
            description="Get all the current student schedules. Use when asked to show/send/provide all schedules.",
            parameters=types.Schema(type="OBJECT", properties={}),
        ),
        types.FunctionDeclaration(
            name="add_student_to_student_roster",
            description="Add a new student to the roster with their lesson time.",
            parameters=types.Schema(
                type="OBJECT",
                properties={
                    "name": str_schema,
                    "start_time": str_schema,
                    "end_time": str_schema,
                },
                required=["name", "start_time", "end_time"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_full_schedule_for_student",
            description="Get a student's current 11-lesson schedule, no absences. Use when asked to show/send/provide a schedule.",
            parameters=types.Schema(
                type="OBJECT",
                properties={"name": name_schema},
                required=["name"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_current_pending_replacements_for_student",
            description="Get the pending replacement classes to be done for students",
            parameters=types.Schema(type="OBJECT", properties={}),
        ),
        types.FunctionDeclaration(
            name="get_schedule_for_term",
            description="Get a student's schedule for a specific term. Use this when a month, a range of months, or the previous/next term is mentioned. month is the first month mentioned as a number, e.g. 'Jan to March' -> 1. Only give year if the user says one, and make it the year of that first month, e.g. 'Nov to Jan 2027' -> month 11, year 2026. For 'last term', 'previous term' or 'next term', give relative instead of month and year.",
            parameters=types.Schema(
                type="OBJECT",
                properties={
                    "name": name_schema,
                    "month": types.Schema(type="INTEGER"),
                    "year": types.Schema(type="INTEGER"),
                    "relative": types.Schema(type="STRING", enum=["previous", "next"]),
                },
                required=["name"],
            ),
        ),
        types.FunctionDeclaration(
            name="report_teacher_absence",
            description="Report that a teacher (refer to myself) will be absent on a date (dd-mm-yyyy format), and rebuild their schedule around it. Resolve relative dates like 'today' or 'tomorrow' using the date given in the system instruction.",
            parameters=types.Schema(
                type="OBJECT",
                properties={"absences": types.Schema(type="ARRAY", items=str_schema)},
                required=["absences"],
            ),
        ),
        types.FunctionDeclaration(
            name="teacher_absence_short_notice",
            description="Notify about the teacher's (refer to myself) short notice absence. The teacher will be absent on a date (dd-mm-yyyy format) and will also notify when the next class will be at (dd-mm-yyyy format). Resolve relative dates like 'today' or 'tomorrow' using the date given in the system instruction. This is for short notice absences",
            parameters=types.Schema(
                type="OBJECT",
                properties={"absences": types.Schema(type="ARRAY", items=str_schema),
                            "next_class_date": types.Schema(type="STRING"),
                            "absent_reason": types.Schema(type="STRING")},
                required=["absences", "next_class_date"],
            ),
        ),
        types.FunctionDeclaration(
            name="report_absence",
            description="Report that one or more students will be absent on a date (dd-mm-yyyy format), and rebuild their schedule around it. Resolve relative dates like 'today' or 'tomorrow' using the date given in the system instruction.",
            parameters=types.Schema(
                type="OBJECT",
                properties={"absences": types.Schema(type="ARRAY", items=absence_item)},
                required=["absences"],
            ),
        ),
        types.FunctionDeclaration(
            name="report_replacement",
            description="Report that one or more students class is replaced on a date (dd-mm-yyyy format), and rebuild their schedule around it. Resolve relative dates like 'today' or 'tomorrow' using the date given in the system instruction.",
            parameters=types.Schema(
                type="OBJECT",
                properties={"replacements": types.Schema(type="ARRAY", items=replace_item)},
                required=["replacements"],
            ),
        ),
        types.FunctionDeclaration(
            name="waive_month_for_students",
            description="Waive a whole month for one or more students, so it has no lessons and the term gets another month instead, e.g. 'Waive December for Tara' -> month 12. Only give year if the user says one.",
            parameters=types.Schema(
                type="OBJECT",
                properties={"waives": types.Schema(type="ARRAY", items=types.Schema(
                    type="OBJECT",
                    properties={"name": name_schema, "month": types.Schema(type="INTEGER"), "year": types.Schema(type="INTEGER")},
                    required=["name", "month"],
                ))},
                required=["waives"],
            ),
        ),
        types.FunctionDeclaration(
            name="delete_attendance_record",
            description="Delete/remove/undo absences or replacement classes that were already recorded, by their date (dd-mm-yyyy format). To undo or cancel a teacher absence, use record_type 'absence' and name 'everyone'. If the user gives no date, ask for it.",
            parameters=types.Schema(
                type="OBJECT",
                properties={"records": types.Schema(type="ARRAY", items=types.Schema(
                    type="OBJECT",
                    properties={"record_type": record_type_schema, "name": record_name_schema, "date": str_schema},
                    required=["record_type", "name", "date"],
                ))},
                required=["records"],
            ),
        ),
        types.FunctionDeclaration(
            name="edit_attendance_record",
            description="Move absences or replacement classes that were already recorded from one date to another (dd-mm-yyyy format). Use when a recorded date was wrong or has changed. For a teacher absence, use name 'everyone'.",
            parameters=types.Schema(
                type="OBJECT",
                properties={"records": types.Schema(type="ARRAY", items=types.Schema(
                    type="OBJECT",
                    properties={"record_type": record_type_schema, "name": record_name_schema, "date": str_schema, "new_date": str_schema},
                    required=["record_type", "name", "date", "new_date"],
                ))},
                required=["records"],
            ),
        ),
    ])


def _route(contents):
    today = datetime.now().strftime("%d-%m-%Y (%A)")
    system_instruction = (
        f"{SYSTEM_INSTRUCTION}\n\nToday's date is {today}. "
        "When the user says 'today' or 'tomorrow', resolve it to the actual "
        "date in dd-mm-yyyy format before calling a tool."
    )
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=[_build_tools()],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True)
        )
    )
    parts = response.candidates[0].content.parts
    text_parts = []
    for part in parts:
        if part.function_call:
            return part.function_call.name, dict(part.function_call.args)
        if getattr(part, "text", None):
            text_parts.append(part.text.strip())
    reply_text = "\n".join(t for t in text_parts if t)
    if reply_text:
        return None, {"message": reply_text}
    return None, None  # Gemini didn't recognize a matching command

def route_text(text: str):
    return _route(text)


def route_text_with_context(text: str, context: str):
    return _route([context, text])

def route_audio(audio_bytes: bytes):
    return _route([types.Part.from_bytes(data=audio_bytes, mime_type="audio/ogg")])
