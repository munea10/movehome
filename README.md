# 무브홈(MoveHome) — 부산 전입자 정착 안내

부산 공공데이터와 AI로 정착 절차 상담, 동네 추천·비교, 지원 혜택, 학교 정보, 안내문 사진 요약, 생활쓰레기 배출 안내를 제공하는 팀 프로젝트다. 답변에는 근거 자료와 출처를 표시하고, 근거가 부족하면 답하지 않는다.

- 구조: `frontend/`(React·TypeScript·Vite), `backend/`(FastAPI·PostgreSQL·ChromaDB), `docs/`(요구사항 요약·계약 초안·진행 기록)
- 실행 방법(Windows): [docs/RUNBOOK.md](docs/RUNBOOK.md) · 백엔드 상세: [backend/README.md](backend/README.md)
- 개인정보: 회원가입 없음, 대화·생활 조건은 서버 메모리에만(30분 미사용 시 삭제), 사진은 분석 직후 삭제, 번호 형식(주민등록번호·전화번호·계좌번호) 마스킹. 외부 AI 전송은 별도 승인 전까지 꺼져 있다.
- 상태: 내부 시연·제출용 v1.0 준비 중. 운영 공개 전 확인 사항은 [docs/DB_SECURITY.md](docs/DB_SECURITY.md)와 [docs/RAG_LICENSE_REVIEW.md](docs/RAG_LICENSE_REVIEW.md) 참고.

## 데이터 출처·이용 조건(NFR-010)

| ID | 데이터 | 제공 기관 | 이용 조건 |
|---|---|---|---|
| DATA-01 | [공공서비스(혜택) 정보](https://www.data.go.kr/data/15113968/openapi.do) | 행정안전부 | 이용허락범위 제한 없음 |
| DATA-02 | [아파트 전월세 실거래가](https://www.data.go.kr/data/15126474/openapi.do) | 국토교통부 | 이용허락범위 제한 없음(Open API 오류 문의 중, CSV는 내부 검증용) |
| DATA-03 | [부산 도시철도 역정보](https://www.data.go.kr/data/3077187/fileData.do) | 부산교통공사 | 이용허락범위 제한 없음 |
| DATA-04 | [전국생활쓰레기배출정보표준데이터](https://www.data.go.kr/data/15025450/standard.do) | 행정안전부(지자체 등록) | 이용허락범위 제한 없음 |
| DATA-05 | [학교기본정보(NEIS)](https://open.neis.go.kr/) · [초중등학교위치표준데이터](https://www.data.go.kr/data/15021148/standard.do) | 부산광역시교육청 · 한국교육시설안전원 | 출처 표시 |
| DATA-06 | 카카오맵·로컬 API | 카카오 | 카카오 운영정책 범위(지도 위 표시, 24시간 이하 메모리 캐시, DB화 금지) |
| DATA-07 | 부산 구·군 정착 안내 문서 | 부산 중구·서구·동래구 | 공공누리 표시 확인 문서만(현재 사람 확인 전이라 사용 안 함) |
| SUPP-01 | [찾기 쉬운 생활법령정보](https://www.easylaw.go.kr/) | 법제처 | 자유 이용, 출처 표시 |
| ADM-01·02 | 행정동 코드·SGIS 경계 | 행정안전부·국가데이터처 | 이용 조건 확인 필요 |

화면의 "데이터 출처" 메뉴에서 데이터명·기관·이용 조건·기준일을 볼 수 있다. 오픈소스 라이선스 목록은 [backend/README.md](backend/README.md#오픈소스-라이선스주요-의존성)에 있다.
