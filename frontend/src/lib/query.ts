import { QueryClient } from '@tanstack/react-query'
import { useAuthStore } from '@/stores/auth'
import { usePlatformAuthStore } from '@/stores/platformAuth'
import type { Session } from '@/types'

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 30_000,
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
})

// The cache holds whatever the last account read (patients, notes, the agenda). When the
// account behind it changes or leaves (logout, an expired session, entering or leaving
// support, another user signing in on the same browser) it is dropped, so the next person
// never sees the previous one's data, not even for the instant before a refetch.
function tenantIdentity(s: Session | null): string | null {
  return s ? `${s.tenant_id}|${s.user_id}|${s.impersonating ? 'support' : 'own'}` : null
}

let tenantKey = tenantIdentity(useAuthStore.getState().session)
useAuthStore.subscribe((state) => {
  const next = tenantIdentity(state.session)
  if (next !== tenantKey) {
    tenantKey = next
    queryClient.clear()
  }
})

let platformSignedIn = usePlatformAuthStore.getState().session !== null
usePlatformAuthStore.subscribe((state) => {
  const next = state.session !== null
  if (next !== platformSignedIn) {
    platformSignedIn = next
    queryClient.clear()
  }
})
