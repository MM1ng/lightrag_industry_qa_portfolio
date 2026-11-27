import { ApiClientError } from './client'

export async function getDocumentPreview(
  kbId: string,
  documentId: string,
  page: number,
  adminToken: string | null,
  signal: AbortSignal,
): Promise<{ image: Blob; pageCount: number }> {
  const headers = new Headers({ Accept: 'image/png' })
  if (adminToken) headers.set('Authorization', 'Bearer ' + adminToken)
  const path = '/v1/knowledge-bases/' + encodeURIComponent(kbId)
    + '/documents/' + encodeURIComponent(documentId) + '/preview?page=' + page
  const response = await fetch(path, { headers, signal })
  if (!response.ok) {
    const details = await response.json().catch(() => null) as { code?: string; message?: string } | null
    throw new ApiClientError({
      code: details?.code ?? 'preview_failed',
      message: details?.message ?? 'PDF 预览暂时无法加载，请重试。',
      retryable: response.status >= 500,
    }, response.status)
  }
  const pageCount = Number(response.headers.get('X-PDF-Page-Count'))
  const image = await response.blob()
  if (image.type !== 'image/png' || image.size === 0 || !Number.isSafeInteger(pageCount) || pageCount < page) {
    throw new Error('Invalid PDF preview response')
  }
  return { image, pageCount }
}