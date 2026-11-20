import { Link } from 'react-router-dom'
import { buttonVariants } from '@/components/ui/button'

export function NotFoundPage() {
  return (
    <div className="mx-auto flex max-w-[1200px] flex-col items-start px-5 py-20 md:px-8">
      <p className="text-sm font-semibold text-brand">404</p>
      <h1 className="mt-2 text-3xl font-bold">페이지를 찾을 수 없어요</h1>
      <p className="mt-3 text-ink-muted">주소가 바뀌었거나 없는 페이지예요.</p>
      <Link to="/" className={buttonVariants({ className: 'mt-6' })}>
        홈으로 가기
      </Link>
    </div>
  )
}
