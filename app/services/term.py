from datetime import date

from app.exceptions import AppError

from app.schemas import TermCreate, TermResponse
from app.services.supabase_client import supabase

def get_term_db(term_id: int) -> TermResponse:
    data = (
        supabase.table("term")
        .select("*")
        .eq("id", term_id)
        .execute()
        .data
    )
    
    if not data:
        return None
    return TermResponse(**data[0])

def add_term_db(record: TermCreate):
    data = supabase.table("term").insert(record.model_dump()).execute().data
    if not data:
        raise AppError(status_code=400, detail="Insert failed")
    return data[0]


def _query_latest_term(student_id: int) -> dict | None:
    result = (
        supabase.table("term")
        .select("*")
        .eq("student_id", student_id)
        .order("year", desc=True)
        .order("id", desc=True)
        .limit(1)
        .execute()
    )
    if not result.data:
        return None
    return result.data[0]


def _term_end_year_month(record: dict) -> tuple[int, int]:
    months = record["term"]
    year = record["year"]
    prev_month = 0
    for month in months:
        if month < prev_month:
            year += 1
        prev_month = month
    return year, months[-1]


def add_term_if_needed(student_id: int):
    existing_record = _query_latest_term(student_id)

    # current month integer
    today = date.today()
    current_month = today.month
    current_year = today.year
    term_month = [((current_month - 1 + i) % 12) + 1 for i in range(3)]  # next three months
    record = TermCreate(student_id=student_id, year=current_year, term=term_month)

    # only add term when there is no existing record or the last term month has already passed
    if not existing_record or _term_end_year_month(existing_record) < (current_year, current_month):
        return add_term_db(record)
    else:
        raise AppError(status_code=400, detail="Cannot add term for this student yet. Last term month is greater than or equal to current month.")


def get_latest_term(student_id: int) -> dict | None:
    latest = _query_latest_term(student_id)
    if not latest:      # no term yet for this student
        return add_term_if_needed(student_id)
    return latest


def find_term_id_by_month(
    student_id: int,
    month: int | None = None,
    year: int | None = None,
) -> TermResponse | None:
    year = year or date.today().year

    query = (
        supabase.table("term")
        .select("*")
        .eq("student_id", student_id)
        .eq("year", year)
    )

    if month is not None:
        query = query.contains("term", [str(month)])

    result = query.order("id", desc=True).limit(1).execute()

    if not result.data:
        return None
    return result.data[0]