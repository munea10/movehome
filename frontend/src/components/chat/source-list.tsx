import { ExternalLink } from 'lucide-react'
import type { Source } from '@/api/types'

/** 답변 근거(FR-004). API가 준 출처만 표시하며 없는 링크를 만들지 않는다. */
export function SourceList({ sources, isMock }: { sources: readonly Source[]; isMock: boolean }) {
  if (sources.length === 0) return null
  const title = isMock ? '출처 링크 표시 예시' : '근거 자료'
  const linkLabel = isMock ? '예시 링크 열기' : '원문 보기'
  return (
    <section aria-label={title} className="mt-4 border-t border-line pt-3">
      <h3 className="text-sm font-bold text-ink">{title}</h3>
      <ul className="mt-2 space-y-2">
        {sources.map((s, i) => (
          <li key={`${s.title}-${i}`} className="break-words text-sm leading-relaxed">
            <p className="font-medium text-ink">{s.title}</p>
            <p className="flex flex-wrap items-center gap-x-2 text-ink-muted">
              <span>{s.provider}</span>
              <span aria-hidden>·</span>
              <span>{s.baseDate ? `기준일 ${s.baseDate}` : '기준일 미확인'}</span>
              <span aria-hidden>·</span>
              {s.url ? (
                <a
                  href={s.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 font-semibold text-brand underline underline-offset-2"
                >
                  {linkLabel} <ExternalLink aria-hidden className="size-3" />
                  <span className="sr-only"> · {s.title} (새 창)</span>
                </a>
              ) : (
                <span>{isMock ? '예시 링크 없음' : '원문 링크 없음'}</span>
              )}
            </p>
          </li>
        ))}
      </ul>
    </section>
  )
}
