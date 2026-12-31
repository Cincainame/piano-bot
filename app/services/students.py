
from app.exceptions import AppError

from app.schemas import StudentCreate, StudentResponse
from app.services.supabase_client import supabase

def get_all_students() -> list[StudentResponse]:
    data = supabase.table("student").select("*").execute().data
    return [StudentResponse(**student) for student in data]

def get_student(student_id: int) -> StudentResponse:
    data = (
        supabase.table("student")
        .select("*")
        .eq("id", student_id)
        .execute()
        .data
    )
    if not data:
        raise AppError(status_code=404, detail="Student not found")
    return StudentResponse(**data[0])

def get_student_by_name(name: str) -> StudentResponse:
    data = (
        supabase.table("student")
        .select("*")
        .ilike("name", f"%{name}%")
        .execute()
        .data
    )
    if not data:
        raise AppError(status_code=404, detail="Student not found")
    # The pattern also matches longer names ("Jo" finds "Joanne"), so prefer an exact one
    exact = [s for s in data if s["name"].lower() == name.lower()]
    return StudentResponse(**(exact or data)[0])

def create_student(record: StudentCreate) -> StudentResponse:
    data = supabase.table("student").insert(record.model_dump(mode="json")).execute().data
    if not data:
        raise AppError(status_code=400, detail="Insert failed")
    return StudentResponse(**data[0])