import { Link } from 'react-router-dom'
import { isMockEnabledFor } from '@/api/mock-config'
import { ROUTES } from '@/app/routes'
import { Logo } from './logo'

const PLANNED_SOURCES = [
  '행정안전부 · 대한민국 공공서비스(혜택) 정보',
  '국토교통부 · 아파트 전월세 실거래가',
  '부산교통공사 · 도시철도 역정보',
  '행정안전부 · 생활쓰레기 배출정보',
  '교육부 NEIS · 학교기본정보',
  '카카오맵 · 지도 표시',
  '부산 구·군 · 정착 안내 문서',
  '법제처 · 찾기 쉬운 생활법령정보',
]

// 실제 API 모드라는 것이 수집이 끝났다는 뜻은 아니므로 수집 여부는 데이터 출처 화면에서 확인하게 한다. Mock 실행에서는 예시 데이터다.
const STATUS_TEXT = isMockEnabledFor('benefits')
  ? '현재는 개발용 예시 데이터로 실행 중이며, 실제 공공데이터와 AI가 연결되지 않은 화면이에요.'
  : isMockEnabledFor('chat')
    ? '지원 혜택·동네 추천·학교 정보는 수집이 끝난 공공데이터만 안내하며, 수집 상태는 데이터 출처에서 확인할 수 있어요. 상담 답변은 예시(Mock)예요.'
    : '혜택·동네·학교·상담은 수집이 끝난 공공자료만 근거로 안내하며, 수집 상태는 데이터 출처에서 확인할 수 있어요. AI·지도처럼 아직 켜지지 않은 기능은 각 화면에서 사용할 수 없다고 안내해요.'

export function Footer() {
  return (
    <footer className="mt-auto border-t border-line bg-canvas">
      <div className="mx-auto grid max-w-[1200px] gap-10 px-5 py-12 md:grid-cols-[1.2fr_1fr_0.8fr] md:px-8">
        <div className="space-y-4">
          <Logo />
          <p className="max-w-sm text-sm leading-relaxed text-ink-muted">
            부산으로 이사하는 분들을 위해 공공데이터를 근거로 정착 정보를 안내하는 서비스예요. 회원가입 없이 이용할 수 있어요.
          </p>
          <p className="inline-block rounded-lg border border-taupe bg-sand px-3 py-2 text-xs font-medium text-sand-ink">
            {STATUS_TEXT}
          </p>
        </div>

        <div>
          <h2 className="text-sm font-bold text-ink">활용 데이터(수집 예정 포함)</h2>
          <ul className="mt-3 space-y-1.5 text-sm text-ink-muted">
            {PLANNED_SOURCES.map((s) => (
              <li key={s}>{s}</li>
            ))}
          </ul>
        </div>

        <div>
          <h2 className="text-sm font-bold text-ink">서비스 안내</h2>
          <ul className="mt-3 space-y-1.5 text-sm">
            <li><Link className="text-ink-muted hover:text-brand hover:underline" to={ROUTES.dataSources.path}>데이터 출처·이용 조건</Link></li>
            <li><Link className="text-ink-muted hover:text-brand hover:underline" to={ROUTES.dataSources.path + '#licenses'}>오픈소스 라이선스</Link></li>
          </ul>
          <p className="mt-6 text-xs leading-relaxed text-ink-subtle">
            안내 정보는 각 기관의 데이터 기준일 기준이며 실제와 다를 수 있어요. 혜택 자격은 소관 기관에서 최종 확인해 주세요.
          </p>
        </div>
      </div>
      <div className="border-t border-line py-5 text-center text-xs text-ink-subtle">© 2026 무브홈 · 소프트웨어공학 4팀</div>
    </footer>
  )
}
