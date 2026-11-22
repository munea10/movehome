"""운영 보조 명령. 비밀번호는 인자·환경변수가 아니라 터미널 입력(getpass)으로만 받는다.

python -m app.cli create-admin --username <아이디>
"""
import argparse
import getpass
import re
import sys

import psycopg
from psycopg.rows import dict_row

from app.config import get_settings
from app.repositories import AdminAccountRepository
from app.security import MIN_PASSWORD_LENGTH, hash_password

_USERNAME = re.compile(r"^[a-z0-9_.-]{3,50}$")


def create_admin(username: str) -> int:
    if not _USERNAME.match(username):
        print("아이디는 영문 소문자·숫자·_.- 3~50자여야 합니다.", file=sys.stderr)
        return 2
    password = getpass.getpass(f"비밀번호({MIN_PASSWORD_LENGTH}자 이상): ")
    if password != getpass.getpass("비밀번호 확인: "):
        print("비밀번호가 일치하지 않습니다.", file=sys.stderr)
        return 2
    try:
        password_hash = hash_password(password)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    settings = get_settings()
    if settings.database_url is None:
        print("DATABASE_URL이 설정되지 않았습니다.", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(settings.database_url.get_secret_value(), row_factory=dict_row) as conn:
            AdminAccountRepository(conn).create(username, password_hash)
    except psycopg.errors.UniqueViolation:
        print("이미 있는 아이디입니다.", file=sys.stderr)
        return 1
    except psycopg.OperationalError:
        print("PostgreSQL에 연결하지 못했습니다.", file=sys.stderr)
        return 1
    print("관리자 계정을 만들었습니다(비밀번호는 해시로만 저장).")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    admin = sub.add_parser("create-admin", help="관리자 계정 생성")
    admin.add_argument("--username", required=True)
    args = parser.parse_args(argv)
    if args.command == "create-admin":
        return create_admin(args.username)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
