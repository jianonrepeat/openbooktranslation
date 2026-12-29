/**
 * The Review screen's calls that `api` in `@/lib/api/client` does not cover yet (E12-6 and
 * E12-7): retranslate (single or in a batch) with a note and a model, mark a finding as fine
 * and undo it, and every open finding of the book.
 */
import { api, call, client, type CallOptions } from '@/lib/api/client'
import type {
  BlockOut,
  CheckName,
  DocumentOut,
  FindingOut,
  JobOut,
  RetranslateBlocksOut,
  VerificationItem,
  VerificationPage,
  VerifyBlocksOut,
} from '@/lib/api/types'
import { chapterMayMatch, filterQueries, mergeBySeq, needsAttention, type BlockQuery, type IssueIndex } from '@/lib/reviewFilter'

const atBlock = (slug: string, blockId: string) => ({ params: { path: { slug, block_id: blockId } } })
const atDismissal = (slug: string, blockId: string, check: CheckName) => ({ params: { path: { slug, block_id: blockId, check } } })

/** A whole filtered listing is small: load it in pages this big. */
const BLOCKS_PAGE = 500

export interface RetranslateOptions {
  /** Replace a translation edited by hand (the server answers 409 `block_edited` otherwise). */
  force?: boolean
  /** What was wrong, for the engine (at most 2000 characters; never stored). */
  note?: string | null
  /** Another model of the book's engine, for this time only. */
  model?: string | null
}

/** The most findings `GET .../findings` returns at once. */
const FINDINGS_PAGE = 500

export const reviewApi = {
  retranslate: (slug: string, blockId: string, { force = false, note = null, model = null }: RetranslateOptions = {}, o?: CallOptions) =>
    call(() => client.POST('/api/projects/{slug}/blocks/{block_id}/retranslate', { ...atBlock(slug, blockId), body: { force, note, model } }), o),

  /** Retranslate several blocks in one job; partial failures come back in `failed`/`error`. */
  retranslateAll: (slug: string, blockIds: readonly string[], force = false, o?: CallOptions): Promise<RetranslateBlocksOut> =>
    call(() => client.POST('/api/projects/{slug}/blocks/retranslate', { params: { path: { slug } }, body: { block_ids: [...blockIds], force } }), o),

  /** Mark the block's `check` finding as fine; answers with the block. */
  dismiss: (slug: string, blockId: string, check: CheckName, o?: CallOptions): Promise<BlockOut> =>
    call(() => client.PUT('/api/projects/{slug}/blocks/{block_id}/dismissals/{check}', atDismissal(slug, blockId, check)), o),

  /** Undo `dismiss`; answers with the block. */
  undismiss: (slug: string, blockId: string, check: CheckName, o?: CallOptions): Promise<BlockOut> =>
    call(() => client.DELETE('/api/projects/{slug}/blocks/{block_id}/dismissals/{check}', atDismissal(slug, blockId, check)), o),

  /** Every open (not dismissed) finding of the book, page by page. */
  openFindings: async (slug: string, o?: CallOptions): Promise<FindingOut[]> => {
    const items: FindingOut[] = []
    for (;;) {
      const page = await call(
        () => client.GET('/api/projects/{slug}/findings', { params: { path: { slug }, query: { offset: items.length, limit: FINDINGS_PAGE } } }),
        o,
      )
      items.push(...page.items)
      if (page.items.length === 0 || items.length >= page.total) return items
    }
  },

  /** Verify every corrected paragraph in the book as one batch. */
  verifyAll: (slug: string, o?: CallOptions): Promise<VerifyBlocksOut> =>
    call(() => client.POST('/api/projects/{slug}/blocks/verify', { params: { path: { slug } } }), o),

  /** Re-run QA + LLM review pass over every translated block to polish the book.
   * Starts a background job (202 `JobOut`): follow progress on the polish event stream. */
  polishAll: (slug: string, o?: CallOptions): Promise<JobOut> => call(() => client.POST('/api/projects/{slug}/polish', { params: { path: { slug } } }), o),

  /** Resume the project's paused polish job (202 `JobOut`). */
  polishResume: (slug: string, o?: CallOptions): Promise<JobOut> =>
    call(() => client.POST('/api/projects/{slug}/polish/resume', { params: { path: { slug } } }), o),

  /** Revert the latest job's review revisions; answers with the restored block ids. */
  polishRevert: (slug: string, o?: CallOptions): Promise<string[]> =>
    call(() => client.POST('/api/projects/{slug}/polish/revert', { params: { path: { slug } } }), o),

  /** Current, non-dismissed verifications of ``verdict``, all pages merged. */
  flaggedVerifications: async (slug: string, { verdict = 'flagged' }: { verdict?: 'ok' | 'flagged' } = {}, o?: CallOptions): Promise<VerificationPage> => {
    const items: VerificationItem[] = []
    for (;;) {
      const page = await call(
        () =>
          client.GET('/api/projects/{slug}/verifications', {
            params: { path: { slug }, query: { verdict, offset: items.length, limit: FINDINGS_PAGE } },
          }),
        o,
      )
      items.push(...page.items)
      if (page.items.length === 0 || items.length >= page.total) return { items, total: items.length, offset: 0, limit: FINDINGS_PAGE }
    }
  },

  /** Mark the block's current verification as fine. */
  dismissVerification: (slug: string, blockId: string, o?: CallOptions): Promise<BlockOut> =>
    call(
      () =>
        client.PUT('/api/projects/{slug}/blocks/{block_id}/verification/dismiss', {
          params: { path: { slug, block_id: blockId } },
        }),
      o,
    ),

  /** Undo the block's verification dismissal. */
  undismissVerification: (slug: string, blockId: string, o?: CallOptions): Promise<BlockOut> =>
    call(
      () =>
        client.DELETE('/api/projects/{slug}/blocks/{block_id}/verification/dismiss', {
          params: { path: { slug, block_id: blockId } },
        }),
      o,
    ),
}

async function loadWhole(slug: string, idx: number, query: BlockQuery): Promise<BlockOut[]> {
  const items: BlockOut[] = []
  for (;;) {
    const page = await api.blocks(slug, idx, { ...query, offset: items.length, limit: BLOCKS_PAGE })
    items.push(...page.items)
    if (page.items.length === 0 || items.length >= page.total) return items
  }
}

/**
 * Every block of the whole book that needs attention (failed or with an open finding), in
 * reading order: all chapters that may have one, not only the loaded pages or a search result.
 */
export async function allAttentionBlocks(slug: string, documents: readonly DocumentOut[], issues: IssueIndex | null): Promise<BlockOut[]> {
  const blocks: BlockOut[] = []
  for (const doc of documents) {
    if (!chapterMayMatch(doc, 'attention', issues)) continue
    const lists = await Promise.all(filterQueries('attention').map((query) => loadWhole(slug, doc.idx, query)))
    blocks.push(...mergeBySeq(...lists).filter(needsAttention))
  }
  return blocks
}
