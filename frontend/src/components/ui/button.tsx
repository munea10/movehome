import { cva, type VariantProps } from 'class-variance-authority'
import type { ButtonHTMLAttributes } from 'react'
import { cn } from '@/lib/cn'

// shadcn/ui 규칙(cva + cn)을 따르는 버튼. 이후 shadcn CLI 도입 시 그대로 호환된다.
export const buttonVariants = cva(
  'inline-flex items-center justify-center gap-2 whitespace-nowrap font-semibold transition-colors duration-150 disabled:pointer-events-none disabled:opacity-45 cursor-pointer',
  {
    variants: {
      variant: {
        primary: 'bg-brand text-white hover:bg-brand-hover',
        secondary: 'bg-sky-100 text-ink hover:bg-sky',
        outline: 'border border-line-strong bg-white text-ink hover:border-dusty hover:bg-sky-50',
        ghost: 'text-ink-muted hover:bg-sky-50 hover:text-ink',
      },
      size: {
        sm: 'h-9 rounded-[10px] px-3.5 text-sm',
        md: 'h-11 rounded-control px-5 text-[15px]',
        lg: 'h-13 rounded-control px-6 text-base',
        icon: 'size-11 rounded-control',
      },
    },
    defaultVariants: { variant: 'primary', size: 'md' },
  },
)

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & VariantProps<typeof buttonVariants>

export function Button({ className, variant, size, type = 'button', ...props }: ButtonProps) {
  return <button type={type} className={cn(buttonVariants({ variant, size }), className)} {...props} />
}
