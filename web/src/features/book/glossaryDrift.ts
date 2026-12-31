/**
 * The glossary's containment tree: when one term appears inside another ("Crawler" in
 * "Crawler Killer"), the compound's translation should contain the root's established
 * rendering. When it doesn't, that's a drift — the compound was translated independently
 * of its root. Purely local string logic: no engine, no tokens. The flags are advisory;
 * the user decides what to unify (a compound may legitimately keep the original spelling,
 * or be a title such as "Dungeon Crawler World").
 */
import type { GlossaryEntry } from '@/lib/api/types'

export interface GlossaryDrift {
  /** Row index of the compound whose translation disagrees with a root. */
  index: number
  /** The compound's term. */
  term: string
  /** Each disagreeing root, as `term (rendering)`, ready to show. */
  roots: string[]
}

/** Escape a string for literal use inside a regular expression. */
const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/** Whether `inner` occurs in `outer` as a whole word (Unicode letters/digits), case-insensitive. */
function containsWord(outer: string, inner: string): boolean {
  const pattern = new RegExp(`(?<![\\p{L}\\p{N}])${escape(inner)}(?![\\p{L}\\p{N}])`, 'iu')
  return pattern.test(outer)
}

/**
 * The compounds (a term containing another term as a whole word) whose translation lacks the
 * root's rendering. An entry kept untranslated (translation equals the term) is never flagged,
 * and neither is one with an empty translation. Empty terms and renderings are skipped.
 */
export function glossaryDrifts(entries: readonly GlossaryEntry[]): GlossaryDrift[] {
  const clean = entries.map((e) => ({
    term: e.term.trim(),
    translation: e.translation.trim(),
  }))
  const drifts: GlossaryDrift[] = []
  for (let i = 0; i < clean.length; i++) {
    const compound = clean[i]
    if (!compound.term || !compound.translation) continue
    if (compound.term.toLowerCase() === compound.translation.toLowerCase()) continue
    const roots: string[] = []
    for (let j = 0; j < clean.length; j++) {
      if (j === i) continue
      const root = clean[j]
      if (!root.term || !root.translation) continue
      if (root.term.length >= compound.term.length) continue
      if (!containsWord(compound.term.toLowerCase(), root.term.toLowerCase())) continue
      if (!compound.translation.toLowerCase().includes(root.translation.toLowerCase())) {
        roots.push(`${root.term} (${root.translation})`)
      }
    }
    if (roots.length > 0) drifts.push({ index: i, term: compound.term, roots })
  }
  return drifts
}
