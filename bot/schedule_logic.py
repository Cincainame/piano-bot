import calendar
import json
from datetime import date, datetime
from pathlib import Path
from typing import TypedDict

lessons_per_term = 11

month_num_to_str = {
    1: 'Jan', 2: 'Feb', 3: 'Mar', 4: 'Apr', 5: 'May', 6: 'Jun',
    7: 'Jul', 8: 'Aug', 9: 'Sep', 10: 'Oct', 11: 'Nov', 12: 'Dec'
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

def daytoWeekdayNumber(day: str) -> int:
    return list(calendar.day_name).index(day)

def dateFormatter(raw_date: str) -> date:
    year, month_str, day_str = raw_date.strip().split("-")
    return date(int(year), int(month_str), int(day_str))

def statusPicker(d: date) -> str:
    return "✅" if d < date.today() else "⭐"

def find_matching_dates(day_index: int, month_in_nums: list[str]) -> list[tuple[date, str]]:
    matching_dates = []
    for month in month_in_nums:
        # Extract the month number from the string (e.g., "1 2023" -> 1)
        month_num = int(month.split()[0])
        year_num = int(month.split()[1])
        for week in calendar.monthcalendar(year_num, month_num):
            day = week[day_index]
            if day != 0:
                d = date(year_num, month_num, day)
                matching_dates.append((d, statusPicker(d)))
    return matching_dates

def remove_absent_class(matchingDates: list[tuple[date, str]], absentList: list[str]) -> list[tuple[date, str]]:
    for d in absentList:
        date_to_remove = dateFormatter(d)
        matchingDates = [(dd, s) for (dd, s) in matchingDates if dd != date_to_remove]
    return matchingDates

def short_time(t: str) -> str:
    """'09:00:00' -> '9am', '09:30:00' -> '930am', '14:05:00' -> '205pm'"""
    dt = datetime.strptime(t.strip(), "%H:%M:%S")   # read the text as a time
    hour = dt.hour % 12 or 12                        # 0 -> 12, 13 -> 1, etc.
    suffix = "am" if dt.hour < 12 else "pm"
    if dt.minute == 0:
        return f"{hour}{suffix}"                     # on the hour: 9am
    return f"{hour}{dt.minute:02d}{suffix}"          # otherwise: 930am

def short_range(text: str) -> str:
    start, end = text.split("-")
    return f"{short_time(start)} - {short_time(end)}"

def determine_year_for_term(term: list[int], term_year: int = None) -> list[str]:
    """Determine the year for a given term based on the current date."""
    temp_month = 0
    year = term_year
    result_month = []
    for month in term:
        if month < temp_month:
            year = term_year + 1
        result_month.append(f"{str(month)} {str(year)}")
        temp_month = month
        
    return result_month

def build_full_schedule(
    name: str,
    start_time: str,
    end_time: str,
    term: list[int],
    absent_list=None,
    replace_list=None,
    special_list=None,
    term_year: int = None,
    day_of_week: str = "Saturday",
    waive_months: list[int] = None,
) -> str:
    """
    Main entry point. absent_list / replace_list: lists of 'YYYY-MM-DD' strings.
    waive_months: months with no lessons; their absences are left out of the text.
    special_list: list of (info_string, slot_index) tuples.
    """
    waive_months = waive_months or []
    absent_list = [d for d in absent_list or [] if dateFormatter(d).month not in waive_months]
    replace_list = replace_list or []
    special_list = special_list or []

    day_time = day_of_week or "Saturday"

    months = determine_year_for_term(term, term_year)
    months_str = ", ".join(month_num_to_str[m] for m in term)

    dates = find_matching_dates(daytoWeekdayNumber(day_time), months)
    dates_after_absent = remove_absent_class(dates, absent_list)

    replacedDates = [(dateFormatter(d), statusPicker(dateFormatter(d))) for d in replace_list]
    replaced_date_values = set(d for d, _ in replacedDates)

    all_dates = sorted(dates_after_absent + replacedDates, key=lambda x: x[0])
    for info, idx in special_list:
        all_dates.insert(idx - 1, (info, "✅"))

    lines = [f"{name} Piano Semester ({months_str})", day_time + " " + short_range(f"{start_time}-{end_time}")]
    lines += [f"{calendar.month_name[m]} waived" for m in waive_months]
    lines.append("")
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
    for absent in absent_list:
        lines.append(f"Absent Date - {dateFormatter(absent).strftime('%d %B')} 🔴")
    lines.append("")

    if replacement:
        lines.append(f"Good morning! For {name}'s ({months_str}) semester, we still have *{replacement}* "
                      f"replacement class to arrange. Let me know when you're free, and we'll find a time that works. 😁")
    else:
        lines.append(f"Good morning! This is {name}'s ({months_str}) semester schedule. "
                      f"Do let me know if you have any questions. 😁")

    return "\n".join(lines)

def find_pending_replacements(student_schedule: str) -> tuple[str, int]:
    """
    Find pending replacement classes in the student's schedule.
    Returns a tuple of the student's name and the count of pending replacement classes.
    """
    lines = student_schedule.splitlines()
    pending_replacements = []
    student_name = ""

    line_count = 0
    replacement_count = 0
    for line in lines:
        if line_count == 0: 
            student_name = line.split(" Piano Semester")[0].strip()  # Extract the student's name from the first line
        line_count += 1
        if "*pending replacement*" in line:
            replacement_count += 1

    return student_name, replacement_count