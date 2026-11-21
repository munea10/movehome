import { Field, inputClass } from '@/components/ui/field'
import { cn } from '@/lib/cn'
import { formatWon, parseAmount, PRESETS } from '@/lib/conditions'

/** 입력 원문을 보관하고 저장 검증과 동일한 규칙으로 안내한다. */
export function AmountInput({ name, label, hint, value, error, onChange }: {
  name: 'deposit' | 'monthlyRent' | 'jeonse'
  label: string
  hint?: string
  value: string
  error?: string
  onChange: (value: string) => void
}) {
  const parsed = parseAmount(value, name)
  const shown = error ?? (value !== '' ? parsed.error : undefined)
  const unitId = `cond-${name}-unit`

  return (
    <Field name={name} label={label} required hint={hint} error={shown}>
      <div className="relative">
        <input
          id={`cond-${name}`}
          type="text"
          inputMode="numeric"
          autoComplete="off"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder={`예: ${PRESETS[name][1]}`}
          aria-invalid={Boolean(shown)}
          aria-required="true"
          aria-describedby={[unitId, hint ? `cond-${name}-hint` : '', shown ? `cond-${name}-error` : ''].filter(Boolean).join(' ')}
          className={cn(inputClass, 'pr-16 tabular-nums', shown ? 'border-coral' : 'border-line-strong')}
        />
        <span id={unitId} className="pointer-events-none absolute inset-y-0 right-4 flex items-center text-sm text-ink-muted">만원</span>
      </div>
      <p className="mt-1.5 min-h-5 text-[13px] text-ink-muted" aria-live="polite">
        {parsed.value !== undefined ? `입력한 금액: ${formatWon(parsed.value)}` : ''}
      </p>
      <div className="mt-1 flex flex-wrap gap-2" role="group" aria-label={`${label} 자주 쓰는 금액`}>
        {PRESETS[name].map((p) => (
          <button
            key={p}
            type="button"
            onClick={() => onChange(String(p))}
            className={cn(
              'min-h-10 rounded-full border px-3.5 text-sm transition-colors hover:border-dusty hover:text-ink',
              parsed.value === p ? 'border-brand bg-sky-50 font-semibold text-brand' : 'border-line bg-white text-ink-muted',
            )}
          >
            {formatWon(p)}
          </button>
        ))}
      </div>
    </Field>
  )
}
