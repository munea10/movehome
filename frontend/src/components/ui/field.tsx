import { AlertCircle } from 'lucide-react'
import type { ReactNode } from 'react'
import { cn } from '@/lib/cn'

// 폼 공통 조각: 필수/선택 표시, 도움말, 오류 문구. 오류는 색만이 아니라 아이콘과 글자로도 전달한다.

export function RequiredBadge({ required }: { required: boolean }) {
  return (
    <span
      className={cn(
        'rounded-md px-1.5 py-0.5 text-[11px] font-semibold',
        required ? 'bg-coral-50 text-coral-ink' : 'bg-sky-50 text-ink-muted',
      )}
    >
      {required ? '필수' : '선택'}
    </span>
  )
}

export function FieldError({ id, children }: { id: string; children?: ReactNode }) {
  if (!children) return null
  return (
    <p id={id} role="alert" className="mt-2 flex items-start gap-1.5 text-[13px] font-medium text-coral-ink">
      <AlertCircle aria-hidden className="mt-0.5 size-4 shrink-0" />
      {children}
    </p>
  )
}

/** 단일 입력(텍스트·선택 상자)용 라벨 묶음 */
export function Field({
  name, label, required, hint, error, children,
}: {
  name: string
  label: string
  required: boolean
  hint?: string
  error?: string
  children: ReactNode
}) {
  return (
    <div data-field={name}>
      <label htmlFor={`cond-${name}`} className="flex items-center gap-2 text-[15px] font-semibold">
        {label} <RequiredBadge required={required} />
      </label>
      {hint && <p id={`cond-${name}-hint`} className="mt-1 text-[13px] text-ink-muted">{hint}</p>}
      <div className="mt-2">{children}</div>
      <FieldError id={`cond-${name}-error`}>{error}</FieldError>
    </div>
  )
}

/** 라디오·체크박스 묶음용 fieldset */
export function Fieldset({
  name, legend, required, hint, error, children,
}: {
  name: string
  legend: string
  required: boolean
  hint?: string
  error?: string
  children: ReactNode
}) {
  return (
    <fieldset
      data-field={name}
      aria-invalid={error ? true : undefined}
      aria-describedby={[hint ? `cond-${name}-hint` : '', error ? `cond-${name}-error` : ''].filter(Boolean).join(' ') || undefined}
      className="min-w-0"
    >
      <legend className="flex items-center gap-2 text-[15px] font-semibold">
        {legend} <RequiredBadge required={required} />
      </legend>
      {hint && <p id={`cond-${name}-hint`} className="mt-1 text-[13px] text-ink-muted">{hint}</p>}
      <div className="mt-3">{children}</div>
      <FieldError id={`cond-${name}-error`}>{error}</FieldError>
    </fieldset>
  )
}

export const inputClass =
  'h-12 w-full scroll-mt-24 rounded-control border bg-white px-4 text-base text-ink placeholder:text-ink-muted transition-colors focus:border-brand focus-visible:outline-brand'
