import calendar
from datetime import date

from app.exceptions import AppError

from app.schemas import TermCreate, TermResponse
from app.services.supabase_client import supabase

MONTHS_PER_TERM = 3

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


def get_terms(student_id: int) -> list[dict]:
    """All of a student's terms, oldest first."""
    data = (
        supabase.table("term")
        .select("*")
        .eq("student_id", student_id)
        .execute()
        .data
    )
    return sorted(data, key=lambda term: (term_months(term)[0], term["id"]))


def term_months(term: dict) -> list[tuple[int, int]]:
    """The (year, month) pairs a term covers. `year` is the year the term
    starts in, so [11, 12, 1] with year 2026 ends in January 2027."""
    year = term["year"]
    prev_month = 0
    months = []
    for month in term["term"]:
        if month < prev_month:
            year += 1
        months.append((year, month))
        prev_month = month
    return months


def _next_month(month: tuple[int, int]) -> tuple[int, int]:
    return (month[0] + month[1] // 12, month[1] % 12 + 1)


def _previous_month(month: tuple[int, int]) -> tuple[int, int]:
    return (month[0], month[1] - 1) if month[1] > 1 else (month[0] - 1, 12)


def _term_starting(year: int, month: int) -> dict:
    return {"year": year, "term": [(month - 1 + i) % 12 + 1 for i in range(MONTHS_PER_TERM)]}


def _term_after(term: dict) -> dict:
    return _term_starting(*_next_month(term_months(term)[-1]))


def covered_months(term: dict) -> list[tuple[int, int]]:
    """Every month from the term's first to last, including any it skips:
    December belongs to an [10, 11, 1] term even though it has no lessons.
    A waived first month counts too: [1, 2, 3] with December waived starts in December."""
    lessons = term_months(term)
    first, last = lessons[0], lessons[-1]
    while _previous_month(first)[1] in (term.get("waive_months") or []):
        first = _previous_month(first)
    months = [first]
    while months[-1] < last:
        months.append(_next_month(months[-1]))
    return months


def term_covers(term: dict, month: tuple[int, int]) -> bool:
    return month in covered_months(term)


def _find_covering(terms: list[dict], month: tuple[int, int]) -> dict | None:
    # If old data has overlapping terms, the later one wins.
    return next((t for t in reversed(terms) if term_covers(t, month)), None)


def _plan_terms(terms: list[dict], day: date, allow_upcoming: bool) -> tuple[dict, list[dict]]:
    """Return (term covering `day`, terms that must be created first).

    Terms run back to back, so missing ones continue from the last term's end.
    Only one term beyond today's may be created, so a mistyped year can't
    create years of terms.

    With allow_upcoming, a day before a saved term uses that term instead of
    being rejected.
    """
    today = date.today()
    this_month = (today.year, today.month)
    target = (day.year, day.month)

    missing = []
    if not terms:
        missing.append(_term_starting(*this_month))
    known = terms + missing

    covering = _find_covering(known, target)
    if covering:
        return covering, missing
    upcoming = [t for t in known if term_months(t)[0] > target]
    if upcoming:
        if allow_upcoming:
            return upcoming[0], missing
        raise AppError(status_code=400, detail=f"No term covers {day:%d-%m-%Y}.")

    last = known[-1]
    while not term_covers(last, target):
        if term_months(last)[0] > this_month:
            raise AppError(
                status_code=400,
                detail=f"{day:%d-%m-%Y} is more than one term ahead. Please check the date.",
            )
        last = _term_after(last)
        missing.append(last)
    return last, missing


def preview_term_for_date(student_id: int, day: date, allow_upcoming: bool = False) -> dict:
    """The term for `day`, without saving anything. Has no "id" if the term
    doesn't exist yet."""
    return _plan_terms(get_terms(student_id), day, allow_upcoming)[0]


def get_or_create_term_for_date(student_id: int, day: date, allow_upcoming: bool = False) -> dict:
    """The saved term for `day`, creating it (and any gap before it) if needed."""
    term, missing = _plan_terms(get_terms(student_id), day, allow_upcoming)
    if "id" in term:
        return term
    created = [add_term_db(TermCreate(student_id=student_id, **m)) for m in missing]
    return next(t for t in created if t["year"] == term["year"] and t["term"] == term["term"])


def get_current_term(student_id: int) -> dict:
    """The term covering today, or the next one if the student hasn't started yet."""
    return get_or_create_term_for_date(student_id, date.today(), allow_upcoming=True)


def get_previous_term(student_id: int, term: dict) -> dict | None:
    """The last saved term that ended before `term` starts."""
    start = term_months(term)[0]
    earlier = [t for t in get_terms(student_id) if term_months(t)[-1] < start]
    return earlier[-1] if earlier else None


def find_adjacent_term(student_id: int, which: str) -> tuple[dict, dict | None]:
    """The current term, and the saved one "previous" or "next" to it. Never creates a term."""
    current = preview_term_for_date(student_id, date.today(), allow_upcoming=True)
    if which == "previous":
        return current, get_previous_term(student_id, current)
    end = term_months(current)[-1]
    return current, next((t for t in get_terms(student_id) if term_months(t)[0] > end), None)


def find_term_by_month(student_id: int, month: int, year: int | None = None) -> dict | None:
    """The saved term covering a month, or the latest one that does if no year
    is given. Never creates a term."""
    for term in reversed(get_terms(student_id)):
        if any(m == month and year in (None, y) for y, m in covered_months(term)):
            return term
    return None


def plan_waive(terms: list[dict], month: int, year: int | None = None) -> list[dict]:
    """`terms` as they would be after waiving a month: its term gets another
    month at the end, and later terms move to follow on. Saves nothing.

    Without a year, the latest term with that month is used. The term after the
    last saved one can be waived too; it is then added to the result."""
    today = date.today()
    upcoming = _term_after(terms[-1]) if terms else _term_starting(today.year, today.month)
    known = terms + [upcoming]

    def wanted(m: tuple[int, int]) -> bool:
        return m[1] == month and year in (None, m[0])

    found = [(i, m) for i, t in enumerate(known) for m in covered_months(t) if wanted(m)]
    if not found:
        # The month right before a term was already left out by hand: only its label is missing
        before = [(i, _previous_month(covered_months(t)[0])) for i, t in enumerate(known)]
        found = [(i, m) for i, m in before if wanted(m)]
    name = f"{calendar.month_name[month]} {year or ''}".strip()
    if not found:
        raise AppError(status_code=404, detail=f"No term covers {name}.")
    index, target = found[-1]
    if month in (known[index].get("waive_months") or []):
        raise AppError(status_code=400, detail=f"{name} is already waived.")

    affected = terms[index:] or [upcoming]
    lessons = {m for t in affected for m in term_months(t)}
    waived = {m for t in affected for m in covered_months(t) if m[1] in (t.get("waive_months") or [])} | {target}
    current = min(target, covered_months(affected[0])[0])
    replanned = []
    for term in affected:
        months, waived_here = [], []
        while len(months) < len(term["term"]):
            if current in waived:
                waived_here.append(current[1])
            elif current in lessons or current > max(lessons):  # else: left out by hand, keep it out
                months.append(current)
            current = _next_month(current)
        replanned.append({
            **term, "year": months[0][0], "term": [m for _, m in months], "waive_months": waived_here,
        })
    return terms[:index] + replanned


def waive_month(student_id: int, month: int, year: int | None = None) -> None:
    """Save plan_waive's result, and move absences whose date is now in another term."""
    before = get_terms(student_id)
    after = plan_waive(before, month, year)
    changed = [t for t in after if t not in before]
    if "id" not in changed[0]:  # the upcoming term, which nothing is recorded in yet
        add_term_db(TermCreate(student_id=student_id, **changed[0]))
        return

    # One request, so the terms can't end up half moved
    if not supabase.table("term").upsert(changed).execute().data:
        raise AppError(status_code=400, detail="Update failed")

    changed_ids = {t["id"] for t in changed}
    moved = []
    for absence in supabase.table("absence").select("*").eq("student_id", student_id).execute().data:
        day = date.fromisoformat(absence["absent_date"])
        term = _find_covering(after, (day.year, day.month))
        if absence["term_id"] in changed_ids and term and term["id"] != absence["term_id"]:
            moved.append({**absence, "term_id": term["id"]})
    if moved and not supabase.table("absence").upsert(moved).execute().data:
        raise AppError(status_code=400, detail="Terms were updated, but moving the absences failed")
