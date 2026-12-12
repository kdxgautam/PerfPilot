// A small line-based highlighter for the preparation-file previews. Output is React text
// nodes only (never HTML), so file content cannot inject markup.

export type Language = 'python' | 'toml' | 'dockerfile' | 'json' | 'text' | 'diff'
type Token = { kind: 'comment' | 'string' | 'keyword' | 'number' | 'key' | 'plain' | 'add' | 'del' | 'hunk'; text: string }

const KEYWORDS: Record<Language, Set<string>> = {
  python: new Set(['def', 'return', 'import', 'from', 'for', 'in', 'if', 'else', 'elif', 'while', 'class', 'with', 'as', 'not', 'and', 'or', 'None', 'True', 'False', 'global', 'lambda', 'yield', 'try', 'except', 'raise', 'pass']),
  toml: new Set(['true', 'false']),
  dockerfile: new Set(['FROM', 'RUN', 'ARG', 'ENV', 'WORKDIR', 'COPY', 'ADD', 'CMD', 'ENTRYPOINT', 'USER', 'LABEL', 'EXPOSE', 'VOLUME', 'ONBUILD']),
  json: new Set(['true', 'false', 'null']),
  text: new Set(),
  diff: new Set(),
}
const PATTERN = /("(?:[^"\\]|\\.)*"?|'(?:[^'\\]|\\.)*'?)|(\b\d+(?:\.\d+)?\b)|([A-Za-z_][A-Za-z0-9_]*)|(\s+)|(.)/g

export function tokenize(line: string, language: Language): Token[] {
  if (language === 'text') return [{ kind: line.startsWith('#') ? 'comment' : 'plain', text: line }]
  if (language === 'diff') {
    if (/^(diff --git|index |--- |\+\+\+ )/.test(line)) return [{ kind: 'key', text: line }]
    if (line.startsWith('@@')) return [{ kind: 'hunk', text: line }]
    if (line.startsWith('+')) return [{ kind: 'add', text: line }]
    if (line.startsWith('-')) return [{ kind: 'del', text: line }]
    return [{ kind: 'plain', text: line }]
  }
  const tokens: Token[] = []
  const hash = commentStart(line, language)
  const code = hash < 0 ? line : line.slice(0, hash)
  if (language === 'toml' && /^\s*\[/.test(code)) tokens.push({ kind: 'key', text: code })
  else {
    const keyMatch = language === 'toml' ? /^(\s*[A-Za-z0-9_.-]+)(\s*=)/.exec(code) : null
    let rest = code
    if (keyMatch) { tokens.push({ kind: 'key', text: keyMatch[1] }); rest = code.slice(keyMatch[1].length) }
    for (const m of rest.matchAll(PATTERN)) {
      const [text, str, num, word] = m
      if (str) tokens.push({ kind: language === 'json' && /^\s*:/.test(rest.slice((m.index ?? 0) + text.length)) ? 'key' : 'string', text })
      else if (num) tokens.push({ kind: 'number', text })
      else if (word && KEYWORDS[language].has(word)) tokens.push({ kind: 'keyword', text })
      else tokens.push({ kind: 'plain', text })
    }
  }
  if (hash >= 0) tokens.push({ kind: 'comment', text: line.slice(hash) })
  return tokens
}

function commentStart(line: string, language: Language): number {
  if (language === 'json') return -1
  let quote = ''
  for (let i = 0; i < line.length; i++) {
    const c = line[i]
    if (quote) { if (c === '\\') i++; else if (c === quote) quote = ''; continue }
    if (c === '"' || c === "'") quote = c
    else if (c === '#') return i
  }
  return -1
}

export function Code({ text, language, label }: { text: string; language: Language; label: string }) {
  const lines = text.replace(/\n$/, '').split('\n')
  return <pre className="code" aria-label={label} tabIndex={0}><code>{lines.map((line, n) =>
    <span className="code-line" key={n}><span className="code-no" aria-hidden>{n + 1}</span>{tokenize(line, language).map((t, i) =>
      t.kind === 'plain' ? t.text : <span key={i} className={`tok-${t.kind}`}>{t.text}</span>)}{'\n'}</span>)}</code></pre>
}
