import type { ButtonProps, Elements } from 'claude-code'

import { expandTabs, isDrawable, shortenCommand } from './calls.js'
import type { Change, Diff, DiffLine } from './diff.js'
import { findEmbedded } from './embedded.js'
import { highlight } from './highlighter.mjs'
import type { Token } from './highlighter.mjs'
import { splitAccents } from './markdown.js'
import type { Block, ListItem, Span } from './markdown.js'
import { palette } from './palette.js'

export type Table = Elements['terminal']

/** A block's copy button: an address of its own, and what a press runs. */
export type Copy = { key: string; onPress: (text: string) => ButtonProps['onPress'] }

// Longer code is left to the engine, which draws it without a tree.
const LONGEST_CODE = { characters: 20_000, lines: 400 }
const CODE_TAB = 4
const LINE_BREAK: Token = { text: '\n', color: palette.foreground, isItalic: false, isBold: false }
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

const ACCENTS = { number: palette.number, path: palette.path } as const

const drawText = ({ Text }: Table, text: string): JSX.Element => (
  <Text>
    {splitAccents(text).map(part =>
      part.kind === 'plain' ? part.text : <Text color={ACCENTS[part.kind]}>{part.text}</Text>,
    )}
  </Text>
)

/** `isNested` is for spans that have the color of the one around them. */
const drawSpans = (table: Table, spans: readonly Span[], isNested = false): JSX.Element[] => {
  const { Link, Text } = table

  return spans.map(span => {
    switch (span.kind) {
      case 'text':
        return isNested ? <Text>{span.text}</Text> : drawText(table, span.text)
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
            {drawSpans(table, span.spans, true)}
          </Text>
        )
      case 'emphasis':
        return (
          <Text color={palette.emphasis} italic>
            {drawSpans(table, span.spans, true)}
          </Text>
        )
      case 'strike':
        return <Text strikethrough>{drawSpans(table, span.spans, true)}</Text>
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

const readPlain = (code: string): Token[][] =>
  code.split('\n').map(text => [{ text, color: palette.foreground, isItalic: false, isBold: false }])

/** Code's lines in VS Code's Dracula colors, or null for a language not bundled. */
const readTokens = (code: string, language: string): Token[][] | null =>
  PLAIN.has(language) ? readPlain(code) : highlight(code, language)

const drawLines = (table: Table, lines: readonly (readonly Token[])[]): JSX.Element => {
  const { Text } = table
  return <Text>{lines.flatMap((line, index) => [index === 0 ? '' : '\n', ...drawTokens(table, line)])}</Text>
}

/** The part of some tokens from one character to another. */
const cutTokens = (tokens: readonly Token[], from: number, to: number): Token[] => {
  let at = 0
  return tokens.flatMap(token => {
    const text = token.text.slice(Math.max(0, from - at), Math.max(0, to - at))
    at += token.text.length
    return text === '' ? [] : [{ ...token, text }]
  })
}

const joinLines = (lines: readonly (readonly Token[])[]): Token[] =>
  lines.flatMap((line, index) => [...(index === 0 ? [] : [{ ...LINE_BREAK }]), ...line])

/** A command's first lines, the code inside it colored as its own language. */
export const drawCommand = (table: Table, command: string): JSX.Element => {
  const { Text } = table
  const full = expandTabs(command, CODE_TAB)
  const shown = shortenCommand(full)
  let tokens = joinLines(highlight(shown, 'shellscript') ?? readPlain(shown))
  for (const { from, language, to } of findEmbedded(full)) {
    const code = shown.slice(from, to)
    const lines = code === '' ? null : highlight(code, language)
    if (lines !== null) {
      const end = from + code.length
      tokens = [...cutTokens(tokens, 0, from), ...joinLines(lines), ...cutTokens(tokens, end, Infinity)]
    }
  }
  return <Text>{drawTokens(table, tokens)}</Text>
}

/** A code block on the editor's background, or null for one left to the engine. */
export const drawCodeBlock = (table: Table, code: string, language: string, copy?: Copy): JSX.Element | null => {
  if (code.trim() === '' || !isDrawable(code) || isTooLong(code.split('\n'))) {
    return null
  }
  const lines = readTokens(expandTabs(code, CODE_TAB), language)
  if (lines === null) {
    return null
  }
  const { Box, Button, Text } = table
  return (
    <Box flexDirection="column" backgroundColor={palette.editor} paddingX={1}>
      {copy === undefined ? null : (
        <Box flexDirection="row" justifyContent="space-between">
          <Text color={palette.divider}>{language}</Text>
          <Button key={copy.key} label="copy" plain dimColor onPress={copy.onPress(code)} />
        </Box>
      )}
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
  return parts.map(({ start, end, isChanged }) => ({ tokens: cutTokens(line, start, end), isChanged }))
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

const TASKS = {
  done: { marker: '✓', color: palette.success },
  open: { marker: '☐', color: palette.divider },
} as const

const markerOf = ({ isDone, marker }: ListItem): { marker: string; color: string } => {
  if (isDone === undefined) {
    return { marker, color: palette.marker }
  }
  return isDone ? TASKS.done : TASKS.open
}

export const drawBlock = (table: Table, block: Block, copy?: Copy): JSX.Element => {
  const { Box, Markdown, Text } = table

  switch (block.kind) {
    case 'source':
      return <Markdown text={block.source} />
    case 'code':
      return drawCodeBlock(table, block.code, block.language, copy) ?? <Markdown text={block.source} />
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
          {block.items.map(item => {
            const { color, marker } = markerOf(item)
            return (
              <Box flexDirection="row" paddingLeft={item.depth * 2}>
                <Box flexShrink={0} width={marker.length + 1}>
                  <Text color={color}>{marker}</Text>
                </Box>
                <Box flexGrow={1} flexShrink={1}>
                  <Text>{drawSpans(table, item.spans)}</Text>
                </Box>
              </Box>
            )
          })}
        </Box>
      )
  }
}
