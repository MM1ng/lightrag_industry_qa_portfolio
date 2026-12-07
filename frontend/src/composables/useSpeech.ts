import { ref } from 'vue'
import { t } from '../i18n'
import type { SpeechClip } from '../types/api'

export type SpeechState = 'idle' | 'synthesizing' | 'playing' | 'error'

export type Synthesize = (text: string) => Promise<SpeechClip>

/**
 * Playback state machine for spoken answers.
 *
 * Synthesis is injected rather than imported so the composable can be tested
 * without network access. Only one clip plays at a time: calling `speak` again
 * stops the previous one.
 *
 * `notice` is for answers that played successfully but were not spoken whole —
 * a truncated clip must not be reported as an error, and it must not play into
 * a silent stop either, because the user would read the cut as the real answer.
 */
export function useSpeech(synthesize: Synthesize) {
  const state = ref<SpeechState>('idle')
  const errorMessage = ref('')
  const notice = ref('')

  let audio: HTMLAudioElement | null = null
  let objectUrl: string | null = null
  let generation = 0

  function cleanup(): void {
    if (audio) {
      audio.onended = null
      audio.onerror = null
      audio.pause()
      audio = null
    }
    if (objectUrl) {
      URL.revokeObjectURL(objectUrl)
      objectUrl = null
    }
  }

  async function speak(text: string): Promise<void> {
    const trimmed = text.trim()
    if (!trimmed || state.value === 'synthesizing') return

    stop()
    const current = generation
    state.value = 'synthesizing'
    errorMessage.value = ''

    let clip: SpeechClip
    try {
      clip = await synthesize(trimmed)
    } catch {
      if (current !== generation) return
      state.value = 'error'
      errorMessage.value = t('error.voiceSpeak')
      return
    }
    if (current !== generation) return
    notice.value = clip.truncated
      ? t('chat.voiceTruncated', { segments: clip.segments })
      : ''

    objectUrl = URL.createObjectURL(clip.blob)
    audio = new Audio(objectUrl)
    audio.onended = () => {
      cleanup()
      state.value = 'idle'
    }
    audio.onerror = () => {
      cleanup()
      state.value = 'error'
      errorMessage.value = t('chat.voiceAudioError')
    }

    try {
      await audio.play()
      if (current !== generation) return
      state.value = 'playing'
    } catch {
      if (current !== generation) return
      cleanup()
      state.value = 'error'
      errorMessage.value = t('chat.voiceAutoplayBlocked')
    }
  }

  function stop(): void {
    generation += 1
    cleanup()
    notice.value = ''
    state.value = 'idle'
  }

  return { state, errorMessage, notice, speak, stop }
}
