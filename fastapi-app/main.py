import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from sqlalchemy import Boolean, CheckConstraint, Date, SmallInteger, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

BASE_DIR = Path(__file__).resolve().parent       # main.py 가 있는 폴더
INDEX_FILE = BASE_DIR / "templates" / "index.html"


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:                                  # 비밀번호가 들어가므로 코드에 기본값을 두지 않는다
        raise RuntimeError("DATABASE_URL 환경 변수가 필요합니다 (예: postgresql+psycopg://todo:<비밀번호>@localhost:5432/todo)")
    return url


engine = create_engine(database_url(), pool_pre_ping=True)  # pre_ping: DB 재시작 뒤 끊긴 연결을 버리고 다시 연결


class Base(DeclarativeBase):
    pass


class TodoRow(Base):                             # todos 테이블
    __tablename__ = "todos"
    __table_args__ = (CheckConstraint("priority BETWEEN 1 AND 4", name="priority_range"),)

    id: Mapped[int] = mapped_column(primary_key=True)  # PostgreSQL SERIAL → 지운 id 를 다시 쓰지 않는다
    title: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="")
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[int] = mapped_column(SmallInteger, default=4)
    due_date: Mapped[date | None] = mapped_column(Date)


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(engine)             # 테이블이 없을 때만 만든다 (있으면 그대로)
    yield


def get_session():                               # 요청마다 세션 하나, 끝나면 연결을 풀에 돌려준다
    with Session(engine, expire_on_commit=False) as session:  # commit 뒤 응답을 만들 때 다시 SELECT 하지 않게
        yield session


SessionDep = Annotated[Session, Depends(get_session)]

app = FastAPI(title="To-Do List API", version="5.0.0", lifespan=lifespan)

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


class TodoIn(BaseModel):                         # 클라이언트가 보내는 데이터 (id 없음)
    # strict: "2"→2, "yes"→True 같은 자동 변환을 하지 않는다 / 앞뒤 공백을 지운 뒤 길이를 검사한다
    model_config = ConfigDict(strict=True, str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=100)
    description: str = ""
    completed: bool = False
    priority: int = Field(default=4, ge=1, le=4)  # 1 이 가장 높다
    due_date: IsoDate | None = None              # 마감일 (날짜만, "YYYY-MM-DD") — 기한 지남 판단은 화면이 한다


class TodoItem(TodoIn):                          # 서버가 돌려주는 데이터 (id 있음)
    id: int


def to_item(row: TodoRow) -> TodoItem:
    return TodoItem(id=row.id, title=row.title, description=row.description,
                    completed=row.completed, priority=row.priority, due_date=row.due_date)


NOT_FOUND = {404: {"description": "To-Do item not found"}}  # get_row 가 던지는 404


def get_row(session: Session, todo_id: int) -> TodoRow:
    row = session.get(TodoRow, todo_id)
    if row is None:
        raise HTTPException(404, "To-Do item not found")
    return row


@app.get("/todos")                               # 목록 조회 — id 순서 (추가한 순서)
def get_todos(session: SessionDep) -> list[TodoItem]:
    return [to_item(row) for row in session.scalars(select(TodoRow).order_by(TodoRow.id))]


@app.post("/todos", status_code=201)             # 추가 — id 는 DB 가 매긴다 (동시 요청에도 겹치지 않음)
def create_todo(payload: TodoIn, session: SessionDep) -> TodoItem:
    row = TodoRow(**payload.model_dump())
    session.add(row)
    session.commit()
    return to_item(row)


@app.put("/todos/{todo_id}", responses=NOT_FOUND)  # 수정 — 전체 교체 (생략한 필드는 기본값)
def update_todo(todo_id: int, payload: TodoIn, session: SessionDep) -> TodoItem:
    row = get_row(session, todo_id)
    for field, value in payload.model_dump().items():
        setattr(row, field, value)
    session.commit()
    return to_item(row)


@app.delete("/todos/{todo_id}", status_code=204, responses=NOT_FOUND)  # 삭제
def delete_todo(todo_id: int, session: SessionDep) -> None:
    session.delete(get_row(session, todo_id))
    session.commit()


@app.get("/", include_in_schema=False)           # 화면 서빙
def read_root() -> FileResponse:
    return FileResponse(INDEX_FILE, media_type="text/html")
