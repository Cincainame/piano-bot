import calendar
import json
from datetime import date
from pathlib import Path
from typing import TypedDict

lessons_per_term = 11
today = date.today()
year = today.year

month_str_to_num = {
    'Jan': 1, 'Feb': 2, 'Mar': 3, 'Apr': 4, 'May': 5, 'Jun': 6,
    'Jul': 7, 'Aug': 8, 'Sep': 9, 'Oct': 10, 'Nov': 11, 'Dec': 12
}

class StudentTerm(TypedDict):
    name: str
    day_time: str
    months: list[str]
    year: int
    attended_dates: list[str]
    replacement_dates: list[str]
    unclear_dates: list[str]

class StudentData(TypedDict):
    parent_number: str
    terms: list[StudentTerm]


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = PROJECT_ROOT / "data" / "student_data.json"
STUDENT_FILE = PROJECT_ROOT / "data" / "student_roster.json"

def _load_all():
    with open(DATA_FILE) as f:
        return json.load(f)


def parse_roster() -> dict[str, str]:
    with open(STUDENT_FILE) as f:
        entries = json.load(f)

    return {
        entry["students"]: f'{entry["day"]} {entry["start"]}-{entry["end"]}'
        for entry in entries
    }


def load_student(name: str) -> StudentData:
    data: dict[str, StudentData] = _load_all()
    if name not in data:
        raise ValueError(f"Student '{name}' not found in student_data.json")
    return data[name]

def daytoWeekdayNumber(day: str) -> int:
    return list(calendar.day_name).index(day)

def monthFormatter(monthList: list[str]) -> list[int]:
    month_abbrs = [m.strip()[:3].title() for m in monthList]
    return [month_str_to_num[m] for m in month_abbrs]

def dateFormatter(raw_date: str) -> date:
    day_str, month_str = raw_date.strip().split("-")
    return date(year, int(month_str), int(day_str))

def statusPicker(d: date) -> str:
    return "✅" if d < today else "⭐"

def find_matching_dates(day_index: int, month_in_nums: list[int], year: int) -> list[tuple[date, str]]:
    matching_dates = []
    for month in month_in_nums:
        for week in calendar.monthcalendar(year, month):
            day = week[day_index]
            if day != 0:
                d = date(year, month, day)
                matching_dates.append((d, statusPicker(d)))
    return matching_dates

def compute_past_absences(day_time: str, months: list[str], year: int, attended_dates: list[str], replacement_dates: list[str], specified_absent_dates: list[str]) -> list[str]:
    all_expected = find_matching_dates(daytoWeekdayNumber(day_time.split(" ")[0]), monthFormatter(months), year)
    today = date.today()
    known = set(attended_dates) | set(replacement_dates) | set(specified_absent_dates)
    return [d.strftime("%d-%m") for d, _ in all_expected if d < today and d.strftime("%d-%m") not in known]

def remove_absent_class(matchingDates: list[tuple[date, str]], absentList: list[str]) -> list[tuple[date, str]]:
    for d in absentList:
        date_to_remove = dateFormatter(d)
        matchingDates = [(dd, s) for (dd, s) in matchingDates if dd != date_to_remove]
    return matchingDates

def build_full_schedule(name: str, term: str, year: int, specific_absent_list=None, replace_list=None, special_list=None) -> str:
    """
    Main entry point. absent_list / replace_list: lists of 'dd-mm' strings.
    special_list: list of (info_string, slot_index) tuples.
    """
    absent_list = []
    specific_absent_list = specific_absent_list or []
    replace_list = replace_list or []
    special_list = special_list or []

    day_time = "Saturday"
    day = day_time.strip().split(" ")[0]

    months = [m.strip() for m in term.strip().split(',')]

    dates = find_matching_dates(daytoWeekdayNumber(day), monthFormatter(months), year)
    absent_list= compute_past_absences(day_time, months, year, specific_absent_list, replace_list)
    aggregate_absent_list = specific_absent_list + absent_list
    dates_after_absent = remove_absent_class(dates, aggregate_absent_list)

    replacedDates = [(dateFormatter(d), statusPicker(dateFormatter(d))) for d in replace_list]
    replaced_date_values = set(d for d, _ in replacedDates)

    all_dates = sorted(dates_after_absent + replacedDates, key=lambda x: x[0])
    for info, idx in special_list:
        all_dates.insert(idx - 1, (info, "✅"))

    lines = [f"{name} Piano Semester ({term})", day_time]
    lessonCount = 0
    for d, status in all_dates:
        if lessonCount < lessons_per_term:
            lessonCount += 1
            note = " (replacement)" if d in replaced_date_values else ""
            date_str = d if isinstance(d, str) else d.strftime('%d %B')
            lines.append(f"#{lessonCount} - {date_str} {status}{note}")
        else:
            lines.append(f"Backup Date - {d.strftime('%d %B')}")

    replacement = 0
    while lessonCount < lessons_per_term:
        replacement += 1
        lessonCount += 1
        lines.append(f"#{lessonCount} - *pending replacement*")

    lines.append("")
    for absent in aggregate_absent_list:
        lines.append(f"Absent Date - {dateFormatter(absent).strftime('%d %B')} 🔴")
    lines.append("")

    if replacement:
        lines.append(f"Good morning! For {name}'s {term} semester, we still have *{replacement}* "
                      f"replacement class to arrange. Let me know when you're free, and we'll find a time that works. 😁")
    else:
        lines.append(f"Good morning! This is {name}'s {term} semester schedule. "
                      f"Do let me know if you have any questions. 😁")

    return "\n".join(lines)
