import type { Elements } from 'claude-code'

import { expandTabs, isDrawable } from './calls.js'
import type { Change, Diff, DiffLine } from './diff.js'
import { highlight } from './highlighter.mjs'
import type { Token } from './highlighter.mjs'
import type { Block, Span } from './markdown.js'
import { palette } from './palette.js'

export type Table = Elements['terminal']

// Longer code is left to the engine, which draws it without a tree.
const LONGEST_CODE = { characters: 20_000, lines: 400 }
const CODE_TAB = 4
// Fence names and extensions of text without a syntax.
const PLAIN: ReadonlySet<string> = new Set(['', 'text', 'txt', 'plain', 'plaintext', 'log', 'output'])

const headingColor = (level: number): string => {
  if (level === 1) {
    return palette.title
  }
  return level === 2 ? palette.section : palette.subsection
}

const plainText = (spans: readonly Span[]): string =>
  spans.map(span => ('spans' in span ? plainText(span.spans) : span.text)).join('')

const drawSpans = (table: Table, spans: readonly Span[]): JSX.Element[] => {
  const { Link, Text } = table

  return spans.map(span => {
    switch (span.kind) {
      case 'text':
        return <Text>{span.text}</Text>
      case 'code':
        return <Text color={palette.code}>{span.text}</Text>
      case 'link':
        return (
          <Text color={palette.link} underline>
            <Link href={span.href}>{plainText(span.spans)}</Link>
          </Text>
        )
      case 'strong':
        return (
          <Text color={palette.strong} weight="bold">
            {drawSpans(table, span.spans)}
          </Text>
        )
      case 'emphasis':
        return (
          <Text color={palette.emphasis} italic>
            {drawSpans(table, span.spans)}
          </Text>
        )
      case 'strike':
        return <Text strikethrough>{drawSpans(table, span.spans)}</Text>
    }
  })
}

const drawTokens = ({ Text }: Table, line: readonly Token[], background?: string): JSX.Element[] =>
  line.map(token => (
    <Text
      color={token.color}
      italic={token.isItalic}
      weight={token.isBold ? 'bold' : 'regular'}
      {...(background === undefined ? {} : { backgroundColor: background })}
    >
      {token.text}
    </Text>
  ))

const isTooLong = (lines: readonly string[]): boolean => {
  const characters = lines.reduce((sum, line) => sum + line.length, 0)
  return lines.length > LONGEST_CODE.lines || characters > LONGEST_CODE.characters
}

/** Code's lines in VS Code's Dracula colors, or null for a language not bundled. */
const readTokens = (code: string, language: string): Token[][] | null => {
  if (!PLAIN.has(language)) {
    return highlight(code, language)
  }
  return code.split('\n').map(text => [{ text, color: palette.foreground, isItalic: false, isBold: false }])
}

const drawLines = (table: Table, lines: readonly (readonly Token[])[]): JSX.Element => {
  const { Text } = table
  return <Text>{lines.flatMap((line, index) => [index === 0 ? '' : '\n', ...drawTokens(table, line)])}</Text>
}

export const drawCommand = (table: Table, command: string): JSX.Element =>
  drawLines(table, readTokens(expandTabs(command, CODE_TAB), 'shellscript') ?? [])

/** A code block on the editor's background, or null for one left to the engine. */
export const drawCodeBlock = (table: Table, code: string, language: string): JSX.Element | null => {
  if (code.trim() === '' || !isDrawable(code) || isTooLong(code.split('\n'))) {
    return null
  }
  const lines = readTokens(expandTabs(code, CODE_TAB), language)
  if (lines === null) {
    return null
  }
  const { Box } = table
  return (
    <Box backgroundColor={palette.editor} paddingX={1}>
      {drawLines(table, lines)}
    </Box>
  )
}

/** The tokens of a line, cut where its changed part starts and ends. */
const splitTokens = (line: readonly Token[], { from, to }: Change): { tokens: Token[]; isChanged: boolean }[] => {
  const parts = [
    { start: 0, end: from, isChanged: false },
    { start: from, end: to, isChanged: true },
    { start: to, end: Infinity, isChanged: false },
  ]
  return parts.map(({ start, end, isChanged }) => {
    let at = 0
    const tokens = line.flatMap(token => {
      const text = token.text.slice(Math.max(0, start - at), Math.max(0, end - at))
      at += token.text.length
      return text === '' ? [] : [{ ...token, text }]
    })
    return { tokens, isChanged }
  })
}

const LINE_LOOKS = {
  context: { mark: ' ', number: palette.divider, background: undefined, part: undefined },
  added: { mark: '+', number: palette.success, background: palette.added, part: palette.addedPart },
  removed: { mark: '-', number: palette.failure, background: palette.removed, part: palette.removedPart },
} as const

const drawNumbered = (table: Table, line: DiffLine, tokens: readonly Token[], digits: number): JSX.Element => {
  const { Box, Text } = table
  const { background, mark, number, part } = LINE_LOOKS[line.kind]
  return (
    <Box flexDirection="row" {...(background === undefined ? {} : { backgroundColor: background })}>
      <Box flexShrink={0} width={digits + 3}>
        <Text color={number}>{`${String(line.number).padStart(digits)} ${mark} `}</Text>
      </Box>
      <Box flexGrow={1} flexShrink={1}>
        <Text>
          {line.change === undefined
            ? drawTokens(table, tokens)
            : splitTokens(tokens, line.change).flatMap(({ isChanged, tokens: cut }) =>
                drawTokens(table, cut, isChanged ? part : undefined),
              )}
        </Text>
      </Box>
    </Box>
  )
}

/** An edit's changed lines, or null for one left to the engine. */
export const drawDiff = (table: Table, diff: Diff, language: string): JSX.Element | null => {
  const { Box, Text } = table
  if (isTooLong(diff.hunks.flat().map(line => line.text))) {
    return null
  }
  const before = readTokens(diff.before.join('\n'), language)
  const after = readTokens(diff.after.join('\n'), language)
  if (before === null || after === null) {
    return null
  }
  const digits = Math.max(...diff.hunks.flat().map(line => String(line.number).length))
  return (
    <Box flexDirection="column">
      {diff.hunks.flatMap((hunk, index) => [
        ...(index === 0 ? [] : [<Text color={palette.divider}>{'⋯'.padStart(digits)}</Text>]),
        ...hunk.map(line => drawNumbered(table, line, (line.side === 'before' ? before : after)[line.index] ?? [], digits)),
      ])}
    </Box>
  )
}

/** The first lines of a new file, numbered, or null for one left to the engine. */
export const drawFile = (table: Table, lines: readonly string[], language: string): JSX.Element | null => {
  if (isTooLong(lines)) {
    return null
  }
  const tokens = readTokens(expandTabs(lines.join('\n'), CODE_TAB), language)
  if (tokens === null) {
    return null
  }
  const { Box } = table
  const digits = String(lines.length).length
  return (
    <Box flexDirection="column">
      {tokens.map((line, index) =>
        drawNumbered(table, { kind: 'context', number: index + 1, text: '', side: 'after', index }, line, digits),
      )}
    </Box>
  )
}

export const drawBlock = (table: Table, block: Block): JSX.Element => {
  const { Box, Markdown, Text } = table

  switch (block.kind) {
    case 'source':
      return <Markdown text={block.source} />
    case 'code':
      return drawCodeBlock(table, block.code, block.language) ?? <Markdown text={block.source} />
    case 'heading':
      return (
        <Text color={headingColor(block.level)} weight="bold" underline={block.level === 1}>
          {plainText(block.spans)}
        </Text>
      )
    case 'paragraph':
      return <Text>{drawSpans(table, block.spans)}</Text>
    case 'list':
      return (
        <Box flexDirection="column">
          {block.items.map(item => (
            <Box flexDirection="row" paddingLeft={item.depth * 2}>
              <Box flexShrink={0} width={item.marker.length + 1}>
                <Text color={palette.marker}>{item.marker}</Text>
              </Box>
              <Box flexGrow={1} flexShrink={1}>
                <Text>{drawSpans(table, item.spans)}</Text>
              </Box>
            </Box>
          ))}
        </Box>
      )
  }
}
