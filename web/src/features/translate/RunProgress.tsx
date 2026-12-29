/**
 * Shared run progress: controls (start / pause / resume / stop), progress bar,
 * and the "done" notice. Used by the Translate page's job and by Review-page
 * batch operations (verify / polish) so every feature shows the same progress UI.
 */
import { Loader2, Pause, Play, Square } from 'lucide-react'
import { useMemo } from 'react'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { Bar } from '@/components/Motion'
import { DoneNotice } from '@/features/translate/Notices'
import { useT } from '@/i18n'

export type RunStatus = 'idle' | 'running' | 'paused' | 'done' | 'failed'

interface RunProgressProps {
  /** Blocks done so far. */
  done: number
  /** Total blocks. */
  total: number
  /** Current status. */
  status: RunStatus
  /** Whether a control action is in flight. */
  pending: 'start' | 'pause' | 'resume' | 'cancel' | null
  /** Called to start the run. */
  onStart: () => void
  /** Called to pause the run. */
  onPause: () => void
  /** Called to resume the run. */
  onResume: () => void
  /** Called to cancel the run. */
  onCancel: () => void
  /** Book slug (for DoneNotice links). */
  slug: string
  /** Whether to show the DoneNotice. */
  isDone: boolean
  /** Whether the run is locked (e.g. analysis running). */
  locked?: boolean
  /** Custom label for the start button (defaults to "Start translation"). */
  startLabel?: string
  /** Show the "done / total" and percentage text label below controls. */
  showLabel?: boolean
  /** Custom label text rendered below controls (overrides default "{done} / {total}"). */
  label?: string
}

const spin = (action: string, pending: RunProgressProps['pending']) => (pending === action ? <Loader2 className="animate-spin" /> : null)

export function RunProgress({
  done,
  total,
  status,
  pending,
  onStart,
  onPause,
  onResume,
  onCancel,
  slug,
  isDone,
  locked = false,
  startLabel,
  showLabel = true,
  label,
}: RunProgressProps) {
  const t = useT().translate
  const pct = useMemo(() => (total > 0 ? Math.min(100, Math.floor((done / total) * 100)) : 0), [done, total])
  const doneStatus = status === 'done'
  const active = status === 'running' || status === 'paused'
  const controls = useMemo(() => {
    const disabled = locked || pending !== null
    return (
      <div className="flex items-center gap-2">
        {active && (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button variant="ghost" disabled={!onCancel || disabled} onClick={onCancel}>
                {spin('cancel', pending) ?? <Square className="size-3.5" />}
                {t.stop}
              </Button>
            </TooltipTrigger>
            <TooltipContent>{t.stopHint}</TooltipContent>
          </Tooltip>
        )}
        {status === 'running' ? (
          <Button variant="secondary" className="min-w-28" disabled={!onPause || disabled} onClick={onPause}>
            {spin('pause', pending) ?? <Pause className="size-3.5" />}
            {t.pause}
          </Button>
        ) : status === 'paused' ? (
          <Button className="min-w-28" disabled={!onResume || disabled} onClick={onResume}>
            {spin('resume', pending) ?? <Play className="size-3.5" />}
            {t.resume}
          </Button>
        ) : total > 0 && status === 'idle' ? (
          <Button className="min-w-36" disabled={!onStart || disabled} onClick={onStart}>
            {spin('start', pending) ?? <Play className="size-3.5" />}
            {startLabel ?? (done > 0 ? t.continueTranslation : t.startTranslation)}
          </Button>
        ) : null}
      </div>
    )
  }, [status, active, pending, locked, onStart, onPause, onResume, onCancel, done, total, t, startLabel])

  return (
    <>
      <div className="flex items-center gap-2">{controls}</div>
      {showLabel && total > 0 && (
        <div className="flex justify-between text-[0.78rem] text-faint mt-1">
          <span>{label ?? `${done} / ${total}`}</span>
          <span>{pct}%</span>
        </div>
      )}
      {total > 0 && (
        <div role="progressbar" aria-label={t.bookTranslated} aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} className="mt-5">
          <Bar value={pct} active={active && !doneStatus} className="h-1.5" tone={doneStatus ? 'ok' : 'primary'} />
        </div>
      )}
      {isDone && <DoneNotice key="done" slug={slug} />}
    </>
  )
}
