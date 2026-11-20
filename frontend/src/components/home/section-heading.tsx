import type { ReactNode } from 'react'

export function SectionHeading({ id, eyebrow, title, description, action }: { id: string; eyebrow: string; title: string; description?: string; action?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-4">
      <div>
        <p className="text-sm font-semibold text-brand">{eyebrow}</p>
        <h2 id={id} className="mt-1.5 text-[26px] font-bold tracking-[-0.025em] md:text-[32px]">
          {title}
        </h2>
        {description && <p className="mt-2 text-[15px] text-ink-muted md:text-base">{description}</p>}
      </div>
      {action}
    </div>
  )
}
