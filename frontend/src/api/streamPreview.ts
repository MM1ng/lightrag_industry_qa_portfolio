/**
 * Keep model envelope syntax and grounding metadata out of the live preview.
 * A token may end mid-string, so retain only the decodable part of that value.
 */
const JSON_TOKEN = /"(?:[^"\\\u0000-\u001f]|\\(?:["\\/bfnrt]|u[\da-fA-F]{4}))*"?|[{}\[\]:,]/g
const ANSWER_POINTS = /"answer_points"\s*:\s*\[/

export function extractAnswerPreview(raw: string): string {
  const start = raw.trimStart()
  const fenced = start.match(/^`{3}(?:json)?[ \t]*\r?\n\s*/i)
  const envelope = fenced ? start.slice(fenced[0].length) : start

  if (/^`{1,3}(?:j(?:s(?:o(?:n)?)?)?)?[ \t]*(?:\r?\n\s*)?$/i.test(start)) return ''
  if (!envelope.startsWith('{')) return raw

  const match = ANSWER_POINTS.exec(envelope)
  if (!match) return ''

  const points: string[] = []
  let depth = 1
  let field: 'key' | 'colon' | 'value' | 'other' = 'other'
  for (const [token] of envelope.slice(match.index + match[0].length).matchAll(JSON_TOKEN)) {
    if (token === '{' || token === '[') {
      depth++
      if (depth === 2 && token === '{') field = 'key'
      continue
    }
    if (token === '}' || token === ']') {
      if (--depth === 0) break
      continue
    }
    if (depth !== 2) continue
    if (token === ',') field = 'key'
    else if (token === ':' && field === 'colon') field = 'value'
    else if (token.startsWith('"')) {
      if (field === 'value') {
        const value = token.match(/^"(?:[^"\\]|\\[\s\S])*"$/) ? token : token + '"'
        points.push((JSON.parse(value) as string).replace(/[\uD800-\uDBFF]$/, ''))
        field = 'other'
      } else {
        field = field === 'key' && token === '"text"' ? 'colon' : 'other'
      }
    }
  }
  return points.join('\n')
}
