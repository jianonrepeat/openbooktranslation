# Batch Retranslate for Needs Attention Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a **Retranslate all** button to Review's Needs attention view that retranslates every paragraph needing attention in the whole book as one backend job, asking before replacing manual edits.

**Architecture:** A new `POST /api/projects/{slug}/blocks/retranslate` route accepts a list of block IDs and calls the existing `JobManager.retranslate`, which now chunks the selected blocks with the pipeline's `chunk_tokens`. The Review toolbar collects attention block IDs across all chapters through existing filtered listings, confirms when edited blocks are included, updates the review store from the response, and toasts done/failed counts.

**Tech Stack:** Python 3.12 / FastAPI / pydantic v2 / pytest; React 19 / TypeScript / Zustand / shadcn/ui / Vitest / Playwright; openapi-typescript generated client.

**Spec:** `docs/superpowers/specs/2026-12-21-batch-retranslate-needs-attention-design.md`

## Global Constraints

- Everything in the repository is written in English: code, identifiers, comments, docs, commit messages.
- Web UI text lives in typed catalogs in `web/src/i18n/messages/`; add every new key to English, Portuguese (Brazil) and Spanish in the same change. Never hard-code UI text in components.
- Local only: no network calls or real LLM calls in the default test suite; use the fake engine/mocks.
- Never read, log, store or return credentials.
- Tests are mandatory; keep the coverage gate (≥ 85% branch coverage on `src/`) green. Do not weaken tests.
- No new dependencies; no AGPL/GPL dependencies.
- `pyright` strict for `src/`, ruff formatting/lint, `pnpm -C web lint` and `pnpm -C web check` must pass.
- Regenerate `web/src/lib/api/openapi.json` and `schema.d.ts` after API changes; a Vitest schema test fails while stale.

## Review Focus

- A batch includes hand-edited paragraphs -> the UI must ask before replacing them and send `force: true` only after confirmation.
- Attention paragraphs span chapters not loaded yet, or a search narrows the visible list -> the batch must still cover the whole book's needs-attention paragraphs, ignoring search and loaded pages.
- Some blocks fail while others succeed -> API returns 200 with `failed`/`error`, successful blocks are updated in the UI, and a partial-failure toast is shown; failure refreshes state.
- A long attention list exceeds one request's token budget -> the retranslate job chunks it into several engine requests inside one job and aggregates done/failed.
- Clicking when the stored count is stale and no block needs attention anymore -> no POST, a "Nothing needs attention now." toast, and the button returns to idle.
- A job is already running -> the button is disabled, and the API refuses with `409 job_running`.

---

### Task 1: Chunk blocks inside a retranslate job

**Files:**
- Modify: `src/openbooktranslation/pipeline/jobs.py`
- Test: `tests/integration/pipeline/test_jobs_lock_retranslate.py`

**Interfaces:**
- Consumes: `make_chunks` from `openbooktranslation.pipeline.chunker`; existing `TranslateStage.run_chunk`, `config.stages.translate.chunk_tokens`, `RetranslateOutcome(job, done, failed, error)`.
- Produces: `JobManager.retranslate(project, block_ids, *, force=False, timeout=None, notes=None, model=None)` unchanged signature; `_retranslate` now processes `make_chunks(sorted_blocks, chunk_tokens)` and returns aggregated `done`, `failed`, first failure `error`.

- [x] **Step 1: Write the failing test** in `tests/integration/pipeline/test_jobs_lock_retranslate.py`

```python
async def test_retranslate_chunks_a_long_batch_into_several_requests(
    md_project: Project, make_manager: ManagerFactory
) -> None:
    await translated(md_project, make_manager)
    configure(md_project, chunk_tokens=1)
    engine = HookEngine(prefix="[v2] ")
    manager = make_manager(engine)

    outcome = await manager.retranslate(md_project, [BOLD, PLAIN])

    assert [req.block_ids for req in engine.log] == [[BOLD], [PLAIN]]
    assert outcome.done == [BOLD, PLAIN]
    assert outcome.failed == []
    assert outcome.error is None
    assert outcome.job.status is JobStatus.COMPLETED
    assert outcome.job.config["blocks"] == [BOLD, PLAIN]
    assert (await md_project.repo.get_translation(BOLD)).text == "[v2] Alpha ⟦1⟧bold⟦/1⟧ word."
    assert (await md_project.repo.get_translation(PLAIN)).text == "[v2] Beta paragraph."
```

Import `configure` from `.conftest` in that test module.

- [x] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/integration/pipeline/test_jobs_lock_retranslate.py::test_retranslate_chunks_a_long_batch_into_several_requests -q --no-cov`
Expected: FAIL because `retranslate` sends both blocks in one request (`[[BOLD, PLAIN]]`).

- [x] **Step 3: Implement chunking in `_retranslate` in `src/openbooktranslation/pipeline/jobs.py`**

- Import `make_chunks` from `openbooktranslation.pipeline.chunker` (remove unused `Chunk` import if no longer referenced).
- In `_retranslate`, keep building one `TranslateStage`. Sort the `blocks` list by `(block.document_idx, block.seq)` before chunking, then:
  - `done: list[str] = []`, `failed: list[str] = []`, `error: str | None = None`.
  - Loop `for chunk in make_chunks(ordered, config.stages.translate.chunk_tokens):` and `chunk_outcome = await stage.run_chunk(chunk)`.
  - Extend `done` and `failed`; on the first chunk with `chunk_outcome.failed`, read `error = (await repo.get_block(chunk_outcome.failed[0])).error`.
  - After all chunks, mark the job `COMPLETED`, emit `job.completed`, and return `RetranslateOutcome(job=record, done=done, failed=failed, error=error)`.
- Leave the existing `except Exception` cleanup/fail behavior around the whole loop, and preserve `job.started`/`job.completed` event shape.

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/integration/pipeline/test_jobs_lock_retranslate.py -q --no-cov`
Expected: PASS (all existing retranslate tests plus the new chunking test).

- [x] **Step 5: Commit**

```bash
git add src/openbooktranslation/pipeline/jobs.py tests/integration/pipeline/test_jobs_lock_retranslate.py
git commit -m "feat(pipeline): chunk blocks in a retranslation job"
```

---

### Task 2: Batch retranslate HTTP route and generated API types

**Files:**
- Modify: `src/openbooktranslation/server/schemas.py`
- Modify: `src/openbooktranslation/server/routers/blocks.py`
- Modify: `web/src/lib/api/openapi.json` (generated)
- Modify: `web/src/lib/api/schema.d.ts` (generated)
- Test: `tests/api/test_blocks_edit.py`

**Interfaces:**
- Consumes: `JobManager.retranslate` (Task 1), `recheck(project, block_ids)`, `blocks_out(project, blocks)`, `JobOut.of(outcome.job)`, `RetranslateIn`.
- Produces:
  - `RetranslateBlocksIn(RetranslateIn)` with `block_ids: list[str] = Field(min_length=1)`.
  - `RetranslateBlocksOut(BaseModel)` with `blocks: list[BlockOut]`, `failed: list[str]`, `error: str | None = None`, `job: JobOut`.
  - `POST /api/projects/{slug}/blocks/retranslate` returning `RetranslateBlocksOut`.

- [x] **Step 1: Write failing API tests** in `tests/api/test_blocks_edit.py`

```python
async def test_retranslate_blocks_translates_every_listed_block_in_one_job(
    api: Api, tmp_path: Path
) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    api.engine.prefix = "[v2] "
    calls_before = len(api.engine.log)
    url = f"/api/projects/{project.slug}/blocks/retranslate"

    response = await api.client.post(url, json={"block_ids": [BOLD, PLAIN]})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["failed"] == []
    assert body["error"] is None
    assert [b["id"] for b in body["blocks"]] == [BOLD, PLAIN]
    assert [b["translation"] for b in body["blocks"]] == [
        "[v2] Alpha ⟦1⟧bold⟦/1⟧ word.",
        "[v2] Beta paragraph.",
    ]
    assert body["job"]["status"] == "completed"
    assert body["job"]["blocks"] == [BOLD, PLAIN]
    assert [req.block_ids for req in api.engine.log[calls_before:]] == [[BOLD, PLAIN]]


async def test_retranslate_blocks_chunks_lists_longer_than_chunk_tokens(
    api: Api, tmp_path: Path
) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    config = project.load_pipeline()
    config = config.model_copy(
        update={
            "stages": config.stages.model_copy(
                update={
                    "translate": config.stages.translate.model_copy(update={"chunk_tokens": 1})
                }
            )
        }
    )
    await project.save_pipeline(config)
    calls_before = len(api.engine.log)

    response = await api.client.post(
        f"/api/projects/{project.slug}/blocks/retranslate", json={"block_ids": [BOLD, PLAIN]}
    )

    assert response.status_code == 200, response.text
    assert [req.block_ids for req in api.engine.log[calls_before:]] == [[BOLD], [PLAIN]]
    assert response.json()["job"]["blocks"] == [BOLD, PLAIN]


async def test_retranslate_blocks_validates_refuses_edits_and_reports_partial_failure(
    api: Api, tmp_path: Path
) -> None:
    project = await api.import_md(tmp_path)
    await translate_all(api, project)
    url = f"/api/projects/{project.slug}/blocks/retranslate"

    empty = await api.client.post(url, json={"block_ids": []})
    unknown = await api.client.post(url, json={"block_ids": ["9999-00000"]})
    assert empty.status_code == 422
    assert empty.json()["error"]["fields"][0]["path"] == "block_ids"
    assert unknown.status_code == 404

    await api.client.patch(block_url(project, PLAIN), json={"text": "Meu texto."})
    refused = await api.client.post(url, json={"block_ids": [BOLD, PLAIN]})
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "block_edited"
    assert await project.repo.jobs()  # only the initial translate job so far
    forced = await api.client.post(url, json={"block_ids": [PLAIN], "force": True})
    assert forced.status_code == 200
    assert forced.json()["blocks"][0]["status"] == "done"

    config = project.load_pipeline()
    config = config.model_copy(
        update={
            "stages": config.stages.model_copy(
                update={
                    "translate": config.stages.translate.model_copy(update={"chunk_tokens": 1})
                }
            )
        }
    )
    await project.save_pipeline(config)

    async def fail_plain(_call: int, req: TranslationRequest) -> None:
        if req.block_ids == [PLAIN]:
            raise EngineUnavailable("the engine crashed")

    api.engine.hook = fail_plain
    partial = await api.client.post(url, json={"block_ids": [BOLD, PLAIN]})
    assert partial.status_code == 200, partial.text
    body = partial.json()
    assert body["failed"] == [PLAIN]
    assert body["error"] == "the engine crashed"
    assert {b["id"]: b["status"] for b in body["blocks"]} == {BOLD: "done", PLAIN: "failed"}
```

Add a running-job case to the same test or a separate test asserting the batch route returns `409 job_running` while a job holds the engine.

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/api/test_blocks_edit.py -q --no-cov`
Expected: FAIL with 404/405 for `/blocks/retranslate` because the route does not exist.

- [x] **Step 3: Implement schemas and route**

In `schemas.py` after `RetranslateOut`:

```python
class RetranslateBlocksIn(RetranslateIn):
    block_ids: list[str] = Field(min_length=1)
    """The blocks to retranslate together in one job."""


class RetranslateBlocksOut(BaseModel):
    blocks: list[BlockOut]
    failed: list[str]
    error: str | None = None
    job: JobOut
```

In `routers/blocks.py` import the two schemas and add:

```python
@router.post(
    "/projects/{slug}/blocks/retranslate",
    responses={
        429: {"model": ErrorResponse, "description": "The engine is rate limited"},
        503: {"model": ErrorResponse, "description": "The engine needs a sign-in"},
        504: {"model": ErrorResponse, "description": "Timed out"},
    },
)
async def retranslate_blocks(
    project: ProjectDep,
    state: StateDep,
    body: RetranslateBlocksIn,
) -> RetranslateBlocksOut:
```

Implementation behavior:
- Deduplicate `ids = list(dict.fromkeys(body.block_ids))`.
- Build trimmed note; if non-empty, pass `notes={block_id: note for block_id in ids}`, else `None`; pass `force=body.force`, `model=body.model`, same `timeout=state.options.retranslate_timeout`.
- Call `outcome = await state.manager.retranslate(project, ids, ...)` once.
- `failed_set = set(outcome.failed)`; call `await recheck(project, [bid for bid in ids if bid not in failed_set])`.
- Fetch each block after recheck and return `RetranslateBlocksOut(blocks=await blocks_out(project, records), failed=outcome.failed, error=outcome.error, job=JobOut.of(outcome.job))`. Partial and total engine failures return 200 with `failed`/`error`; `409`, `429`, `503`, `504`, `404`, `422` still come from manager/validation/error handlers.
- Update the module docstring ("paginated listing, manual edits and retranslation") and route docstring with the batch behavior.

- [x] **Step 4: Regenerate OpenAPI files**

Run:
```bash
uv run python -m openbooktranslation.server.openapi
pnpm -C web gen:api
```
Expected: `web/src/lib/api/openapi.json` and `schema.d.ts` gain `RetranslateBlocksIn`/`RetranslateBlocksOut` and the `/blocks/retranslate` path.

- [x] **Step 5: Run backend and schema tests**

Run: `uv run pytest tests/api/test_blocks_edit.py tests/api/test_app.py -q --no-cov`
Run: `pnpm -C web test -- src/lib/api/schema.test.ts`
Expected: PASS.

- [x] **Step 6: Commit**

```bash
git add src/openbooktranslation/server/schemas.py src/openbooktranslation/server/routers/blocks.py tests/api/test_blocks_edit.py web/src/lib/api/openapi.json web/src/lib/api/schema.d.ts
git commit -m "feat(api): retranslate a list of blocks in one job"
```

---

### Task 3: Review "Retranslate all" button, confirmation dialog and i18n

**Files:**
- Modify: `web/src/lib/api/types.ts`
- Modify: `web/src/features/review/reviewApi.ts`
- Modify: `web/src/i18n/messages/review.ts`
- Modify: `web/src/features/review/ReviewPage.tsx`
- Test: `web/src/features/review/ReviewPage.test.tsx`

**Interfaces:**
- Consumes: `api.blocks`, generated client `client.POST('/api/projects/{slug}/blocks/retranslate', ...)`, `filterQueries('attention')`, `mergeBySeq`, `chapterMayMatch`, `needsAttention`, `useReviewStore.getState().put/setBusy/reset`, `reload`.
- Produces:
  - Types `RetranslateBlocksIn`, `RetranslateBlocksOut` in `types.ts`.
  - `reviewApi.retranslateAll(slug, blockIds, force = false, o?) -> Promise<RetranslateBlocksOut>`.
  - `allAttentionBlocks(slug, documents, issues) -> Promise<BlockOut[]>` exported from `reviewApi.ts`.
  - New review message keys: `retranslateAll`, `retranslatingAll`, `retranslateAllHint`, `batchDone(done)`, `batchPartial(done, failed)`, `batchNothing`, `batchEditsTitle(n)`, `batchEditsBody`, `replaceEdits`.

- [x] **Step 1: Write failing component tests** in `ReviewPage.test.tsx`

Add a route handler in `serve` overrides for `POST ${BASE}/blocks/retranslate`. Write these tests:

1. **Button visibility and whole-book direct batch (no edits).** Open review; assert no `Retranslate all` button in All view. Click `Needs attention`; find button; click; assert POST called once with `{ block_ids: ['0000-00001', '0000-00002'], force: false }`; mock returns updated done blocks with no findings; assert toast `Retranslated 2 paragraphs.` and the blocked rows update (or drop from attention list).
2. **Whole book ignores search and includes unloaded chapters, and edited blocks ask first.** Set `stored[1][1] = block(1, { status: 'edited', findings: [finding('0001-00001')] }, 1)`. Open review, click Needs attention, type a search that narrows visible rows, click `Retranslate all` **without** reaching chapter 1. Assert no POST yet, a dialog named `Replace 1 edited paragraph?` is shown with `Retranslating them replaces your edits.`; cancel makes no request; click again and confirm `Replace and retranslate`; assert POST body `{ block_ids: ['0000-00001', '0000-00002', '0001-00001'], force: true }`.
3. **Partial failure toast.** Mock POST returning `blocks` with one `done` and one `failed`, `failed: ['0000-00002']`, `error: 'down'`; assert error toast text `Retranslated 1 paragraph; 1 failed.` and reload request occurred.
4. **Stale empty attention list.** Mock attention listings returning no matching blocks while footer counts attention > 0; click button; assert no POST and toast `Nothing needs attention now.`.
5. **Disabled while a job runs.** Render with `GET ${BASE}` returning a book whose `latest_job.status` is `'running'`; in Needs attention view assert `Retranslate all` is disabled.

- [x] **Step 2: Run tests to verify they fail**

Run: `pnpm -C web test -- src/features/review/ReviewPage.test.tsx`
Expected: FAIL (button/message keys/routes missing; TypeScript may also complain once keys added partially).

- [x] **Step 3: Implement API helpers and messages**

- In `types.ts` add:
  ```ts
  export type RetranslateBlocksIn = S['RetranslateBlocksIn']
  export type RetranslateBlocksOut = S['RetranslateBlocksOut']
  ```
- In `reviewApi.ts`:
  - Import `api` from `@/lib/api/client`, `chapterMayMatch`, `filterQueries`, `mergeBySeq`, `needsAttention`, `type IssueIndex` from `@/lib/reviewFilter`, and `DocumentOut`, `BlockOut` types.
  - Add to `reviewApi`:
    ```ts
    retranslateAll: (slug: string, blockIds: readonly string[], force = false, o?: CallOptions): Promise<RetranslateBlocksOut> =>
      call(() => client.POST('/api/projects/{slug}/blocks/retranslate', {
        params: { path: { slug } },
        body: { block_ids: [...blockIds], force },
      }), o),
    ```
  - Export `async function allAttentionBlocks(slug, documents, issues): Promise<BlockOut[]>`: filter documents by `chapterMayMatch(d, 'attention', issues)`; for each matching chapter, run `filterQueries('attention')` queries concurrently, loading all pages (`limit: 500`, `offset` advancing until `items.length >= page.total` or empty page) with `api.blocks(slug, doc.idx, {...query, offset, limit: 500})`; merge each chapter's lists with `mergeBySeq`, flatten, and filter with `needsAttention`. Keep reading order across chapters.
- Add the nine message keys to `en`, `pt` and `es` in `web/src/i18n/messages/review.ts` with the exact English strings above and idiomatic Portuguese/Spanish translations (singular/plural handled inside the functions; `batchPartial` includes both counts).

- [x] **Step 4: Implement Review UI in `ReviewPage.tsx`**

In `ReviewTools`:
- Add imports: `RotateCcw` from `lucide-react`, shadcn `Dialog`, `DialogContent`, `DialogDescription`, `DialogFooter`, `DialogHeader`, `DialogTitle`, `allAttentionBlocks`, `reviewApi`, and types as needed.
- Add `const [working, setWorking] = useState(false)` and `const [pending, setPending] = useState<{ ids: string[]; edited: number } | null>(null)`. Compute `const running = book.latest_job?.status === 'running'`.
- Implement `runBatch(ids: string[], force: boolean)`:
  - `setWorking(true)`; mark each id busy with `useReviewStore.getState().setBusy(id, true)`.
  - `try`: call `reviewApi.retranslateAll(book.slug, ids, force)`; for each returned block call `useReviewStore.getState().put(block)`; compute `done = ids.length - result.failed.length`; if `result.failed.length > 0` call `toast.error(getT().review.batchPartial(done, result.failed.length))` else `toast.success(getT().review.batchDone(done))`; `void reload()`.
  - `catch`: `useReviewStore.getState().reset()` and `void reload()` (the client shows the server's message).
  - `finally`: unmark busy for every id; `setWorking(false)`.
- Implement `retranslateAllAttention`:
  - If `running || working`, return. `setWorking(true)`.
  - `try`: `const blocks = await allAttentionBlocks(book.slug, book.documents, issues)`; if `blocks.length === 0`, `toast(getT().review.batchNothing)`, `void reload()`, return. Compute `edited = blocks.filter((b) => b.status === 'edited').length`; if `edited > 0`, `setPending({ ids: blocks.map((b) => b.id), edited })`, return (finally sets working false). Otherwise `await runBatch(blocks.map((b) => b.id), false)`.
  - `catch`: `setWorking(false)` (client already toasted); ensure working resets.
- Render in the toolbar fragment after the Run checks tooltip:
  - Only when `filter === 'attention' && attention > 0`: a `Tooltip` with `TooltipTrigger asChild` wrapping `<Button variant="ghost" size="sm" onClick={() => void retranslateAllAttention()} disabled={running || working}>{working ? <Loader2 className="animate-spin" /> : <RotateCcw />} {working ? t.retranslatingAll : t.retranslateAll}</Button>` and `TooltipContent` = `t.retranslateAllHint`.
- Render the edit-confirmation `Dialog` (portal) with `open={pending != null}`, title `t.batchEditsTitle(pending?.edited ?? 0)`, description `t.batchEditsBody`, cancel button `getT().common.cancel` (closes dialog, disabled while working), confirm button `t.replaceEdits` (sets `pending` to null, calls `void runBatch(ids, true)`). Keep dialog translation-aware via hooks; `useT().review` and `useT().common` available in component.

- [x] **Step 5: Run component tests and typecheck**

Run: `pnpm -C web test -- src/features/review/ReviewPage.test.tsx`
Run: `pnpm -C web check`
Expected: PASS, no type errors.

- [x] **Step 6: Commit**

```bash
git add web/src/lib/api/types.ts web/src/features/review/reviewApi.ts web/src/i18n/messages/review.ts web/src/features/review/ReviewPage.tsx web/src/features/review/ReviewPage.test.tsx
git commit -m "feat(web): add Retranslate all button for needs attention"
```

---

### Task 4: End-to-end coverage and documentation

**Files:**
- Modify: `web/e2e/review.spec.ts`
- Modify: `docs/architecture.md`
- Modify: `docs/user-guide.md`
- Modify: `CHANGELOG.md`

**Interfaces:**
- Consumes: the button from Task 3 and batch route from Task 2.
- Produces: Playwright coverage and docs for the new behavior.

- [x] **Step 1: Add the Playwright test** in `web/e2e/review.spec.ts`

```ts
test('retranslates every paragraph that needs attention in one batch', async ({ page }) => {
  await reviewTranslatedBook(page)
  await page.getByRole('radiogroup', { name: 'Show' }).getByRole('radio', { name: /^Needs attention/ }).click()
  const sent = page.waitForRequest((r) => r.method() === 'POST' && r.url().endsWith('/blocks/retranslate'))
  await page.getByRole('button', { name: /^Retranslate all/ }).click()
  const body = (await sent).postDataJSON() as { block_ids: string[]; force: boolean }
  expect(body.block_ids.length).toBeGreaterThan(0)
  expect(body.force).toBe(false)
  await expect(toasts(page).getByText(/^Retranslated \d+ paragraph/)).toBeVisible()
})
```

- [x] **Step 2: Update docs**

- `docs/architecture.md` §Retranslate line: describe chunking the retranslate job's blocks with `chunk_tokens` (no longer "one-chunk") and aggregating done/failed/error.
- `docs/architecture.md` API table: add `POST /api/projects/{slug}/blocks/retranslate` with `block_ids`, same options as single-block retranslate, response `{blocks, failed, error, job}`, partial failures in 200.
- `docs/architecture.md` Review screen row: mention **Retranslate all** in Needs attention and edit confirmation.
- `docs/user-guide.md` Review section: explain the **Retranslate all** button under Needs attention, whole book, edited confirmation.
- `CHANGELOG.md` under `## [Unreleased]`: add a concise `### Added` bullet describing the batch **Retranslate all** button in Review and the API route.

- [x] **Step 3: Run targeted verification**

Run:
```bash
uv run pytest tests/api/test_blocks_edit.py tests/integration/pipeline/test_jobs_lock_retranslate.py -q --no-cov
pnpm -C web test -- src/features/review/ReviewPage.test.tsx src/i18n/i18n.test.tsx src/lib/reviewFilter.test.ts
uv run ruff check src tests && uv run ruff format --check src tests
uv run pyright
pnpm -C web lint
pnpm -C web check
```
Run Playwright review spec if browsers/install available:
`pnpm -C web test:e2e -- e2e/review.spec.ts`
Expected: PASS. (If the local Playwright install is unavailable, report that explicitly rather than claiming the e2e ran.)

- [x] **Step 4: Run coverage gate**

Run: `uv run pytest` and `pnpm -C web test`
Expected: PASS, coverage gate green, schema test green.

- [x] **Step 5: Commit**

```bash
git add web/e2e/review.spec.ts docs/architecture.md docs/user-guide.md CHANGELOG.md
git commit -m "docs: document batch retranslate for needs attention"
```
