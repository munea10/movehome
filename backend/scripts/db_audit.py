"""DB 보안 상태 읽기 전용 점검(변경 없음). 접속 문자열·비밀번호·인증키는 출력하지 않는다.

사용(backend 폴더): .venv/Scripts/python.exe scripts/db_audit.py [--env .env|.env.demo|.env.ai-verify]
- 연결한 DB·계정 이름, 슈퍼유저·역할 생성·DB 생성 권한
- 마이그레이션 적용 상태(ok·outdated·missing·mismatch)
- movehome·movehome_test·movehome_demo의 PUBLIC 접속(CONNECT) 허용 여부
- pg_hba 인증 방식 요약(슈퍼유저 연결일 때만 보인다: trust 규칙 수), password_encryption
권한·비밀번호·인증 설정을 바꾸는 명령은 이 도구에 없다(docs/DB_SECURITY.md의 절차와 B 승인 필요).
"""
import argparse
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
DATABASES = ("movehome", "movehome_test", "movehome_demo")


def env_value(path: Path, key: str) -> str | None:
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip() == key:
            return v.strip() or None
    return None


def audit(conn) -> list[str]:
    from app.db.migrate import schema_status
    lines = []
    me = conn.execute("""SELECT current_database() AS db, current_user AS role, r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolbypassrls
                         FROM pg_roles r WHERE r.rolname = current_user""").fetchone()
    lines.append(f"연결: DB={me['db']}, 계정={me['role']}, 슈퍼유저={me['rolsuper']}, 역할 생성={me['rolcreaterole']}, "
                 f"DB 생성={me['rolcreatedb']}, RLS 우회={me['rolbypassrls']}")
    state = schema_status(conn)
    lines.append(f"마이그레이션: {state['status']} (적용 {state['applied']}, 최신 {state['expected']})")
    for name in DATABASES:
        row = conn.execute("""SELECT d.datname, pg_get_userbyid(d.datdba) AS owner, has_database_privilege('public', d.datname, 'CONNECT') AS public_connect
                              FROM pg_database d WHERE d.datname = %s""", (name,)).fetchone()
        lines.append(f"DB {name}: " + ("없음" if row is None else f"소유자={row['owner']}, PUBLIC 접속 허용={row['public_connect']}"))
    lines.append(f"password_encryption={conn.execute('SHOW password_encryption').fetchone()['password_encryption']}")
    if me["rolsuper"]:
        rules = conn.execute("SELECT type, auth_method, address FROM pg_hba_file_rules WHERE error IS NULL").fetchall()
        trust = [r for r in rules if r["auth_method"] == "trust"]
        local = [r for r in trust if r["type"] == "local" or (r["address"] or "") in ("127.0.0.1", "::1")]
        lines.append(f"pg_hba: 규칙 {len(rules)}개, trust {len(trust)}개(그중 로컬·루프백 {len(local)}개), "
                     f"인증 방식 {sorted({r['auth_method'] for r in rules})}")
    else:
        lines.append("pg_hba: 슈퍼유저가 아니어서 확인할 수 없음")
    return lines


def main() -> int:
    import psycopg
    from psycopg.rows import dict_row
    parser = argparse.ArgumentParser(prog="python scripts/db_audit.py")
    parser.add_argument("--env", default=".env", choices=[".env", ".env.demo", ".env.ai-verify"])
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    url = env_value(BACKEND / args.env, "DATABASE_URL")
    if not url:
        print(f"{args.env}에 DATABASE_URL이 없습니다.", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(url, row_factory=dict_row, connect_timeout=5, options="-c default_transaction_read_only=on") as conn:
            print("\n".join(audit(conn)))
    except psycopg.Error as exc:
        print(f"DB 오류({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
