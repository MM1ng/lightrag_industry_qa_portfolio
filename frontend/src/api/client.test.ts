import { describe, expect, it, vi, beforeEach } from 'vitest'
import { ApiClient, ApiClientError } from './client'

const queryResult = {
  request_id: 'req-1', status: 'success', answer: '结论\n\n请停机。', citations: [], claims: [], evidence: [], latency_ms: 42,
}

beforeEach(() => vi.restoreAllMocks())

describe('ApiClient', () => {
  it('sends query and history and returns the public result', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify(queryResult), { status: 200 }))
    const client = new ApiClient()
    const result = await client.queryKnowledgeBase('kb/1', '如何停机？', [{ role: 'user', content: '之前的问题' }])
    expect(result).toEqual(queryResult)
    expect(fetchMock).toHaveBeenCalledWith('/v1/knowledge-bases/kb%2F1/query', expect.objectContaining({ method: 'POST', body: JSON.stringify({ query: '如何停机？', history: [{ role: 'user', content: '之前的问题' }] }) }))
  })

  it('preserves insufficient evidence status', async () => {
    const result = { ...queryResult, status: 'insufficient_evidence', answer: '无法可靠回答。' }
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify(result), { status: 200 }))
    await expect(new ApiClient().queryKnowledgeBase('kb-1', 'x', [])).resolves.toMatchObject({ status: 'insufficient_evidence' })
  })

  it('keeps source-opening ids but projects chunk ids out of the ordinary-user result', async () => {
    const result = { ...queryResult, citations: [{ citation_id: 'c-1', document_name: 'manual.pdf', page: 4, chunk_id: 'secret-chunk', document_id: 'doc-1', generation_id: 'gen-1', evidence_id: 'E1' }], evidence: [{ evidence_id: 'E1', citation_id: 'c-1', document_name: 'manual.pdf', document_id: 'doc-1', page: 4, chunk_id: 'secret-chunk', generation_id: 'gen-1', excerpt: '片段' }] }
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify(result), { status: 200 }))
    const projected = await new ApiClient().queryKnowledgeBase('kb-1', 'x', [])
    expect(projected.citations[0]).not.toHaveProperty('chunk_id')
    expect(projected.citations[0]).toMatchObject({ document_id: 'doc-1', generation_id: 'gen-1', evidence_id: 'E1' })
    expect(projected.evidence[0]).not.toHaveProperty('chunk_id')
    expect(projected.evidence[0]).toMatchObject({ document_id: 'doc-1', generation_id: 'gen-1' })
    expect(projected.evidence[0].excerpt).toBe('片段')
  })

  it('loads document source metadata for citation verification', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ document_id: 'doc-1', document_name: 'manual.pdf', knowledge_base_id: 'kb-1', generation_id: 'gen-1', document_version: 2, page: 4, page_context: '上下文', excerpt: '片段', source_available: true, source_url: '/source-file' }), { status: 200 }))
    const source = await new ApiClient().getDocumentSource({ kbId: 'kb-1', documentId: 'doc/1', page: 4, generationId: 'gen-1', evidenceId: 'E1', excerpt: '片段' })
    expect(source.page_context).toBe('上下文')
    expect(fetchMock).toHaveBeenCalledWith('/v1/knowledge-bases/kb-1/documents/doc%2F1/source?page=4&generation_id=gen-1&evidence_id=E1&excerpt=%E7%89%87%E6%AE%B5', expect.any(Object))
  })

  it('normalizes public 503 errors without exposing the raw body', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('secret traceback', { status: 503 }))
    await expect(new ApiClient().getGraphOverview('kb-1')).rejects.toMatchObject({ code: 'http_503', retryable: true, message: '服务暂时不可用，请稍后重试。' } satisfies Partial<ApiClientError>)
  })

  it('submits feedback with the request id', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(null, { status: 204 }))
    await new ApiClient().submitFeedback({ request_id: 'req-1', feedback_type: 'helpful' })
    expect(fetchMock).toHaveBeenCalledWith('/v1/feedback', expect.objectContaining({ method: 'POST', body: JSON.stringify({ request_id: 'req-1', feedback_type: 'helpful' }) }))
  })

  it('streams deltas and resolves the validated final payload', async () => {
    const frames = [
      { type: 'stage', stage: 'retrieving' },
      { type: 'delta', text: '结论：' },
      { type: 'delta', text: '请先停机。' },
      { type: 'final', payload: { request_id: 'r1', status: 'success', answer: '结论：请先停机。', citations: [], claims: [], evidence: [], latency_ms: 12 } },
    ]
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(frames.map((frame) => `data: ${JSON.stringify(frame)}\n\n`).join(''), { status: 200, headers: { 'Content-Type': 'text/event-stream' } }))

    const stages: string[] = []
    let preview = ''
    const result = await new ApiClient().queryKnowledgeBaseStream('kb-1', '问题', [], {
      onStage: (stage) => stages.push(stage),
      onDelta: (text) => { preview += text },
    })

    expect(stages).toEqual(['retrieving'])
    expect(preview).toBe('结论：请先停机。')
    expect(result.answer).toBe('结论：请先停机。')
  })

  it('streams thinking frames before deltas and preserves thinking metadata', async () => {
    const frames = [
      { type: 'stage', stage: 'retrieving' },
      { type: 'stage', stage: 'thinking' },
      { type: 'thinking', text: '先核对内存规格。' },
      { type: 'thinking', text: '共支持 32 个槽位。' },
      { type: 'stage', stage: 'generating' },
      { type: 'delta', text: '支持 32 个 DDR5 内存插槽。' },
      {
        type: 'final',
        payload: {
          request_id: 'r2',
          status: 'success',
          answer: '支持 32 个 DDR5 内存插槽。',
          citations: [],
          claims: [],
          evidence: [],
          latency_ms: 820,
          thinking_content: '先核对内存规格。共支持 32 个槽位。',
          thinking_ms: 410,
        },
      },
    ]
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(frames.map((frame) => `data: ${JSON.stringify(frame)}\n\n`).join(''), { status: 200, headers: { 'Content-Type': 'text/event-stream' } }))

    const stages: string[] = []
    let thinking = ''
    let preview = ''
    const result = await new ApiClient().queryKnowledgeBaseStream('kb-1', '支持多少槽位', [], {
      enableThinking: true,
      onStage: (stage) => stages.push(stage),
      onThinking: (text) => { thinking += text },
      onDelta: (text) => { preview += text },
    })

    expect(stages).toEqual(['retrieving', 'thinking', 'generating'])
    expect(thinking).toBe('先核对内存规格。共支持 32 个槽位。')
    expect(preview).toBe('支持 32 个 DDR5 内存插槽。')
    expect(result.thinking_content).toBe('先核对内存规格。共支持 32 个槽位。')
    expect(result.thinking_ms).toBe(410)
  })

  it('turns a streamed error frame into a retryable client error', async () => {
    const frames = [{ type: 'error', code: 'QA_TIMEOUT', message: '问答请求超时，请稍后重试。' }]
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(frames.map((frame) => `data: ${JSON.stringify(frame)}\n\n`).join(''), { status: 200, headers: { 'Content-Type': 'text/event-stream' } }))

    await expect(
      new ApiClient().queryKnowledgeBaseStream('kb-1', '问题', []),
    ).rejects.toMatchObject({ code: 'QA_TIMEOUT', retryable: true } satisfies Partial<ApiClientError>)
  })
})
describe('voice methods', () => {
  it('transcribeAudio posts multipart and returns text', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ text: '泵的温度是多少？', language: 'zh', low_confidence: false }),
      { status: 200 },
    ))
    vi.stubGlobal('fetch', fetchMock)

    const blob = new Blob([new Uint8Array([1, 2, 3])], { type: 'audio/webm' })
    const result = await new ApiClient().transcribeAudio(blob, 1500)

    expect(result.text).toBe('泵的温度是多少？')
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/v1/voice/transcribe')
    expect(init.method).toBe('POST')
    expect(init.body).toBeInstanceOf(FormData)
  })

  it('transcribeAudio surfaces http errors', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ code: 'VOICE_AUDIO_UNRECOGNISED', message: '无法识别音频格式' }),
      { status: 415 },
    )))

    const blob = new Blob([new Uint8Array([1])], { type: 'audio/webm' })
    await expect(new ApiClient().transcribeAudio(blob, 1500)).rejects.toMatchObject({
      code: 'VOICE_AUDIO_UNRECOGNISED',
    })
  })

  it('synthesizeSpeech returns an audio blob', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
      new Uint8Array([9, 9]).buffer,
      { status: 200, headers: { 'content-type': 'audio/wav' } },
    )))

    const audio = await new ApiClient().synthesizeSpeech('温度 85 摄氏度')
    // Assert the blob contract, not constructor identity: under Node 20 the
    // Blob returned by Response.blob() comes from a different realm than the
    // global Blob, so `toBeInstanceOf(Blob)` fails there while passing on
    // Node 24. Size and type are what the caller actually relies on.
    expect(audio.blob.size).toBe(2)
    expect(audio.blob.type).toContain('audio')
    expect(Object.prototype.toString.call(audio.blob)).toBe('[object Blob]')
    // Absent headers mean the answer was spoken whole.
    expect(audio.truncated).toBe(false)
    expect(audio.segments).toBe(1)
  })

  it('synthesizeSpeech reads the segmentation headers', async () => {
    // Long answers come back as several billed segments, and the tail can be
    // dropped by the segment or time budget. The UI needs both numbers.
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
      new Uint8Array([9, 9]).buffer,
      {
        status: 200,
        headers: {
          'content-type': 'audio/wav',
          'X-Voice-Segments': '3',
          'X-Voice-Truncated': 'true',
        },
      },
    )))

    const audio = await new ApiClient().synthesizeSpeech('很长的回答')
    expect(audio.segments).toBe(3)
    expect(audio.truncated).toBe(true)
  })
})