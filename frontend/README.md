# 무브홈 – 부산 정착 길잡이 (프론트엔드)

React + TypeScript + Vite + Tailwind CSS v4 · React Router · TanStack Query · lucide-react

## 실행
```bash
npm install
npm run dev        # http://localhost:5173
npm run build      # 타입 검사 + 프로덕션 빌드
npm run preview    # 빌드 결과 확인
```

## 환경 변수 (.env.local)
| 변수 | 기본값 | 설명 |
|---|---|---|
| `VITE_USE_MOCK` | (미설정 = Mock) | `false`면 실제 API 호출 |
| `VITE_API_BASE_URL` | `''` | FastAPI 주소 (예: http://localhost:8000) |

## 구조
```
src/
  app/        routes.ts(UI-01~09 경로·요구사항 ID), router.tsx
  api/        types.ts(응답 타입), client.ts(공통 요청), home.ts(서비스 + 훅)
  mocks/      개발용 예시 데이터 (실제 공공데이터 아님)
  components/ layout(헤더·푸터), ui(Button·MockBadge), home(홈 섹션)
  pages/      home, placeholder(UI-01~09 기본 틀), not-found
```
- 화면은 `api/*` 서비스 함수만 사용합니다. Mock ↔ 실제 API 교체는 서비스 파일에서만 일어납니다.
- 디자인 토큰은 `src/index.css`의 `@theme`에 있습니다. 파스텔 색 위 텍스트는 흰색 대신 `ink`를 씁니다.
- 관리자 화면(`/admin`)은 메뉴에 노출하지 않습니다.
- `VITE_USE_MOCK=false`면 실제 백엔드(공공데이터·지도·상담·사진 분석)에 연결합니다. Mock 응답은 화면에 'Mock' 표시가 붙고 실제 자료로 보이지 않게 합니다. 실행 절차는 `docs/RUNBOOK.md`.
