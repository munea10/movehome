import { Menu, MessageSquarePlus, X } from 'lucide-react'
import { useState } from 'react'
import { Link, NavLink, useLocation } from 'react-router-dom'
import { NAV_ITEMS, ROUTES } from '@/app/routes'
import { buttonVariants } from '@/components/ui/button'
import { cn } from '@/lib/cn'
import { Logo } from './logo'

export function Header() {
  const { pathname } = useLocation()
  // 메뉴를 연 경로를 기억해, 페이지가 바뀌면 자동으로 닫힌 상태가 된다.
  const [openAt, setOpenAt] = useState<string | null>(null)
  const open = openAt === pathname

  return (
    <header className="sticky top-0 z-40 border-b border-line/80 bg-white/85 backdrop-blur-md">
      <div className="mx-auto flex h-16 max-w-[1200px] items-center gap-8 px-5 md:h-[72px] md:px-8">
        <Logo />

        <nav aria-label="주요 메뉴" className="hidden flex-1 lg:block">
          <ul className="flex items-center gap-1">
            {NAV_ITEMS.map((item) => (
              <li key={item.path}>
                <NavLink
                  to={item.path}
                  className={({ isActive }) =>
                    cn(
                      'rounded-full px-4 py-2 text-[15px] font-medium transition-colors',
                      isActive ? 'bg-sky-100 text-brand' : 'text-ink-muted hover:bg-sky-50 hover:text-ink',
                    )
                  }
                >
                  {item.navLabel}
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>

        <Link to={ROUTES.chat.path} className={cn(buttonVariants({ size: 'sm' }), 'ml-auto hidden lg:inline-flex')}>
          <MessageSquarePlus aria-hidden className="size-4" />
          새 상담 시작
        </Link>

        <button
          type="button"
          className="ml-auto grid size-11 place-items-center rounded-control text-ink hover:bg-sky-50 lg:hidden"
          aria-expanded={open}
          aria-controls="mobile-nav"
          aria-label={open ? '메뉴 닫기' : '메뉴 열기'}
          onClick={() => setOpenAt(open ? null : pathname)}
        >
          {open ? <X className="size-6" /> : <Menu className="size-6" />}
        </button>
      </div>

      {open && (
        <nav id="mobile-nav" aria-label="모바일 메뉴" className="animate-fade-up border-t border-line bg-white px-5 pb-6 pt-3 lg:hidden">
          <ul className="flex flex-col">
            {NAV_ITEMS.map((item) => (
              <li key={item.path}>
                <NavLink
                  to={item.path}
                  className={({ isActive }) =>
                    cn(
                      'flex min-h-13 items-center justify-between border-b border-line text-base font-medium',
                      isActive ? 'text-brand' : 'text-ink',
                    )
                  }
                >
                  {item.navLabel}
                  <span aria-hidden className="text-ink-subtle">›</span>
                </NavLink>
              </li>
            ))}
          </ul>
          <Link to={ROUTES.chat.path} className={cn(buttonVariants({ size: 'lg' }), 'mt-5 w-full')}>
            새 상담 시작
          </Link>
        </nav>
      )}
    </header>
  )
}
