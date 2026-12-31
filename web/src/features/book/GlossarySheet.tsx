/**
 * The Glossary and style sheet, opened from the Translate screen: run the analysis, edit its style
 * notes and dialogue style (`stages.analyze.style_notes` and `.dialogue` of `pipeline.yaml`) and
 * the glossary (`glossary.yaml`). Saving writes only what changed: the style notes and dialogue
 * style over the stored `pipeline.yaml` (read again first, so nothing else in it is overwritten) and
 * the glossary (`PUT .../glossary`); the server's validation errors appear next to their fields.
 * With unsaved changes, "Save and analyze" saves them before the analysis runs.
 * Recommendations propose similar glossary entries (inflections, variants) that occur in the book;
 * the user picks which ones to add.
 */
import { AlertCircle, Loader2, Sparkles } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { Segmented } from '@/components/Segmented'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Sheet, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle } from '@/components/ui/sheet'
import { Textarea } from '@/components/ui/textarea'
import { getT, useT } from '@/i18n'
import { ApiError, api, reportError } from '@/lib/api/client'
import type { GlossaryEntry, GlossaryRefineCandidate, PipelineConfig, ProjectOut } from '@/lib/api/types'
import { cleanGlossary, fieldId, glossaryPath, mapFieldErrors, sameData } from '@/lib/configForm'
import { formatDateTime } from '@/lib/format'
import { Field, Section } from './formParts'
import { GlossaryEditor } from './GlossaryEditor'
import { cellId, newRow, toRows, type GlossaryRow } from './glossaryRows'
import type { Analysis } from './useAnalysis'

const NOTES = 'stages.analyze.style_notes'
const DIALOGUE = 'stages.analyze.dialogue'

type Dialogue = 'dashes' | 'quotes' | null
/** The segmented control's value for "no rule". */
const NO_RULE = 'none'

const dialogueOf = (pipeline: PipelineConfig): Dialogue => pipeline.stages.analyze?.dialogue ?? null

interface Props {
  book: ProjectOut
  open: boolean
  onOpenChange: (open: boolean) => void
  analysis: Analysis
  /** A translation runs: the analysis must wait. */
  jobRunning: boolean
  /** After a save. */
  onSaved: () => void
}

export function GlossarySheet({ book, open, onOpenChange, analysis, jobRunning, onSaved }: Props) {
  const tt = useT().book
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      {/* About half the screen (the glossary table needs room), never narrower than 44rem nor wider than the window. */}
      {/* With the sheet's own `data-[side=right]:` variants, or its narrower defaults (`w-3/4`, `sm:max-w-sm`) win. */}
      <SheetContent
        className="gap-0 data-[side=right]:w-[min(100vw,max(44rem,48vw))] data-[side=right]:sm:max-w-[min(100vw,max(44rem,48vw))]"
        aria-describedby="glossary-sheet-description"
      >
        <SheetHeader className="border-b border-border">
          <SheetTitle>{tt.analysis.title}</SheetTitle>
          <SheetDescription id="glossary-sheet-description">{tt.glossarySheet.description(book.title)}</SheetDescription>
        </SheetHeader>
        {/* Mounted while open: every opening starts from the saved glossary. */}
        {open && <GlossaryForm book={book} analysis={analysis} jobRunning={jobRunning} onSaved={onSaved} onClose={() => onOpenChange(false)} />}
      </SheetContent>
    </Sheet>
  )
}

interface Loaded {
  notes: string
  savedNotes: string
  dialogue: Dialogue
  savedDialogue: Dialogue
  rows: GlossaryRow[]
  savedGlossary: GlossaryEntry[]
  counts: Record<string, number>
}

interface GlossaryRefineCandidateRow {
  candidate: GlossaryRefineCandidate
  selected: boolean
}

function GlossaryForm({ book, analysis, jobRunning, onSaved, onClose }: Pick<Props, 'book' | 'analysis' | 'jobRunning' | 'onSaved'> & { onClose: () => void }) {
  const [form, setForm] = useState<Loaded | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [otherErrors, setOtherErrors] = useState<string[]>([])
  const [saving, setSaving] = useState(false)
  // Re-renders with the language: the dates follow it.
  const tt = useT()
  const t = tt.book.glossarySheet
  const ta = tt.book.analysis
  const tg = tt.book.glossary

  const [recommendCandidates, setRecommendCandidates] = useState<GlossaryRefineCandidateRow[] | null>(null)
  const [recommending, setRecommending] = useState(false)
  const [recommendDialogOpen, setRecommendDialogOpen] = useState(false)
  /** The row keys in loaded order while sorted by count, so toggling back restores that
      order without dropping edits made in between (rows added meanwhile go last). */
  const [sortedKeys, setSortedKeys] = useState<number[] | null>(null)

  const load = async () => {
    const [pipeline, glossary, counts] = await Promise.all([
      api.pipeline(book.slug, { toast: false }),
      api.glossary(book.slug, { toast: false }),
      api.glossaryCounts(book.slug, { toast: false }),
    ])
    const notes = pipeline.stages.analyze?.style_notes ?? ''
    const dialogue = dialogueOf(pipeline)
    const countMap: Record<string, number> = {}
    for (const [term, count] of Object.entries(counts.counts)) countMap[term] = count
    setSortedKeys(null)
    setForm({
      notes,
      savedNotes: notes,
      dialogue,
      savedDialogue: dialogue,
      rows: toRows(glossary.entries),
      savedGlossary: cleanGlossary(glossary.entries),
      counts: countMap,
    })
  }

  // Load once per opening (the form is mounted while the sheet is open).
  const loadOnce = useRef(load)
  useEffect(() => {
    // eslint-disable-next-line react/set-state-in-effect
    loadOnce.current().catch((error: unknown) => setLoadError(error instanceof Error ? error.message : String(error)))
  }, [])

  if (loadError)
    return (
      <div role="alert" className="m-4 flex gap-2.5 rounded-lg border border-destructive/30 bg-destructive/8 px-3 py-2.5 text-[0.85rem]">
        <AlertCircle className="mt-0.5 size-4 shrink-0 text-destructive" />
        <p>{t.loadFailed(loadError)}</p>
      </div>
    )
  if (!form)
    return (
      <div className="grid flex-1 place-items-center text-muted-foreground" role="status">
        <Loader2 className="size-5 animate-spin" aria-label={t.loading} />
      </div>
    )

  const { rows, counts } = form
  const entries = cleanGlossary(rows.map((r) => r.entry))
  const notesDirty = form.notes !== form.savedNotes || form.dialogue !== form.savedDialogue
  const glossaryDirty = !sameData(entries, form.savedGlossary)
  const dirty = notesDirty || glossaryDirty
  const analyzing = analysis.running

  const showErrors = (error: unknown, scope: 'pipeline' | 'glossary') => {
    if (error instanceof ApiError && error.fields.length > 0) {
      const fields = scope === 'glossary' ? error.fields.map((f) => ({ ...f, path: glossaryPath(f.path) ?? f.path })) : error.fields
      const mapped = mapFieldErrors(fields, (path) => path === NOTES || path === DIALOGUE || path.startsWith('glossary.'))
      setErrors(mapped.byField)
      setOtherErrors(mapped.other)
      toast.error(getT().book.glossarySheet.needsFixing)
      const first = Object.keys(mapped.byField)[0]
      if (first) {
        const match = /^glossary\.(\d+)\.(\w+)$/.exec(first)
        const id = match ? cellId(Number(match[1]), match[2]) : fieldId(first)
        requestAnimationFrame(() => document.getElementById(id)?.focus())
      }
    } else {
      reportError(error)
    }
  }

  /** Save what changed; resolves `true` when everything was saved. `quiet`: no "saved" toast. */
  const save = async (quiet = false): Promise<boolean> => {
    setSaving(true)
    setErrors({})
    setOtherErrors([])
    if (notesDirty) {
      try {
        // The stored settings, so only the style notes and the dialogue style change.
        const current = await api.pipeline(book.slug, { toast: false })
        const analyze = { ...current.stages.analyze, style_notes: form.notes, dialogue: form.dialogue }
        const stored = await api.savePipeline(book.slug, { ...current, stages: { ...current.stages, analyze } }, { toast: false })
        const notes = stored.stages.analyze?.style_notes ?? ''
        const dialogue = dialogueOf(stored)
        setForm((f) => (f ? { ...f, notes, savedNotes: notes, dialogue, savedDialogue: dialogue } : f))
      } catch (error) {
        showErrors(error, 'pipeline')
        setSaving(false)
        return false
      }
    }
    if (glossaryDirty) {
      try {
        const glossary = await api.saveGlossary(book.slug, entries, { toast: false })
        setSortedKeys(null) // the saved order is the order now
        setForm((f) => (f ? { ...f, rows: toRows(glossary.entries), savedGlossary: cleanGlossary(glossary.entries) } : f))
      } catch (error) {
        showErrors(error, 'glossary')
        setSaving(false)
        if (notesDirty) onSaved()
        return false
      }
    }
    setSaving(false)
    onSaved()
    if (!quiet) {
      const done = getT().book.glossarySheet
      toast(done.saved, { description: done.savedText })
    }
    return true
  }

  const analyze = async () => {
    if (dirty && !(await save(true))) return
    if (await analysis.run()) await load()
  }

  const recommend = async () => {
    setRecommending(true)
    try {
      const candidates = await api.recommendGlossary(book.slug, { toast: false })
      const rows: GlossaryRefineCandidateRow[] = candidates.candidates.map((c) => ({ candidate: c, selected: true }))
      setRecommendCandidates(rows)
      setRecommendDialogOpen(true)
    } catch (error) {
      reportError(error)
    } finally {
      setRecommending(false)
    }
  }

  const reorganize = () => {
    if (!form) return
    if (sortedKeys) {
      // Back to the loaded order; rows added while sorted keep their places at the end.
      const order = new Map(sortedKeys.map((key, i) => [key, i]))
      const restored = [...form.rows].sort((a, b) => (order.get(a.key) ?? Number.MAX_SAFE_INTEGER) - (order.get(b.key) ?? Number.MAX_SAFE_INTEGER))
      setSortedKeys(null)
      setForm((f) => (f ? { ...f, rows: restored } : f))
    } else {
      setSortedKeys(form.rows.map((r) => r.key))
      const next = [...form.rows].sort((a, b) => (counts[b.entry.term] ?? 0) - (counts[a.entry.term] ?? 0))
      setForm((f) => (f ? { ...f, rows: next } : f))
    }
  }

  const applySelected = () => {
    if (!form || !recommendCandidates) return
    const selected = recommendCandidates.filter((r) => r.selected)
    setRecommendDialogOpen(false)
    setRecommendCandidates(null)
    if (selected.length === 0) return

    const additions = selected.filter((r) => r.candidate.kind === 'add')
    const removals = selected.filter((r) => r.candidate.kind === 'remove')
    const removeTerms = new Set(removals.map((r) => r.candidate.term.toLowerCase()))
    // A removal wins over a refinement of the same term: refining a row about to go is noise.
    const refinements = selected.filter((r) => r.candidate.kind === 'refine' && !removeTerms.has(r.candidate.term.toLowerCase()))

    // Computed from the current form, outside the updater: a state updater must stay pure.
    let rows = [...form.rows]
    const counts = { ...form.counts }
    for (const r of additions) {
      const c = r.candidate
      rows.push(newRow({ term: c.term, translation: c.translation, note: c.note, kind: null, source: 'user' }))
      counts[c.term] = c.count // the server computed it; show it instead of a fresh zero
    }
    const rowByTerm = new Map(rows.map((row, idx) => [row.entry.term.toLowerCase(), idx]))
    let termRefined = 0
    for (const r of refinements) {
      const c = r.candidate
      const idx = rowByTerm.get(c.term.toLowerCase())
      if (idx !== undefined) {
        rows[idx] = { ...rows[idx], entry: { ...rows[idx].entry, note: c.note } }
        termRefined += 1
      }
    }
    rows = rows.filter((row) => !removeTerms.has(row.entry.term.toLowerCase()))
    setForm((f) => (f ? { ...f, rows, counts } : f))

    const parts: string[] = []
    if (additions.length > 0) parts.push(tg.refineAdded(additions.length))
    if (termRefined > 0) parts.push(tg.refineRefined(termRefined))
    if (removals.length > 0) parts.push(tg.refineRemoved(removals.length))
    if (parts.length > 0) toast(tg.refineApplied(parts.join(', ')))
  }

  const status = analyzing
    ? ta.running
    : jobRunning
      ? ta.waits
      : book.analyzed_at
        ? `${ta.analyzedOn(formatDateTime(book.analyzed_at))}.`
        : `${ta.notAnalyzed}.`

  return (
    <>
      <form
        id="glossary-sheet-form"
        className="flex-1 space-y-8 overflow-y-auto px-4 py-5"
        noValidate
        onSubmit={(e) => {
          e.preventDefault()
          void save()
        }}
      >
        <Section title={t.sections.analysis} description={ta.entriesKept}>
          <div className="flex flex-wrap items-center gap-3">
            <Button type="button" variant="outline" size="sm" onClick={() => void analyze()} disabled={analyzing || saving || jobRunning}>
              {analyzing ? <Loader2 className="animate-spin" /> : <Sparkles />} {dirty ? ta.saveAndRun : book.analyzed_at ? ta.runAgain : ta.run}
            </Button>
            <span className="text-xs text-muted-foreground" aria-live="polite">
              {status}
            </span>
          </div>
          <Field label={t.styleNotes} path={NOTES} error={errors[NOTES]} hint={t.styleNotesHint}>
            <Textarea
              id={fieldId(NOTES)}
              rows={4}
              maxLength={10000}
              disabled={analyzing}
              aria-invalid={!!errors[NOTES] || undefined}
              value={form.notes}
              onChange={(e) => {
                const notes = e.target.value
                setForm((f) => (f ? { ...f, notes } : f))
              }}
            />
          </Field>
          <Field label={t.dialogue} path={DIALOGUE} error={errors[DIALOGUE]} hint={t.dialogueHint}>
            <Segmented
              aria-label={t.dialogue}
              value={form.dialogue ?? NO_RULE}
              disabled={analyzing}
              onValueChange={(value) => {
                const dialogue = value === NO_RULE ? null : value
                setForm((f) => (f ? { ...f, dialogue } : f))
              }}
              items={[
                { value: NO_RULE, label: t.dialogueStyles.none },
                { value: 'dashes', label: t.dialogueStyles.dashes },
                { value: 'quotes', label: t.dialogueStyles.quotes },
              ]}
            />
          </Field>
        </Section>

        <Section
          title={t.sections.glossary}
          aside={<span className="text-xs text-muted-foreground tabular">{ta.terms(rows.length)}</span>}
          description={t.glossaryText}
        >
          <GlossaryEditor
            rows={rows}
            onChange={(next) => setForm((f) => (f ? { ...f, rows: next } : f))}
            errors={errors}
            filename={`${book.slug}-glossary.csv`}
            disabled={analyzing}
            filterable
            counts={counts}
            onRecommend={recommend}
            onReorganize={reorganize}
            busy={recommending}
          />
        </Section>

        {otherErrors.length > 0 && (
          <div role="alert" className="rounded-lg border border-destructive/30 bg-destructive/8 px-3 py-2.5 text-[0.85rem]">
            <p className="font-medium">{t.couldNotSave}</p>
            <ul className="mt-1 list-disc pl-5">
              {otherErrors.map((m) => (
                <li key={m}>{m}</li>
              ))}
            </ul>
          </div>
        )}
      </form>
      <Dialog open={recommendDialogOpen} onOpenChange={setRecommendDialogOpen}>
        <DialogContent className="sm:max-w-[48rem]">
          <DialogHeader>
            <DialogTitle>{tg.refineTitle}</DialogTitle>
            <DialogDescription>{tg.refineDescription}</DialogDescription>
          </DialogHeader>
          <div className="overflow-y-auto max-h-[60vh]">
            {!recommendCandidates || recommendCandidates.length === 0 ? (
              <p className="px-4 py-3 text-[0.82rem] text-muted-foreground">{tg.refineNone}</p>
            ) : (
              <div className="space-y-3">
                {(['add', 'refine', 'remove'] as const).map((kind) => {
                  const items = recommendCandidates.filter((r) => r.candidate.kind === kind)
                  if (items.length === 0) return null
                  const kindLabel = kind === 'add' ? tg.refineAdd : kind === 'refine' ? tg.refineRefine : tg.refineRemove
                  return (
                    <div key={kind} className="divide-y divide-border rounded-lg border border-border">
                      <div className="px-4 py-2 bg-muted/50 text-[0.75rem] font-medium text-muted-foreground uppercase tracking-wider">
                        {kindLabel} ({items.length})
                      </div>
                      {items.map((r) => {
                        const c = r.candidate
                        const fullIndex = recommendCandidates.indexOf(r)
                        return (
                          <div key={fullIndex} className="flex items-center gap-3 px-4 py-3">
                            <input
                              type="checkbox"
                              checked={r.selected}
                              onChange={() =>
                                setRecommendCandidates((rows) => (rows ? rows.map((x, i) => (i === fullIndex ? { ...x, selected: !x.selected } : x)) : rows))
                              }
                              className="h-4 w-4 shrink-0"
                            />
                            <div className="flex-1">
                              <div className="text-sm font-medium">{c.term}</div>
                              {kind === 'add' && (
                                <div className="text-xs text-muted-foreground">
                                  {c.source_term ? `${c.source_term} → ` : ''}
                                  {c.translation} · {tg.refineInBook(c.count)}
                                </div>
                              )}
                              {kind === 'refine' && (
                                <div className="text-xs text-muted-foreground">
                                  {tg.refineNoteChange(c.current_note, c.note)} · {tg.refineInBook(c.count)}
                                </div>
                              )}
                              {kind === 'remove' && (
                                <div className="text-xs text-muted-foreground">
                                  {c.current_translation} · {tg.refineInBook(c.count)}
                                  {c.count > 0 ? ` ${tg.refineMayAffect}` : ''}
                                </div>
                              )}
                              {c.reason && <div className="text-xs text-muted-foreground italic">{c.reason}</div>}
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  )
                })}
              </div>
            )}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setRecommendDialogOpen(false)}>
              {tt.common.close}
            </Button>
            <Button type="button" onClick={applySelected} disabled={recommending || !recommendCandidates?.some((r) => r.selected)}>
              {tg.refineApply}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <SheetFooter className="flex-row items-center justify-end border-t border-border">
        <p className="mr-auto text-xs text-muted-foreground" aria-live="polite">
          {dirty ? t.unsaved : t.allSaved}
        </p>
        <Button type="button" variant="ghost" onClick={onClose}>
          {dirty ? t.discard : tt.common.close}
        </Button>
        <Button type="submit" form="glossary-sheet-form" disabled={!dirty || saving || analyzing}>
          {saving && <Loader2 className="animate-spin" />} {tt.common.save}
        </Button>
      </SheetFooter>
    </>
  )
}
