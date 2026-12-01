from datetime import date

from app.exceptions import AppError
from app.schemas import AbsenceCreate, ReplacementCreate
from app.services.supabase_client import supabase
from app.services.term import get_latest_term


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
        replacement_dates.append(_to_ddmm(record["replacement_date"]))
    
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
        absent_dates.append(_to_ddmm(record["absent_date"]))
    
    return absent_dates

def create_replacement(record: ReplacementCreate):
    if record.term_id is None or record.term_id == 0:
        # If term_id is not provided, fetch the latest term_id for the student
        latest_term_id = get_latest_term(record.student_id)["id"]
        if latest_term_id is None:
            raise AppError(status_code=400, detail="No term found for the student")
        record.term_id = latest_term_id

    if check_existing_replacement(record.student_id, record.term_id, record.replacement_date):
        raise AppError(status_code=400, detail="Replacement record already exists for this student, term, and date.")

    data = supabase.table("replacement").insert(record.model_dump(mode="json")).execute().data
    if not data:
        raise AppError(status_code=400, detail="Insert failed")
    return data[0]

def create_absence(record: AbsenceCreate):
    if record.term_id is None or record.term_id == 0:
        # If term_id is not provided, fetch the latest term_id for the student
        latest_term_id = get_latest_term(record.student_id)["id"]
        if latest_term_id is None:
            raise AppError(status_code=400, detail="No term found for the student")
        record.term_id = latest_term_id

    if check_existing_absence(record.student_id, record.term_id, record.absent_date):
        raise AppError(status_code=400, detail="Absence record already exists for this student, term, and date.")

    data = supabase.table("absence").insert(record.model_dump(mode="json")).execute().data
    if not data:
        raise AppError(status_code=400, detail="Insert failed")
    return data[0]

def check_existing_replacement(student_id: int, term_id: int, replacement_date: date) -> bool:
    data = (
        supabase.table("replacement")
        .select("id")
        .eq("student_id", student_id)
        .eq("term_id", term_id)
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
