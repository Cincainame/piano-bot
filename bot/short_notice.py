from datetime import datetime, timedelta


def find_relative_date(absent_date: str) -> str:
    """
    Given a date, find is this date is actually this weeks' Saturday 
    or else just return the absent_date (%d-%m).
    """
    today = datetime.now().date()
    absent_date_obj = datetime.strptime(absent_date, "%d-%m-%Y").date()

    # Check if the absent date is in the past
    if absent_date_obj < today:
        return absent_date

    # Find the next Saturday from today
    days_ahead = 5 - today.weekday()  # Saturday is 5
    if days_ahead < 0:  # Target day already passed this week
        days_ahead += 7
    next_saturday = today + timedelta(days=days_ahead)

    # If the absent date is the same as next Saturday, return "this Saturday"
    if absent_date_obj == next_saturday:
        return "this Saturday"

    return absent_date_obj.strftime("%d-%m")

def find_weekday_name(next_class_date: str) -> str:
    """
    Given a date, return the weekday name (e.g., Monday, Tuesday).
    """
    next_class_date_obj = datetime.strptime(next_class_date, "%d-%m-%Y").date()
    return next_class_date_obj.strftime("%A")

def generate_short_notice_text(absences: list[str], next_class_date: str, absent_reason: str) -> str:
    """
    Generate a short notice text for teacher absence.
    """
    absent_dates = " and ".join([find_relative_date(a) for a in absences])
    weekday_name = find_weekday_name(next_class_date)
    
    if absent_reason:
        absent_reason = f" as I will be {absent_reason}"
        
    # Create the message
    message = f"⚠️Just a quick note - there will be no class {absent_dates}{absent_reason}. Our next class will be on {next_class_date} ({weekday_name}).😁"
    
    return message