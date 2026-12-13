import type { ComponentChildren } from 'preact'
import type { TokenStream } from 'prismjs'
import Prism from 'prismjs/components/prism-core'
import 'prismjs/components/prism-python'

// Code is untrusted project text. Render token contents as text nodes.
function spans(tokens: TokenStream): ComponentChildren {
  if (Array.isArray(tokens)) return tokens.map(spans)
  if (typeof tokens === 'string') return tokens
  return <span class={'tok-' + tokens.type}>{spans(tokens.content)}</span>
}

export function python(line: string) {
  return spans(Prism.tokenize(line, Prism.languages.python))
}
