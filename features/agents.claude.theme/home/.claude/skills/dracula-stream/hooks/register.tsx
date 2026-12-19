import type { PromptOrigin, Register } from 'claude-code'

import {
  expandTabs, isDrawable, isRecord, languageOf, readCall, readCommand, readOutput, shortenCommand, shortenOutput, shortenPath,
} from './calls.js'
import { readCreated, readDiff } from './diff.js'
import { drawBlock, drawCodeBlock, drawCommand, drawDiff, drawFile } from './draw.js'
import { readBlocks } from './markdown.js'
import type { Block } from './markdown.js'
import { palette } from './palette.js'

// One drawing holds 100000 characters; a reply near that is left to the engine.
const LONGEST_REPLY = 60_000
// The side bar and the space after it.
const GUTTER = 2
// Claude Code shortens a longer prompt itself.
const LONGEST_PROMPT = 4_000
// At this prompt, or in another of the person's windows on this session.
const TYPED: ReadonlySet<PromptOrigin['kind']> = new Set(['composer', 'bridge'] as const)
// What stands left of a tool's output.
const RESULT_MARK = '  ⎿  '
const OUTPUT_TAB = 8
// How much of a new file shows before ctrl+o.
const SHORT_FILE_LINES = 10
const PATH = /[\w.~-]*\/[\w./~-]+|\b[\w-]+\.[a-z]{1,5}:\d+/i

export const register: Register = on => {
  on('ui.render', { component: 'AssistantMessage', surface: 'terminal' }, async ($, e, next) => {
    const { text, isSummary } = e.props
    if (isSummary === true || text.trim() === '' || text.length > LONGEST_REPLY) {
      return next(e)
    }

    const table = $.ui.resolve(e)
    const { Box } = table
    const proseWidth = await $.settings.read({ key: 'maxProseWidth' })
    const room = (e.viewport?.columns ?? 80) - GUTTER
    const width = typeof proseWidth === 'number' && proseWidth < room ? proseWidth : undefined
    // In the fullscreen layout a click on a path opens the file, which only the
    // engine's own Markdown does.
    const isClickable = e.viewport?.isFullscreen === true
    const blocks = readBlocks(text).map((block): Block => {
      const { source } = block
      const isProse = block.kind !== 'code'
      return isClickable && isProse && PATH.test(source) ? { kind: 'source', source } : block
    })

    return (
      <Box flexDirection="column" marginTop={1} paddingLeft={GUTTER}>
        <Box position="absolute" top={0} bottom={0} left={0} width={1} backgroundColor={palette.bar} />
        {blocks.map((block, index) => {
          const isTight = index === 0 || blocks[index - 1]?.kind === 'heading'
          return (
            <Box
              flexDirection="column"
              marginTop={isTight ? 0 : 1}
              {...(block.kind === 'source' || block.kind === 'code' || width === undefined ? {} : { width })}
            >
              {drawBlock(table, block)}
            </Box>
          )
        })}
      </Box>
    )
  })

  on('ui.render', { component: 'TurnDuration', surface: 'terminal' }, async ($, e, next) => {
    const line = await next(e)
    if (e.props.waitingFor !== undefined) {
      return line
    }
    const { Box, Text } = $.ui.resolve(e)
    const columns = e.viewport?.columns ?? 80

    return (
      <Box flexDirection="column">
        {line}
        <Text color={palette.divider} wrap="clip">
          {'─'.repeat(Math.max(1, columns - 1))}
        </Text>
      </Box>
    )
  })

  on('ui.render', { component: 'UserMessage', surface: 'terminal' }, ($, e, next) => {
    const { from, origin, task, text } = e.props
    const isTyped = task === undefined && from === undefined && TYPED.has(origin.kind)
    if (!isTyped || text.trim() === '' || text.length > LONGEST_PROMPT || !isDrawable(text)) {
      return next(e)
    }
    const { Box, Text } = $.ui.resolve(e)

    return (
      <Box flexDirection="row" marginTop={1} backgroundColor={palette.promptBackground}>
        <Box flexShrink={0} width={GUTTER}>
          <Text color={palette.promptMark} weight="bold">
            ❯
          </Text>
        </Box>
        <Box flexGrow={1} flexShrink={1}>
          <Text color={palette.prompt}>{text}</Text>
        </Box>
      </Box>
    )
  })

  // A block that closes while the reply is still streaming.
  on('ui.render', { component: 'CodeBlock', surface: 'terminal' }, ($, e, next) => {
    const { isClosed, language, source } = e.props
    const block = isClosed ? drawCodeBlock($.ui.resolve(e), source, language) : null
    return block ?? next(e)
  })

  on('ui.render', { component: 'ToolUse', surface: 'terminal' }, async ($, e, next) => {
    const { input, isErrored, isExpanded, isInterrupted, isRunning, tool } = e.props
    // A row unfolded from a group holds the call's output too, and nothing here
    // tells it from a row whose output is drawn below it.
    if (isInterrupted || isExpanded === true) {
      return next(e)
    }
    const table = $.ui.resolve(e)
    const { Box, Link, Text } = table
    let name = tool
    let detail: JSX.Element

    if (tool === 'Bash') {
      const command = readCommand(input)
      if (command === null) {
        return next(e)
      }
      detail = drawCommand(table, shortenCommand(command))
    } else {
      const call = readCall(tool, input)
      const { argument = '', path = '' } = call ?? {}
      if (call === null || argument + path === '' || !isDrawable(argument + path)) {
        return next(e)
      }
      name = call.name
      if (path === '') {
        detail = <Text color={palette.argument}>{shortenCommand(argument)}</Text>
      } else {
        const [folder, home] = await Promise.all([$.session.cwd(), $.env.get('HOME')])
        detail = (
          <Text color={palette.path}>
            <Link href={`file://${encodeURI(path)}`}>{shortenPath(path, folder, home)}</Link>
          </Text>
        )
      }
    }
    const ended = isErrored ? palette.failure : palette.success

    return (
      <Box flexDirection="row" marginTop={1}>
        <Box flexShrink={0} width={GUTTER}>
          <Text color={isRunning ? palette.output : ended}>⏺</Text>
        </Box>
        <Box flexShrink={0}>
          <Text color={palette.tool} weight="bold">
            {name}{' '}
          </Text>
        </Box>
        <Box flexGrow={1} flexShrink={1}>
          {detail}
        </Box>
      </Box>
    )
  })

  on('ui.render', { component: 'ToolResult', surface: 'terminal', props: { tool: 'Bash' } }, ($, e, next) => {
    const { isErrored, isExpanded, output } = e.props
    const result = isErrored ? null : readOutput(output)
    if (result === null || result.stdout.length + result.stderr.length > LONGEST_REPLY) {
      return next(e)
    }
    const { Box, Text } = $.ui.resolve(e)
    const width = Math.max(20, (e.viewport?.columns ?? 80) - RESULT_MARK.length - 1)

    const drawStream = (text: string, color: string): JSX.Element | null => {
      if (text === '') {
        return null
      }
      if (isExpanded === true) {
        return <Text color={color}>{text}</Text>
      }
      const { hidden, shown } = shortenOutput(text, width)
      const count = result.isPartial ? 'more' : `+${hidden} lines`
      return (
        <Box flexDirection="column">
          <Text color={color}>{shown.join('\n')}</Text>
          {hidden === 0 ? null : <Text color={palette.divider}>… {count} (ctrl+o to expand)</Text>}
        </Box>
      )
    }

    return (
      <Box flexDirection="row">
        <Box flexShrink={0} width={RESULT_MARK.length}>
          <Text color={palette.divider}>{RESULT_MARK}</Text>
        </Box>
        <Box flexDirection="column" flexGrow={1} flexShrink={1}>
          {drawStream(expandTabs(result.stdout, OUTPUT_TAB), palette.output)}
          {drawStream(expandTabs(result.stderr, OUTPUT_TAB), palette.failure)}
          {result.notice === '' ? null : <Text color={palette.divider}>{result.notice}</Text>}
        </Box>
      </Box>
    )
  })

  on('ui.render', { component: 'ToolResult', surface: 'terminal', props: { tool: ['Edit', 'Write'] } }, ($, e, next) => {
    const { isErrored, isExpanded, output } = e.props
    if (isErrored || !isRecord(output) || typeof output.filePath !== 'string') {
      return next(e)
    }
    const table = $.ui.resolve(e)
    const { Box, Text } = table
    const language = languageOf(output.filePath)
    const created = readCreated(output)
    const diff = created === null ? readDiff(output) : null
    const shown = isExpanded === true ? created : (created?.slice(0, SHORT_FILE_LINES) ?? null)
    const body = shown === null ? diff && drawDiff(table, diff, language) : drawFile(table, shown, language)
    if (body === null) {
      return next(e)
    }
    const count = (lines: number): string => `${lines} ${lines === 1 ? 'line' : 'lines'}`
    const hidden = (created?.length ?? 0) - (shown?.length ?? 0)

    return (
      <Box flexDirection="row">
        <Box flexShrink={0} width={RESULT_MARK.length}>
          <Text color={palette.divider}>{RESULT_MARK}</Text>
        </Box>
        <Box flexDirection="column" flexGrow={1} flexShrink={1}>
          <Text color={palette.output}>
            {diff === null || diff.added > 0 ? (
              <Text color={palette.success}>{`+${count(diff?.added ?? created?.length ?? 0)}`}</Text>
            ) : null}
            {diff !== null && diff.added > 0 && diff.removed > 0 ? '  ' : null}
            {diff !== null && diff.removed > 0 ? (
              <Text color={palette.failure}>{`-${count(diff.removed)}`}</Text>
            ) : null}
          </Text>
          {body}
          {hidden === 0 ? null : <Text color={palette.divider}>{`… +${count(hidden)} (ctrl+o to expand)`}</Text>}
        </Box>
      </Box>
    )
  })
}
