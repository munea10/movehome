# MoveHome 실행 절차(Windows, 팀원 PC 기준) — 2026-11-29

모든 명령은 PowerShell 기준이다(Git Bash도 같은 경로를 쓰면 된다). 비밀번호·인증키는 화면·채팅·문서에 붙이지 않고 각 `.env*` 파일에만 직접 넣는다.

## 0. 준비물
- Docker Desktop, Python 3.12(3.11 이상), Node.js 22 이상, Git
- 저장소: `C:\movehome\movehome`(브랜치 `integration/movehome-full`)

## 1. DB·ChromaDB 시작
```powershell
cd C:\movehome\movehome
docker compose --env-file backend/.env up -d postgres chroma   # 기존 볼륨 보존. 'down -v'는 데이터 삭제라 쓰지 않는다
docker compose ps
```
`backend/.env`는 `backend/.env.example`을 복사해 `POSTGRES_PASSWORD`·`DATABASE_URL`을 넣는다(Git 제외).

## 2. 백엔드 설치·모델
```powershell
cd C:\movehome\movehome\backend
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m app.cli models download       # 임베딩(E5 small, 약 135MB, SHA-256 확인)
.venv\Scripts\python -m app.cli models download-ocr   # 로컬 OCR 한국어 인식 모델(약 13MB, SHA-256 확인)
```
OCR 확인: `.venv\Scripts\python eval\run_eval.py notice --local`(합성 안내문 15장, 외부 전송 없음).

## 3. 시연 DB(실제 공공데이터, 내부 시연 전용)
```powershell
.venv\Scripts\python scripts\demo.py setup     # 최소 권한 전용 계정·DB(movehome_demo). 이미 있으면 상태만 확인
.venv\Scripts\python scripts\demo.py migrate   # movehome_demo에만 0001~최신
.venv\Scripts\python scripts\demo.py load      # 원천 파일(다른 Worktree, 읽기 전용)·개발 DB 혜택(읽기 전용) 적재
.venv\Scripts\python scripts\demo.py check     # 건수·출처·수집 이력
.venv\Scripts\python scripts\db_audit.py --env .env.demo   # 계정·마이그레이션·접속 권한 읽기 전용 점검
```
시연 DB 기대값: 혜택 320, 역 140, 배출 규칙 128, 학교 664(좌표·기준점 603), 행정동 206(대표점 206), 관계 361, 전월세 CSV 56,737, 마이그레이션 0001~0016.

## 4. 시연 서버 실행(외부 API 없음)
```powershell
cd C:\movehome\movehome\backend
.venv\Scripts\python scripts\demo.py serve --local-ocr --rule-chat
```
- `--local-ocr`: 사진을 이 컴퓨터 안에서만 글자 인식(안내문 제목·기한·준비물). 외부 전송 없음.
- `--rule-chat`: AI 없이 상담 의도를 낱말 규칙으로 나눠 동네·혜택·학교 기능에 연결. 정착 상담(전입신고 등)은 "AI 상담을 지금 쓸 수 없어요"로 안내한다.
- 두 옵션 없이도 실행된다(그때는 상담·사진이 사용 불가 안내).

프론트(새 창):
```powershell
cd C:\movehome\movehome\frontend
npm ci
$env:VITE_USE_MOCK='false'; $env:VITE_API_BASE_URL='http://localhost:8000'; npm run dev -- --port 5173 --strictPort
# 지도 키는 frontend/.env.local의 VITE_KAKAO_MAP_JS_KEY(Git 제외)를 Vite가 자동으로 읽는다(없으면 지도 대신 목록만)
```
브라우저: **http://localhost:5173** (주소를 섞지 않는다)
- 화면·API 호스트 이름을 모두 `localhost`로 맞춘다. `localhost` 화면 + `127.0.0.1` API는 다른 사이트라 SameSite=Lax 세션 쿠키가 차단되어 조건 저장이 401로 반복 실패한다.
- 카카오 JavaScript 키에 등록된 웹 도메인은 `http://localhost:5173`뿐이다. `127.0.0.1:5173`·`localhost:5174`에서는 SDK가 `domain mismatched`로 거부되어 지도가 뜨지 않는다.
- `--strictPort`: 5173이 사용 중이면 5174로 넘어가지 않고 종료한다(5174는 CORS·카카오 도메인 모두 불일치). 이때는 5173을 쓰는 이전 Vite를 먼저 끈다.
- `VITE_USE_MOCK='false'`를 빼면 Mock 모드(MSW)로 뜬다.

## 5. 관리자(선택, 격리 환경 권장)
```powershell
.venv\Scripts\python -m app.cli create-admin --username <아이디>   # 비밀번호는 프롬프트로만 입력(기본 계정 없음)
```
`ADMIN_ENABLED=true`인 설정에서만 `/admin`이 열린다. 시연 설정(.env.demo)은 관리자를 끈다.

## 6. AI·외부 API 검증 환경(B 승인 후)
```powershell
.venv\Scripts\python scripts\ai_verify.py init    # backend\.env.ai-verify 템플릿(키 없음, 외부 모두 꺼짐)
# B가 .env.ai-verify에 DATABASE_URL(.env.demo와 같은 값)·GROQ_API_KEY를 직접 입력하고,
# Groq 콘솔 Data Controls에서 ZDR을 켠 뒤 AI_ZERO_RETENTION_CONFIRMED=true, APPROVE_GROQ_TEXT=yes
.venv\Scripts\python scripts\ai_verify.py check   # 가드 검사(값 비출력)
.venv\Scripts\python scripts\ai_verify.py serve   # 127.0.0.1:8010 (프론트는 VITE_API_BASE_URL='http://localhost:8010', 브라우저 http://localhost:5173)
.venv\Scripts\python scripts\ai_verify.py eval intent   # AI-REQ-05(40회 이상 호출)
.venv\Scripts\python scripts\ai_verify.py eval notice   # AI-REQ-04(APPROVE_GROQ_VISION·IMAGE_EXTERNAL_APPROVED 필요, 합성 이미지만)
.venv\Scripts\python scripts\ai_verify.py eval rag      # AI-REQ-01(승인 문서 색인 필요)
```
승인 전 점검: `eval intent --synthetic`(외부 호출 없음, 점수 의미 없음).

## 7. 시험
```powershell
cd C:\movehome\movehome\backend
.venv\Scripts\python -m pytest -q                       # 전체(테스트 DB 필요: TEST_DATABASE_URL·PGPASSFILE 규칙은 backend/README.md)
.venv\Scripts\python eval\run_eval.py masking           # AI-REQ-03 10건
cd ..\frontend; npm test; npm run lint; npm run build
```

## 8. 시연 시나리오(약 7분, 외부 API 없이)
1. 홈 → 상담: "해운대구 30세 1인 가구 출산 축하금 있어?" → 혜택(DB 원문·출처·확인 필요 문구)
2. 생활 조건: 직장 위치 "서면" 입력 → 자동완성 "서면역" 선택 → 월세 예산·선호 시설 저장
3. 동네 추천: 3곳(번호 마커·이유·직선거리 표시) → 2곳 선택 비교(전월세 평균·표본·역 거리)
4. 상담: "동네 추천해줘" → 안내 문구와 "동네 추천 바로가기" 버튼(누르면 동네 추천 화면). "전포제1동 살기 어때?" → "거기 월세는 어때?"(직전 대화 맥락, 행정동 정보)
5. 학교 정보: "서면역" → 반경 2km 초·중·고 목록·지도 마커, 배정은 교육지원청 확인 문구
6. 상담에 사진: 팀 제작 합성 가정통신문 → 제목·기한·준비물(로컬 글자 인식 표시), 전화번호 가림
7. 사진 + "소파 버리려면?" + 구·군 선택 → 대형폐기물은 분류 불가·구청 확인 안내
8. 데이터 출처 화면: 데이터명·기관·이용 조건·기준일
