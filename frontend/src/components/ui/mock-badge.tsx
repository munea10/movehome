import { FlaskConical } from 'lucide-react'
import { cn } from '@/lib/cn'

/** Mock 데이터임을 화면에 명확히 표시한다. 실제 API 연결 후에는 응답의 isMock=false면 숨겨진다. */
export function MockBadge({ className, label = '개발용 예시 데이터' }: { className?: string; label?: string }) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1.5 rounded-full border border-taupe bg-sand px-2.5 py-1 text-xs font-semibold text-sand-ink',
        className,
      )}
    >
      <FlaskConical aria-hidden className="size-3.5" />
      {label}
    </span>
  )
}
