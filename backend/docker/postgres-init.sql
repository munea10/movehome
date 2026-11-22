-- 컨테이너를 처음 만들 때 한 번만 실행된다(빈 볼륨일 때). pytest 전용 DB를 개발 DB와 분리한다.
CREATE DATABASE movehome_test OWNER movehome;
