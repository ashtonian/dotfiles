// What the mod needs to draw a tool call the way Claude Code does.

export type ShellOutput = { stdout: string; stderr: string; notice: string; isPartial: boolean }

export type Call = { name: string; path?: string; argument?: string }

export type Rows = { shown: string[]; hidden: number }

const SHORT_COMMAND = { lines: 2, characters: 160 }
const MCP_TOOL = /^mcp__(.+?)__(.+)$/
const SHORT_OUTPUT_ROWS = 3
const CWD_NOTICE = /(?:^|\n)(Shell cwd was reset to .+)$/
// A drawing may hold no control character but tab and newline.
const UNDRAWABLE = /[\x00-\x08\x0b-\x1f\x7f-\x9f]/

export const isDrawable = (text: string): boolean => !UNDRAWABLE.test(text)

export const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null

export const readCommand = (input: unknown): string | null => {
  if (!isRecord(input) || typeof input.command !== 'string' || !isDrawable(input.command)) {
    return null
  }
  return input.command.trim()
}

const readText = (input: Record<string, unknown>, key: string): string => {
  const value = input[key]
  return typeof value === 'string' ? value : ''
}

/** How a call reads in one line, or null for a tool with a drawing of its own. */
export const readCall = (tool: string, input: unknown): Call | null => {
  if (!isRecord(input)) {
    return null
  }
  switch (tool) {
    case 'Edit':
      return { name: readText(input, 'old_string') === '' ? 'Create' : 'Update', path: readText(input, 'file_path') }
    case 'Write':
      return { name: 'Write', path: readText(input, 'file_path') }
    case 'NotebookEdit':
      return { name: 'Update', path: readText(input, 'notebook_path') }
    case 'WebFetch':
      return { name: 'Fetch', argument: readText(input, 'url') }
    case 'WebSearch':
      return { name: 'Web Search', argument: readText(input, 'query') }
  }
  const mcp = MCP_TOOL.exec(tool)
  if (mcp === null) {
    return null
  }
  const given = Object.entries(input).map(([key, value]) => `${key}: ${JSON.stringify(value)}`)
  return { name: `${mcp[1]} · ${mcp[2]}`, argument: given.join(', ') }
}

/** The highlighter's name for a file's language: its extension, or its name. */
export const languageOf = (path: string): string => {
  const name = path.slice(path.lastIndexOf('/') + 1).toLowerCase()
  return name.slice(name.lastIndexOf('.') + 1)
}

/** Where a file is, from the session's folder or the home folder when inside one. */
export const shortenPath = (path: string, folder: string, home: string | undefined): string => {
  if (path.startsWith(`${folder}/`)) {
    return path.slice(folder.length + 1)
  }
  return home !== undefined && path.startsWith(`${home}/`) ? `~${path.slice(home.length)}` : path
}

/** Tabs as the spaces that reach the next stop, since a drawing has no tab stops. */
export const expandTabs = (text: string, stop: number): string =>
  text
    .split('\n')
    .map(line => {
      let expanded = ''
      for (const [index, part] of line.split('\t').entries()) {
        expanded += index === 0 ? '' : ' '.repeat(stop - (expanded.length % stop))
        expanded += part
      }
      return expanded
    })
    .join('\n')

/** A finished call's output, or null when Claude Code has its own way to show it. */
export const readOutput = (output: unknown): ShellOutput | null => {
  if (!isRecord(output) || typeof output.stdout !== 'string' || typeof output.stderr !== 'string') {
    return null
  }
  const isSpecial =
    output.isImage === true || output.interrupted === true || output.backgroundTaskId !== undefined
  if (isSpecial || !isDrawable(output.stdout) || !isDrawable(output.stderr)) {
    return null
  }
  const notice = CWD_NOTICE.exec(output.stderr)?.[1] ?? ''
  const stdout = output.stdout.replace(/^(?:[ \t]*\n)+/, '').trimEnd()
  const stderr = output.stderr.replace(CWD_NOTICE, '').trim()
  if (stdout === '' && stderr === '') {
    return null
  }
  return { stdout, stderr, notice, isPartial: output.persistedOutputPath !== undefined }
}

export const shortenCommand = (command: string): string => {
  const lines = command.split('\n')
  const short = lines.slice(0, SHORT_COMMAND.lines).join('\n').slice(0, SHORT_COMMAND.characters)
  return short === command ? command : `${short.trimEnd()}…`
}

/** The first rows of text once wrapped to width, and how many follow. */
export const shortenOutput = (text: string, width: number): Rows => {
  const rows = text.split('\n').flatMap(line => {
    const wrapped: string[] = []
    for (let at = 0; at === 0 || at < line.length; at += width) {
      wrapped.push(line.slice(at, at + width))
    }
    return wrapped
  })
  // A line saying that one row is hidden takes the room of that row.
  if (rows.length <= SHORT_OUTPUT_ROWS + 1) {
    return { shown: rows, hidden: 0 }
  }
  return { shown: rows.slice(0, SHORT_OUTPUT_ROWS), hidden: rows.length - SHORT_OUTPUT_ROWS }
}
