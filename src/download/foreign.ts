import type { TFunction } from 'i18next'
import { apiRequest, isApiError } from '../api/http'
import { errorText } from '../auth/errors'
import type { ToastInput } from '../hooks/useToast'

/**
 * Asks for the first byte of a file before the browser downloads it. Someone else's file may be refused because its
 * location cannot be removed (OP-063), and a plain download link would then fail without saying why. Throws the
 * server's `ApiError`.
 */
export async function checkFile(url: string): Promise<void> {
  await apiRequest(url, { headers: { Range: 'bytes=0-0' } })
}

/** What a failed download says; the codes of a refusal are in the shared catalogue. */
export function downloadErrorText(t: TFunction, error: unknown): string {
  if (isApiError(error) && error.status === 404) return t('download.notFound')
  if (isApiError(error) && (error.code || error.network || error.status === 429)) return errorText(t, error)
  return t('download.failed')
}

/** Downloads one file of another person, or says why it cannot be. */
export async function downloadForeign(url: string, trigger: (url: string) => void, t: TFunction, setToast: (toast: ToastInput) => void) {
  try {
    await checkFile(url)
    trigger(url)
  } catch (error) {
    setToast(downloadErrorText(t, error))
  }
}
