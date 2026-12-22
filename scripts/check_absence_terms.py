"""List absences saved under a term that doesn't cover their date.

Read-only: changes nothing. Run with: python -m scripts.check_absence_terms
"""
from datetime import date

from app.services.supabase_client import supabase
from app.services.term import term_covers


def main():
    students = {s["id"]: s["name"] for s in supabase.table("student").select("id,name").execute().data}
    terms = {t["id"]: t for t in supabase.table("term").select("*").execute().data}
    absences = supabase.table("absence").select("*").execute().data

    wrong = 0
    for absence in absences:
        day = date.fromisoformat(absence["absent_date"])
        term = terms[absence["term_id"]]
        if not term_covers(term, (day.year, day.month)):
            wrong += 1
            print(f"absence {absence['id']}: {students[absence['student_id']]} on {day} "
                  f"is under term {term['id']} ({term['year']} {term['term']})")
    print(f"{wrong} of {len(absences)} absences are under the wrong term.")


if __name__ == "__main__":
    main()
