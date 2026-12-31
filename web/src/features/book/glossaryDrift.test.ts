import { describe, expect, it } from 'vitest'
import type { GlossaryEntry } from '@/lib/api/types'
import { glossaryDrifts } from './glossaryDrift'

const entry = (term: string, translation: string, note = ''): GlossaryEntry => ({
  term,
  translation,
  note,
  kind: null,
  source: 'user',
})

// The real drift from Dungeon Crawler Carl: one word, several renderings.
const DUNGEON: GlossaryEntry[] = [
  entry('Crawler', 'người khám phá'),
  entry('Crawlers', 'người khám phá', 'Dạng số nhiều của crawler.'),
  entry('Find Crawler', 'Tìm Người leo hầm'),
  entry('Crawler Killer', 'kẻ sát hại crawler', 'Danh hiệu hệ thống.'),
  entry('Crawler Rebecca W', 'Người Chơi Rebecca W'),
  entry('Dungeon Crawler World', 'Dungeon Crawler World'),
]

describe('glossary drifts', () => {
  it('flags the compounds that ignore the root rendering', () => {
    const drifts = glossaryDrifts(DUNGEON)
    // "Crawlers" is not a whole-word containment ("Crawler" + "s"); "Dungeon Crawler World"
    // keeps the original: both skip.
    expect(drifts.map((d) => d.term)).toEqual(['Find Crawler', 'Crawler Killer', 'Crawler Rebecca W'])
    expect(drifts[0].roots).toEqual(['Crawler (người khám phá)'])
    expect(drifts[1].roots).toEqual(['Crawler (người khám phá)'])
  })

  it('stays quiet once the renderings agree', () => {
    const unified: GlossaryEntry[] = [
      entry('Crawler', 'Người leo hầm'),
      entry('Find Crawler', 'Tìm Người leo hầm'),
      entry('Crawler Killer', 'Kẻ Sát hại Người leo hầm'),
    ]
    expect(glossaryDrifts(unified)).toEqual([])
  })

  it('accepts a compound keeping the original when the root is kept too', () => {
    const kept: GlossaryEntry[] = [entry('Crawler', 'Crawler'), entry('Crawler Killer', 'kẻ sát hại Crawler')]
    expect(glossaryDrifts(kept)).toEqual([])
  })

  it('skips empty terms and empty translations', () => {
    const sparse: GlossaryEntry[] = [entry('Crawler', 'Người leo hầm'), entry('', ''), entry('Crawler Killer', '')]
    expect(glossaryDrifts(sparse)).toEqual([])
  })

  it('matches words with diacritics as whole words', () => {
    const vi: GlossaryEntry[] = [entry('hầm', 'hầm ngục'), entry('Người leo hầm', 'người leo hầm ngục')]
    // "hầm" occurs inside "Người leo hầm" and its translation "hầm ngục" occurs too: no drift.
    expect(glossaryDrifts(vi)).toEqual([])
    const drifted: GlossaryEntry[] = [entry('hầm', 'hầm ngục'), entry('Người leo hầm', 'người khám phá')]
    expect(glossaryDrifts(drifted).map((d) => d.term)).toEqual(['Người leo hầm'])
  })
})
