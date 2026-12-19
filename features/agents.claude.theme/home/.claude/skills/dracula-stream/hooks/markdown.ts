// Reads the markdown a reply is mostly made of: headings, paragraphs and simple
// lists and code. Whatever it cannot read with certainty (tables, quotes, HTML,
// escapes) comes back as `source`, for Claude Code's own renderer to draw.

export type Span =
  | { kind: 'text'; text: string }
  | { kind: 'code'; text: string }
  | { kind: 'link'; href: string; spans: Span[] }
  | { kind: 'strong' | 'emphasis' | 'strike'; spans: Span[] }

/** `isDone` is set on an item of a task list. */
export type ListItem = { depth: number; marker: string; spans: Span[]; isDone?: boolean }

export type Accent = { kind: 'plain' | 'number' | 'path'; text: string }

type Content =
  | { kind: 'heading'; level: number; spans: Span[] }
  | { kind: 'paragraph'; spans: Span[] }
  | { kind: 'list'; items: ListItem[] }
  | { kind: 'code'; language: string; code: string }
  | { kind: 'source' }

/** `source` is the markdown the block was read from. */
export type Block = Content & { source: string }

const CODE = /(`+)(?!`)([\s\S]*?[^`])\1(?!`)/y
const STRONG = /\*\*(?=[^\s*])([\s\S]*?\S)\*\*(?!\*)/y
const EMPHASIS = /\*(?=[^\s*])([^*\n]*[^\s*])\*(?!\*)/y
const UNDERSCORE = /_(?=[^\s_])([^_\n]*[^\s_])_(?!\w)/y
const STRIKE = /~~(?=\S)([^~\n]*[^\s~])~~/y
const LINK = /\[([^[\]\n]+)\]\(((?:https?|file):\/\/[^\s()<>]+)\)/y
const URL_TEXT = /https?:\/\/[^\s<>()[\]`*]*[^\s<>()[\]`*.,;:!?'"]/y

// Left in plain text, any of these means markdown this reader did not take.
const UNREAD =
  /`|\*\*|~~|__|!\[|\]\(|\]\[|\[\^|<[A-Za-z/!]|\\[!-/:-@[-`{-~]|&(?:#\d+|#x[\da-f]+|[a-z]+\d*);|(?: {2}|\\)\n/i

const FENCE = /^ {0,3}(`{3,}|~{3,})/
const FENCE_OPENING = /^(`{3,}|~{3,})[ \t]*([^\s`]*)/
const HEADING = /^ {0,3}(#{1,6})[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$/
const ITEM = /^( *)([-*+]|\d{1,9}[.)])( +)(\S.*)$/
const RULE = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/
const SETEXT = /^ {0,3}(?:=+|-+)[ \t]*$/
const TABLE_RULE = /^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)+\|?[ \t]*$/
const OPAQUE_START = /^(?: {4}|\t| {0,3}(?:>|\||<))/
const ITEM_OPAQUE = /^(?:>|\||<|`{3}|~{3}|#{1,6} |[-*+] |\d+[.)] )/
const REFERENCE = /^ {0,3}\[[^\]]+\]:/m
const TASK = /^\[([ xX])\] +(?=\S)/

// A path from the root, the home folder or a dot, or one that ends in a file's
// name; a number with its sign and unit, which no word or path holds.
const ACCENTS =
  /(?<path>(?<![\w./~-])(?:(?:~|\.{1,2})?\/[\w.@~-]+(?:\/[\w.@~-]+)*\/?|[\w.@-]+(?:\/[\w.@-]+)+\.\w{1,5})(?::\d+)*(?<![.-]))|(?<number>(?<![\w./+-])[+-]?[$€£]?\d+(?:[.,:]\d+)*(?:%| ?(?:ms|[KMG]i?B|s|min|h)\b)?(?![\w/]))/g

/** Cuts text into its paths, its numbers and what stands between them. */
export const splitAccents = (text: string): Accent[] => {
  const parts: Accent[] = []
  let at = 0
  for (const found of text.matchAll(ACCENTS)) {
    if (found.index > at) {
      parts.push({ kind: 'plain', text: text.slice(at, found.index) })
    }
    parts.push({ kind: found.groups?.path === undefined ? 'number' : 'path', text: found[0] })
    at = found.index + found[0].length
  }
  if (at < text.length) {
    parts.push({ kind: 'plain', text: text.slice(at) })
  }
  return parts
}

const match = (pattern: RegExp, text: string, at: number): RegExpExecArray | null => {
  pattern.lastIndex = at
  return pattern.exec(text)
}

type Reading = { span: Span; length: number }

const nested = (
  kind: 'strong' | 'emphasis' | 'strike',
  found: RegExpExecArray,
): Reading | null => {
  const spans = readSpans(found[1] ?? '')
  if (spans === null) {
    return null
  }
  return { span: { kind, spans }, length: found[0].length }
}

const readSpan = (text: string, at: number): Reading | null => {
  const follows = at > 0 && /\w/.test(text.charAt(at - 1))

  switch (text.charAt(at)) {
    case '`': {
      const code = match(CODE, text, at)
      if (code === null) {
        return null
      }
      const body = code[2] ?? ''
      const isPadded = /^ .*\S.* $/s.test(body)
      const trimmed = isPadded ? body.slice(1, -1) : body
      return { span: { kind: 'code', text: trimmed }, length: code[0].length }
    }
    case '*': {
      const strong = match(STRONG, text, at)
      if (strong !== null) {
        return nested('strong', strong)
      }
      const emphasis = match(EMPHASIS, text, at)
      return emphasis === null ? null : nested('emphasis', emphasis)
    }
    case '_': {
      const emphasis = follows ? null : match(UNDERSCORE, text, at)
      return emphasis === null ? null : nested('emphasis', emphasis)
    }
    case '~': {
      const strike = match(STRIKE, text, at)
      return strike === null ? null : nested('strike', strike)
    }
    case '[': {
      const link = match(LINK, text, at)
      const isImage = at > 0 && text.charAt(at - 1) === '!'
      if (link === null || isImage) {
        return null
      }
      const spans = readSpans(link[1] ?? '')
      if (spans === null) {
        return null
      }
      return { span: { kind: 'link', href: link[2] ?? '', spans }, length: link[0].length }
    }
    case 'h': {
      const url = follows ? null : match(URL_TEXT, text, at)
      if (url === null) {
        return null
      }
      const href = url[0]
      return { span: { kind: 'link', href, spans: [{ kind: 'text', text: href }] }, length: href.length }
    }
    default:
      return null
  }
}

/** Reads inline markdown, or answers null when some of it is not understood. */
export const readSpans = (text: string): Span[] | null => {
  const spans: Span[] = []
  let plain = ''
  let at = 0

  while (at < text.length) {
    const reading = readSpan(text, at)
    if (reading === null) {
      plain += text.charAt(at)
      at += 1
      continue
    }
    if (plain !== '') {
      spans.push({ kind: 'text', text: plain })
      plain = ''
    }
    spans.push(reading.span)
    at += reading.length
  }
  if (plain !== '') {
    spans.push({ kind: 'text', text: plain })
  }

  const isUnread = spans.some(span => span.kind === 'text' && UNREAD.test(span.text))
  return isUnread ? null : spans
}

const readList = (lines: readonly string[]): ListItem[] | null => {
  const drafts: { depth: number; marker: string; text: string }[] = []
  const contentColumns: number[] = []
  const counters: (number | null)[] = []
  let isAfterBlank = false

  for (const line of lines) {
    if (line.trim() === '') {
      isAfterBlank = true
      continue
    }
    const item = ITEM.exec(line)
    const last = drafts[drafts.length - 1]

    if (item === null) {
      // A second paragraph inside an item.
      if (last === undefined || isAfterBlank) {
        return null
      }
      const continuation = line.trim()
      if (ITEM_OPAQUE.test(continuation)) {
        return null
      }
      last.text += `\n${continuation}`
      continue
    }

    const indent = (item[1] ?? '').length
    const bullet = item[2] ?? ''
    const padding = (item[3] ?? '').length
    const text = item[4] ?? ''
    if (padding > 4 || ITEM_OPAQUE.test(text)) {
      return null
    }

    while (contentColumns.length > 0 && indent < (contentColumns[contentColumns.length - 1] ?? 0)) {
      contentColumns.pop()
    }
    const depth = contentColumns.length
    contentColumns.push(indent + bullet.length + padding)
    counters.length = Math.min(counters.length, depth + 1)

    const isOrdered = /\d/.test(bullet)
    const previous = counters[depth] ?? null
    const ordinal = previous === null ? Number.parseInt(bullet, 10) : previous + 1
    counters[depth] = isOrdered ? ordinal : null

    const glyph = depth === 0 ? '•' : '–'
    const marker = isOrdered ? `${ordinal}.` : glyph
    drafts.push({ depth, marker, text })
    isAfterBlank = false
  }

  const items: ListItem[] = []
  for (const draft of drafts) {
    const task = TASK.exec(draft.text)
    const spans = readSpans(draft.text.slice(task?.[0].length ?? 0))
    if (spans === null) {
      return null
    }
    const item = { depth: draft.depth, marker: draft.marker, spans }
    items.push(task === null ? item : { ...item, isDone: task[1] !== ' ' })
  }
  return items
}

const readParagraph = (lines: readonly string[]): Content | null => {
  const isOpaque =
    OPAQUE_START.test(lines[0] ?? '') ||
    lines.some(line => RULE.test(line) || SETEXT.test(line) || TABLE_RULE.test(line))
  if (isOpaque) {
    return null
  }
  const spans = readSpans(lines.map(line => line.trimStart()).join('\n').trimEnd())
  if (spans === null) {
    return null
  }
  const only = spans.length === 1 ? spans[0] : undefined
  // A line that is bold from end to end is a heading in all but name.
  if (only?.kind === 'strong' && lines.length === 1) {
    return { kind: 'heading', level: 3, spans: only.spans }
  }
  return { kind: 'paragraph', spans }
}

const isBlank = (line: string | undefined): boolean => line === undefined || line.trim() === ''

const fenceEnd = (lines: readonly string[], start: number, opening: string): number => {
  for (let at = start + 1; at < lines.length; at += 1) {
    const closing = (lines[at] ?? '').trim()
    const isClosing =
      closing.length >= opening.length && closing === opening.charAt(0).repeat(closing.length)
    if (isClosing) {
      return at + 1
    }
  }
  return lines.length
}

const readFence = (lines: readonly string[]): Content | null => {
  const opening = FENCE_OPENING.exec(lines[0] ?? '')
  const isClosed = lines.length > 1 && FENCE.test(lines[lines.length - 1] ?? '')
  if (opening === null || !isClosed) {
    return null
  }
  return { kind: 'code', language: (opening[2] ?? '').toLowerCase(), code: lines.slice(1, -1).join('\n') }
}

const listEnd = (lines: readonly string[], start: number): number => {
  let at = start + 1
  while (at < lines.length) {
    const line = lines[at] ?? ''
    if (isBlank(line)) {
      const next = lines[at + 1]
      const continues = next !== undefined && (ITEM.test(next) || /^ {2,}\S/.test(next))
      if (!continues) {
        return at
      }
    } else if (!line.startsWith(' ') && !ITEM.test(line) && (FENCE.test(line) || HEADING.test(line))) {
      return at
    }
    at += 1
  }
  return at
}

const paragraphEnd = (lines: readonly string[], start: number): number => {
  let at = start + 1
  while (at < lines.length) {
    const line = lines[at] ?? ''
    const item = ITEM.exec(line)
    // As in CommonMark, only a list that starts at 1 interrupts a paragraph.
    const isList = item !== null && (!/\d/.test(item[2] ?? '') || /^1[.)]$/.test(item[2] ?? ''))
    if (isBlank(line) || FENCE.test(line) || HEADING.test(line) || isList) {
      return at
    }
    at += 1
  }
  return at
}

/** Splits a reply into blocks, joining neighbours it leaves to the engine. */
export const readBlocks = (text: string): Block[] => {
  if (REFERENCE.test(text)) {
    return [{ kind: 'source', source: text }]
  }

  const lines = text.split('\n')
  const blocks: Block[] = []
  let sourceStart: number | null = null
  let sourceEnd = 0
  let at = 0

  const flushSource = (): void => {
    if (sourceStart === null) {
      return
    }
    blocks.push({ kind: 'source', source: lines.slice(sourceStart, sourceEnd).join('\n') })
    sourceStart = null
  }

  while (at < lines.length) {
    const line = lines[at] ?? ''
    if (isBlank(line)) {
      at += 1
      continue
    }

    const fence = FENCE.exec(line)
    const heading = HEADING.exec(line)
    let end = at + 1
    let content: Content | null = null

    if (fence !== null) {
      end = fenceEnd(lines, at, fence[1] ?? '```')
      content = readFence(lines.slice(at, end))
    } else if (heading !== null) {
      const spans = readSpans(heading[2] ?? '')
      content = spans === null ? null : { kind: 'heading', level: (heading[1] ?? '#').length, spans }
    } else if (ITEM.test(line) && !RULE.test(line)) {
      end = listEnd(lines, at)
      const items = readList(lines.slice(at, end))
      content = items === null ? null : { kind: 'list', items }
    } else {
      end = paragraphEnd(lines, at)
      content = readParagraph(lines.slice(at, end))
    }

    if (content === null) {
      sourceStart ??= at
      sourceEnd = end
    } else {
      flushSource()
      blocks.push({ ...content, source: lines.slice(at, end).join('\n') })
    }
    at = end
  }
  flushSource()
  return blocks
}
