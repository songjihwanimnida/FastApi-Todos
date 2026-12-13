import os

import pytest
from sqlalchemy.engine import make_url

# main 을 import 하기 전에 테스트용 DB 로 바꿔 둔다 (main 이 import 할 때 엔진을 만든다)
_url = os.environ.get("TEST_DATABASE_URL")
if not _url:
    pytest.exit("TEST_DATABASE_URL 환경 변수가 필요합니다 (예: postgresql+psycopg://todo:<비밀번호>@localhost:5432/todo_test)", returncode=4)
if not make_url(_url).database.endswith("_test"):  # 테스트마다 테이블을 지우므로 운영 DB 를 가리키면 안 된다
    pytest.exit(f"TEST_DATABASE_URL 의 DB 이름은 _test 로 끝나야 합니다: {make_url(_url).database}", returncode=4)
os.environ["DATABASE_URL"] = _url
