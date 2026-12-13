-- 볼륨이 비어 있을 때(처음 시작할 때) 한 번만 실행된다
-- pytest 전용 DB: 테스트가 테이블을 지웠다 만들므로 운영 DB(todo)와 분리한다
CREATE DATABASE todo_test;
