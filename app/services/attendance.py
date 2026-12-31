from datetime import date

from app.exceptions import AppError
from app.schemas import AbsenceCreate, ReplacementCreate
from app.services.supabase_client import supabase
from app.services.term import get_or_create_term_for_date


def _to_ddmm(raw) -> str:
    """Supabase returns DATE columns as ISO strings ('2026-11-04');
    build_full_schedule expects 'dd-mm' strings."""
    d = date.fromisoformat(raw) if isinstance(raw, str) else raw
    return d.strftime("%d-%m")

def get_replacement_dates(student_id: int, term_id: int):
    replacement_dates = []
    
    data = (
        supabase.table("replacement")
        .select("*")
        .eq("student_id", student_id)
        .eq("term_id", term_id)
        .execute()
        .data
    )
    
    for record in data:
        replacement_dates.append(record["replacement_date"])
    
    return replacement_dates

def get_absent_dates(student_id: int, term_id: int):
    absent_dates = []
    
    data = (
        supabase.table("absence")
        .select("*")
        .eq("student_id", student_id)
        .eq("term_id", term_id)
        .execute()
        .data
    )
    
    for record in data:
        absent_dates.append(record["absent_date"])
    
    return absent_dates

def create_replacement(record: ReplacementCreate):
    if record.term_id is None or record.term_id == 0:
        # If term_id is not provided, use the term covering the date
        record.term_id = get_or_create_term_for_date(record.student_id, record.replacement_date)["id"]

    if check_existing_replacement(record.student_id, record.replacement_date):
        raise AppError(status_code=400, detail="Replacement record already exists for this student and date.")

    data = supabase.table("replacement").insert(record.model_dump(mode="json")).execute().data
    if not data:
        raise AppError(status_code=400, detail="Insert failed")
    return data[0]

def create_absence(record: AbsenceCreate):
    if record.term_id is None or record.term_id == 0:
        # If term_id is not provided, use the term covering the date
        record.term_id = get_or_create_term_for_date(record.student_id, record.absent_date)["id"]

    if check_existing_absence(record.student_id, record.term_id, record.absent_date):
        raise AppError(status_code=400, detail="Absence record already exists for this student, term, and date.")

    data = supabase.table("absence").insert(record.model_dump(mode="json")).execute().data
    if not data:
        raise AppError(status_code=400, detail="Insert failed")
    return data[0]

# Record type (also its table name) -> date column
DATE_COLUMNS = {"absence": "absent_date", "replacement": "replacement_date"}

def _record_exists(record_type: str, student_id: int, day: date) -> bool:
    data = (
        supabase.table(record_type)
        .select("id")
        .eq("student_id", student_id)
        .eq(DATE_COLUMNS[record_type], day)
        .execute()
        .data
    )
    return len(data) > 0

def delete_record(record_type: str, student_id: int, day: date):
    if not _record_exists(record_type, student_id, day):
        raise AppError(status_code=404, detail=f"No {record_type} recorded on {day:%d-%m-%Y}.")

    data = (
        supabase.table(record_type)
        .delete()
        .eq("student_id", student_id)
        .eq(DATE_COLUMNS[record_type], day)
        .execute()
        .data
    )
    if not data:
        raise AppError(status_code=400, detail="Delete failed")

def change_record_date(record_type: str, student_id: int, day: date, new_day: date):
    if not _record_exists(record_type, student_id, day):
        raise AppError(status_code=404, detail=f"No {record_type} recorded on {day:%d-%m-%Y}.")
    if _record_exists(record_type, student_id, new_day):
        raise AppError(status_code=400, detail=f"There is already a {record_type} on {new_day:%d-%m-%Y}.")

    changes = {DATE_COLUMNS[record_type]: new_day.isoformat()}
    # A replacement still makes up for the same term's class; an absence belongs to the term it falls in
    if record_type == "absence":
        changes["term_id"] = get_or_create_term_for_date(student_id, new_day)["id"]

    data = (
        supabase.table(record_type)
        .update(changes)
        .eq("student_id", student_id)
        .eq(DATE_COLUMNS[record_type], day)
        .execute()
        .data
    )
    if not data:
        raise AppError(status_code=400, detail="Update failed")

def check_existing_replacement(student_id: int, replacement_date: date) -> bool:
    # Not limited to one term: a replacement may be filed under the previous
    # term, and repeating it must not add it to the current one as well.
    data = (
        supabase.table("replacement")
        .select("id")
        .eq("student_id", student_id)
        .eq("replacement_date", replacement_date)
        .execute()
        .data
    )
    return len(data) > 0

def check_existing_absence(student_id: int, term_id: int, absent_date: date) -> bool:
    data = (
        supabase.table("absence")
        .select("id")
        .eq("student_id", student_id)
        .eq("term_id", term_id)
        .eq("absent_date", absent_date)
        .execute()
        .data
    )
    return len(data) > 0
