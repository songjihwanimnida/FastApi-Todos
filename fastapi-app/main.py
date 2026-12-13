import calendar
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from sqlalchemy import (JSON, Boolean, CheckConstraint, Date, ForeignKey, Index, SmallInteger, String, Text,
                        create_engine, func, or_, select)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

BASE_DIR = Path(__file__).resolve().parent       # main.py 가 있는 폴더
INDEX_FILE = BASE_DIR / "templates" / "index.html"


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:                                  # 비밀번호가 들어가므로 코드에 기본값을 두지 않는다
        raise RuntimeError("DATABASE_URL 환경 변수가 필요합니다 (예: postgresql+psycopg://todo:<비밀번호>@localhost:5432/todo)")
    return url


engine = create_engine(database_url(), pool_pre_ping=True)  # pre_ping: DB 재시작 뒤 끊긴 연결을 버리고 다시 연결

ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def parse_iso_date(value):
    # FastAPI 는 요청 본문을 dict 로 검증해서 strict 모드가 "2026-10-31" 문자열을 거부한다
    # → "YYYY-MM-DD" 모양 문자열만 date 로 바꾼다. 다른 문자열은 여기서, 숫자 등은 strict 검증에서 422
    if isinstance(value, str):
        if not ISO_DATE.fullmatch(value):
            raise ValueError("날짜는 YYYY-MM-DD 형식이어야 합니다")
        return date.fromisoformat(value)         # 없는 날짜(2026-02-30)는 ValueError → 422
    return value


IsoDate = Annotated[date, BeforeValidator(parse_iso_date)]
Repeat = Literal["daily", "weekly", "monthly"]

# strict: "2"→2, "yes"→True 같은 자동 변환을 하지 않는다 / 앞뒤 공백을 지운 뒤 길이를 검사한다
STRICT = ConfigDict(strict=True, str_strip_whitespace=True)


class SubtaskIn(BaseModel):                      # 하위 할 일 — id 없이 할 일 PUT 으로 목록째 바꾼다
    model_config = STRICT

    title: str = Field(min_length=1, max_length=100)
    completed: bool = False


class TodoIn(BaseModel):                         # 클라이언트가 보내는 데이터 (id 없음)
    model_config = STRICT

    title: str = Field(min_length=1, max_length=100)
    description: str = ""
    completed: bool = False
    priority: int = Field(default=4, ge=1, le=4)  # 1 이 가장 높다
    due_date: IsoDate | None = None              # 마감일 (날짜만, "YYYY-MM-DD") — 기한 지남 판단은 화면이 한다
    project_id: int | None = None                # null 은 수집함 — 있는지는 엔드포인트가 DB 를 보고 확인
    subtasks: list[SubtaskIn] = Field(default_factory=list, max_length=50)
    repeat: Repeat | None = None                 # 완료하면 다음 회차를 만든다 (update_todo)

    @model_validator(mode="after")
    def repeat_needs_due_date(self) -> "TodoIn":  # 다음 회차 날짜를 계산할 기준이 없다
        if self.repeat and self.due_date is None:
            raise ValueError("반복하려면 마감일이 있어야 합니다")
        return self


class TodoItem(TodoIn):                          # 서버가 돌려주는 데이터 (id 있음)
    id: int


class ProjectIn(BaseModel):
    model_config = STRICT

    name: str = Field(min_length=1, max_length=30)


class ProjectItem(ProjectIn):
    id: int


# ---------- DB 테이블 ----------

class Base(DeclarativeBase):
    pass


class ProjectRow(Base):                          # projects 테이블
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)  # SERIAL → 지운 id 를 다시 쓰지 않는다
    name: Mapped[str] = mapped_column(String(30))


# 대소문자만 다른 이름도 같은 이름 — check_name_free 를 동시에 통과한 두 요청도 DB 가 막는다
Index("projects_name_lower_key", func.lower(ProjectRow.name), unique=True)


class TodoRow(Base):                             # todos 테이블
    __tablename__ = "todos"
    __table_args__ = (
        CheckConstraint("priority BETWEEN 1 AND 4", name="priority_range"),
        CheckConstraint("repeat IN ('daily', 'weekly', 'monthly')", name="repeat_values"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)  # SERIAL → 동시 요청에도 겹치지 않고, 지운 id 를 다시 쓰지 않는다
    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="")
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[int] = mapped_column(SmallInteger, default=4)
    due_date: Mapped[date | None] = mapped_column(Date)
    # 프로젝트를 지우면 안의 할 일도 DB 가 함께 지운다
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    # 하위 할 일은 id 없이 목록째 바뀌므로 따로 테이블을 두지 않는다 ([{"title", "completed"}, ...])
    subtasks: Mapped[list] = mapped_column(JSON().with_variant(JSONB, "postgresql"), default=list)
    repeat: Mapped[str | None] = mapped_column(String(10))


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)             # 테이블이 없을 때만 만든다 (있으면 그대로 — 컬럼 추가는 따로 ALTER)
    yield


def get_session():                               # 요청마다 세션 하나, 끝나면 연결을 풀에 돌려준다
    with Session(engine, expire_on_commit=False) as session:  # commit 뒤 응답을 만들 때 다시 SELECT 하지 않게
        yield session


SessionDep = Annotated[Session, Depends(get_session)]

app = FastAPI(title="To-Do List API", version="5.1.0", lifespan=lifespan)

Instrumentator().instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)  # Prometheus 계측

# 액세스 로그를 stdout 으로 → Docker 컨테이너 로그 → Alloy 가 읽어 Loki 로 보낸다
access_logger = logging.getLogger("todo.access")
access_logger.setLevel(logging.INFO)
if not access_logger.handlers:                   # 모듈을 다시 import 해도 핸들러가 겹쳐 두 줄씩 찍히지 않게
    access_logger.addHandler(logging.StreamHandler(sys.stdout))
access_logger.propagate = False                  # 상위 로거로 넘기면 같은 줄이 두 번 찍힌다

# uvicorn 기본 액세스 로그는 끈다 (켜 두면 요청 1번에 2줄 → 대시보드 카운트가 2배)
logging.getLogger("uvicorn.access").disabled = True


@app.middleware("http")                          # 모든 요청을 한 줄씩 기록
async def log_requests(request: Request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    duration = time.perf_counter() - start
    client = request.client.host if request.client else "-"
    # 형식: IP - "METHOD PATH HTTP/1.1" 상태코드 응답시간 → Grafana LogQL 쿼리가 이 형식으로 파싱
    access_logger.info(
        f'{client} - "{request.method} {request.url.path} HTTP/1.1" '
        f'{response.status_code} {duration:.3f}s'
    )
    return response


def next_due(due: date, repeat: Repeat) -> date | None:
    # 반복 할 일의 다음 마감일 — 원래 마감일 기준. date 범위(9999-12-31)를 넘으면 None
    if repeat == "monthly":
        year, month = (due.year + 1, 1) if due.month == 12 else (due.year, due.month + 1)
        if year > date.max.year:
            return None
        last_day = calendar.monthrange(year, month)[1]
        return date(year, month, min(due.day, last_day))  # 1/31 → 2/28 (원래 31일이었는지는 기억하지 않는다)
    step = timedelta(days=1 if repeat == "daily" else 7)
    return due + step if date.max - due >= step else None


def to_item(row: TodoRow) -> TodoItem:
    return TodoItem(id=row.id, title=row.title, description=row.description, completed=row.completed,
                    priority=row.priority, due_date=row.due_date, project_id=row.project_id,
                    subtasks=row.subtasks, repeat=row.repeat)


def to_project(row: ProjectRow) -> ProjectItem:
    return ProjectItem(id=row.id, name=row.name)


NOT_FOUND = {404: {"description": "To-Do item not found"}}  # get_todo_row 가 던지는 404
PROJECT_NOT_FOUND = {404: {"description": "Project not found"}}
NAME_TAKEN = {409: {"description": "Project name already exists"}}
# 모양은 FastAPI 검증 오류(422)와 맞춘다
PROJECT_MISSING = HTTPException(422, [{"loc": ["body", "project_id"], "msg": "프로젝트가 없습니다", "type": "project_not_found"}])


def get_todo_row(session: Session, todo_id: int, lock: bool = False) -> TodoRow:
    row = session.get(TodoRow, todo_id, with_for_update=lock)
    if row is None:
        raise HTTPException(404, "To-Do item not found")
    return row


def get_project_row(session: Session, project_id: int) -> ProjectRow:
    row = session.get(ProjectRow, project_id)
    if row is None:
        raise HTTPException(404, "Project not found")
    return row


def check_project(session: Session, project_id: int | None) -> None:
    # DB 를 봐야 알 수 있어 모델 검증이 아니라 여기서 한다 (동시에 지워지는 경우는 commit 의 FK 오류가 잡는다)
    if project_id is not None and session.get(ProjectRow, project_id) is None:
        raise PROJECT_MISSING


def commit_todo(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError:                       # 확인한 뒤 프로젝트가 지워짐 → FK 위반. 500 대신 같은 422
        session.rollback()
        raise PROJECT_MISSING


def check_name_free(session: Session, name: str, except_id: int | None = None) -> None:
    # 대소문자만 다른 이름도 같은 이름으로 본다 / 자기 이름을 다시 저장하는 것은 허용
    stmt = select(ProjectRow.id).where(func.lower(ProjectRow.name) == name.lower())
    if except_id is not None:
        stmt = stmt.where(ProjectRow.id != except_id)
    if session.scalars(stmt).first() is not None:
        raise HTTPException(409, "Project name already exists")


def commit_project(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError:                       # 같은 이름을 동시에 만든 경우 — 유니크 인덱스가 막는다
        session.rollback()
        raise HTTPException(409, "Project name already exists")


SORT_KEYS = {
    "created": [TodoRow.id],
    "priority": [TodoRow.priority, TodoRow.id],
    "due": [TodoRow.due_date.asc().nulls_last(), TodoRow.priority, TodoRow.id],  # 마감일 없는 할 일은 뒤로
    "title": [func.lower(TodoRow.title).collate("C"), TodoRow.id],  # C: 로캘과 상관없이 글자 코드 순 (v5.0 과 같은 순서)
}


@app.get("/todos")                               # 목록 조회 — 쿼리가 없으면 v4 와 같이 전체를 id 순으로
def get_todos(
    session: SessionDep,
    q: Annotated[str | None, Query(description="제목이나 설명에 포함된 글자 (대소문자 무시)")] = None,
    project_id: Annotated[int | None, Query(ge=0, description="프로젝트 id. 0 은 수집함(프로젝트 없음)")] = None,
    priority: Annotated[int | None, Query(ge=1, le=4)] = None,
    status: Annotated[Literal["open", "done"] | None, Query(description="open: 미완료, done: 완료")] = None,
    sort: Annotated[Literal["created", "priority", "due", "title"], Query(description="created 는 id 순")] = "created",
) -> list[TodoItem]:
    stmt = select(TodoRow)
    keyword = (q or "").strip()
    if keyword:                                  # autoescape: 검색어의 % _ 를 글자 그대로 찾는다
        stmt = stmt.where(or_(TodoRow.title.icontains(keyword, autoescape=True),
                              TodoRow.description.icontains(keyword, autoescape=True)))
    if project_id is not None:                   # 쿼리의 0 → 저장된 NULL(수집함)
        stmt = stmt.where(TodoRow.project_id == project_id if project_id else TodoRow.project_id.is_(None))
    if priority is not None:
        stmt = stmt.where(TodoRow.priority == priority)
    if status:
        stmt = stmt.where(TodoRow.completed == (status == "done"))
    return [to_item(row) for row in session.scalars(stmt.order_by(*SORT_KEYS[sort]))]


@app.post("/todos", status_code=201)             # 추가 — id 는 DB 가 매긴다
def create_todo(payload: TodoIn, session: SessionDep) -> TodoItem:
    check_project(session, payload.project_id)
    row = TodoRow(**payload.model_dump())        # date 는 date 그대로, subtasks 는 dict 목록 → JSONB
    session.add(row)
    commit_todo(session)
    return to_item(row)


@app.put("/todos/{todo_id}", responses=NOT_FOUND)  # 수정 — 전체 교체 (생략한 필드는 기본값)
def update_todo(todo_id: int, payload: TodoIn, session: SessionDep) -> TodoItem:
    row = get_todo_row(session, todo_id, lock=True)  # FOR UPDATE: 같은 완료가 동시에 와도 회차를 두 번 만들지 않는다
    check_project(session, payload.project_id)
    was_done = row.completed
    data = payload.model_dump()
    for field, value in data.items():
        setattr(row, field, value)
    upcoming_due = next_due(payload.due_date, payload.repeat) if payload.repeat and payload.completed and not was_done else None
    if upcoming_due:                             # 반복 할 일을 완료 → 다음 회차를 새로 만든다
        session.add(TodoRow(**{
            **data, "completed": False, "due_date": upcoming_due,
            "subtasks": [{**s, "completed": False} for s in data["subtasks"]],
        }))
        row.repeat = None                        # 반복은 새 회차가 이어받는다 → 완료 해제·재완료해도 회차가 또 생기지 않음
    commit_todo(session)
    return to_item(row)


@app.delete("/todos/{todo_id}", status_code=204, responses=NOT_FOUND)  # 삭제
def delete_todo(todo_id: int, session: SessionDep) -> None:
    session.delete(get_todo_row(session, todo_id))
    session.commit()


@app.get("/projects")                            # 프로젝트 목록 (id 순)
def get_projects(session: SessionDep) -> list[ProjectItem]:
    return [to_project(row) for row in session.scalars(select(ProjectRow).order_by(ProjectRow.id))]


@app.post("/projects", status_code=201, responses=NAME_TAKEN)  # 프로젝트 추가
def create_project(payload: ProjectIn, session: SessionDep) -> ProjectItem:
    check_name_free(session, payload.name)
    row = ProjectRow(name=payload.name)
    session.add(row)
    commit_project(session)
    return to_project(row)


@app.put("/projects/{project_id}", responses={**PROJECT_NOT_FOUND, **NAME_TAKEN})  # 이름 변경
def update_project(project_id: int, payload: ProjectIn, session: SessionDep) -> ProjectItem:
    row = get_project_row(session, project_id)
    check_name_free(session, payload.name, except_id=project_id)
    row.name = payload.name
    commit_project(session)
    return to_project(row)


@app.delete("/projects/{project_id}", status_code=204, responses=PROJECT_NOT_FOUND)  # 삭제 — 안의 할 일도 함께 (FK CASCADE)
def delete_project(project_id: int, session: SessionDep) -> None:
    session.delete(get_project_row(session, project_id))
    session.commit()


@app.get("/", include_in_schema=False)           # 화면 서빙
def read_root() -> FileResponse:
    return FileResponse(INDEX_FILE, media_type="text/html")
