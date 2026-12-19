// Finds code in another language inside a shell command: a script given to an
// interpreter as an argument, or a heredoc.

export type Embedded = { from: number; to: number; language: string }

type Runner = { program: RegExp; language: string; flags: RegExp | null }

// With no flag, the program takes its script as the first quoted argument.
const RUNNERS: readonly Runner[] = [
  { program: /^(?:python|pypy)[\d.]*$/, language: 'python', flags: /^-\w*c$/ },
  { program: /^(?:node|bun|deno|tsx|ts-node)$/, language: 'typescript', flags: /^(?:-e|-p|-pe|--eval|--print|eval)$/ },
  { program: /^ruby$/, language: 'ruby', flags: /^-\w*e$/ },
  { program: /^perl$/, language: 'perl', flags: /^-\w*e$/i },
  { program: /^php$/, language: 'php', flags: /^-r$/ },
  { program: /^(?:ba|z|da|k)?sh$/, language: 'shellscript', flags: /^-\w*c$/ },
  { program: /^(?:psql|mysql|clickhouse-client|duckdb)$/, language: 'sql', flags: /^(?:-c|-e|-q|--command|--execute|--query)$/ },
  { program: /^sqlite3$/, language: 'sql', flags: null },
  { program: /^[gmn]?awk$/, language: 'awk', flags: null },
]
// Programs that run the one after them.
const WRAPPERS = /^(?:sudo|env|exec|time|nice|nohup|command|xargs|uv|uvx|poetry|pipenv|npx|run)$/
const ASSIGNMENT = /^\w+=/
// A simple command's words: quoted text, which may hold separators, or bare.
const WORD = /'[^']*'|"(?:[^"\\]|\\[\s\S])*"|(?:[^\s;|&()<>'"\\]|\\[\s\S])+|[;|&()\n]|<<-?|[<>]/g
const HEREDOC = /<<(-?)[ \t]*(['"]?)([A-Za-z_]\w*)\2/g
const FILE = /(?:>>?|\btee(?:[ \t]+-a)?)[ \t]*(['"]?)([\w./~$-]+\.\w+)\1/

const baseName = (word: string): string => word.slice(word.lastIndexOf('/') + 1)

const isQuoted = (word: string): boolean => word.startsWith("'") || word.startsWith('"')

/** The interpreter a list of words runs, and where its arguments start. */
const findRunner = (words: readonly string[]): { runner: Runner; next: number } | null => {
  for (const [index, word] of words.entries()) {
    const name = baseName(word)
    if (ASSIGNMENT.test(word) || WRAPPERS.test(name) || word.startsWith('-')) {
      continue
    }
    const runner = RUNNERS.find(({ program }) => program.test(name))
    return runner === undefined ? null : { runner, next: index + 1 }
  }
  return null
}

const findScript = (words: readonly RegExpExecArray[]): Embedded | null => {
  const texts = words.map(word => word[0])
  const found = findRunner(texts)
  if (found === null) {
    return null
  }
  const { language, flags } = found.runner
  for (let index = found.next; index < texts.length; index += 1) {
    const text = texts[index] ?? ''
    const isScript = flags === null ? true : flags.test(texts[index - 1] ?? '')
    // In double quotes the shell still reads variables and escapes.
    const isPlain = text.startsWith("'") || (text.startsWith('"') && !/[\\$`]/.test(text))
    if (isScript && isQuoted(text)) {
      const from = (words[index]?.index ?? 0) + 1
      return isPlain ? { from, to: from + text.length - 2, language } : null
    }
  }
  return null
}

const findHeredocs = (command: string): Embedded[] => {
  const found: Embedded[] = []
  let searched = 0
  for (const opening of command.matchAll(HEREDOC)) {
    const { index } = opening
    const [, dash, , mark = ''] = opening
    const lineEnd = command.indexOf('\n', index)
    if (index < searched || lineEnd === -1) {
      continue
    }
    const from = lineEnd + 1
    const closing = new RegExp(`^${dash === '-' ? '[ \\t]*' : ''}${mark}$`, 'm').exec(command.slice(from))
    const to = closing === null ? command.length : from + closing.index
    searched = to
    const line = command.slice(command.lastIndexOf('\n', index - 1) + 1, lineEnd)
    const file = FILE.exec(line)?.[2]
    const before = command.slice(command.lastIndexOf('\n', index - 1) + 1, index)
    const start = Math.max(before.lastIndexOf('|'), before.lastIndexOf(';'), before.lastIndexOf('&'), before.lastIndexOf('('))
    const runner = findRunner(before.slice(start + 1).match(WORD) ?? [])
    const language = runner?.runner.language ?? (file === undefined ? undefined : file.slice(file.lastIndexOf('.') + 1))
    if (language !== undefined && to > from) {
      found.push({ from, to, language })
    }
  }
  return found
}

/** Code in another language inside a command, in order and apart. */
export const findEmbedded = (command: string): Embedded[] => {
  const heredocs = findHeredocs(command)
  const isInHeredoc = (at: number): boolean => heredocs.some(({ from, to }) => at >= from && at < to)
  const found = [...heredocs]
  let words: RegExpExecArray[] = []
  const endCommand = (): void => {
    const script = findScript(words)
    if (script !== null && script.to > script.from) {
      found.push(script)
    }
    words = []
  }
  for (const word of command.matchAll(WORD)) {
    if (isInHeredoc(word.index)) {
      continue
    }
    if (/^[;|&()\n]$/.test(word[0])) {
      endCommand()
    } else {
      words.push(word)
    }
  }
  endCommand()
  return found.sort((one, other) => one.from - other.from)
}
