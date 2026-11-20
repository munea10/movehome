import { Check, type LucideIcon } from 'lucide-react'
import { cn } from '@/lib/cn'

type Option = { code: string; label: string; description?: string; icon?: LucideIcon }

// 실제 radio/checkbox를 쓰므로 키보드(방향키·스페이스)와 스크린리더가 기본으로 동작한다.
// 선택 상태는 색뿐 아니라 체크 표시로도 구분한다.
function Card({ option, type, name, checked, onChange, compact, required }: {
  option: Option
  type: 'radio' | 'checkbox'
  name: string
  checked: boolean
  onChange: () => void
  compact?: boolean
  required?: boolean
}) {
  const Icon = option.icon
  return (
    <label className="relative block cursor-pointer">
      <input type={type} name={name} checked={checked} onChange={onChange} required={required} className="peer sr-only" />
      <span
        className={cn(
          'flex min-h-14 items-center gap-3 rounded-control border bg-white px-4 py-3 text-[15px] font-medium text-ink transition-colors',
          'hover:border-dusty peer-checked:border-brand peer-checked:bg-sky-50 peer-checked:ring-2 peer-checked:ring-sky-100',
          'peer-focus-visible:outline-[3px] peer-focus-visible:outline-offset-2 peer-focus-visible:outline-brand',
          'border-line-strong',
          compact && 'flex-col justify-center gap-1.5 px-2 py-3 text-center text-[14px]',
        )}
      >
        {Icon && <Icon aria-hidden className={cn('shrink-0 text-dusty', checked && 'text-brand', compact ? 'size-6' : 'size-5')} />}
        <span className={cn('flex-1', compact && 'flex-none')}>
          {option.label}
          {option.description && <span className="block text-[12px] font-normal text-ink-muted">{option.description}</span>}
        </span>
        <Check aria-hidden className={cn('size-4 shrink-0 text-brand', checked ? 'opacity-100' : 'opacity-0', compact && 'absolute right-2 top-2')} />
      </span>
    </label>
  )
}

export function RadioCards({ name, options, value, onChange, required, columns = 'sm:grid-cols-2' }: {
  name: string
  options: readonly Option[]
  value: string
  onChange: (code: string) => void
  columns?: string
  required?: boolean
}) {
  return (
    <div className={cn('grid grid-cols-1 gap-2.5', columns)}>
      {options.map((o) => (
        <Card key={o.code} option={o} type="radio" name={name} checked={value === o.code} onChange={() => onChange(o.code)} required={required} />
      ))}
    </div>
  )
}

export function CheckboxCards({ name, options, values, onToggle }: {
  name: string
  options: readonly Option[]
  values: readonly string[]
  onToggle: (code: string) => void
}) {
  return (
    <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
      {options.map((o) => (
        <Card key={o.code} option={o} type="checkbox" name={name} checked={values.includes(o.code)} onChange={() => onToggle(o.code)} compact />
      ))}
    </div>
  )
}
