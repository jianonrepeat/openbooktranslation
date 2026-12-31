import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useLocale } from '@/i18n'
import type { BlockOut, ProjectOut } from '@/lib/api/types'
import { mockApi, renderApp, resetStores } from '@/lib/testing/app'
import { MockEventSource } from '@/lib/testing/mockEventSource'
import { block, counts, finding, job, jsonResponse, project, summary } from '@/lib/testing/fixtures'
import { useReviewStore } from './reviewStore'

/** IntersectionObserver for jsdom: the test says which placeholder comes into view. */
class FakeObserver {
  static all: FakeObserver[] = []
  readonly elements = new Set<Element>()
  readonly callback: IntersectionObserverCallback
  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback
    FakeObserver.all.push(this)
  }
  observe(el: Element) {
    this.elements.add(el)
  }
  unobserve(el: Element) {
    this.elements.delete(el)
  }
  disconnect() {
    this.elements.clear()
  }
  takeRecords() {
    return []
  }
}

/** Scroll a chapter's placeholder into view. */
function reach(idx: number) {
  const el = document.querySelector(`[data-chapter="${idx}"]`)
  expect(el).not.toBeNull()
  for (const io of FakeObserver.all)
    if (io.elements.has(el!))
      act(() => io.callback([{ target: el!, isIntersecting: true } as unknown as IntersectionObserverEntry], io as unknown as IntersectionObserver))
}

const SLUG = 'three-fables'
const BASE = `/api/projects/${SLUG}`

/** The server's blocks, per chapter. */
let stored: Record<number, BlockOut[]>

function listBlocks(request: Request) {
  const url = new URL(request.url)
  const idx = Number(url.pathname.split('/')[5])
  const q = url.searchParams
  const status = q.get('status')
  const check = q.get('check')
  const revised = q.get('revised')
  const includeDismissed = q.get('include_dismissed') === 'true'
  const matching = (stored[idx] ?? []).filter(
    (b) =>
      (!status || b.status === status) &&
      // The server leaves dismissed findings out of the check match unless include_dismissed.
      (!check || b.findings.some((f) => (includeDismissed || !f.dismissed) && (check === 'any' || f.check === check))) &&
      (!revised || b.revision != null),
  )
  const offset = Number(q.get('offset') ?? 0)
  const limit = Number(q.get('limit') ?? 100)
  return { items: matching.slice(offset, offset + limit), total: matching.length, offset, limit }
}

function allFindings() {
  const items = Object.values(stored)
    .flat()
    .flatMap((b) => b.findings.filter((f) => !f.dismissed))
  return { items, total: items.length, offset: 0, limit: 500, summary: { total: items.length, blocks: 0, by_check: {}, by_severity: {} }, chapters: 0 }
}

const find = (id: string) =>
  Object.values(stored)
    .flat()
    .find((b) => b.id === id)!

function put(next: BlockOut) {
  stored[next.document_idx] = stored[next.document_idx].map((b) => (b.id === next.id ? next : b))
  return next
}

function book(): ProjectOut {
  const doc0 = counts({ pending: 0, done: 4, failed: 1, total: 5 })
  const doc1 = counts({ pending: 0, done: 4, edited: 1, total: 5 })
  const base = project()
  return project({
    progress: counts({ pending: 0, done: 8, failed: 1, edited: 1, total: 10 }),
    engine: { id: 'fake', model: 'm' },
    findings: { total: 1, blocks: 1, by_check: { glossary: 1 }, by_severity: { warning: 1 } },
    documents: [
      { ...base.documents[0], progress: doc0 },
      { ...base.documents[1], progress: doc1 },
    ],
  })
}

/** Routes of a translated two-chapter book; `extra` adds or replaces some. */
function serve(extra: Record<string, unknown> = {}) {
  return mockApi({
    'GET /api/projects': [summary()],
    [`GET ${BASE}`]: book(),
    [`GET ${BASE}/documents/0/blocks`]: listBlocks,
    [`GET ${BASE}/documents/1/blocks`]: listBlocks,
    [`GET ${BASE}/findings`]: allFindings,
    [`GET ${BASE}/verifications`]: () => ({ items: [], total: 0, offset: 0, limit: 500 }),
    'GET /api/engines': [{ id: 'fake', display_name: 'Fake engine', subscription_based: false, setup_hint: '', capabilities: {} }],
    'GET /api/engines/fake/models': {
      engine: 'fake',
      models: [
        { id: 'm', display_name: 'Model M', default: true },
        { id: 'big', display_name: 'Big model', default: false },
      ],
      unavailable_reason: null,
    },
    ...extra,
  })
}

const paragraph = (id: string) => document.getElementById(`block-${id}`)!
const query = (request: Request) => Object.fromEntries(new URL(request.url).searchParams)
const body = async (request: Request) => JSON.parse(await request.text()) as Record<string, unknown>

async function openReview() {
  const view = renderApp(`/books/${SLUG}/review`)
  await screen.findByRole('navigation', { name: 'Chapters' })
  reach(0)
  await waitFor(() => expect(paragraph('0000-00000')).toBeInTheDocument())
  return view
}

beforeEach(() => {
  resetStores()
  FakeObserver.all = []
  vi.stubGlobal('IntersectionObserver', FakeObserver)
  vi.stubGlobal('EventSource', MockEventSource)
  MockEventSource.reset()
  stored = {
    0: [
      block(0),
      block(1, { findings: [finding('0000-00001')] }),
      block(2, { status: 'failed', translation: null, error: 'The engine refused this paragraph.' }),
      block(3),
      block(4),
    ],
    1: [
      block(0, {}, 1),
      block(1, { status: 'edited' }, 1),
      block(
        2,
        {
          revision: {
            old_text: 'A raposa viu as uvas.',
            new_text: 'A raposa avistou as uvas.',
            job_id: 1,
            engine: 'fake',
            model: 'm',
            created_at: '2026-12-04T10:00:00Z',
            category: 'mistranslation',
            severity: 'minor',
            reason: 'Avistar é mais preciso.',
          },
          translation: 'A raposa avistou as uvas.',
          spans: [],
        },
        1,
      ),
      block(3, {}, 1),
      block(4, {}, 1),
    ],
  }
})

afterEach(() => {
  toast.dismiss()
  vi.unstubAllGlobals()
})

describe('Review', () => {
  it('shows the book side by side, chapter by chapter, with what needs attention', async () => {
    serve()
    const { user } = await openReview()
    const rail = screen.getByRole('navigation', { name: 'Chapters' })
    expect(rail).toHaveTextContent('9 of 10 paragraphs translated')
    // Chapter One: a failed paragraph and one with a finding.
    await waitFor(() => expect(within(rail).getByRole('button', { name: /One/ })).toHaveTextContent('2 need attention'))
    expect(within(rail).getByRole('button', { name: /Two/ })).toHaveTextContent('Nothing to fix')
    expect(screen.getByRole('status')).toHaveTextContent('10 paragraphs · 2 need attention')

    const flagged = paragraph('0000-00001')
    expect(within(flagged).getByText('raposa')).toBeInTheDocument()
    expect(within(flagged).getByText('Glossary')).toBeInTheDocument()
    expect(within(paragraph('0000-00002')).getByText('Not translated')).toBeInTheDocument()

    // Selecting shows the finding in readers' words.
    await user.click(flagged)
    expect(within(flagged).getByText(/“fox” should be translated as “raposa”/)).toBeInTheDocument()
    expect(within(flagged).getByText('Fake engine · Model M')).toBeInTheDocument()

    // Keyboard: J and K move, N goes to the next issue.
    await user.keyboard('j')
    expect(paragraph('0000-00002')).toHaveAttribute('aria-current', 'true')
    expect(within(paragraph('0000-00002')).getByText(/The engine refused this paragraph/)).toBeInTheDocument()
    await user.keyboard('k')
    expect(paragraph('0000-00001')).toHaveAttribute('aria-current', 'true')
    await user.keyboard('n')
    expect(paragraph('0000-00002')).toHaveAttribute('aria-current', 'true')
    await user.keyboard('/')
    expect(screen.getByRole('searchbox', { name: 'Search the text' })).toHaveFocus()
  })

  it('loads a chapter page by page as the list scrolls', async () => {
    const server = serve()
    useReviewStore.setState({ pageSize: 2 })
    renderApp(`/books/${SLUG}/review`)
    await screen.findByRole('navigation', { name: 'Chapters' })
    // Nothing loads until a chapter comes into view.
    expect(server.calls(`GET ${BASE}/documents/0/blocks`)).toHaveLength(0)

    reach(0)
    await waitFor(() => expect(paragraph('0000-00001')).toBeInTheDocument())
    expect(document.getElementById('block-0000-00002')).toBeNull()
    expect(query(server.calls(`GET ${BASE}/documents/0/blocks`)[0])).toEqual({ offset: '0', limit: '2' })

    reach(0)
    await waitFor(() => expect(paragraph('0000-00003')).toBeInTheDocument())
    expect(query(server.calls(`GET ${BASE}/documents/0/blocks`)[1])).toEqual({ offset: '2', limit: '2' })

    // The keyboard way: the placeholder's button.
    fireEvent.click(await screen.findByRole('button', { name: 'Show more (1 left)' }))
    await waitFor(() => expect(paragraph('0000-00004')).toBeInTheDocument())
    expect(query(server.calls(`GET ${BASE}/documents/0/blocks`)[2])).toEqual({ offset: '4', limit: '2' })
    expect(document.querySelector('[data-chapter="0"]')).toBeNull()
    expect(server.calls(`GET ${BASE}/documents/1/blocks`)).toHaveLength(0)
  })

  it('lands on a chapter picked in the rail and holds it at the top while pages load above', async () => {
    const server = serve()
    useReviewStore.setState({ pageSize: 2 })
    const scrolled: Element[] = []
    vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(function (this: Element) {
      scrolled.push(this)
    })
    const { user } = renderApp(`/books/${SLUG}/review`)
    const rail = await screen.findByRole('navigation', { name: 'Chapters' })
    const two = screen.getByRole('region', { name: 'Two' })

    await user.click(within(rail).getByRole('button', { name: /Two/ }))
    expect(scrolled[0]).toBe(two)
    expect(within(rail).getByRole('button', { name: /Two/ })).toHaveAttribute('aria-current', 'location')
    // The chapter's first page loads at once, without waiting for the observer.
    await waitFor(() => expect(paragraph('0001-00001')).toBeInTheDocument())
    expect(query(server.calls(`GET ${BASE}/documents/1/blocks`)[0])).toEqual({ offset: '0', limit: '2' })
    // Loading the page changed the layout: still there, and nowhere else.
    expect(scrolled.every((el) => el === two)).toBe(true)

    // A page of the chapter above loads and pushes it down: it goes back to the top.
    scrolled.length = 0
    reach(0)
    await waitFor(() => expect(paragraph('0000-00001')).toBeInTheDocument())
    expect(scrolled).toContain(two)
    expect(scrolled.every((el) => el === two)).toBe(true)

    // The person scrolls: the next page above does not move the list any more.
    fireEvent.wheel(screen.getByTestId('review-list'))
    scrolled.length = 0
    reach(0)
    await waitFor(() => expect(paragraph('0000-00003')).toBeInTheDocument())
    expect(scrolled).toEqual([])
  })

  it('keeps the picked chapter marked in the rail until the list is moved or settles', async () => {
    serve()
    const scrolled: Element[] = []
    vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(function (this: Element) {
      scrolled.push(this)
    })
    const { user } = await openReview()
    const rail = screen.getByRole('navigation', { name: 'Chapters' })
    const list = screen.getByTestId('review-list')
    const one = () => within(rail).getByRole('button', { name: /One/ })
    const two = () => within(rail).getByRole('button', { name: /Two/ })
    // jsdom has no layout: every section is at the top, so the scroll spy names the last one.
    fireEvent.scroll(list)
    await waitFor(() => expect(two()).toHaveAttribute('aria-current', 'location'))

    // Picked, chapter One stays marked through the scroll events the jump itself causes.
    await user.click(one())
    expect(scrolled[0]).toBe(screen.getByRole('region', { name: 'One' }))
    fireEvent.scroll(list)
    await new Promise((resolve) => requestAnimationFrame(resolve))
    expect(one()).toHaveAttribute('aria-current', 'location')

    // A turn of the wheel lets go: the scroll spy follows the list again.
    fireEvent.wheel(list)
    fireEvent.scroll(list)
    await waitFor(() => expect(two()).toHaveAttribute('aria-current', 'location'))

    // So does a key that moves the list...
    await user.click(one())
    fireEvent.scroll(list)
    await new Promise((resolve) => requestAnimationFrame(resolve))
    expect(one()).toHaveAttribute('aria-current', 'location')
    fireEvent.keyDown(list, { key: 'PageDown' })
    fireEvent.scroll(list)
    await waitFor(() => expect(two()).toHaveAttribute('aria-current', 'location'))

    // ...and a moment without changes.
    await user.click(one())
    const later = performance.now() + 60_000
    vi.spyOn(performance, 'now').mockReturnValue(later)
    fireEvent.scroll(list)
    await waitFor(() => expect(two()).toHaveAttribute('aria-current', 'location'))
  })

  it('dims the chapters a filter leaves empty, and does not jump to them', async () => {
    const server = serve()
    const scrollIntoView = vi.spyOn(Element.prototype, 'scrollIntoView')
    const { user } = await openReview()
    const rail = screen.getByRole('navigation', { name: 'Chapters' })
    await waitFor(() => expect(within(rail).getByRole('button', { name: /One/ })).toHaveTextContent('2 need attention'))

    await user.click(screen.getByRole('radio', { name: /Needs attention/ }))
    const two = within(rail).getByRole('button', { name: /Two/ })
    expect(two).toHaveAttribute('aria-disabled', 'true')
    expect(two).toHaveAccessibleName(/Nothing here matches what the list shows/)
    expect(within(rail).getByRole('button', { name: /One/ })).not.toHaveAttribute('aria-disabled')

    scrollIntoView.mockClear()
    await user.click(two)
    expect(scrollIntoView).not.toHaveBeenCalled()
    expect(two).not.toHaveAttribute('aria-current')
    expect(server.calls(`GET ${BASE}/documents/1/blocks`)).toHaveLength(0)

    // Back to everything: it is a place to go again.
    await user.click(screen.getByRole('radio', { name: 'All' }))
    expect(within(rail).getByRole('button', { name: /Two/ })).not.toHaveAttribute('aria-disabled')
  })

  it('edits with the chip editor, shows the server’s problems, saves and undoes', async () => {
    let refuse = true
    const server = serve({
      [`PATCH ${BASE}/blocks/0000-00003`]: async (request: Request) => {
        const { text } = await body(request)
        if (refuse) {
          refuse = false
          return jsonResponse(422, {
            error: {
              code: 'invalid_placeholders',
              message: 'bad nesting',
              problems: [{ kind: 'bad_nesting', n: 1, message: 'placeholder ⟦1⟧ is not nested properly' }],
            },
          })
        }
        return put({ ...find('0000-00003'), translation: text as string, status: 'edited' })
      },
    })
    const { user } = await openReview()
    await user.click(paragraph('0000-00003'))
    await user.keyboard('{Enter}')
    const editor = await screen.findByRole('textbox', { name: 'Translation' })
    expect(editor.querySelectorAll('.chip')).toHaveLength(2)
    const save = screen.getByRole('button', { name: /^Save/ })
    expect(save).toBeDisabled()

    // Removing a chip is caught before saving; the missing chip can be put back with a click.
    editor.lastChild!.after(document.createTextNode(' de novo'))
    fireEvent.input(editor)
    const range = document.createRange()
    range.setStart(editor.childNodes[1].nextSibling!, 0)
    range.collapse(true)
    document.getSelection()!.removeAllRanges()
    document.getSelection()!.addRange(range)
    fireEvent.keyDown(editor, { key: 'Backspace' })
    expect(screen.getByText(/Missing formatting/)).toBeInTheDocument()
    expect(save).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'Insert start of em' }))
    await waitFor(() => expect(screen.queryByText(/Missing formatting/)).toBeNull())
    expect(save).toBeEnabled()

    // The server can still refuse: its problems show under the editor.
    await user.click(save)
    expect(await screen.findByText(/The “em” markers overlap another formatting span/)).toBeInTheDocument()
    expect(editor).toHaveAttribute('aria-invalid', 'true')
    expect(server.calls(`PATCH ${BASE}/blocks/0000-00003`)).toHaveLength(1)

    await user.click(save)
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'Translation' })).toBeNull())
    const saved = (await body(server.calls(`PATCH ${BASE}/blocks/0000-00003`)[1])).text as string
    expect(saved).toMatch(/de novo/)
    expect(within(paragraph('0000-00003')).getByText('Edited by you')).toBeInTheDocument()

    // Undo puts the earlier translation back.
    const done = await screen.findByText('Edit saved')
    await user.click(within(done.closest('[data-sonner-toast]')!).getByRole('button', { name: 'Undo' }))
    await waitFor(() => expect(server.calls(`PATCH ${BASE}/blocks/0000-00003`)).toHaveLength(3))
    expect(await body(server.calls(`PATCH ${BASE}/blocks/0000-00003`)[2])).toEqual({ text: 'A ⟦1⟧raposa⟦/1⟧ correu 3.' })
  })

  it('marks a finding as fine and undoes it', async () => {
    const dismissed = (on: boolean) => {
      const b = find('0000-00001')
      return put({ ...b, findings: b.findings.map((f) => ({ ...f, dismissed: on })) })
    }
    const server = serve({
      [`PUT ${BASE}/blocks/0000-00001/dismissals/1`]: () => dismissed(true),
      [`DELETE ${BASE}/blocks/0000-00001/dismissals/1`]: () => dismissed(false),
    })
    const { user } = await openReview()
    const rail = screen.getByRole('navigation', { name: 'Chapters' })
    await waitFor(() => expect(within(rail).getByRole('button', { name: /One/ })).toHaveTextContent('2 need attention'))

    await user.click(paragraph('0000-00001'))
    await user.click(within(paragraph('0000-00001')).getByRole('button', { name: 'Mark as fine' }))
    expect(await within(paragraph('0000-00001')).findByText('Glossary marked as fine')).toBeInTheDocument()
    expect(server.calls(`PUT ${BASE}/blocks/0000-00001/dismissals/1`)).toHaveLength(1)
    expect(within(rail).getByRole('button', { name: /One/ })).toHaveTextContent('1 need attention')

    const note = await screen.findByText('Marked “Glossary” as fine')
    await user.click(within(note.closest('[data-sonner-toast]')!).getByRole('button', { name: 'Undo' }))
    await waitFor(() => expect(server.calls(`DELETE ${BASE}/blocks/0000-00001/dismissals/1`)).toHaveLength(1))
    expect(await within(paragraph('0000-00001')).findByRole('button', { name: 'Mark as fine' })).toBeInTheDocument()
    expect(within(rail).getByRole('button', { name: /One/ })).toHaveTextContent('2 need attention')
  })

  it('shows a finding the review marked as fine, with its reason, and undoes it', async () => {
    const dismissal = { by: 'review' as const, reason: 'Here “Fox” is the animal.', engine: 'fake', model: 'm', job_id: 1, created_at: '2026-12-04T10:00:00Z' }
    stored[0][1] = block(1, { findings: [{ ...finding('0000-00001'), dismissed: true, dismissal }] })
    const server = serve({
      [`DELETE ${BASE}/blocks/0000-00001/dismissals/1`]: () => {
        const b = find('0000-00001')
        return put({ ...b, findings: b.findings.map((f) => ({ ...f, dismissed: false, dismissal: null })) })
      },
    })
    const { user } = await openReview()
    const row = paragraph('0000-00001')
    expect(within(row).getByText('Confirmed by the review')).toBeInTheDocument()

    await user.click(row)
    expect(await within(row).findByText('Glossary marked as fine by the review')).toBeInTheDocument()
    expect(within(row).getByText('Here “Fox” is the animal.')).toBeInTheDocument()
    expect(within(row).getByText(/^Fake engine · Model M · /)).toBeInTheDocument()

    await user.click(within(row).getByRole('button', { name: 'Undo' }))
    await waitFor(() => expect(server.calls(`DELETE ${BASE}/blocks/0000-00001/dismissals/1`)).toHaveLength(1))
    expect(await within(row).findByRole('button', { name: 'Mark as fine' })).toBeInTheDocument()
    expect(within(row).queryByText('Here “Fox” is the animal.')).not.toBeInTheDocument()
  })

  it('unmarks every finding marked fine from the listing, without re-fetching blocks', async () => {
    const userDismissal = { by: 'user' as const, reason: null, engine: null, model: null, job_id: null, created_at: '2026-12-04T10:00:00Z' }
    const reviewDismissal = { by: 'review' as const, reason: 'ok', engine: 'fake', model: 'm', job_id: 1, created_at: '2026-12-04T10:00:00Z' }
    stored[0][1] = block(1, {
      findings: [
        { ...finding('0000-00001'), id: 11, dismissed: true, dismissal: userDismissal },
        { ...finding('0000-00001'), id: 12, check: 'artifacts' as const, message: 'leaked JSON', dismissed: true, dismissal: userDismissal },
      ],
    })
    stored[0][0] = block(0, { findings: [{ ...finding('0000-00000'), id: 13, dismissed: true, dismissal: reviewDismissal }] })
    const unmark = (id: number) => () => {
      const b = find('0000-00001')
      return put({ ...b, findings: b.findings.map((f) => (f.id === id ? { ...f, dismissed: false, dismissal: null } : f)) })
    }
    const server = serve({
      [`DELETE ${BASE}/blocks/0000-00001/dismissals/11`]: unmark(11),
      [`DELETE ${BASE}/blocks/0000-00001/dismissals/12`]: unmark(12),
    })
    const { user } = await openReview()

    await user.click(screen.getByRole('radio', { name: /Fine/ }))
    await user.click(screen.getByRole('button', { name: 'Unmark all as fine' }))

    expect(await screen.findByText('Re-opened 2 findings.')).toBeInTheDocument()
    expect(server.calls(`DELETE ${BASE}/blocks/0000-00001/dismissals/11`)).toHaveLength(1)
    expect(server.calls(`DELETE ${BASE}/blocks/0000-00001/dismissals/12`)).toHaveLength(1)
    // The review's dismissal is not this button's business, and the listing pages already
    // carried the findings: no per-block re-fetch.
    expect(server.calls(`DELETE ${BASE}/blocks/0000-00000/dismissals/13`)).toHaveLength(0)
    expect(server.calls(`GET ${BASE}/blocks/0000-00001`)).toHaveLength(0)
  })

  it('undoes all confirmations, counting findings, not blocks', async () => {
    const reviewDismissal = { by: 'review' as const, reason: 'ok', engine: 'fake', model: 'm', job_id: 1, created_at: '2026-12-04T10:00:00Z' }
    const userDismissal = { by: 'user' as const, reason: null, engine: null, model: null, job_id: null, created_at: '2026-12-04T10:00:00Z' }
    stored[0][1] = block(1, {
      findings: [
        { ...finding('0000-00001'), id: 11, dismissed: true, dismissal: reviewDismissal },
        { ...finding('0000-00001'), id: 12, check: 'artifacts' as const, message: 'leaked JSON', dismissed: true, dismissal: reviewDismissal },
      ],
    })
    stored[1][0] = block(0, { findings: [{ ...finding('0001-00000'), id: 13, dismissed: true, dismissal: reviewDismissal }] }, 1)
    stored[1][1] = block(1, { findings: [{ ...finding('0001-00001'), id: 14, dismissed: true, dismissal: userDismissal }] }, 1)
    const reopen = (blockId: string, id: number) => () => {
      const b = find(blockId)
      return put({ ...b, findings: b.findings.map((f) => (f.id === id ? { ...f, dismissed: false, dismissal: null } : f)) })
    }
    const server = serve({
      [`DELETE ${BASE}/blocks/0000-00001/dismissals/11`]: reopen('0000-00001', 11),
      [`DELETE ${BASE}/blocks/0000-00001/dismissals/12`]: reopen('0000-00001', 12),
      [`DELETE ${BASE}/blocks/0001-00000/dismissals/13`]: reopen('0001-00000', 13),
    })
    const { user } = await openReview()

    await user.click(screen.getByRole('radio', { name: /Confirmed by review/ }))
    await user.click(screen.getByRole('button', { name: 'Undo all confirmations' }))

    expect(await screen.findByText('Re-opened 3 findings.')).toBeInTheDocument()
    expect(server.calls(`DELETE ${BASE}/blocks/0001-00001/dismissals/14`)).toHaveLength(0)
  })

  it('undoes a fine from the toast even after a QA rerun gave the finding a new id', async () => {
    const userDismissal = { by: 'user' as const, reason: null, engine: null, model: null, job_id: null, created_at: '2026-12-04T10:00:00Z' }
    stored[0][1] = block(1, { findings: [{ ...finding('0000-00001'), id: 11 }] })
    const server = serve({
      [`PUT ${BASE}/blocks/0000-00001/dismissals/11`]: () => {
        const b = find('0000-00001')
        return put({ ...b, findings: b.findings.map((f) => ({ ...f, dismissed: true, dismissal: userDismissal })) })
      },
      [`GET ${BASE}/blocks/0000-00001`]: () => find('0000-00001'),
      // The real DELETE answers 200 with the block, a no-op when the id is gone: the stale
      // toast's undo of id 11 changes nothing; the recreated finding (99) is still dismissed.
      [`DELETE ${BASE}/blocks/0000-00001/dismissals/11`]: () => find('0000-00001'),
      [`DELETE ${BASE}/blocks/0000-00001/dismissals/99`]: () => {
        const b = find('0000-00001')
        return put({ ...b, findings: b.findings.map((f) => ({ ...f, id: 99, dismissed: false, dismissal: null })) })
      },
    })
    const { user } = await openReview()
    await user.click(paragraph('0000-00001'))
    await user.click(within(paragraph('0000-00001')).getByRole('button', { name: 'Mark as fine' }))
    await waitFor(() => expect(server.calls(`PUT ${BASE}/blocks/0000-00001/dismissals/11`)).toHaveLength(1))
    const note = await screen.findByText(/Marked .Glossary. as fine/)

    // The rerun happens while the toast is up: the block's finding now has id 99.
    stored[0][1] = block(1, { findings: [{ ...finding('0000-00001'), id: 99, dismissed: true, dismissal: userDismissal }] })
    await user.click(within(note.closest('[data-sonner-toast]')!).getByRole('button', { name: 'Undo' }))

    await waitFor(() => expect(server.calls(`DELETE ${BASE}/blocks/0000-00001/dismissals/99`)).toHaveLength(1))
  })

  it('retranslates with a note and another model, and asks before replacing an edit', async () => {
    const server = serve({
      [`POST ${BASE}/blocks/0000-00000/retranslate`]: () => ({
        block: put({ ...find('0000-00000'), translation: 'A ⟦1⟧raposa⟦/1⟧ fugiu.', model: 'big' }),
        job: { id: 2, status: 'completed' },
      }),
      [`POST ${BASE}/blocks/0001-00001/retranslate`]: () => ({
        block: put({ ...find('0001-00001'), translation: 'Outra vez.', status: 'done' }),
        job: { id: 3, status: 'completed' },
      }),
    })
    const { user } = await openReview()
    await user.click(paragraph('0000-00000'))
    await user.click(within(paragraph('0000-00000')).getByRole('button', { name: /^Retranslate/ }))
    const form = await screen.findByRole('form', { name: 'Retranslate' })
    await user.type(within(form).getByLabelText('Note for the engine'), 'Keep it informal.')
    await user.click(within(form).getByRole('combobox', { name: 'Model' }))
    await user.click(await screen.findByRole('option', { name: 'Big model' }))
    await user.click(within(form).getByRole('button', { name: 'Retranslate' }))

    await waitFor(() => expect(within(paragraph('0000-00000')).getByText(/fugiu/)).toBeInTheDocument())
    expect(await body(server.calls(`POST ${BASE}/blocks/0000-00000/retranslate`)[0])).toEqual({ force: false, note: 'Keep it informal.', model: 'big' })
    expect(await screen.findByText('Translated again')).toBeInTheDocument()

    // A paragraph edited by hand: ⌥R asks first, then sends `force`.
    reach(1)
    await waitFor(() => expect(paragraph('0001-00001')).toBeInTheDocument())
    await user.click(paragraph('0001-00001'))
    await user.keyboard('{Alt>}r{/Alt}')
    const ask = await screen.findByRole('form', { name: 'Retranslate' })
    expect(within(ask).getByText('This replaces your edit.')).toBeInTheDocument()
    expect(server.calls(`POST ${BASE}/blocks/0001-00001/retranslate`)).toHaveLength(0)
    await user.click(within(ask).getByRole('button', { name: 'Replace my edit' }))
    await waitFor(() => expect(server.calls(`POST ${BASE}/blocks/0001-00001/retranslate`)).toHaveLength(1))
    expect(await body(server.calls(`POST ${BASE}/blocks/0001-00001/retranslate`)[0])).toEqual({ force: true, note: null, model: null })
  })

  it('retranslates every paragraph that needs attention in one batch', async () => {
    const server = serve({
      [`POST ${BASE}/blocks/retranslate`]: () => ({
        blocks: [
          put({ ...find('0000-00001'), status: 'done', findings: [] }),
          put({ ...find('0000-00002'), status: 'done', translation: 'A ⟦1⟧raposa⟦/1⟧ correu 2.', error: null }),
        ],
        failed: [],
        error: null,
        job: job({ status: 'completed' }),
      }),
    })
    const { user } = await openReview()
    expect(screen.queryByRole('button', { name: /Retranslate all/ })).toBeNull()

    await user.click(screen.getByRole('radio', { name: /Needs attention/ }))
    reach(0)
    await waitFor(() => expect(paragraph('0000-00002')).toBeInTheDocument())
    await user.click(screen.getByRole('button', { name: /^Retranslate all/ }))

    await waitFor(() => expect(server.calls(`POST ${BASE}/blocks/retranslate`)).toHaveLength(1))
    expect(await body(server.calls(`POST ${BASE}/blocks/retranslate`)[0])).toEqual({
      block_ids: ['0000-00001', '0000-00002'],
      force: false,
    })
    expect(await screen.findByText('Retranslated 2 paragraphs.')).toBeInTheDocument()
    expect(await screen.findByText('Nothing needs attention')).toBeInTheDocument()
  })

  it('shows the Verify all button only on the Corrected filter', async () => {
    const server = serve({})
    const { user } = await openReview()
    expect(screen.queryByRole('button', { name: /Verify all/ })).toBeNull()

    await user.click(screen.getByRole('radio', { name: /Needs attention/ }))
    expect(screen.queryByRole('button', { name: /Verify all/ })).toBeNull()

    await user.click(screen.getByRole('radio', { name: /Corrected/ }))
    expect(screen.getByRole('button', { name: /Verify all/ })).toBeInTheDocument()
    expect(server.calls(`POST ${BASE}/blocks/verify`)).toHaveLength(0)
  })

  it('verifies every corrected paragraph in one batch', async () => {
    put({
      ...find('0000-00001'),
      revision: {
        old_text: 'x',
        new_text: 'y',
        job_id: 1,
        engine: 'fake',
        model: 'm',
        created_at: '2026-12-04T10:00:00Z',
        category: null,
        severity: null,
        reason: null,
      },
    })
    put({
      ...find('0000-00002'),
      revision: {
        old_text: 'x',
        new_text: 'y',
        job_id: 1,
        engine: 'fake',
        model: 'm',
        created_at: '2026-12-04T10:00:00Z',
        category: null,
        severity: null,
        reason: null,
      },
    })
    const server = serve({
      [`POST ${BASE}/blocks/verify`]: () => ({
        blocks: [
          put({
            ...find('0000-00001'),
            verification: { verdict: 'ok', reason: '', dismissed: false, dismissed_at: null, engine: 'fake', model: 'm', created_at: '2026-12-04T10:00:00Z' },
          }),
          put({
            ...find('0000-00002'),
            verification: {
              verdict: 'flagged',
              reason: 'muito literal',
              dismissed: false,
              dismissed_at: null,
              engine: 'fake',
              model: 'm',
              created_at: '2026-12-04T10:00:00Z',
            },
          }),
        ],
        failed: [],
        error: null,
      }),
    })
    const { user } = await openReview()
    await user.click(screen.getByRole('radio', { name: /Corrected/ }))
    await user.click(screen.getByRole('button', { name: /^Verify all/ }))

    await waitFor(() => expect(server.calls(`POST ${BASE}/blocks/verify`)).toHaveLength(1))
    expect(await screen.findByText('Verified 2 paragraphs: 1 flagged.')).toBeInTheDocument()
  })

  it('shows verify progress while the engine checks each corrected paragraph', async () => {
    put({
      ...find('0000-00001'),
      revision: {
        old_text: 'x',
        new_text: 'y',
        job_id: 1,
        engine: 'fake',
        model: 'm',
        created_at: '2026-12-04T10:00:00Z',
        category: null,
        severity: null,
        reason: null,
      },
    })
    put({
      ...find('0000-00002'),
      revision: {
        old_text: 'x',
        new_text: 'y',
        job_id: 1,
        engine: 'fake',
        model: 'm',
        created_at: '2026-12-04T10:00:00Z',
        category: null,
        severity: null,
        reason: null,
      },
    })
    let resolveVerify = () => {}
    const server = serve({
      [`POST ${BASE}/blocks/verify`]: () =>
        new Promise((resolve) => {
          resolveVerify = () => resolve({ blocks: [], failed: [], error: null })
        }),
    })
    const { user } = await openReview()
    await user.click(screen.getByRole('radio', { name: /Corrected/ }))
    await user.click(screen.getByRole('button', { name: /^Verify all/ }))

    await waitFor(() => expect(server.calls(`POST ${BASE}/blocks/verify`)).toHaveLength(1))

    const source = MockEventSource.last
    act(() => {
      source.emit('job.progress', {
        seq: 1,
        type: 'job.progress',
        project: SLUG,
        job_id: null,
        at: '2026-12-04T10:00:00Z',
        data: { done: 1, total: 2 },
      })
    })
    expect(await screen.findByText('1 of 2 paragraph')).toBeInTheDocument()
    expect(screen.getByText('50%')).toBeInTheDocument()

    act(() => {
      source.emit('job.progress', {
        seq: 2,
        type: 'job.progress',
        project: SLUG,
        job_id: null,
        at: '2026-12-04T10:00:01Z',
        data: { done: 2, total: 2 },
      })
    })
    expect(await screen.findByText('2 of 2 paragraphs')).toBeInTheDocument()
    expect(screen.getByText('100%')).toBeInTheDocument()

    resolveVerify()
    await waitFor(() => expect(screen.queryByText('1 of 2 paragraphs')).not.toBeInTheDocument())
    expect(await screen.findByText('No corrected paragraphs to verify.')).toBeInTheDocument()
  })

  it('tells the person when there is nothing to verify', async () => {
    const server = serve({
      [`POST ${BASE}/blocks/verify`]: () => ({ blocks: [], failed: [], error: null }),
    })
    const { user } = await openReview()
    await user.click(screen.getByRole('radio', { name: /Corrected/ }))
    await user.click(screen.getByRole('button', { name: /^Verify all/ }))

    await waitFor(() => expect(server.calls(`POST ${BASE}/blocks/verify`)).toHaveLength(1))
    expect(await screen.findByText('No corrected paragraphs to verify.')).toBeInTheDocument()
  })

  it('reports a partial verify failure and refreshes the book', async () => {
    stored[0][1] = put({
      ...find('0000-00001'),
      revision: {
        old_text: 'x',
        new_text: 'y',
        job_id: 1,
        engine: 'fake',
        model: 'm',
        created_at: '2026-12-04T10:00:00Z',
        category: null,
        severity: null,
        reason: null,
      },
    })
    const server = serve({
      [`POST ${BASE}/blocks/verify`]: () => ({
        blocks: [
          put({
            ...find('0000-00001'),
            verification: { verdict: 'ok', reason: '', dismissed: false, dismissed_at: null, engine: 'fake', model: 'm', created_at: '2026-12-04T10:00:00Z' },
          }),
        ],
        failed: ['0000-00002'],
        error: 'down',
      }),
    })
    const { user } = await openReview()
    const before = server.calls(`GET ${BASE}`).length
    await user.click(screen.getByRole('radio', { name: /Corrected/ }))
    await user.click(screen.getByRole('button', { name: /^Verify all/ }))

    expect(await screen.findByText('Verified 1 paragraph; 1 could not be verified.')).toBeInTheDocument()
    await waitFor(() => expect(server.calls(`GET ${BASE}`).length).toBe(before + 1))
  })

  it('disables the verify button while a job is running', async () => {
    serve({ [`GET ${BASE}`]: { ...book(), latest_job: job({ status: 'running' }) } })
    const { user } = await openReview()
    await user.click(screen.getByRole('radio', { name: /Corrected/ }))

    expect(screen.getByRole('button', { name: /^Verify all/ })).toBeDisabled()
  })

  it('retranslates the whole book ignoring the search, and asks before replacing edits', async () => {
    stored[1][1] = block(1, { status: 'edited', findings: [finding('0001-00001')] }, 1)
    const server = serve({
      [`POST ${BASE}/blocks/retranslate`]: () => ({
        blocks: [
          put({ ...find('0000-00001'), findings: [] }),
          put({ ...find('0000-00002'), status: 'done' }),
          put({ ...find('0001-00001'), status: 'done', findings: [] }),
        ],
        failed: [],
        error: null,
        job: job({ status: 'completed' }),
      }),
    })
    const { user } = await openReview()
    await user.click(screen.getByRole('radio', { name: /Needs attention/ }))
    await user.type(screen.getByRole('searchbox', { name: 'Search the text' }), 'nothing matches this')
    await user.click(screen.getByRole('button', { name: /^Retranslate all/ }))

    const dialog = await screen.findByRole('dialog', { name: 'Replace 1 edited paragraph?' })
    expect(within(dialog).getByText('Retranslating them replaces your edits.')).toBeInTheDocument()
    expect(server.calls(`POST ${BASE}/blocks/retranslate`)).toHaveLength(0)

    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Replace 1 edited paragraph?' })).toBeNull())
    expect(server.calls(`POST ${BASE}/blocks/retranslate`)).toHaveLength(0)

    await user.click(screen.getByRole('button', { name: /^Retranslate all/ }))
    const again = await screen.findByRole('dialog', { name: 'Replace 1 edited paragraph?' })
    await user.click(within(again).getByRole('button', { name: 'Replace and retranslate' }))
    await waitFor(() => expect(server.calls(`POST ${BASE}/blocks/retranslate`)).toHaveLength(1))
    expect(await body(server.calls(`POST ${BASE}/blocks/retranslate`)[0])).toEqual({
      block_ids: ['0000-00001', '0000-00002', '0001-00001'],
      force: true,
    })
  })

  it('reports a partial batch failure and refreshes the book', async () => {
    const server = serve({
      [`POST ${BASE}/blocks/retranslate`]: () => ({
        blocks: [put({ ...find('0000-00001'), findings: [] }), put({ ...find('0000-00002'), status: 'failed', error: 'down' })],
        failed: ['0000-00002'],
        error: 'down',
        job: job({ status: 'completed' }),
      }),
    })
    const { user } = await openReview()
    const before = server.calls(`GET ${BASE}`).length
    await user.click(screen.getByRole('radio', { name: /Needs attention/ }))
    await user.click(screen.getByRole('button', { name: /^Retranslate all/ }))

    expect(await screen.findByText('Retranslated 1 paragraph; 1 failed.')).toBeInTheDocument()
    await waitFor(() => expect(server.calls(`GET ${BASE}`).length).toBe(before + 1))
  })

  it('reports when a stale attention count has nothing left to retranslate', async () => {
    const emptyAttention = (request: Request) => {
      const q = query(request)
      if (q.check || q.status || q.verification) return { items: [], total: 0, offset: 0, limit: 500 }
      return listBlocks(request)
    }
    const server = serve({
      [`GET ${BASE}/documents/0/blocks`]: emptyAttention,
      [`GET ${BASE}/documents/1/blocks`]: emptyAttention,
    })
    const { user } = await openReview()
    await user.click(screen.getByRole('radio', { name: /Needs attention/ }))
    await user.click(screen.getByRole('button', { name: /^Retranslate all/ }))

    expect(await screen.findByText('Nothing needs attention now.')).toBeInTheDocument()
    expect(server.calls(`POST ${BASE}/blocks/retranslate`)).toHaveLength(0)
  })

  it('disables the batch button while a job is running', async () => {
    serve({ [`GET ${BASE}`]: { ...book(), latest_job: job({ status: 'running' }) } })
    const { user } = await openReview()
    await user.click(screen.getByRole('radio', { name: /Needs attention/ }))

    expect(screen.getByRole('button', { name: /^Retranslate all/ })).toBeDisabled()
  })

  it('filters on the server, searches, shows corrections as a diff and runs the checks', async () => {
    const server = serve({
      [`POST ${BASE}/qa`]: () => ({ checked: 9, findings: 2, flagged: 1, summary: { total: 2, blocks: 1, by_check: {}, by_severity: {} } }),
    })
    const { user } = await openReview()

    await user.click(screen.getByRole('radio', { name: /Needs attention/ }))
    reach(0)
    await waitFor(() => expect(paragraph('0000-00002')).toBeInTheDocument())
    expect(document.getElementById('block-0000-00000')).toBeNull()
    expect(paragraph('0000-00001')).toBeInTheDocument()
    const asked = server.calls(`GET ${BASE}/documents/0/blocks`).map(query)
    expect(asked).toContainEqual({ check: 'any', offset: '0', limit: '500' })
    expect(asked).toContainEqual({ status: 'failed', offset: '0', limit: '500' })
    // Chapter Two has nothing to fix: it is not even asked for.
    expect(server.calls(`GET ${BASE}/documents/1/blocks`)).toHaveLength(0)
    expect(screen.queryByRole('region', { name: 'Two' })).toBeNull()

    await user.click(screen.getByRole('radio', { name: /Corrected/ }))
    reach(1)
    await waitFor(() => expect(paragraph('0001-00002')).toBeInTheDocument())
    // The changes show in every corrected paragraph, without opening it.
    const changes = screen.getByRole('switch', { name: 'Show changes' })
    expect(changes).toBeChecked()
    expect(paragraph('0001-00002').querySelector('del')).toHaveTextContent('viu')
    expect(paragraph('0001-00002').querySelector('ins')).toHaveTextContent('avistou')
    // A paragraph can hide its own.
    await user.click(paragraph('0001-00002'))
    await user.click(within(paragraph('0001-00002')).getByRole('button', { name: 'Hide changes' }))
    expect(paragraph('0001-00002').querySelector('del')).toBeNull()
    await user.click(within(paragraph('0001-00002')).getByRole('button', { name: 'Show changes' }))
    expect(paragraph('0001-00002').querySelector('ins')).toHaveTextContent('avistou')
    // The switch turns them off for all.
    await user.click(changes)
    expect(changes).not.toBeChecked()
    expect(paragraph('0001-00002').querySelector('del')).toBeNull()
    expect(paragraph('0001-00002')).toHaveTextContent('avistou')

    await user.click(screen.getByRole('radio', { name: 'All' }))
    // "All" shows the corrected text as it is: the switch is only in the filters about fixes.
    expect(screen.queryByRole('switch', { name: 'Show changes' })).toBeNull()
    await user.type(screen.getByRole('searchbox', { name: 'Search the text' }), 'correu 4')
    await waitFor(() => expect(paragraph('0001-00004')).toBeInTheDocument())
    expect(paragraph('0000-00004')).toBeInTheDocument()
    expect(document.getElementById('block-0000-00003')).toBeNull()

    await user.click(screen.getByRole('button', { name: /Run checks/ }))
    expect(await screen.findByText('Checked 9 paragraphs: 2 findings in 1.')).toBeInTheDocument()
    expect(server.calls(`POST ${BASE}/qa`)).toHaveLength(1)
    await waitFor(() => expect(server.calls(`GET ${BASE}/findings`)).toHaveLength(2))
  })

  it('says when a paragraph the review corrected is still flagged', async () => {
    const revision = {
      old_text: 'A lebre correu.',
      new_text: 'A lebre correu muito.',
      job_id: 1,
      engine: 'fake',
      model: 'm',
      created_at: '2026-12-04T10:00:00Z',
      category: null,
      severity: null,
      reason: null,
    }
    stored[1][3] = block(3, { revision, translation: 'A lebre correu muito.', spans: [], findings: [finding('0001-00003', { check: 'meaning' })] }, 1)
    serve()
    const { user } = await openReview()
    reach(1)
    await waitFor(() => expect(paragraph('0001-00003')).toBeInTheDocument())

    // The other correction has nothing left to flag.
    expect(paragraph('0001-00002')).toHaveTextContent('Corrected')
    expect(paragraph('0001-00002')).not.toHaveTextContent('still flagged')
    expect(paragraph('0001-00003')).toHaveTextContent('Corrected by the review, still flagged')
    await user.click(paragraph('0001-00003'))
    expect(await within(paragraph('0001-00003')).findByText('Corrected by the review, still flagged')).toBeInTheDocument()

    // "Needs attention" shows what the review changed too, without opening the paragraph.
    await user.click(screen.getByRole('radio', { name: /Needs attention/ }))
    reach(1)
    await waitFor(() => expect(paragraph('0001-00003').querySelector('ins')).toHaveTextContent('muito'))
  })

  it('speaks the chosen language, and follows a change while open', async () => {
    useLocale.setState({ locale: 'es' })
    serve()
    const { user } = renderApp(`/books/${SLUG}/review`)
    const rail = await screen.findByRole('navigation', { name: 'Capítulos' })
    reach(0)
    await waitFor(() => expect(paragraph('0000-00002')).toBeInTheDocument())
    expect(rail).toHaveTextContent('9 de 10 párrafos traducidos')
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('10 párrafos · 2 requieren atención'))
    expect(within(paragraph('0000-00002')).getByText('Sin traducir')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /Requieren atención/ })).toBeInTheDocument()
    await user.click(paragraph('0000-00001'))
    expect(within(paragraph('0000-00001')).getByRole('button', { name: 'Marcar como correcto' })).toBeInTheDocument()

    // The rows are memoized: they still re-render in the new language.
    act(() => useLocale.setState({ locale: 'pt' }))
    expect(within(paragraph('0000-00002')).getByText('Não traduzido')).toBeInTheDocument()
    expect(within(paragraph('0000-00001')).getByRole('button', { name: 'Marcar como correto' })).toBeInTheDocument()
    expect(screen.getByRole('searchbox', { name: 'Buscar no texto' })).toBeInTheDocument()
    expect(rail).toHaveTextContent('9 de 10 parágrafos traduzidos')
  })

  it('has nothing to show before the translation starts', async () => {
    mockApi({
      'GET /api/projects': [summary()],
      [`GET ${BASE}`]: project({ progress: counts() }),
      [`GET ${BASE}/findings`]: allFindings,
    })
    renderApp(`/books/${SLUG}/review`)
    expect(await screen.findByText('Nothing to review yet')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Translate this book' })).toHaveAttribute('href', `/books/${SLUG}`)
  })
})
