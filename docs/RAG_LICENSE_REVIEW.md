# 정착 상담 문서 이용 조건 검토(DATA-07·SUPP-01) — 사람 확인용

작성: 2026-11-29 Claude Code(개발 DB 읽기 전용 + `app/rights.py` 자동 판정). **아래 판정은 자동 판정이며 사람의 이용 승인 기록이 아니다.** 사람 확인 기록(`rights.LICENSE_REVIEWS`)은 현재 0건이다.

## 1. 지금 상태 한눈에

| 구분 | 건수 | 색인·검색·외부 AI 전송 | 할 일 |
|---|---|---|---|
| 자동 판정 사용 가능(SUPP-01 법제처) | 8 | 사용 | 출처 표시·외부 AI 전송 조건을 사람이 한 번 확인(권장) |
| 사람 확인 대기(DATA-07, 외부 스타일시트) | 28 | 제외 | 아래 체크리스트로 실제 화면 확인 |
| 보류(원본 재확인 필요) | 2 | 제외 | 보류 해제 여부 B 결정 |

- 평가 세트 `rag_30` 30문항 중 18문항의 정답 문서가 '사람 확인 대기'에 있다. 확인 전에는 AI-REQ-01(24/30)을 구조적으로 넘을 수 없다.
- 기존 활성 색인(231조각)은 미승인 문서 조각 159개를 포함하지만 검색 단계에서 코드가 뺀다. 새 색인 전환은 아래 3절 절차(B 승인)로만 한다.

## 2. 확인 방법(문서 1건당 약 1분)

1. 아래 체크리스트의 URL을 브라우저(Chrome·Edge)로 연다.
2. 페이지 아래쪽 공공누리 표시(유형 1~4)가 **실제로 보이는지**, 유형이 '저장된 이용 조건'과 같은지 본다.
3. 확인 결과·확인일·확인자를 칸에 적는다(예: `제1유형 확인`, `표시 없음`, `유형 다름(제4유형)`).
4. 확인한 문서만 개발자가 `backend/app/rights.py`의 `LICENSE_REVIEWS`에 기록한다(문서 ID·URL·본문 SHA-256(부록 표)·유형·근거·확인일·역할). 본문이 다시 수집돼 해시가 바뀌면 다시 확인해야 한다.
5. 자동으로 일괄 승인하지 않는다. 표시가 없거나 다르면 기록하지 않는다(계속 제외).

## 3. 승인 뒤 색인 전환 절차(B 승인 필요)

1. `python scripts/rag_candidate.py check` — 테스트 DB 임시 스키마·임시 로컬 폴더에 승인 문서만으로 후보 색인을 만들어 검색 평가(외부 호출 없음, 끝나면 정리).
2. 결과를 보고 B가 전환을 승인하면 `python -m app.cli index documents --confirm-switch` — 이용 가능 문서만 새 컬렉션으로 색인하고 활성화한다. 기존 컬렉션은 지우지 않는다(`--confirm-switch`가 없으면 아무것도 바꾸지 않고 멈춤).
3. 실제 AI 평가는 `python scripts/ai_verify.py eval rag`(Groq 승인·ZDR 확인 후).

## 4. 사람 확인 체크리스트(30건)

| # | 문서 ID | 제공기관 | 제목 | 저장된 이용 조건 | 판정 | 평가 문항 | URL | 확인 결과(사람) | 확인일 | 확인자 |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | d07-dongnae-000000102002004000 | 부산광역시 동래구 | 무인민원발급창구 | 공공누리 제2유형(출처표시+상업적 이용금지) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000102002004000 |  |  |  |
| 2 | d07-dongnae-000000102002005000 | 부산광역시 동래구 | 어디서나 민원안내 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 0 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000102002005000 |  |  |  |
| 3 | d07-dongnae-000000102005003000 | 부산광역시 동래구 | 월별지방세납기 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 0 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000102005003000 |  |  |  |
| 4 | d07-dongnae-000000102005004000 | 부산광역시 동래구 | 지방세납부방법 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000102005004000 |  |  |  |
| 5 | d07-dongnae-000000105004001001 | 부산광역시 동래구 | 공영주차장 | 공공누리 제2유형(출처표시+상업적 이용금지) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105004001001 |  |  |  |
| 6 | d07-dongnae-000000105004001002 | 부산광역시 동래구 | 주거지전용주차장 | 공공누리 제2유형(출처표시+상업적 이용금지) | 사람 확인 대기(외부 스타일시트) | 0 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105004001002 |  |  |  |
| 7 | d07-dongnae-000000105004004003 | 부산광역시 동래구 | 주차위반차의 견인·보관 및 반환 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105004004003 |  |  |  |
| 8 | d07-dongnae-000000105007002003 | 부산광역시 동래구 | 부동산중개보수기준 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105007002003 |  |  |  |
| 9 | d07-dongnae-000000105007003006 | 부산광역시 동래구 | 도로명주소 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 0 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105007003006 |  |  |  |
| 10 | d07-dongnae-000000105007003008 | 부산광역시 동래구 | 도로명상세주소 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105007003008 |  |  |  |
| 11 | d07-dongnae-000000105009001002 | 부산광역시 동래구 | 쓰레기 문전수거제 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001002 |  |  |  |
| 12 | d07-dongnae-000000105009001003 | 부산광역시 동래구 | 대형폐기물수거 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001003 |  |  |  |
| 13 | d07-dongnae-000000105009001004 | 부산광역시 동래구 | 재활용품 분리요령 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001004 |  |  |  |
| 14 | d07-dongnae-000000105009001006 | 부산광역시 동래구 | 쓰레기 종량제 규격봉투 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001006 |  |  |  |
| 15 | d07-dongnae-000000105009001007 | 부산광역시 동래구 | 쓰레기배출 요일제 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 2 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001007 |  |  |  |
| 16 | d07-dongnae-000000105009001008 | 부산광역시 동래구 | 음식물 쓰레기 분리배출 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001008 |  |  |  |
| 17 | d07-dongnae-000000105010002003 | 부산광역시 동래구 | 행정복지센터에서 하는 일 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105010002003 |  |  |  |
| 18 | d07-junggu-000000109001001000 | 부산광역시 중구 | 쓰레기처리안내 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000109001001000 |  |  |  |
| 19 | d07-junggu-000000110002005000 | 부산광역시 중구 | 주민세 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000110002005000 |  |  |  |
| 20 | d07-junggu-000000110002008000 | 부산광역시 중구 | 자동차세 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 0 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000110002008000 |  |  |  |
| 21 | d07-junggu-000000111001002000 | 부산광역시 중구 | 주거지전용주차장 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 0 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000111001002000 |  |  |  |
| 22 | d07-junggu-000000111005000000 | 부산광역시 중구 | 그린주차 사업 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000111005000000 |  |  |  |
| 23 | d07-junggu-000000112003002000 | 부산광역시 중구 | 주택임대차 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 0 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000112003002000 |  |  |  |
| 24 | d07-seogu-000000101001002000 | 부산광역시 서구 | 무인민원발급창구 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 0 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000101001002000 |  |  |  |
| 25 | d07-seogu-000000101001006000 | 부산광역시 서구 | 민원창구안내 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 1 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000101001006000 |  |  |  |
| 26 | d07-seogu-000000102003004000 | 부산광역시 서구 | 도로명주소 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 0 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000102003004000 |  |  |  |
| 27 | d07-seogu-000000102006001000 | 부산광역시 서구 | 공영주차장 안내 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 0 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000102006001000 |  |  |  |
| 28 | d07-seogu-000000102006012000 | 부산광역시 서구 | 불법주정차 주민신고제 | 공공누리 제1유형(출처표시) | 사람 확인 대기(외부 스타일시트) | 0 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000102006012000 |  |  |  |
| 29 | d07-junggu-000000101004001000 | 부산광역시 중구 | 여권민원안내 | 공공누리 제1유형(출처표시) | 보류(보관 원본 재확인 필요) | 1 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000101004001000 |  |  |  |
| 30 | d07-seogu-000000102004002006 | 부산광역시 서구 | 청소/재활용 | 공공누리 제1유형(출처표시) | 보류(보관 원본 재확인 필요) | 1 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000102004002006 |  |  |  |

## 5. 자동 판정 사용 가능 문서(8건, 사람 확인 권장)

| 문서 ID | 제공기관 | 제목 | 저장된 이용 조건 | 평가 문항 | URL | 확인 결과(사람) |
|---|---|---|---|---|---|---|
| s01-easylaw-629-2-2-5 | 법제처 찾기 쉬운 생활법령정보 | 주택 임대차 계약 신고제(전월세신고제) | 자유 이용(출처: 법제처) | 2 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=629&csmfldClsfSeq=3&itrfldNo=2&itritmNo=2&itrrlNo=5 |  |
| s01-easylaw-629-2-3-1 | 법제처 찾기 쉬운 생활법령정보 | 대항력 및 우선변제권 취득 | 자유 이용(출처: 법제처) | 3 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=629&csmfldClsfSeq=3&itrfldNo=2&itritmNo=3&itrrlNo=1 |  |
| s01-easylaw-629-3-2-1 | 법제처 찾기 쉬운 생활법령정보 | 전입신고 등 | 자유 이용(출처: 법제처) | 5 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=629&csmfldClsfSeq=3&itrfldNo=3&itritmNo=2&itrrlNo=1 |  |
| s01-easylaw-629-4-4-1 | 법제처 찾기 쉬운 생활법령정보 | 임대차계약의 갱신 | 자유 이용(출처: 법제처) | 2 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=629&csmfldClsfSeq=3&itrfldNo=4&itritmNo=4&itrrlNo=1 |  |
| s01-easylaw-666-2-2-2 | 법제처 찾기 쉬운 생활법령정보 | 부동산 거래 및 주택 임대차 계약 신고하기 | 자유 이용(출처: 법제처) | 2 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=666&csmfldClsfSeq=3&itrfldNo=2&itritmNo=2&itrrlNo=2 |  |
| s01-easylaw-666-3-3-1 | 법제처 찾기 쉬운 생활법령정보 | 전기, 가스 및 상하수도요금 정산하기 | 자유 이용(출처: 법제처) | 1 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=666&csmfldClsfSeq=3&itrfldNo=3&itritmNo=3&itrrlNo=1 |  |
| s01-easylaw-666-4-1-1 | 법제처 찾기 쉬운 생활법령정보 | 전입신고하기 | 자유 이용(출처: 법제처) | 6 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=666&csmfldClsfSeq=3&itrfldNo=4&itritmNo=1&itrrlNo=1 |  |
| s01-easylaw-666-4-2-1 | 법제처 찾기 쉬운 생활법령정보 | 아이 전학시키기 | 자유 이용(출처: 법제처) | 1 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=666&csmfldClsfSeq=3&itrfldNo=4&itritmNo=2&itrrlNo=1 |  |

## 부록. 전체 문서 상세(본문 SHA-256 포함, 2026-11-29 자동 정리 원본)


작성: 2026-11-29, Claude Code 자동 정리(개발 DB 읽기 전용 조회 + `app/rights.py` 판정). **자동 판정이며 사람의 이용 승인 기록이 아니다.**
- 판정 기준: `rights.usable()`. 공공누리 제1·2유형 자동 판정 문서 중 페이지가 외부 스타일시트를 연결해 이용허락 표시의 실제 노출을 정적 HTML로 확정할 수 없는 문서는 `사람 확인 대기`(LICENSE_PENDING), 보관 원본이 없던 2건은 `보류`(HELD).
- 외부 AI 전송 허용: 색인·검색·답변에 쓸 수 있는 문서만 외부 AI(분류·인용 단위 선택) 요청에 들어간다. 이용 조건상 허용 여부의 법적 판단은 B·팀 확인 사항이다.
- 사람 확인 방법: 해당 URL을 브라우저로 열어 공공누리 유형 표시가 실제로 보이는지 확인 → `rights.LICENSE_REVIEWS`에 문서 ID·URL·확인한 본문 SHA-256(아래 값)·유형·근거·확인일·역할을 기록한다. 본문이 다시 수집돼 해시가 바뀌면 다시 확인해야 한다.
- 평가 문항 수: `eval/rag_30.json`에서 이 문서를 정답 근거로 쓰는 문항 수(30문항 중 18문항이 DATA-07 문서가 정답).

| 문서 ID | 원천 | 제공기관 | 제목 | 기준일 | 이용 조건(저장값) | 본문 SHA-256 | 판정 | 색인·검색·외부 AI | 평가 문항 | 공식 URL |
|---|---|---|---|---|---|---|---|---|---|---|
| d07-dongnae-000000102002004000 | DATA-07 | 부산광역시 동래구 | 무인민원발급창구 | None | 공공누리 제2유형(출처표시+상업적 이용금지) | `d80e7093d841357200bf2b710bad0ffbeca857fdb16f505ab4dd018b451dd149` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000102002004000 |
| d07-dongnae-000000102002005000 | DATA-07 | 부산광역시 동래구 | 어디서나 민원안내 | None | 공공누리 제1유형(출처표시) | `970a2956b2e30bce7955ef0a4a1122dc62ff30ac49ac5a975c42a4738ac82ae3` | 사람 확인 대기(외부 스타일시트) | 제외 | 0 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000102002005000 |
| d07-dongnae-000000102005003000 | DATA-07 | 부산광역시 동래구 | 월별지방세납기 | None | 공공누리 제1유형(출처표시) | `71e051ad42c3fde284cd9983df550564d82b0d4bca8288277cfc848c3c2bc1c8` | 사람 확인 대기(외부 스타일시트) | 제외 | 0 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000102005003000 |
| d07-dongnae-000000102005004000 | DATA-07 | 부산광역시 동래구 | 지방세납부방법 | None | 공공누리 제1유형(출처표시) | `d306768aa3108143d7da6f720dbe12065bdb6ba35312447694e7f14dea7178ac` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000102005004000 |
| d07-dongnae-000000105004001001 | DATA-07 | 부산광역시 동래구 | 공영주차장 | None | 공공누리 제2유형(출처표시+상업적 이용금지) | `02e8bf633310a5d51875aea4d6d1ab064a77bb9b9f6e4fadf53b92311c6ce28a` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105004001001 |
| d07-dongnae-000000105004001002 | DATA-07 | 부산광역시 동래구 | 주거지전용주차장 | None | 공공누리 제2유형(출처표시+상업적 이용금지) | `4c499ed08b0070e3ead5666b1b7a7d2e98d6dd84a2cbd2ac803dd10af3228124` | 사람 확인 대기(외부 스타일시트) | 제외 | 0 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105004001002 |
| d07-dongnae-000000105004004003 | DATA-07 | 부산광역시 동래구 | 주차위반차의 견인·보관 및 반환 | None | 공공누리 제1유형(출처표시) | `4122c684efdf788b82b76ac3646556419ecef21a5f4fbe5275675156b1680f10` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105004004003 |
| d07-dongnae-000000105007002003 | DATA-07 | 부산광역시 동래구 | 부동산중개보수기준 | None | 공공누리 제1유형(출처표시) | `75599df88c64c518aa94600ff284f6c5884e55be3379b15ea57caf517ca957f5` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105007002003 |
| d07-dongnae-000000105007003006 | DATA-07 | 부산광역시 동래구 | 도로명주소 | None | 공공누리 제1유형(출처표시) | `43b846819ba8eced272863c6d355c0b77645c3e4951cd04f47e9e1dd984e9c7d` | 사람 확인 대기(외부 스타일시트) | 제외 | 0 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105007003006 |
| d07-dongnae-000000105007003008 | DATA-07 | 부산광역시 동래구 | 도로명상세주소 | None | 공공누리 제1유형(출처표시) | `e55d3f1a555dbe031f5e918c77acc16601f52deb6ef438ba538c9bde2f9977f3` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105007003008 |
| d07-dongnae-000000105009001002 | DATA-07 | 부산광역시 동래구 | 쓰레기 문전수거제 | None | 공공누리 제1유형(출처표시) | `6052adc00e560f470462136c9b807d8717a7e97f52e870e8ebb77ac1aa35b1d5` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001002 |
| d07-dongnae-000000105009001003 | DATA-07 | 부산광역시 동래구 | 대형폐기물수거 | None | 공공누리 제1유형(출처표시) | `7f56181097f9ee3d059684e5248ce7c1fef410f42d6ac210353bf190755d0e36` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001003 |
| d07-dongnae-000000105009001004 | DATA-07 | 부산광역시 동래구 | 재활용품 분리요령 | None | 공공누리 제1유형(출처표시) | `79c471c7a282cb6d3df83cef5186294e40ea8f14813b120bf8595815ee1957d8` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001004 |
| d07-dongnae-000000105009001006 | DATA-07 | 부산광역시 동래구 | 쓰레기 종량제 규격봉투 | None | 공공누리 제1유형(출처표시) | `03e33ea08101de85b07c5331a143ed0e5ca96ef6585f1dcf495c48d4e77e0d28` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001006 |
| d07-dongnae-000000105009001007 | DATA-07 | 부산광역시 동래구 | 쓰레기배출 요일제 | None | 공공누리 제1유형(출처표시) | `15f875a9e49209a09964f84fca1423048e38710ceb93a67dccd1487aac0e365f` | 사람 확인 대기(외부 스타일시트) | 제외 | 2 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001007 |
| d07-dongnae-000000105009001008 | DATA-07 | 부산광역시 동래구 | 음식물 쓰레기 분리배출 | None | 공공누리 제1유형(출처표시) | `9355d3d64ff3a3c50114862ea8432a3b375063a7223e239876c06fbcb97a22d3` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105009001008 |
| d07-dongnae-000000105010002003 | DATA-07 | 부산광역시 동래구 | 행정복지센터에서 하는 일 | None | 공공누리 제1유형(출처표시) | `21789dae4f99311d18dcaf6ef0aece6cffbcc5da746580b28a1a12354c317fb2` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.dongnae.go.kr/index.dongnae?menuCd=DOM_000000105010002003 |
| d07-junggu-000000109001001000 | DATA-07 | 부산광역시 중구 | 쓰레기처리안내 | 2024-03-20 | 공공누리 제1유형(출처표시) | `b2eb65890aed788a39575f71b4c02215b08ad776d45f016460611a29a740d4e3` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000109001001000 |
| d07-junggu-000000110002005000 | DATA-07 | 부산광역시 중구 | 주민세 | 2026-11-13 | 공공누리 제1유형(출처표시) | `bcd2469e29a0134de39c0476fb18917462f649f4b2a006be6f132d8d1a3f3f21` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000110002005000 |
| d07-junggu-000000110002008000 | DATA-07 | 부산광역시 중구 | 자동차세 | 2024-09-20 | 공공누리 제1유형(출처표시) | `da8a7c97263ad1cbc276ee0790a98416337e661a35adc12ee57ba167a4fdd20a` | 사람 확인 대기(외부 스타일시트) | 제외 | 0 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000110002008000 |
| d07-junggu-000000111001002000 | DATA-07 | 부산광역시 중구 | 주거지전용주차장 | 2026-11-25 | 공공누리 제1유형(출처표시) | `2c41d59c0ccc68de2a3e8bd459719dd150b5fa69a16f3cab5a757cae7cd1b726` | 사람 확인 대기(외부 스타일시트) | 제외 | 0 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000111001002000 |
| d07-junggu-000000111005000000 | DATA-07 | 부산광역시 중구 | 그린주차 사업 | 2026-01-08 | 공공누리 제1유형(출처표시) | `5b7846869a0f4de1855b689acc754ed5697680648e8494442d99a42f2a9005fe` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000111005000000 |
| d07-junggu-000000112003002000 | DATA-07 | 부산광역시 중구 | 주택임대차 | 2024-08-21 | 공공누리 제1유형(출처표시) | `94b643fcd6b5495830671fedf65d174a1992033de5c866af130c709ccc2923a2` | 사람 확인 대기(외부 스타일시트) | 제외 | 0 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000112003002000 |
| d07-seogu-000000101001002000 | DATA-07 | 부산광역시 서구 | 무인민원발급창구 | 2026-04-07 | 공공누리 제1유형(출처표시) | `3010d3e1f25f4cdc19207dcefa7465dab4f8af05fe180ff619acb3a1ff9287cd` | 사람 확인 대기(외부 스타일시트) | 제외 | 0 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000101001002000 |
| d07-seogu-000000101001006000 | DATA-07 | 부산광역시 서구 | 민원창구안내 | 2026-01-12 | 공공누리 제1유형(출처표시) | `71e3dc7314bb949e632f923e17e973f4c1bf0911cdefdba45f8e1ea7cd0c7e19` | 사람 확인 대기(외부 스타일시트) | 제외 | 1 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000101001006000 |
| d07-seogu-000000102003004000 | DATA-07 | 부산광역시 서구 | 도로명주소 | 2025-11-04 | 공공누리 제1유형(출처표시) | `09d204b28120d1fdf91f3304eca405c3575c6e47264a02620cfa94421f12e85d` | 사람 확인 대기(외부 스타일시트) | 제외 | 0 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000102003004000 |
| d07-seogu-000000102006001000 | DATA-07 | 부산광역시 서구 | 공영주차장 안내 | 2026-03-11 | 공공누리 제1유형(출처표시) | `3bccd077ced603f43aa93f305c2e552ab0f0c1c3331ba505b44f48f2bc9f7b10` | 사람 확인 대기(외부 스타일시트) | 제외 | 0 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000102006001000 |
| d07-seogu-000000102006012000 | DATA-07 | 부산광역시 서구 | 불법주정차 주민신고제 | 2023-11-20 | 공공누리 제1유형(출처표시) | `123233e691f513c5653fb12dd08f41471cc4b68fcd404a012c0c04061def2c1b` | 사람 확인 대기(외부 스타일시트) | 제외 | 0 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000102006012000 |
| d07-junggu-000000101004001000 | DATA-07 | 부산광역시 중구 | 여권민원안내 | 2025-05-16 | 공공누리 제1유형(출처표시) | `ca9ca46811d91eb3d50ba2bde2263a50a7ebc0e3cdd75bf331d6bcfe34ac5198` | 보류(보관 원본 재확인 필요) | 제외 | 1 | https://www.bsjunggu.go.kr/index.junggu?menuCd=DOM_000000101004001000 |
| d07-seogu-000000102004002006 | DATA-07 | 부산광역시 서구 | 청소/재활용 | 2026-08-25 | 공공누리 제1유형(출처표시) | `5078a8aa0a282e6efbe30bfabdd7d1a1c8ab427a5ae377b914360ecf3f57666a` | 보류(보관 원본 재확인 필요) | 제외 | 1 | https://www.bsseogu.go.kr/index.bsseogu?menuCd=DOM_000000102004002006 |
| s01-easylaw-629-2-2-5 | SUPP-01 | 법제처 찾기 쉬운 생활법령정보 | 주택 임대차 계약 신고제(전월세신고제) | 2026-10-30 | 자유 이용(출처: 법제처) | `77189fdf8e388fc2bb454e2e27e810cf1865ad28be8888092eb376279f3edd05` | 자동 판정 사용 가능 | 사용 | 2 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=629&csmfldClsfSeq=3&itrfldNo=2&itritmNo=2&itrrlNo=5 |
| s01-easylaw-629-2-3-1 | SUPP-01 | 법제처 찾기 쉬운 생활법령정보 | 대항력 및 우선변제권 취득 | 2026-10-30 | 자유 이용(출처: 법제처) | `0c560555a56cedfb24210ba22b6a73ccb949df9b402f73fc3c3ffd13ca519a87` | 자동 판정 사용 가능 | 사용 | 3 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=629&csmfldClsfSeq=3&itrfldNo=2&itritmNo=3&itrrlNo=1 |
| s01-easylaw-629-3-2-1 | SUPP-01 | 법제처 찾기 쉬운 생활법령정보 | 전입신고 등 | 2026-10-30 | 자유 이용(출처: 법제처) | `b4d557fd48619585a4582c2eb4a0e1e80a531db79dd9edee24deaed4f979c8a1` | 자동 판정 사용 가능 | 사용 | 5 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=629&csmfldClsfSeq=3&itrfldNo=3&itritmNo=2&itrrlNo=1 |
| s01-easylaw-629-4-4-1 | SUPP-01 | 법제처 찾기 쉬운 생활법령정보 | 임대차계약의 갱신 | 2026-10-30 | 자유 이용(출처: 법제처) | `022ea21a09c0903c5dbede481d52c464bb7d07c4603fdbd6bd01697205858185` | 자동 판정 사용 가능 | 사용 | 2 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=629&csmfldClsfSeq=3&itrfldNo=4&itritmNo=4&itrrlNo=1 |
| s01-easylaw-666-2-2-2 | SUPP-01 | 법제처 찾기 쉬운 생활법령정보 | 부동산 거래 및 주택 임대차 계약 신고하기 | 2026-10-15 | 자유 이용(출처: 법제처) | `e5ededc6e8cecb3786120b4a03e7c970b6a7c166681ffed5b97491e9023ad1d2` | 자동 판정 사용 가능 | 사용 | 2 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=666&csmfldClsfSeq=3&itrfldNo=2&itritmNo=2&itrrlNo=2 |
| s01-easylaw-666-3-3-1 | SUPP-01 | 법제처 찾기 쉬운 생활법령정보 | 전기, 가스 및 상하수도요금 정산하기 | 2026-10-15 | 자유 이용(출처: 법제처) | `b64f1424c5289ada6365c7d0ceefde0c11ab495a4ed96901b13ab86b71e81679` | 자동 판정 사용 가능 | 사용 | 1 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=666&csmfldClsfSeq=3&itrfldNo=3&itritmNo=3&itrrlNo=1 |
| s01-easylaw-666-4-1-1 | SUPP-01 | 법제처 찾기 쉬운 생활법령정보 | 전입신고하기 | 2026-10-15 | 자유 이용(출처: 법제처) | `d70d63904c5f9865fbff9f73522e1e974613867c1836a3aa0c44c3523c887b6d` | 자동 판정 사용 가능 | 사용 | 6 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=666&csmfldClsfSeq=3&itrfldNo=4&itritmNo=1&itrrlNo=1 |
| s01-easylaw-666-4-2-1 | SUPP-01 | 법제처 찾기 쉬운 생활법령정보 | 아이 전학시키기 | 2026-10-15 | 자유 이용(출처: 법제처) | `7e4db066444db56cda98b347b5d96fe80510767ef4f711b2037f491797fc876a` | 자동 판정 사용 가능 | 사용 | 1 | https://www.easylaw.go.kr/CSP/csp1/lifeLawDetail/getLifeLawDetail.do?csmfldSeq=666&csmfldClsfSeq=3&itrfldNo=4&itritmNo=2&itrrlNo=1 |

## B·팀 확인이 필요한 사항
1. 사람 확인 대기 28건(동래구 17·중구 6·서구 5): 실제 화면에서 공공누리 유형 표시 확인 후 확인 기록 작성 여부. 확인 전에는 새 색인·검색·답변·외부 AI 전송에서 제외된다.
2. 보류 2건(중구 여권·서구 생활쓰레기): 이전 기록과 달리 보관 원본 HTML과 본문 해시가 일치함을 확인한 바 있다. 보류 해제 여부(B 결정).
3. SUPP-01 8건(법제처 찾기쉬운 생활법령정보, 저장값 '자유 이용(출처: 법제처)'): 자동 판정으로 사용 중. 출처 표시 조건과 외부 AI 전송 허용을 사람이 한 번 확인하는 것을 권한다(현재 확인 기록 없음).
4. 제2유형 3건(상업적 이용금지): 서비스 성격(비상업·교육용 과제)과의 부합 여부.
5. 기존 활성 색인(`movehome_settlement_e5small_v1_20261126033713_7c3ebec2`, 231조각)은 위 미승인 30건의 조각 159개를 포함한다(검색 시 코드에서 제외). 승인 범위가 정해지면 새 색인으로 전환할지 결정.
