import { useRef } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { errorMessage } from '@/api/client'
import { toast } from '@/components/ui/Toast'
import type { Consultation } from '@/types'

/**
 * Removes an item of a consultation's list (exam, procedure, application, prescription) by
 * its position, one at a time.
 *
 * The API addresses items by index, so a second click sent before the first answer lands
 * would remove whatever item moved into that position. The ref blocks it synchronously
 * (`isPending` only shows after a render); `pending` disables the buttons meanwhile. A
 * failure refetches the consultation, so the list on screen matches the server again.
 */
export function useRemoveAt(
  consultationId: string,
  removeAt: (consultationId: string, index: number) => Promise<Consultation>,
) {
  const qc = useQueryClient()
  const busy = useRef(false)
  const mutation = useMutation({
    mutationFn: (index: number) => removeAt(consultationId, index),
    onSuccess: (c) => qc.setQueryData(['consultation', consultationId], c),
    onError: (err) => {
      qc.invalidateQueries({ queryKey: ['consultation', consultationId] })
      toast(errorMessage(err), 'danger')
    },
    onSettled: () => {
      busy.current = false
    },
  })
  const remove = (index: number) => {
    if (busy.current) return
    busy.current = true
    mutation.mutate(index)
  }
  return { remove, pending: mutation.isPending }
}
