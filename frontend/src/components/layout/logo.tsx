import { Link } from 'react-router-dom'

export function Logo() {
  return (
    <Link to="/" className="flex items-center gap-2.5 rounded-lg" aria-label="무브홈 홈으로">
      <span className="grid size-9 place-items-center rounded-[11px] bg-gradient-to-br from-brand to-[#4b78a0] shadow-[0_4px_12px_rgb(53_91_121/0.3)]">
        <svg aria-hidden viewBox="0 0 24 24" className="size-5" fill="none" stroke="#fff" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M3 11.5 12 4l9 7.5" />
          <path d="M5.5 10v9.5h13V10" />
          <path d="M9 19.5c.8-2.2 1.8-3.3 3-3.3s2.2 1.1 3 3.3" stroke="#AACDDC" />
        </svg>
      </span>
      <span className="flex flex-col leading-none">
        <span className="text-[17px] font-bold tracking-[-0.02em] text-ink">무브홈</span>
        <span className="mt-1 text-[11px] font-medium text-ink-subtle">부산 정착 길잡이</span>
      </span>
    </Link>
  )
}
