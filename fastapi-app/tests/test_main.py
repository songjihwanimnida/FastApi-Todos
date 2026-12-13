from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.orm import Session

import main
from main import app, Base, TodoIn, TodoItem, TodoRow

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_and_teardown():
    # 테스트마다 테이블을 새로 만든다 → 데이터와 id 시퀀스가 1 부터 다시 시작 (테스트 간 격리)
    Base.metadata.drop_all(main.engine)
    Base.metadata.create_all(main.engine)


def seed(count):                                 # API 로 할 일을 count 개 추가 → id 1..count
    for i in range(1, count + 1):
        client.post("/todos", json={"title": f"할 일 {i}"})


def stored():                                    # DB 에 저장된 할 일 목록 (id 순)
    with Session(main.engine) as session:
        return [main.to_item(row) for row in session.scalars(select(TodoRow).order_by(TodoRow.id))]


# ---------- 데이터 모델링 ----------

def test_model_defaults():
    todo = TodoIn(title="Test")
    assert (todo.description, todo.completed, todo.priority, todo.due_date) == ("", False, 4, None)


def test_model_requires_id():
    with pytest.raises(ValidationError):         # TodoItem 은 id 필수
        TodoItem(title="Test")


# ---------- 상태관리 ----------

def test_saved_in_database():                    # 응답만이 아니라 실제로 DB 에 들어갔는지
    client.post("/todos", json={"title": "장보기", "priority": 1, "due_date": "2026-10-31"})
    with main.engine.connect() as conn:
        row = conn.execute(text("SELECT id, title, priority, due_date FROM todos")).one()
    assert tuple(row) == (1, "장보기", 1, date(2026, 10, 31))  # 한글 그대로, 날짜는 DATE 컬럼


def test_priority_checked_by_database():         # API 를 거치지 않고 넣어도 DB 가 1~4 밖을 막는다
    with Session(main.engine) as session, pytest.raises(Exception, match="priority_range"):
        session.add(TodoRow(title="Test", priority=5))
        session.commit()


def test_new_id_is_max_plus_one():
    seed(3)
    assert client.post("/todos", json={"title": "Test"}).json()["id"] == 4


def test_deleted_id_is_not_reused():             # 가장 큰 id 를 지워도 그 id 는 다시 쓰지 않음
    seed(2)
    client.delete("/todos/2")
    assert client.post("/todos", json={"title": "Test"}).json()["id"] == 3


def test_lifecycle():                            # 생성 → 수정 → 삭제 동안 DB 상태 확인
    todo_id = client.post("/todos", json={"title": "Test"}).json()["id"]
    client.put(f"/todos/{todo_id}", json={"title": "Test", "completed": True})
    assert stored()[0].completed is True
    client.delete(f"/todos/{todo_id}")
    assert stored() == []
    assert client.post("/todos", json={"title": "Next"}).json()["id"] == todo_id + 1


# ---------- CRUD ----------

def test_get_todos_empty():
    response = client.get("/todos")
    assert response.status_code == 200
    assert response.json() == []


def test_get_todos_with_items():
    seed(2)
    response = client.get("/todos")
    assert response.status_code == 200
    assert [t["id"] for t in response.json()] == [1, 2]


def test_create_todo():
    response = client.post("/todos", json={"title": "Test", "id": 999})  # 보낸 id 는 무시됨
    assert response.status_code == 201
    assert response.json() == {"id": 1, "title": "Test", "description": "", "completed": False, "priority": 4, "due_date": None}
    assert len(stored()) == 1


def test_due_date_roundtrip():                   # 저장 → 다시 읽기 경로를 지나야 load/save 문제가 드러난다
    response = client.post("/todos", json={"title": "과제", "due_date": "2026-10-31"})
    assert response.status_code == 201
    assert response.json()["due_date"] == "2026-10-31"
    assert client.get("/todos").json()[0]["due_date"] == "2026-10-31"
    assert stored()[0].due_date == date(2026, 10, 31)


def test_update_due_date():
    seed(1)
    assert client.put("/todos/1", json={"title": "과제", "due_date": "2026-10-31"}).json()["due_date"] == "2026-10-31"
    assert client.put("/todos/1", json={"title": "과제", "due_date": None}).json()["due_date"] is None
    client.put("/todos/1", json={"title": "과제", "due_date": "2026-10-31"})
    assert client.put("/todos/1", json={"title": "과제"}).json()["due_date"] is None  # PUT 은 전체 교체 → 생략하면 지워짐
    assert stored()[0].due_date is None


def test_create_todo_strips_whitespace():
    response = client.post("/todos", json={"title": "  장보기  ", "description": " 우유 \n"})
    assert (response.json()["title"], response.json()["description"]) == ("장보기", "우유")


def test_update_todo():
    client.post("/todos", json={"title": "Test", "priority": 1})
    response = client.put("/todos/1", json={"title": "Updated"})
    assert response.status_code == 200
    assert response.json()["title"] == "Updated"
    assert response.json()["priority"] == 4      # PUT 은 전체 교체 → 생략한 값은 기본값


def test_delete_todo():
    seed(2)
    response = client.delete("/todos/1")
    assert response.status_code == 204           # 응답 본문 없음
    assert [t.id for t in stored()] == [2]


def test_update_and_delete_not_found():
    assert client.put("/todos/1", json={"title": "Test"}).status_code == 404
    assert client.delete("/todos/1").status_code == 404


def test_concurrent_requests():                  # JMeter 에서 나온 문제(v4.1.0): 동시 요청 때 500, id 중복·누락
    threads, rounds = 8, 25
    quiet = TestClient(app, raise_server_exceptions=False)  # 500 을 예외 대신 상태 코드로 받는다

    def user(n):
        codes = []
        for i in range(rounds):
            codes.append(quiet.post("/todos", json={"title": f"동시 {n}-{i}"}).status_code)
            codes.append(quiet.get("/todos").status_code)
        return codes

    with ThreadPoolExecutor(threads) as pool:
        codes = [c for result in pool.map(user, range(threads)) for c in result]

    assert set(codes) == {200, 201}              # 500 없음
    ids = [t.id for t in stored()]
    assert sorted(ids) == list(range(1, threads * rounds + 1))  # 빠진 할 일·겹친 id 없음


def test_read_root():
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]


def test_api_version():
    assert client.get("/openapi.json").json()["info"]["version"] == "5.0.0"


def test_metrics_endpoint():                     # Prometheus 가 수집하는 /metrics 가 살아 있고 문서에는 숨겨져 있다
    client.get("/todos")
    response = client.get("/metrics")
    assert response.status_code == 200
    assert "http_requests_total" in response.text
    assert "/metrics" not in client.get("/openapi.json").json()["paths"]


# ---------- 유효성 검사 ----------

@pytest.mark.parametrize("payload", [
    {"title": "a"},                              # 최소 길이
    {"title": "a" * 100},                        # 최대 길이
    {"title": "Test", "priority": 1},
    {"title": "Test", "priority": 4},
    {"title": "Test", "due_date": "2000-01-01"},  # 지난 날짜 허용
    {"title": "Test", "due_date": "0001-01-01"},  # 연도 범위는 제한하지 않음
    {"title": "Test", "due_date": "9999-12-31"},
    {"title": "Test", "due_date": None},
])
def test_create_todo_boundary(payload):
    assert client.post("/todos", json=payload).status_code == 201


@pytest.mark.parametrize("payload", [
    {"description": "Test"},                     # title 누락
    {"title": ""},                               # 너무 짧음
    {"title": "   "},                            # 공백만 → 앞뒤 공백을 지우면 빈 문자열
    {"title": "a" * 101},                        # 너무 김
    {"title": 123},                              # 문자열 아님
    {"title": "Test", "priority": 0},            # 범위(1~4) 밖
    {"title": "Test", "priority": 5},
    {"title": "Test", "completed": "abc"},       # bool 아님
    {"title": "Test", "priority": True},         # 자동 타입 변환 안 함 (true→1)
    {"title": "Test", "priority": "2"},          # ("2"→2)
    {"title": "Test", "completed": "yes"},       # ("yes"→true)
    {"title": "Test", "due_date": "2026-02-30"},  # 없는 날짜
    {"title": "Test", "due_date": "2026-1-5"},    # YYYY-MM-DD 아님
    {"title": "Test", "due_date": "20261031"},
    {"title": "Test", "due_date": "2026-10-31T00:00:00"},  # 시간 포함
    {"title": "Test", "due_date": ""},            # 빈 문자열 (화면은 null 로 보낸다)
    {"title": "Test", "due_date": 1793404800},    # 타임스탬프
])
def test_create_todo_invalid(payload):
    assert client.post("/todos", json=payload).status_code == 422
    assert stored() == []                        # 잘못된 요청은 저장되지 않음


def test_invalid_path_id():
    assert client.delete("/todos/abc").status_code == 422

