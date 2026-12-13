# Intent: 할 일을 PostgreSQL 에 저장하기
Author: songjihwan. Date: 2026-12-13. Status: draft.

## Problem
할 일을 앱 컨테이너 안의 `todo.json` 파일 하나에 저장하고 있다.
- 앱 컨테이너를 다시 만들면(새 버전 배포) 할 일이 이미지에 들어 있던 내용으로 돌아간다. 배포할 때마다 `docker cp` 로 백업하고 되돌려야 한다.
- 요청마다 파일 전체를 읽고 다시 쓰고, 쓰기는 한 번에 하나씩만 처리한다. 할 일이 많아지면 느려지고, uvicorn 프로세스를 늘릴 수 없다.
- 수동 테스트만 해도 git 이 추적하는 `todo.json` 이 바뀐다.

## Proposed outcome
- 할 일이 PostgreSQL 에 저장된다. 앱 컨테이너를 다시 만들어도 할 일이 그대로 남는다.
- `docker compose up` 으로 앱과 PostgreSQL 이 같이 뜨고, 앱은 DB 가 준비된 뒤에 시작한다.
- 동시에 추가·수정·삭제·조회해도 500 이 나지 않고, id 가 겹치거나 지운 id 를 다시 쓰지 않는다.
- pytest 는 실제 PostgreSQL(운영 DB 와 분리된 테스트용 DB)로 돈다.
- 서버의 `FastApi-app2` 를 새 버전으로 바꿔 배포하고, v5.1.0 으로 릴리즈한다 (v5.0.0 은 프로젝트·하위 할 일·반복 기능이 먼저 사용).

## Out of scope
- 기존 `todo.json` 데이터 옮기기 (빈 DB 로 새로 시작한다)
- 화면(`index.html`)과 API 모양 변경
- uvicorn `--workers` 늘리기, 사용자·로그인 기능
- DB 백업·복구 자동화

## Affected users and systems
- 사용자: 화면과 API 는 같고, 배포 뒤 기존 할 일은 보이지 않는다.
- `fastapi-app/main.py`, `requirements.txt`, `tests/test_main.py`, 루트 `docker-compose.yml`, `.env`
- 서버: `FastApi-app2` 컨테이너, 새 PostgreSQL 컨테이너와 데이터 볼륨, Jenkins 의 테스트 단계(PostgreSQL 이 필요해짐)
- `RELEASE_NOTES.md`, `CLAUDE.md`, 태그 `version5.1`

## Constraints
- API 요청·응답 모양, 상태 코드, 검증 규칙(`strict`, PUT 전체 교체)은 그대로 둔다.
- DB 비밀번호는 git 에 올리지 않는다(`.env` 로만).
- 테스트가 운영 DB 의 데이터를 지우면 안 된다.
- PostgreSQL 포트는 외부에 공개하지 않는다.
- `/metrics`(Prometheus 계측)와 액세스 로그 형식을 유지한다.

## Open questions
- Jenkins 잡이 테스트용 PostgreSQL 에 어떻게 접속할지 (Jenkins 설정은 이 계정으로 볼 수 없다)
