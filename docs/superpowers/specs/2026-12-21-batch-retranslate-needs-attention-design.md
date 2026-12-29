# Batch retranslate for "Needs attention"

## Intent

On Review, after checking a book, the reviewer can see every paragraph that needs attention
(failed paragraphs and paragraphs with open findings). Fixing them one by one is slow when the
checks flag many paragraphs. They want one button that sends all of them back to the engine.

## Goals and non-goals

- **Goal:** when the **Needs attention** filter is selected and the count is above zero, a
  **Retranslate all** button translates every paragraph needing attention in the whole book
  (not only loaded chapters or the current search results) as one job.
- **Goal:** manual edits are never replaced without asking first, matching single-paragraph
  retranslate.
- **Non-goal:** choosing a note or another model for the batch (the book's current engine,
  model and note-free request are used).
- **Non-goal:** background progress, pause and cancel UI for the batch; it keeps the current
  single-paragraph retranslate request/response behavior.
- **Non-goal:** changing what counts as "needs attention" or altering the filter semantics.

## Approaches considered

1. **Loop over the existing single-block route from the browser.** Rejected: each call creates
   its own job and later calls conflict with the first (`409 job_running`); it is not a batch.
2. **New batch route over a list of block IDs, reusing the retranslate job (chosen).** The job
   manager already accepts several block IDs for one retranslate job; the route adds the missing
   HTTP surface. The retranslate job chunks its blocks with the pipeline's `chunk_tokens` so a
   long attention list is several requests inside one job and still gets normal retry/split
   behavior.
3. **New chunked background job + live progress.** More scalable for very large batches, but
   adds job-stream subscription, progress and lifecycle UI to Review for a command whose
   existing semantics are synchronous with a timeout. Kept as a possible follow-up.

## Design

- **API:** `POST /api/projects/{slug}/blocks/retranslate` takes
  `{block_ids: list[str], force?: bool, note?: str|null, model?: str|null}` (same options as
  the single-block route, with `block_ids` required and non-empty). It calls
  `JobManager.retranslate` once, rechecks the translated blocks when checks are enabled, and
  returns `{blocks, failed, error, job}`. Partial failures are reported in `failed`/`error`
  with HTTP 200 so the UI can show both what changed and what failed. Existing error mappings
  still apply (`409 job_running`, `409 block_edited`, `429`, `503`, `504`, `404`, `422`).
- **Job manager:** `_retranslate` packs the selected blocks (in reading order) into chunks with
  `make_chunks(..., chunk_tokens)`, runs them through `TranslateStage`, and aggregates
  `done`/`failed`/`error`. A single-block or small batch still makes one request, so existing
  behavior is preserved.
- **Review UI:** with the Needs attention filter active and `attention > 0`, show a
  **Retranslate all** button beside **Run checks**; disabled while a translation runs or the
  batch is in progress. On click, fetch the book's attention block IDs fresh across chapters
  (existing `check=any` and `status=failed` listings, deduplicated). If any are `edited`, open a
  confirmation dialog stating how many edits will be replaced; confirming sends `force: true`.
  Otherwise start immediately. Mark the selected blocks busy, replace returned blocks in the
  review store, reload the book, and toast the done/failed counts. Refresh even on failure so
  the list reflects the server state.
- **Localization:** add English, Portuguese (Brazil) and Spanish strings in the Review catalog.

## Verification

- API tests for batch success, chunking, edited refusal/force, validation, unknown block and
  running-job conflict.
- Review component tests for button visibility, whole-book IDs (including chapters not loaded),
  edited confirmation, update/toast, and disabled state while running.
- Playwright coverage in Review for the button and request; i18n type check; lint/typecheck and
  coverage gates; update architecture, user guide and changelog.
