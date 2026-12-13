# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

FastAPI To-Do 앱 (API 5.0.0). 할 일은 PostgreSQL 에 저장하고(SQLAlchemy + psycopg 3), 화면은 `templates/index.html` 한 파일(바닐라 JS)을 `/` 에서 서빙한다.

## 명령어 (모두 `fastapi-app/` 에서)

```powershell
# 설치 — Windows 는 PYTHONUTF8=1 필수 (requirements*.txt 의 한글 주석을 cp949 로 읽다가 실패함)
python -m venv .venv
$env:PYTHONUTF8 = "1"; .venv\Scripts\python.exe -m pip install -r requirements.txt
#   Git Bash: PYTHONUTF8=1 .venv/Scripts/python.exe -m pip install -r requirements.txt

# 테스트 — 실제 PostgreSQL 이 필요하다: 저장소 루트에서 docker compose up -d postgres 후 TEST_DATABASE_URL 지정 (DB 이름이 _test 로 끝나야 함)
$env:TEST_DATABASE_URL = "postgresql+psycopg://todo:<POSTGRES_PASSWORD>@localhost:5432/todo_test"
#   리눅스: set -a; . ../.env; set +a; export TEST_DATABASE_URL="postgresql+psycopg://todo:$POSTGRES_PASSWORD@localhost:5432/todo_test"
.venv\Scripts\python.exe -m pytest                                   # 전체
.venv\Scripts\python.exe -m pytest tests/test_main.py::test_lifecycle  # 하나만
.venv\Scripts\python.exe -m pytest --cov=. --cov-report=xml            # SonarQube 용 coverage.xml

# UI 테스트 (Playwright, 설치된 Chrome 사용) — 서버를 먼저 띄워야 하고 기본 pytest 에는 포함되지 않는다
$env:PYTHONUTF8 = "1"; .venv\Scripts\python.exe -m pip install -r requirements-ui.txt
.venv\Scripts\python.exe -m pytest ui_tests          # 기본 대상 http://localhost:8000 , 다른 서버는 $env:BASE_URL, 창 보기는 $env:HEADED = "1"

# 실행
.venv\Scripts\python.exe -m uvicorn main:app --reload    # http://localhost:8000 , 문서 /docs — DATABASE_URL 필요 (.../todo)
docker compose up -d --build fastapi-app                 # (저장소 루트) http://localhost:5005 , postgres 도 같이 뜬다 (.env 의 POSTGRES_PASSWORD 필요)
docker compose up -d sonarqube                           # (저장소 루트) http://localhost:9000
docker compose up -d prometheus grafana node-exporter cadvisor  # (저장소 루트) 모니터링: Grafana http://localhost:3000
docker compose up -d influxdb grafana                    # (저장소 루트) JMeter 결과 저장용 InfluxDB 1.x
$env:JMETER_LOOPS = "30"; docker compose run --rm jmeter # 부하 테스트 → InfluxDB. JMETER_THREADS / JMETER_LOOPS / JMETER_RAMP 생략 시 10명·1회·10초
#   리눅스 서버(~/FastApi_Todos-deploy, 도메인 계정): JMETER_LOOPS=30 docker compose run --rm --user "$(id -u):$(id -g)" jmeter
docker exec influxdb influx -database jmeter -execute "SELECT count(*) FROM jmeter"   # 저장 확인
```

## 컨벤션

- 코드 주석·커밋 메시지·문서는 한국어. 주석은 줄 끝에 짧게 "왜"를 적는 스타일.
- 새 기능은 코드 전에 `/intent` 스킬로 `intent/<slug>/intent.md` 를 쓴다. 커밋은 사용자 승인 후.
- 작업 브랜치에서 작업하고 `main` 으로 PR.
- SonarQube 토큰은 파일에 쓰지 않는다 (Jenkins Credentials 로만).
- Jenkins 는 서버에 systemd 서비스로 떠 있고 포트는 **8088** (http://163.239.77.86:8088). 포트 설정은 `/etc/systemd/system/jenkins.service.d/override.conf` 의 `JENKINS_PORT`(sudo 필요).

## 구조

- `main.py` 하나에 API 전부. API 모델은 `TodoIn`(입력, id 없음) → `TodoItem`(+id), DB 모델은 `TodoRow`(`todos` 테이블). `to_item()` 이 행을 응답으로 바꾼다.
- 엔드포인트는 `SessionDep`(요청마다 SQLAlchemy 세션)으로 읽고 쓴다. id 는 PostgreSQL SERIAL 이 매긴다(동시 요청에도 겹치지 않고, 지운 id 를 다시 쓰지 않음). 테이블은 앱 시작(lifespan) 때 `create_all` 로 없을 때만 만든다 — 마이그레이션 도구는 없다.
- `DATABASE_URL` 환경 변수 필수(코드에 기본값 없음). compose 에서는 `.env` 의 `POSTGRES_PASSWORD` 로 만든다.
- 할 일 필드: `title`, `description`, `completed`, `priority`(1~4), `due_date`(`"YYYY-MM-DD"` 또는 `null`). "기한 지남" 판단은 서버가 아니라 화면이 브라우저 로컬 날짜로 한다.
- `tests/test_main.py`: API 단위 테스트. `tests/conftest.py` 가 `TEST_DATABASE_URL` 을 `DATABASE_URL` 로 넣고(이름이 `_test` 로 끝나지 않으면 중단), autouse fixture 가 테스트마다 테이블을 지웠다 다시 만든다.
- `ui_tests/`: 실행 중인 서버를 대상으로 하는 Playwright 테스트. 제목이 `[UI테스트 …]` 인 항목만 만들고 지운다.
- 기능 문서는 `intent/<slug>/` 에 intent.md → spec.md → plan.md 순서로 쌓는다.
- `GET /metrics`: `prometheus-fastapi-instrumentator` 가 노출하는 Prometheus 메트릭 (Swagger 문서에는 숨김).
- `docker-compose.yml`(루트): 앱(5005→8000) + PostgreSQL 18(`todo-postgres`, `127.0.0.1:5432`, 볼륨 `postgres-data`, DB `todo`·`todo_test` — `todo_test` 는 `postgres/init/` 스크립트가 볼륨이 비었을 때 한 번 만든다) + SonarQube(설정은 `sonar-project.properties`) + 모니터링(Prometheus `127.0.0.1:7070`, Grafana 3000, node-exporter, cadvisor). 수집 대상은 `prometheus/prometheus.yml`.
- InfluxDB 1.x(포트 비공개, DB `jmeter`): JMeter 의 Backend Listener 가 테스트 도중 결과를 밀어 넣는다(Prometheus 와 반대로 push). Grafana 데이터 소스 `InfluxDB-JMeter` 는 `grafana/provisioning/datasources/` 파일로 자동 등록되고, 대시보드는 UI 에서 5496 을 import 한다.

## Claude가 자주 틀리는 것

- **시스템 `python` 으로 pytest 실행** → "No module named pytest". 항상 `.venv` 의 Python 을 쓴다.
- **pip 설치 실패를 패키지 문제로 착각** → 원인은 인코딩. `PYTHONUTF8=1` 을 붙인다. 주석을 지우거나 영어로 바꾸지 말 것.
- **pytest 의 `TEST_DATABASE_URL` 을 운영 DB(`todo`)로 지정** → 테스트가 테이블을 지운다. 항상 `todo_test`. conftest 의 `_test` 검사를 없애지 말 것.
- **`main` 을 import 한 뒤에 `DATABASE_URL` 을 바꿈** → 엔진은 import 때 만들어진다. 테스트 DB 는 conftest 에서 import 전에 정한다.
- **PUT 을 부분 수정으로 구현** → PUT 은 전체 교체다. 생략한 필드는 기본값으로 돌아가고, 테스트도 이걸 검사한다.
- **`strict=True` 를 풀거나 우회** → `"2"`, `true`, `"yes"` 같은 값을 422 로 거부하는 것이 의도된 동작이다.
- **`due_date` 를 그냥 `date` 로 선언** → FastAPI 는 요청 본문을 dict 로 검증해서, strict 모드에서는 올바른 `"2026-10-31"` 도 422 가 된다. `parse_iso_date` 검증기(`IsoDate`)가 필요하다. 저장도 `model_dump(mode="json")` 이어야 한다(아니면 `TypeError`).
- **화면에서 날짜를 `Date` 로 파싱하거나 `toISOString()` 사용** → UTC 기준이라 한국에서 오전 9시 전에는 하루가 어긋난다. `"YYYY-MM-DD"` 문자열로 비교한다(`todayLocal`, `isOverdue`).
- **편집 PUT 에서 `due_date` 를 빼먹음** → 전체 교체라 마감일이 지워지거나, 지운 마감일이 남는다. 지울 때도 `null` 을 보낸다.
- **`max(id)+1` 로 새 id 계산하거나 id 를 직접 넣어 INSERT** → 동시 요청 때 겹치고, 직접 넣은 id 는 시퀀스를 올리지 않아 다음 추가가 중복 키 500 이 된다. id 는 DB 에 맡긴다(테스트 데이터도 API 로 만든다).
- **`TodoRow` 에 컬럼을 추가하고 끝** → `create_all` 은 이미 있는 테이블을 바꾸지 않는다. 운영 DB 에는 `ALTER TABLE` 을 따로 해야 한다.
- **`httpx` 를 의존성에 추가** → 이 프로젝트는 `httpx2` 를 쓴다.
- **`main.py` 를 고치다 `Instrumentator().instrument(app)...` 줄을 지움** → `/metrics` 가 404 가 되어 Prometheus 수집과 Grafana 대시보드가 빈다. 충돌 해결·리팩터링 때 남아 있는지 확인한다.
- **서버에서 JMeter 가 `jmeter.log (Permission denied)`, `Cannot write to '/jmeter/report'`** → 이미지는 uid 1000 인데 서버 계정은 도메인 uid 라 `./jmeter` 에 못 쓴다. `--user "$(id -u):$(id -g)"` 로 돌린다. `chmod 777` / `chown 1000` 은 하지 않는다.
- **에러율 100% + `UnknownHostException: fastapi-app`** → 앱 컨테이너가 `loadtest-net` 에 없다(네트워크 설정 전에 만든 컨테이너). `docker network connect --alias fastapi-app <프로젝트>_loadtest-net FastApi-app2` 로 연결한다. (v5.0.0 부터 할 일은 DB 볼륨에 있어 앱 컨테이너를 다시 만들어도 남는다.)
- **Jenkins 를 8080 으로 접속** → 2026-12-13 에 8088 로 옮겼다. 서버의 `163.239.77.86:8080`·`8081` 은 쿠버네티스(kube-proxy)가 Snip 앱으로 가로채므로 Jenkins 포트로 쓰지 않는다. `localhost:8080` 과 외부 IP:8080 이 서로 다른 앱을 보여 주는 것도 이 때문이다.
- **`pytest` 만 돌리고 UI 까지 확인했다고 생각** → `testpaths = ["tests"]` 라 `ui_tests/` 는 따로 `pytest ui_tests` 로 돌려야 한다. `integration_tests/` 는 커밋 33dfed3 에서 삭제됐다.
