# Batch LLM verification of corrected paragraphs

## Intent

The automatic review pass can change a translated paragraph, and the Review screen lets the
person filter by **Corrected** and inspect each change. Those corrections are only validated
structurally (placeholders, still `done`, text unchanged), not semantically: the review pass is
itself an LLM and can introduce a bad rewording or miss a problem. The person wants assurance
across the whole book without clicking through every corrected paragraph.

They asked for a **batch**, **LLM** verification of every corrected paragraph, with the
button in Review beside the existing **Needs attention** batch action (**Retranslate all**).

## Goals and non-goals

- **Goal:** with the **Corrected** filter active, a **Verify all** button sends every
  verifiable corrected paragraph in the whole book, in chunks, to the book's current engine
  and model, as one request-driven batch. It is not limited to loaded chapters or a search.
- **Goal:** each paragraph gets a verdict (`ok` or `flagged`) with an optional short reason,
  stored per paragraph with the model and time.
- **Goal:** `ok` shows as **Verified by LLM**; `flagged` shows as **Flagged by
  verification** with its reason, keeps the corrected text untouched, counts under **Needs
  attention**, and can be marked as fine (and undone) like a finding.
- **Goal:** only paragraphs the review corrected and whose text is still that corrected text
  are verified. A paragraph edited by hand, retranslated, corrected again, or no longer
  `done` is not verified; a verdict is cleared whenever the paragraph text changes.
- **Non-goal:** automatically fixing or reverting flagged paragraphs. Verification is
  advisory; the text never changes without the person.
- **Non-goal:** live progress, streaming events, pause/cancel UI or a record in the jobs
  table. It follows the synchronous, timeout-bounded batch shape of `Retranslate all`.
- **Non-goal:** choosing another model, a note, or a prompt; using the book's configured
  engine/model and existing style/glossary settings.
- **Non-goal:** verifying manually edited, failed, untranslated, or never-corrected
  paragraphs.
- **Anti-goal:** a second LLM opinion silently overwriting the review's correction or a
  user's edit.

## Constraints

- Apache-2.0 only; no new dependencies; local-only server; never touch credentials.
- Python 3.12 / FastAPI / pydantic v2; React / TypeScript / Zustand / shadcn/ui.
- UI strings in all three catalogs (`web/src/i18n/messages/review.ts`: English, Portuguese
  (Brazil), Spanish).
- Default tests make no network or real LLM calls; use `FakeEngine` (scripted
  `complete_json`) and mocked routes. Coverage gate ≥ 85% branch coverage on `src/`.
- Repository is in English (code, comments, docs, commits).
- Schema changes are a new forward-only migration `0009_verifications.sql`.

## Approaches considered

1. **Batch LLM verification with flags only (chosen).** One button, chunks of corrected
   paragraphs sent to the LLM; store a verdict per paragraph; disagreements become flags
   under Needs attention that the person can dismiss. Keeps the human in charge and reuses
   the Review screen's attention/fine workflow.
2. **Batch verification with auto-revert.** Rejected: the original review correction may
   have fixed a real mistake, and a verifier disagreement does not prove it was wrong.
3. **Batch verification with auto-fix from the verifier's suggested replacement.** Rejected:
   two LLM passes can ping-pong, a wrong verifier can damage good text, and the request was
   to verify, not rewrite.
4. **Per-paragraph verification or a guided one-by-one mode.** Rejected: the person asked
   explicitly for a batch.

## Design

### Data

New migration `0009_verifications.sql`:

```sql
CREATE TABLE verifications (
    block_id     TEXT PRIMARY KEY REFERENCES blocks (id),
    verdict      TEXT NOT NULL CHECK (verdict IN ('ok', 'flagged')),
    text_hash    TEXT NOT NULL,                 -- hash of the translation verified
    reason       TEXT NOT NULL DEFAULT '',
    dismissed_at TEXT,
    engine       TEXT,
    model        TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX idx_verifications_verdict ON verifications (verdict);
```

- One current verification per block; re-verifying replaces it and clears `dismissed_at`.
- `reason` is trimmed and capped at 500 characters (like review reasons).
- The existing `_text_changed` cleanup (manual edit, new translation, review revision) also
  deletes `verifications` rows for those blocks. QA re-runs do not touch them.
- Verifications only apply while `text_hash` matches the current translation; queries check
  the hash like finding dismissals do.

Repository additions:

- `VerificationRecord` (block/verdict/reason/dismissed/engine/model/created_at) +
  `verifications_for(ids)`.
- Selection of verifiable blocks in reading order: status `done`, a latest revision exists,
  and the current translation equals that latest revision's `new_text`; return the block
  with its latest revision (or its `old_text`) for the prompt.
- `save_verifications(results, engine, model)` in one transaction: save a row only while the
  block is still `done` with the exact text verified (compare hash); report saved ids and
  blocks that changed meanwhile.
- `verifications(verdict, offset, limit)` for the attention index: current, non-dismissed
  rows with block id, document index and total.
- `dismiss_verification(block_id)` (returns whether a current verification applied) and
  `undismiss_verification(block_id)`.
- Block listing filters accept `verification: 'ok' | 'flagged'`: rows with a current,
  non-dismissed verification of that verdict.

### Prompt and verifier

New template `pipeline/prompts/verify.j2` and `render_verify_system(...)` in `prompts/__init__.py`
(same style prompt, style notes and glossary filtering/dropping as the review prompt).

- System prompt: independent verifier of an automatic correction. For each block it gets the
  `source`, `before` (translation before the automatic correction), and `translation` (the
  current corrected text). It judges whether the current translation is accurate and
  complete against the source and whether the correction was justified; it must not prefer
  `before` merely because it is older and must not rewrite text. Flag introduced errors,
  omissions, additions, changed meaning, broken style/glossary, or an unfixed problem.
  Reasons are plain English, at most two sentences (matching QA finding messages).
- Output JSON contract: `{"verifications": [{"id": "<block id>", "ok": true, "reason": "..."}]}`,
  one entry per block, no extra ids. Reason may be empty when `ok` is true.
- User payload JSON: `{"blocks": [{"id", "source", "before", "translation"}]}`.
- Chunking: `make_chunks(blocks, max(1, config.stages.translate.chunk_tokens // 3))`
  because the request carries three texts per block.
- Engine: the book's configured engine and model, `complete_json(..., VerifyResult,
  model=config.engine.model, effort=config.engine.effort)`.
- Answer validation (`pipeline/stages/verify.py`):
  - Pydantic models `VerificationAnswer(id, ok, reason)` and `VerifyResult(verifications)`;
    reason trimmed to 500 chars.
  - The returned id set must equal the chunk's ids exactly, once each; duplicates, extras
    or missing ids mark the whole chunk not verified with a descriptive error.
  - `InvalidOutput` or another engine error marks that chunk's blocks not verified and the
    batch continues with the next chunk; `RateLimited` and `AuthRequired` abort and propagate
    (the server maps them to 429 / 503).
  - Each successful chunk is saved before the next, so rate limits or timeouts keep earlier
    chunks' verdicts. The first error message is kept for the response.
- `JobManager.verify_corrected(project, *, timeout=None)`:
  - Runs like `retranslate` without creating a job row: `_check_not_running`, project lock,
    recovery check, configured engine, verifiable-block selection. No bus events.
  - Timeout budget scales with chunk count (`timeout * chunks`, like `retranslate`). On
    timeout cancel, release the lock and raise a new `VerifyTimeout(timeout)`, mapped to
    `504 timeout` in `server/errors.py`.
  - Log only counts and block ids, never paragraph text.
  - Returns `VerifyOutcome(verified, failed, error)`, where `failed` are blocks not verified
    (engine/answer failure or text changed before saving).

### API

- `BlockOut` gains `verification: VerificationOut | None` with `verdict`, `reason`,
  `dismissed`, `dismissed_at`, `engine`, `model`, `created_at`. `blocks_out` loads
  verifications alongside findings and revisions.
- Block listing (`GET /api/projects/{slug}/documents/{idx}/blocks`) gains query parameter
  `verification: 'ok' | 'flagged'`.
- `POST /api/projects/{slug}/blocks/verify` (no body) → `VerifyBlocksOut {blocks, failed,
  error}`: verifies all verifiable corrected paragraphs in the book, returns the blocks that
  received a saved verdict (with their updated verification), the ids not verified, and the
  first error. Empty eligible set returns 200 with empty lists (no error). Errors: 409
  `job_running` / `project_locked`, 429 `rate_limited`, 503 `auth_required`, 504 `timeout`.
- `GET /api/projects/{slug}/verifications?verdict=flagged&offset&limit` → `VerificationPage
  {items: [{block_id, document_idx}], total, offset, limit}` over current, non-dismissed
  verifications (limit ≤ 500).
- `PUT /api/projects/{slug}/blocks/{block_id}/verification/dismiss` → `BlockOut` (404
  `verification_not_found` when no current verification applies); `DELETE` on the same path
  clears the dismissal (idempotent) → `BlockOut`.
- Regenerate `web/src/lib/api/openapi.json` and `schema.d.ts`.

### Review UI

- **Toolbar (ReviewTools):** when `filter === 'corrected'`, show a **Verify all** button
  with tooltip, beside **Run checks**, disabled while a translation job runs or any batch is
  working. Clicking calls `verifyAll`, marks blocks from the response in the store with
  `put`, and reloads the book. Toasts:
  - nothing eligible and no failures: "No corrected paragraphs to verify."
  - failures present: "Verified N paragraphs; M could not be verified." (error toast)
  - otherwise: "Verified N paragraphs" or "Verified N paragraphs: F flagged".
  - request error: reset the review store and reload (client already shows the server
    message).
- **Tags (BlockRow):** a current `ok` verification shows **Verified by LLM**; a `flagged`
  non-dismissed verification shows **Flagged by verification** (warning tone). Tags coexist
  with **Corrected**.
- **Details (BlockRow):** a verification note shows the label, the reason when present,
  model and relative time. For a flagged one, an action marks the flag as fine (toast with
  Undo), or undoes the dismissal when already dismissed (mirroring finding dismissals).
- **Filter rules and attention index:**
  - `reviewFilter.ts`: `needsAttention` includes non-dismissed `flagged` verification;
    `filterQueries('attention')` adds `{ verification: 'flagged' }`; `reindex` treats a
    flagged verification like an open finding.
  - `reviewStore.loadIssues` loads open findings and all flagged verification refs
    (`reviewApi.flaggedVerifications`, paged 500 like `openFindings`) in parallel and merges
    them into the existing per-chapter issue index, so the toolbar count, chapter rail and
    `chapterMayMatch` include verifier flags with deduplication.
- **i18n:** add all new strings (`verifyAll`, `verifyingAll`, `verifyAllHint`, toasts, tag
  labels, `verificationMarkedFine`, etc.) to English, Portuguese (Brazil) and Spanish. Reuse
  existing `review.row.markAsFine` and `review.undo` where they fit.

### Fake engine and E2E

- Extend `server/fake_script.py`'s `ScriptedFakeEngine.complete_json` for `VerifyResult`:
  answer every block in the chunk `ok: true` with a static reason (optionally a payload field
  listing block ids or a substring to flag if E2E needs a flagged case). Count the call like
  the review request.
- Playwright spec in `web/e2e/review.spec.ts`: open a book with review corrections, switch
  to **Corrected**, click **Verify all**, assert the POST, wait for the toast, and see the
  verified tag.

## Verification

- Migration/repository tests: table constraints, save/replace, dismiss/undismiss, deletion
  on text change, hash guard, verifiable-block selection (excludes edited/changed/`done`
  without latest text match), listing filter and attention refs.
- Verifier tests: prompt rendering; chunking with `chunk_tokens // 3`; ok and flagged
  verdicts saved; strict id-set validation; invalid output and engine errors mark one chunk
  while other chunks continue; rate limit/auth errors propagate; text changed mid-batch is
  not saved; empty eligible set; timeout raises `VerifyTimeout`.
- API tests: route verifies all eligible corrected blocks in reading order (FakeEngine
  scripted), skips edited ones, returns updated `BlockOut`s, partial failure 200, 409 while
  a job runs, 429/503/504 mapping; `GET /verifications`; dismiss/undismiss; block listing
  `verification=flagged`; schema generation.
- Frontend tests: toolbar button visibility/disabled state on Corrected, success/flagged/
  partial/nothing toasts, store and project reload; tags and details with reason and
  mark-as-fine/undo calls; attention filter/count includes flagged verifications and
  deduplicates; `reviewFilter` unit tests; i18n type check; full Vitest and `pnpm check`.
- Docs: `docs/architecture.md` (revision/verification data, verifier prompt, API table,
  Review screen), `docs/user-guide.md` Review section (Verify all, tags, mark as fine),
  `CHANGELOG.md` Unreleased.

## Decisions after the plan

These shipped with the feature but were not in the plan above; recorded here so the doc
stays the record of why the code looks the way it does.

- **Live progress (deviation from the non-goal above).** Verify publishes `job.progress`
  events (`job_id=None`) on `GET /api/projects/{slug}/verify/events`, and polish streams
  `review.progress` plus lifecycle events on `GET /api/projects/{slug}/polish/events`. The
  Translate screen needed a live polish bar, and verify runs long enough on a whole book to
  want one too. The polish stream ends on its terminal event
  (`job.completed`/`job.failed`/`job.cancelled`); the verify stream ends when the client
  disconnects or the server stops (there is no job row to terminate it).
- **Verify timeout.** The route passes the server's per-batch timeout option
  (`retranslate_timeout`, shared with Retranslate all); the manager budgets
  `timeout × chunks` and answers 504 past it. Without it the 504 was unreachable and a hung
  engine request held the project lock indefinitely.
- **Show changes switch.** Needs attention and Corrected get a **Show changes** switch, on
  by default, marking what the review pass changed in every corrected paragraph. A
  paragraph's own **Hide changes** still overrides it. Small, presentational; no server
  change (the revision is already on the block).
- **Confirmed filter and bulk undo.** A **Confirmed by review** filter lists paragraphs the
  review pass marked as fine, with **Undo all confirmations**; the **Fine** filter lists
  every marked-as-fine paragraph, with **Unmark all as fine** for the user's own. Both bulk
  actions run browser-side over the block listing (which already carries each finding's
  dismissal) through one shared helper; there is no server batch route, deliberately — the
  listing is paged and the undo is one DELETE per finding, the same shape as the other
  per-block actions.
- Gates: `uv run pytest`, `uv run ruff check . && uv run ruff format --check .`,
  `uv run pyright`, `pnpm -C web test`, `pnpm -C web check`, `pnpm -C web lint`,
  `pnpm -C web build` if practical, and Playwright review spec when browsers are available.
