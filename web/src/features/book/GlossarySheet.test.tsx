import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ANALYSIS_POLL_MS } from '@/features/book/useAnalysis'
import { useLocale } from '@/i18n'
import type { GlossaryEntry, PipelineConfig } from '@/lib/api/types'
import { mockApi, renderApp, resetStores } from '@/lib/testing/app'
import { analysisDone, analysisRun, config, jsonResponse, project, summary } from '@/lib/testing/fixtures'
import { MockEventSource } from '@/lib/testing/mockEventSource'

const BASE = '/api/projects/three-fables'

const GLOSSARY: GlossaryEntry[] = [
  { term: 'Fox', translation: 'Raposa', note: '', kind: 'name', source: 'analyze' },
  { term: 'grapes', translation: 'uvas', note: 'fruit', kind: null, source: 'user' },
]

const STORED = config({ stages: { ...config().stages, analyze: { ...config().stages.analyze, style_notes: 'A wry narrator.' } } })

function api(overrides: Record<string, unknown> = {}) {
  return mockApi({
    'GET /api/projects': [summary()],
    [`GET ${BASE}`]: project({ analyzed_at: '2026-12-05T14:32:00Z' }),
    [`GET ${BASE}/pipeline`]: STORED,
    [`GET ${BASE}/glossary`]: { entries: GLOSSARY },
    [`GET ${BASE}/glossary/counts`]: { counts: { Fox: 2, grapes: 1 } },
    'GET /api/engines': [],
    ...overrides,
  })
}

/** Open the Translate screen and its Glossary and style sheet; resolves when the form has loaded. */
async function openSheet() {
  const view = renderApp('/books/three-fables')
  fireEvent.click(await screen.findByRole('button', { name: 'Glossary and style' }))
  const sheet = await screen.findByRole('dialog', { name: 'Glossary and style' })
  await within(sheet).findByLabelText('Style notes')
  return { ...view, sheet }
}

const saveButton = () => screen.getByRole('button', { name: 'Save' })

beforeEach(() => {
  resetStores()
  MockEventSource.reset()
  vi.stubGlobal('EventSource', MockEventSource)
  vi.spyOn(toast, 'error').mockImplementation(() => 1)
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('Glossary and style sheet', () => {
  it('shows the style notes and the glossary, with the analysis entries marked', async () => {
    api()
    const { sheet } = await openSheet()
    expect(within(sheet).getByText('These apply to “Three Fables” only.')).toBeInTheDocument()
    expect(within(sheet).getByLabelText('Style notes')).toHaveValue('A wry narrator.')
    expect(within(sheet).getByRole('heading', { name: 'Glossary' })).toBeInTheDocument()
    expect(within(sheet).getByText('2 terms')).toBeInTheDocument()
    const rows = within(within(sheet).getByRole('table', { name: 'Glossary' }))
      .getAllByRole('row')
      .slice(1)
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('From the analysis · name')
    expect(rows[1]).not.toHaveTextContent('From the analysis')
    expect(within(sheet).getByRole('button', { name: 'Analyze again' })).toBeEnabled()
    expect(within(sheet).getByText(/^Analyzed /)).toBeInTheDocument()
    expect(saveButton()).toBeDisabled()
  })

  it('follows the interface language', async () => {
    api()
    const { sheet } = await openSheet()
    act(() => useLocale.setState({ locale: 'pt' }))
    expect(screen.getByRole('dialog', { name: 'Glossário e estilo' })).toBe(sheet)
    expect(within(sheet).getByLabelText('Notas de estilo')).toHaveValue('A wry narrator.')
    expect(within(sheet).getByRole('table', { name: 'Glossário' })).toHaveTextContent('Da análise · name')
    expect(within(sheet).getByRole('button', { name: 'Analisar de novo' })).toBeInTheDocument()
    expect(within(sheet).getByText('2 termos')).toBeInTheDocument()

    act(() => useLocale.setState({ locale: 'es' }))
    expect(within(sheet).getByRole('heading', { name: 'Glosario' })).toBeInTheDocument()
    expect(within(sheet).getByText('Todos los cambios guardados')).toBeInTheDocument()
  })

  it('saves the style notes over the stored settings, and the glossary', async () => {
    // Something else changed pipeline.yaml since the sheet opened: it is kept.
    let stored: PipelineConfig = STORED
    const server = api({
      [`GET ${BASE}/pipeline`]: () => stored,
      [`PUT ${BASE}/pipeline`]: async (r: Request) => (stored = (await r.json()) as PipelineConfig),
      [`PUT ${BASE}/glossary`]: async (r: Request) => (await r.json()) as unknown,
    })
    const { sheet } = await openSheet()
    stored = { ...STORED, engine: { ...STORED.engine, effort: 'high' } }
    fireEvent.change(within(sheet).getByLabelText('Style notes'), { target: { value: 'Formal.' } })
    fireEvent.change(within(sheet).getByLabelText('Translation 2'), { target: { value: 'uva' } })
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()

    fireEvent.click(saveButton())
    await waitFor(() => expect(server.calls(`PUT ${BASE}/glossary`)).toHaveLength(1))
    const pipeline = (await server.calls(`PUT ${BASE}/pipeline`)[0].json()) as PipelineConfig
    expect(pipeline.stages.analyze.style_notes).toBe('Formal.')
    expect(pipeline.engine.effort).toBe('high')
    expect(pipeline.stages.translate).toEqual(STORED.stages.translate)
    expect(((await server.calls(`PUT ${BASE}/glossary`)[0].json()) as { entries: GlossaryEntry[] }).entries[1]).toEqual({
      term: 'grapes',
      translation: 'uva',
      note: 'fruit',
      kind: null,
      source: 'user',
    })
    expect(await within(sheet).findByText('All changes saved')).toBeInTheDocument()
    expect(await screen.findByText('Glossary and style notes saved')).toBeInTheDocument()
  })

  it('saves the dialogue style chosen in the sheet', async () => {
    let stored: PipelineConfig = { ...STORED, stages: { ...STORED.stages, analyze: { ...STORED.stages.analyze, dialogue: 'quotes' } } }
    const server = api({
      [`GET ${BASE}/pipeline`]: () => stored,
      [`PUT ${BASE}/pipeline`]: async (r: Request) => (stored = (await r.json()) as PipelineConfig),
    })
    const { sheet } = await openSheet()
    const group = within(sheet).getByRole('radiogroup', { name: 'Dialogue' })
    expect(within(group).getByRole('radio', { name: 'Quotation marks (“ ”)' })).toBeChecked()

    fireEvent.click(within(group).getByRole('radio', { name: 'Dashes (—)' }))
    expect(screen.getByText('Unsaved changes')).toBeInTheDocument()
    fireEvent.click(saveButton())
    await waitFor(() => expect(server.calls(`PUT ${BASE}/pipeline`)).toHaveLength(1))
    const pipeline = (await server.calls(`PUT ${BASE}/pipeline`)[0].json()) as PipelineConfig
    expect(pipeline.stages.analyze.dialogue).toBe('dashes')
    expect(pipeline.stages.analyze.style_notes).toBe('A wry narrator.')
    expect(await within(sheet).findByText('All changes saved')).toBeInTheDocument()
    expect(server.calls(`PUT ${BASE}/glossary`)).toHaveLength(0)

    fireEvent.click(within(group).getByRole('radio', { name: 'No rule' }))
    fireEvent.click(saveButton())
    await waitFor(() => expect(server.calls(`PUT ${BASE}/pipeline`)).toHaveLength(2))
    expect(((await server.calls(`PUT ${BASE}/pipeline`)[1].json()) as PipelineConfig).stages.analyze.dialogue).toBeNull()
  })

  it('saves only what changed', async () => {
    const server = api({ [`PUT ${BASE}/glossary`]: async (r: Request) => (await r.json()) as unknown })
    const { sheet } = await openSheet()
    fireEvent.change(within(sheet).getByLabelText('Note 1'), { target: { value: 'the hero' } })
    fireEvent.click(saveButton())
    await waitFor(() => expect(server.calls(`PUT ${BASE}/glossary`)).toHaveLength(1))
    expect(await within(sheet).findByText('All changes saved')).toBeInTheDocument()
    expect(server.calls(`PUT ${BASE}/pipeline`)).toHaveLength(0)
  })

  it('maps glossary errors to their cells', async () => {
    api({
      [`PUT ${BASE}/glossary`]: () =>
        jsonResponse(422, {
          error: {
            code: 'validation_error',
            message: 'dup',
            fields: [{ path: 'entries.1.term', message: "duplicate term 'fox' (also entry 0)", type: 'value_error' }],
          },
        }),
    })
    const { sheet } = await openSheet()
    fireEvent.change(within(sheet).getByLabelText('Term 2'), { target: { value: 'fox' } })
    fireEvent.click(saveButton())
    expect(await within(sheet).findByText("duplicate term 'fox' (also entry 0)")).toBeInTheDocument()
    expect(within(sheet).getByLabelText('Term 2')).toHaveAttribute('aria-invalid', 'true')
    expect(toast.error).toHaveBeenCalledWith('Some entries need fixing before they can be saved.')
  })

  it('shows an error on the style notes next to them', async () => {
    api({
      [`PUT ${BASE}/pipeline`]: () =>
        jsonResponse(422, {
          error: {
            code: 'validation_error',
            message: 'invalid pipeline',
            fields: [{ path: 'stages.analyze.style_notes', message: 'String should have at most 10000 characters', type: 'string_too_long' }],
          },
        }),
    })
    const { sheet } = await openSheet()
    fireEvent.change(within(sheet).getByLabelText('Style notes'), { target: { value: 'Too long.' } })
    fireEvent.click(saveButton())
    expect(await within(sheet).findByText('String should have at most 10000 characters')).toBeInTheDocument()
    expect(within(sheet).getByLabelText('Style notes')).toHaveAttribute('aria-invalid', 'true')
  })

  it('runs the analysis and shows the new entries and style notes', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let entries = GLOSSARY
    let stored = STORED
    let run = analysisRun()
    const server = api({
      [`GET ${BASE}/glossary`]: () => ({ entries }),
      [`GET ${BASE}/pipeline`]: () => stored,
      [`POST ${BASE}/analyze`]: () => jsonResponse(202, run),
      [`GET ${BASE}/analysis`]: () => run,
    })
    const { sheet } = await openSheet()
    fireEvent.click(within(sheet).getByRole('button', { name: 'Analyze again' }))
    await waitFor(() => expect(server.calls(`POST ${BASE}/analyze`)).toHaveLength(1))
    // It runs in the background: the sheet waits, locked.
    await waitFor(() => expect(within(sheet).getByText('Analyzing the book…')).toBeInTheDocument())
    expect(within(sheet).getByLabelText('Style notes')).toBeDisabled()

    entries = [...GLOSSARY, { term: 'Crow', translation: 'Corvo', note: '', kind: 'name', source: 'analyze' }]
    stored = { ...STORED, stages: { ...STORED.stages, analyze: { ...STORED.stages.analyze, style_notes: 'Plain prose.' } } }
    run = analysisDone({ added: [entries[2]], proposed: 3, style_notes: 'Plain prose.' })
    await act(() => vi.advanceTimersByTimeAsync(ANALYSIS_POLL_MS))
    expect(await within(sheet).findByDisplayValue('Crow')).toBeInTheDocument()
    expect(within(sheet).getAllByText(/From the analysis/)).toHaveLength(2)
    expect(within(sheet).getByLabelText('Style notes')).toHaveValue('Plain prose.')
    expect(await screen.findByText('Analysis done: 1 new glossary entry')).toBeInTheDocument()
    expect(screen.getByText('The style notes were updated too. Check both before translating.')).toBeInTheDocument()
    // The card behind the sheet follows.
    expect(screen.getByTestId('analysis-status')).toHaveTextContent('3 terms (2 from the analysis) · With style notes')
  })

  it('saves the changes first with "Save and analyze"', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const server = api({
      [`PUT ${BASE}/glossary`]: async (r: Request) => (await r.json()) as unknown,
      [`POST ${BASE}/analyze`]: jsonResponse(202, analysisRun()),
      [`GET ${BASE}/analysis`]: analysisDone({ added: [], proposed: 2 }),
    })
    const { sheet } = await openSheet()
    // Toasts of earlier tests may still be on screen.
    const savedToasts = () => screen.queryAllByText('Glossary and style notes saved').length
    const before = savedToasts()
    fireEvent.change(within(sheet).getByLabelText('Term 2'), { target: { value: 'grape' } })
    fireEvent.click(within(sheet).getByRole('button', { name: 'Save and analyze' }))
    await waitFor(() => expect(server.calls(`POST ${BASE}/analyze`)).toHaveLength(1))
    expect(server.calls(`PUT ${BASE}/glossary`)).toHaveLength(1)
    expect(server.fetch.mock.calls.findIndex(([r]) => r.url.endsWith('/glossary') && r.method === 'PUT')).toBeLessThan(
      server.fetch.mock.calls.findIndex(([r]) => r.url.endsWith('/analyze')),
    )
    await act(() => vi.advanceTimersByTimeAsync(ANALYSIS_POLL_MS))
    expect(await screen.findByText('Analysis done: 0 new glossary entries')).toBeInTheDocument()
    expect(screen.getByText('2 proposed.')).toBeInTheDocument()
    expect(savedToasts()).toBeLessThanOrEqual(before)
  })

  it('does not analyze when saving fails', async () => {
    const server = api({
      [`PUT ${BASE}/glossary`]: () =>
        jsonResponse(422, { error: { code: 'validation_error', message: 'bad', fields: [{ path: 'entries.0.term', message: 'empty', type: 'value_error' }] } }),
    })
    const { sheet } = await openSheet()
    fireEvent.change(within(sheet).getByLabelText('Term 1'), { target: { value: '' } })
    fireEvent.click(within(sheet).getByRole('button', { name: 'Save and analyze' }))
    expect(await within(sheet).findByText('empty')).toBeInTheDocument()
    expect(server.calls(`POST ${BASE}/analyze`)).toHaveLength(0)
  })

  it('filters the glossary, keeping the rows’ numbers', async () => {
    api()
    const { sheet } = await openSheet()
    const filter = within(sheet).getByRole('searchbox', { name: 'Filter terms' })
    fireEvent.change(filter, { target: { value: 'FRUIT' } })
    expect(within(sheet).queryByLabelText('Term 1')).not.toBeInTheDocument()
    expect(within(sheet).getByLabelText('Term 2')).toHaveValue('grapes')

    fireEvent.change(filter, { target: { value: 'owl' } })
    expect(within(sheet).getByText('No terms match “owl”.')).toBeInTheDocument()

    // A new term clears the filter, so it can be seen.
    fireEvent.click(within(sheet).getByRole('button', { name: 'Add term' }))
    expect(filter).toHaveValue('')
    expect(within(sheet).getByLabelText('Term 1')).toHaveValue('Fox')
    expect(within(sheet).getByLabelText('Term 3')).toHaveValue('')
    expect(within(sheet).getByText('3 terms')).toBeInTheDocument()
  })

  it('reorganizing back keeps the edits made while sorted', async () => {
    api({ [`GET ${BASE}/glossary/counts`]: { counts: { Fox: 1, grapes: 5 } } })
    const { sheet } = await openSheet()
    const term = (n: number) => within(sheet).getByLabelText(`Term ${n}`) as HTMLInputElement

    fireEvent.click(within(sheet).getByRole('button', { name: 'Reorganize by count' }))
    expect(term(1).value).toBe('grapes') // most occurrences first
    fireEvent.click(within(sheet).getByRole('button', { name: 'Add term' }))
    fireEvent.change(term(3), { target: { value: 'Newterm' } })

    fireEvent.click(within(sheet).getByRole('button', { name: 'Reorganize by count' }))
    expect(term(1).value).toBe('Fox') // original order again...
    expect(term(2).value).toBe('grapes')
    expect(term(3).value).toBe('Newterm') // ...without losing the added row
  })

  it('applies refine picks and shows the added term count', async () => {
    const candidate = (over: Record<string, unknown>) => ({
      kind: 'add',
      source_term: '',
      term: '',
      translation: '',
      note: '',
      reason: '',
      count: 0,
      current_translation: '',
      current_note: '',
      ...over,
    })
    api({
      [`POST ${BASE}/glossary/recommend`]: {
        candidates: [
          candidate({ kind: 'add', source_term: 'Fox', term: 'Foxes', translation: 'Raposas', note: 'plural', reason: 'plural', count: 3 }),
          candidate({
            kind: 'refine',
            source_term: 'Fox',
            term: 'Fox',
            note: 'the animal',
            reason: 'clarify',
            count: 2,
            current_translation: 'Raposa',
            current_note: '',
          }),
          candidate({ kind: 'remove', source_term: 'grapes', term: 'grapes', reason: 'dup', count: 1, current_translation: 'uvas', current_note: 'fruit' }),
        ],
      },
    })
    const { sheet } = await openSheet()
    const term = (n: number) => within(sheet).getByLabelText(`Term ${n}`) as HTMLInputElement
    const note = (n: number) => within(sheet).getByLabelText(`Note ${n}`) as HTMLInputElement

    fireEvent.click(within(sheet).getByRole('button', { name: 'Refine glossary' }))
    const dialog = await screen.findByRole('dialog', { name: 'Refine glossary' })
    const boxes = within(dialog).getAllByRole('checkbox')
    expect(boxes).toHaveLength(3)

    // Unselect the removal: one click must toggle it (the updater is pure).
    fireEvent.click(boxes[2])
    expect(boxes[2]).not.toBeChecked()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Apply selected' }))
    expect(await screen.findByText(/Glossary refined: 1 added, 1 refined\. Save to keep\./)).toBeInTheDocument()

    expect(term(3).value).toBe('Foxes')
    expect(note(1).value).toBe('the animal')
    expect(term(2).value).toBe('grapes') // not removed: it was unselected
    // The added term shows the count the engine computed, not a fresh zero.
    const countCell = term(3).closest('[role="row"]')?.querySelectorAll('[role="cell"]')[3]
    expect(countCell).toHaveTextContent('3')
  })

  it('a removal wins over a refinement of the same term', async () => {
    const candidate = (over: Record<string, unknown>) => ({
      kind: 'add',
      source_term: '',
      term: '',
      translation: '',
      note: '',
      reason: '',
      count: 0,
      current_translation: '',
      current_note: '',
      ...over,
    })
    api({
      [`POST ${BASE}/glossary/recommend`]: {
        candidates: [
          candidate({ kind: 'refine', source_term: 'Fox', term: 'Fox', note: 'new note', reason: 'r', count: 2, current_translation: 'Raposa' }),
          candidate({ kind: 'remove', source_term: 'Fox', term: 'Fox', reason: 'r', count: 2, current_translation: 'Raposa' }),
        ],
      },
    })
    const { sheet } = await openSheet()
    const term = (n: number) => within(sheet).getByLabelText(`Term ${n}`) as HTMLInputElement

    fireEvent.click(within(sheet).getByRole('button', { name: 'Refine glossary' }))
    const dialog = await screen.findByRole('dialog', { name: 'Refine glossary' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Apply selected' }))

    expect(await screen.findByText(/Glossary refined: 1 removed\. Save to keep\./)).toBeInTheDocument()
    expect(term(1).value).toBe('grapes')
  })

  it('shows the load error', async () => {
    api({ [`GET ${BASE}/glossary`]: () => jsonResponse(500, { error: { code: 'internal', message: 'disk on fire' } }) })
    renderApp('/books/three-fables')
    fireEvent.click(await screen.findByRole('button', { name: 'Glossary and style' }))
    const sheet = await screen.findByRole('dialog', { name: 'Glossary and style' })
    expect(await within(sheet).findByRole('alert')).toHaveTextContent('The glossary could not be loaded: disk on fire')
  })
})
