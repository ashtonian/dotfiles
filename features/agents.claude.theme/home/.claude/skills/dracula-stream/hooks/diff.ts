// Reads the patch an Edit or a Write stores into numbered lines, with the text
// of both sides for the highlighter.
import { isDrawable, isRecord } from './calls.js'

export type Change = { from: number; to: number }

type Side = 'before' | 'after'

export type DiffLine = {
  kind: 'context' | 'added' | 'removed'
  number: number
  text: string
  /** Where the line stands in the text of its side. */
  side: Side
  index: number
  /** The part of a replaced line that differs from its counterpart. */
  change?: Change
}

export type Diff = { hunks: DiffLine[][]; before: string[]; after: string[]; added: number; removed: number }

type Patch = { oldStart: number; oldLines: number; newStart: number; lines: string[] }

// A longer file is highlighted from each hunk's first line, not from its own.
const LONGEST_LEAD = 400
// Past this share, two lines have too little in common to mark what differs.
const LARGEST_CHANGE = 0.6

const isPatch = (value: unknown): value is Patch =>
  isRecord(value) &&
  typeof value.oldStart === 'number' &&
  typeof value.oldLines === 'number' &&
  typeof value.newStart === 'number' &&
  Array.isArray(value.lines) &&
  value.lines.every(line => typeof line === 'string' && isDrawable(line))

const isWord = (character: string | undefined): boolean => character !== undefined && /\w/.test(character)

/** What differs between two versions of a line, in whole words. */
export const findChange = (before: string, after: string): { before: Change; after: Change } | null => {
  const shorter = Math.min(before.length, after.length)
  let start = 0
  while (start < shorter && before[start] === after[start]) {
    start++
  }
  let end = 0
  while (end < shorter - start && before[before.length - 1 - end] === after[after.length - 1 - end]) {
    end++
  }
  while (start > 0 && isWord(before[start - 1]) && (isWord(before[start]) || isWord(after[start]))) {
    start--
  }
  while (end > 0 && isWord(before[before.length - end]) && isWord(before[before.length - end - 1])) {
    end--
  }
  const changed = Math.max(before.length, after.length) - start - end
  if (changed === 0 || changed > LARGEST_CHANGE * Math.max(before.trim().length, after.trim().length)) {
    return null
  }
  return { before: { from: start, to: before.length - end }, after: { from: start, to: after.length - end } }
}

const markChanges = (lines: DiffLine[]): void => {
  let at = 0
  while (at < lines.length) {
    const removed: DiffLine[] = []
    const added: DiffLine[] = []
    for (; lines[at]?.kind === 'removed'; at++) {
      removed.push(lines[at]!)
    }
    for (; lines[at]?.kind === 'added'; at++) {
      added.push(lines[at]!)
    }
    if (removed.length === 0 && added.length === 0) {
      at++
      continue
    }
    for (const [index, line] of removed.entries()) {
      const counterpart = added[index]
      const change = counterpart === undefined ? null : findChange(line.text, counterpart.text)
      if (counterpart !== undefined && change !== null) {
        line.change = change.before
        counterpart.change = change.after
      }
    }
  }
}

/** A stored result's patch, or null when it has none to draw. */
export const readDiff = (output: unknown): Diff | null => {
  if (!isRecord(output) || !Array.isArray(output.structuredPatch) || output.structuredPatch.length === 0) {
    return null
  }
  const patches: unknown[] = output.structuredPatch
  if (!patches.every(isPatch)) {
    return null
  }
  const original = typeof output.originalFile === 'string' ? output.originalFile.split('\n') : []
  const last = patches[patches.length - 1]
  const isShort = last !== undefined && last.oldStart <= LONGEST_LEAD
  const diff: Diff = { hunks: [], before: [], after: [], added: 0, removed: 0 }
  let read = 0

  for (const patch of patches) {
    const start = Math.max(0, patch.oldStart - 1)
    const between = isShort ? original.slice(read, start) : []
    diff.before.push(...between)
    diff.after.push(...between)
    read = start + patch.oldLines

    const hunk: DiffLine[] = []
    let before = patch.oldStart
    let after = patch.newStart
    for (const line of patch.lines) {
      const text = line.slice(1)
      if (line.startsWith('-')) {
        hunk.push({ kind: 'removed', number: before, text, side: 'before', index: diff.before.length })
        diff.before.push(text)
        diff.removed++
        before++
      } else if (line.startsWith('+')) {
        hunk.push({ kind: 'added', number: after, text, side: 'after', index: diff.after.length })
        diff.after.push(text)
        diff.added++
        after++
      } else if (!line.startsWith('\\')) {
        hunk.push({ kind: 'context', number: after, text, side: 'after', index: diff.after.length })
        diff.before.push(text)
        diff.after.push(text)
        before++
        after++
      }
    }
    markChanges(hunk)
    diff.hunks.push(hunk)
  }
  return diff
}

/** The lines of a file a Write created, or null when it changed one. */
export const readCreated = (output: unknown): string[] | null => {
  if (!isRecord(output) || output.type !== 'create' || typeof output.content !== 'string') {
    return null
  }
  const { content } = output
  if (content.trim() === '' || !isDrawable(content)) {
    return null
  }
  return content.replace(/\n$/, '').split('\n')
}
