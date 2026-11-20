const disabledGroups = (import.meta.env.VITE_MOCK_DISABLE ?? '').split(',').map((group: string) => group.trim())

export function isMockEnabledFor(group: string): boolean {
  return import.meta.env.VITE_USE_MOCK !== 'false' && !disabledGroups.includes(group)
}
