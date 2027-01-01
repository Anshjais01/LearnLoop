import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  ListVideo,
  Loader2,
  RefreshCw,
  RotateCcw,
  Settings,
  XCircle,
} from 'lucide-react';
import { Button, Card } from '@/components/ui';
import type { JobStage, ProcessingJobDTO } from '@/hooks';
import { cn } from '@/lib/cn';
import {
  classifyJobError,
  getFallbackStatusSummary,
  type SanitizedProviderEvent,
} from './jobErrors';

interface StepDefinition {
  id: string;
  label: string;
  stages: JobStage[];
}

const PROGRESS_STEPS: StepDefinition[] = [
  { id: 'metadata', label: 'Fetching metadata', stages: ['fetching_metadata'] },
  {
    id: 'video',
    label: 'Analyzing video with AI',
    stages: ['fetching_transcript', 'analyzing_video', 'segmenting'],
  },
  {
    id: 'topics',
    label: 'Extracting topics & subtopics',
    stages: ['outlining', 'reconciling', 'validating'],
  },
  {
    id: 'content',
    label: 'Generating notes & quizzes',
    stages: ['generating_notes', 'generating_quizzes'],
  },
  { id: 'schedule', label: 'Building daily schedule', stages: ['scheduling'] },
  { id: 'ready', label: 'Ready', stages: ['completed'] },
];

const QUEUE_STALL_WARNING_MS = 15_000;

function ProviderEventHistory({
  events,
  open,
  onToggle,
  id,
  tone = 'neutral',
}: {
  events: SanitizedProviderEvent[];
  open: boolean;
  onToggle: () => void;
  id: string;
  tone?: 'neutral' | 'danger';
}) {
  if (events.length === 0) return null;
  return (
    <div
      className={cn(
        'border-t pt-2.5 space-y-2 min-w-0',
        tone === 'danger' ? 'border-danger/25' : 'border-border/70',
      )}
    >
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={onToggle}
        className={cn(
          'inline-flex items-center gap-1.5 font-mono text-[11px] font-medium transition-colors hover:opacity-80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-bg rounded-sm',
          tone === 'danger'
            ? 'text-danger focus-visible:ring-danger'
            : 'text-ink-muted hover:text-ink focus-visible:ring-accent',
        )}
      >
        {open ? (
          <ChevronUp className="h-3.5 w-3.5 shrink-0" strokeWidth={1.75} />
        ) : (
          <ChevronDown className="h-3.5 w-3.5 shrink-0" strokeWidth={1.75} />
        )}
        <span>
          {open
            ? 'Hide provider events'
            : `Show provider events (${events.length})`}
        </span>
      </button>

      {open && (
        <ol
          id={id}
          className="space-y-1.5 rounded-sm border border-border bg-surface p-2.5 min-w-0"
        >
          {events.map((ev, idx) => (
            <li
              key={`${ev.at ?? 'ev'}-${idx}`}
              className="space-y-0.5 text-[12px] text-ink-muted min-w-0"
            >
              <div className="flex flex-wrap items-center gap-1.5 font-mono text-[11px] text-ink min-w-0">
                <span className="font-medium">{ev.fromProviderLabel}</span>
                <ArrowRight className="h-3 w-3 shrink-0 text-ink-muted" strokeWidth={1.75} />
                <span className="font-medium">{ev.toProviderLabel}</span>
                {ev.reason && (
                  <span className="rounded-sm border border-border bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-muted">
                    {ev.reason}
                  </span>
                )}
              </div>
              {ev.message && (
                <p className="leading-relaxed break-words [overflow-wrap:anywhere]">{ev.message}</p>
              )}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

function findActiveStepIndex(stage: JobStage): number {
  if (stage === 'queued') return -1;
  const idx = PROGRESS_STEPS.findIndex((step) => step.stages.includes(stage));
  return idx >= 0 ? idx : -1;
}

function getActiveVideoTitle(
  checkpoint: Record<string, unknown> | null | undefined,
  fallbackTitle?: string,
): string | null {
  const candidates = [checkpoint?.current_video_title, checkpoint?.title, fallbackTitle];
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim().length > 0) {
      return candidate.trim();
    }
  }
  return null;
}

function getPlaylistProgress(
  checkpoint: Record<string, unknown> | null | undefined,
): { completed: number; total: number } | null {
  if (!checkpoint) return null;
  const completedCount = checkpoint.playlist_completed_count;
  const totalCount =
    typeof checkpoint.playlist_total_count === 'number'
      ? checkpoint.playlist_total_count
      : checkpoint.playlist_total;
  if (typeof completedCount === 'number' && typeof totalCount === 'number' && totalCount > 1) {
    return { completed: completedCount, total: totalCount };
  }
  const doneIds = Array.isArray(checkpoint.completed_video_ids)
    ? checkpoint.completed_video_ids.length
    : null;
  const order = Array.isArray(checkpoint.playlist_order) ? checkpoint.playlist_order.length : null;
  if (doneIds !== null && order !== null && order > 1) {
    return { completed: doneIds, total: order };
  }
  return null;
}

export function JobProgressStepper({
  job,
  videoTitle,
  onRetry,
  isRetrying,
  onOpenCourse,
  hideContinueButton = false,
}: {
  job: ProcessingJobDTO;
  videoTitle?: string;
  onRetry: () => void;
  isRetrying: boolean;
  onOpenCourse: () => void;
  hideContinueButton?: boolean;
}) {
  const currentIdx = findActiveStepIndex(job.stage);
  const failed = job.status === 'failed';
  const done = job.status === 'completed';
  const isQueued = job.status === 'queued' && job.stage === 'queued';
  const playlistProgress = getPlaylistProgress(job.checkpoint);
  const activeTitle = getActiveVideoTitle(job.checkpoint, videoTitle);
  const pct = Math.min(100, Math.max(0, Math.round(job.progress_pct)));

  const [waitedMs, setWaitedMs] = useState(0);
  const [showDetails, setShowDetails] = useState(false);
  const [showTechDetails, setShowTechDetails] = useState(false);
  const [showProviderEvents, setShowProviderEvents] = useState(false);

  useEffect(() => {
    if (!isQueued) {
      setWaitedMs(0);
      return;
    }
    const refTs = Date.parse(job.updated_at || job.created_at || '');
    const startTs = Number.isNaN(refTs) ? Date.now() : refTs;
    const update = () => setWaitedMs(Math.max(0, Date.now() - startTs));
    update();
    const timer = window.setInterval(update, 2000);
    return () => window.clearInterval(timer);
  }, [isQueued, job.updated_at, job.created_at]);

  const queueStalled = isQueued && job.attempts === 0 && waitedMs >= QUEUE_STALL_WARNING_MS;
  const fallback = getFallbackStatusSummary(job);
  const classifiedError = failed
    ? classifyJobError(
        job.error_code,
        job.error_detail,
        'Check your configured AI providers in Settings → API Providers and retry.',
        { checkpoint: job.checkpoint },
      )
    : null;

  const fallbackModelSuffix = fallback.modelUsed ? ` (${fallback.modelUsed})` : '';
  const fallbackBannerTitle = fallback.isRecoveredFallback
    ? `Completed with backup provider (${fallback.activeProviderLabel})`
    : `Switched to ${fallback.toProviderLabel} automatically`;
  const fallbackBannerBody = fallback.fromProvider
    ? fallback.isRecoveredFallback
      ? `${fallback.fromProviderLabel} hit ${fallback.lastReasonLabel}. Generation recovered automatically using ${fallback.activeProviderLabel}${fallbackModelSuffix}.`
      : `${fallback.fromProviderLabel} hit ${fallback.lastReasonLabel}. Continuing automatically with ${fallback.toProviderLabel}${fallbackModelSuffix} from your saved checkpoint — no manual retry needed.`
    : fallback.isRecoveredFallback
      ? `Generation completed automatically using backup provider ${fallback.activeProviderLabel}${fallbackModelSuffix}.`
      : `Continuing automatically with backup provider ${fallback.toProviderLabel}${fallbackModelSuffix} from your saved checkpoint — no manual retry needed.`;

  const shortStatusLabel = failed
    ? classifiedError?.title ?? 'Generation failed'
    : done
      ? 'Ready'
      : isQueued
        ? 'Waiting for worker'
        : currentIdx >= 0
          ? (PROGRESS_STEPS[currentIdx]?.label ?? 'Processing')
          : 'Processing';

  const progressAriaLabel = activeTitle
    ? `${shortStatusLabel} — ${activeTitle}`
    : shortStatusLabel;

  const failedStepStage =
    typeof job.checkpoint?.failed_stage === 'string'
      ? (job.checkpoint.failed_stage as JobStage)
      : typeof job.checkpoint?.stage === 'string'
        ? (job.checkpoint.stage as JobStage)
        : null;
  const failedStepIdx = failedStepStage ? findActiveStepIndex(failedStepStage) : -1;

  return (
    <Card variant="index" className="p-4 sm:p-5 space-y-4 min-w-0">
      <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-2.5 sm:gap-4 min-w-0">
        <div className="space-y-1 min-w-0 flex-1">
          <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-ink-muted">
            Step 3 · Generate course
          </p>
          <h2 className="font-serif text-[clamp(1.25rem,1.1rem+0.5vw,1.375rem)] font-medium text-ink break-words">
            {done
              ? 'Course is ready'
              : failed
                ? 'Generation failed'
                : isQueued
                  ? 'Waiting for worker'
                  : 'Building your course'}
          </h2>
          {activeTitle && (
            <p className="truncate text-[13px] font-medium text-ink min-w-0" title={activeTitle}>
              {activeTitle}
            </p>
          )}
        </div>

        {playlistProgress && (
          <div className="inline-flex max-w-full shrink-0 flex-wrap items-center gap-1.5 self-start rounded-sm border border-border bg-surface-2 px-2.5 py-1 font-mono text-[11px] text-ink tabular-nums">
            <ListVideo className="h-3.5 w-3.5 shrink-0 text-ink-muted" strokeWidth={1.5} />
            <span>
              Playlist progress: {playlistProgress.completed} of {playlistProgress.total} videos
            </span>
          </div>
        )}
      </div>

      {/* Compact linear progress bar + live percentage readout */}
      <div className="space-y-2 min-w-0">
        <div className="flex items-center justify-between gap-3 min-w-0">
          <div className="flex items-center gap-1.5 min-w-0">
            {done ? (
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-done" strokeWidth={1.75} />
            ) : failed ? (
              <XCircle className="h-3.5 w-3.5 shrink-0 text-danger" strokeWidth={1.75} />
            ) : isQueued ? (
              <Clock className="h-3.5 w-3.5 shrink-0 text-ink-muted" strokeWidth={1.5} />
            ) : (
              <Loader2
                className="h-3.5 w-3.5 shrink-0 animate-spin text-accent-text"
                strokeWidth={1.75}
              />
            )}
            <span
              className={cn(
                'truncate text-[13px] font-medium min-w-0',
                done ? 'text-done' : failed ? 'text-danger' : 'text-ink',
              )}
              title={shortStatusLabel}
            >
              {shortStatusLabel}
            </span>
          </div>
          <span
            className={cn(
              'font-mono text-[13px] font-medium tabular-nums shrink-0',
              done ? 'text-done' : failed ? 'text-danger' : 'text-ink',
            )}
          >
            {pct}%
          </span>
        </div>

        <div className="flex items-center gap-3 min-w-0">
          <div
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={pct}
            aria-label={progressAriaLabel}
            className="h-2.5 flex-1 min-w-0 overflow-hidden rounded-full border border-border bg-surface-2"
          >
            <div
              className={cn(
                'h-full rounded-full transition-[width] duration-base ease-paper',
                failed ? 'bg-danger' : done ? 'bg-done' : 'bg-accent',
              )}
              style={{ width: `${pct}%` }}
            />
          </div>
        </div>

        {isQueued && (
          <p className="font-mono text-[11px] text-ink-muted break-words">
            Queued — waiting for the background worker to start analysis
          </p>
        )}

        {!failed && !done && !isQueued && job.message && (
          <p className="text-[12px] text-ink-muted break-words">{job.message}</p>
        )}
      </div>

      {/* Informational automatic provider fallback status (not an error) */}
      {!failed && fallback.hasFallback && (
        <div
          role="status"
          aria-live="polite"
          className={cn(
            'space-y-2.5 rounded-sm border p-3.5 text-[13px] text-ink min-w-0',
            fallback.isRecoveredFallback
              ? 'border-done/35 bg-[var(--done-wash)]'
              : 'border-accent/40 bg-[var(--warning-soft)]',
          )}
        >
          <div className="flex items-start gap-2.5 min-w-0">
            <RefreshCw
              className={cn(
                'h-4 w-4 shrink-0 mt-0.5',
                fallback.isRecoveredFallback ? 'text-done' : 'text-[var(--warning-text)]',
              )}
              strokeWidth={1.75}
            />
            <div className="min-w-0 flex-1 space-y-1">
              <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                <span
                  className={cn(
                    'inline-flex items-center rounded-sm border bg-surface px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.06em]',
                    fallback.isRecoveredFallback
                      ? 'border-done/35 text-done'
                      : 'border-accent/40 text-[var(--warning-text)]',
                  )}
                >
                  {fallback.isRecoveredFallback ? 'Recovered via backup' : 'Automatic fallback'}
                </span>
                {fallback.activeProvider && (
                  <span className="font-mono text-[11px] text-ink-muted">
                    {fallback.activeProviderLabel}
                  </span>
                )}
              </div>
              <h3 className="text-[13px] font-semibold text-ink break-words">
                {fallbackBannerTitle}
              </h3>
              <p className="text-[12px] leading-relaxed text-ink-muted break-words [overflow-wrap:anywhere]">
                {fallbackBannerBody}
              </p>
            </div>
          </div>

          <ProviderEventHistory
            events={fallback.events}
            open={showProviderEvents}
            onToggle={() => setShowProviderEvents((prev) => !prev)}
            id="job-provider-events"
            tone="neutral"
          />
        </div>
      )}

      {/* Collapsible stage breakdown (hidden by default) */}
      <div className="border-t border-border pt-3 space-y-2.5 min-w-0">
        <button
          type="button"
          aria-expanded={showDetails}
          aria-controls="job-stage-details"
          onClick={() => setShowDetails((prev) => !prev)}
          className="inline-flex items-center gap-1.5 font-mono text-[11px] font-medium text-ink-muted transition-colors hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-2 focus-visible:ring-offset-bg rounded-sm"
        >
          {showDetails ? (
            <ChevronUp className="h-3.5 w-3.5 shrink-0" strokeWidth={1.75} />
          ) : (
            <ChevronDown className="h-3.5 w-3.5 shrink-0" strokeWidth={1.75} />
          )}
          <span>{showDetails ? 'Hide stage details' : 'Show stage details'}</span>
        </button>

        {showDetails && (
          <ol id="job-stage-details" className="space-y-1.5 min-w-0">
            {PROGRESS_STEPS.map((step, idx) => {
              const isComplete =
                done ||
                (!failed && currentIdx >= 0 && idx < currentIdx) ||
                (failed && failedStepIdx >= 0 && idx < failedStepIdx);
              const isActive = !done && !failed && currentIdx >= 0 && idx === currentIdx;
              const isErrorStep = failed && failedStepIdx >= 0 && idx === failedStepIdx;
              return (
                <li
                  key={step.id}
                  className={cn(
                    'flex items-center gap-2 rounded-sm border px-3 py-1.5 text-[13px] min-w-0',
                    isComplete
                      ? 'border-done/30 bg-[var(--done-wash)] text-done'
                      : isErrorStep
                        ? 'border-danger/40 bg-[var(--danger-wash)] text-danger font-medium'
                        : isActive
                          ? 'border-accent/60 bg-accent/10 text-ink font-medium'
                          : 'border-border bg-bg text-ink-muted',
                  )}
                >
                  {isComplete ? (
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0" strokeWidth={1.75} />
                  ) : isErrorStep ? (
                    <XCircle className="h-3.5 w-3.5 shrink-0" strokeWidth={1.75} />
                  ) : isActive ? (
                    <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" strokeWidth={1.75} />
                  ) : (
                    <span className="h-2 w-2 rounded-full bg-border shrink-0 mx-0.5" />
                  )}
                  <span className="min-w-0 break-words">{step.label}</span>
                </li>
              );
            })}
          </ol>
        )}
      </div>

      {queueStalled && !failed && (
        <div
          role="alert"
          className="rounded-sm border border-accent/50 bg-accent/10 p-3.5 text-[13px] text-ink"
        >
          <div className="flex items-start gap-2 min-w-0">
            <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-accent-text" strokeWidth={1.5} />
            <p className="leading-relaxed min-w-0 break-words">
              This job has been waiting in the queue for over{' '}
              {Math.max(15, Math.floor(waitedMs / 1000))}s without a worker claiming it. Ensure the
              background worker is running (`python -m app.workers.job_worker`) or try again.
            </p>
          </div>
        </div>
      )}

      {failed && classifiedError && (
        <div
          role="alert"
          className="space-y-3 rounded-sm border border-danger/40 bg-[var(--danger-wash)] p-3.5 sm:p-4 text-[13px] text-ink min-w-0"
        >
          <div className="flex items-start gap-2.5 min-w-0">
            <XCircle className="h-4 w-4 shrink-0 mt-0.5 text-danger" strokeWidth={1.75} />
            <div className="min-w-0 flex-1 space-y-1.5">
              <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                <span className="inline-flex items-center rounded-sm border border-danger/40 bg-surface px-2 py-0.5 font-mono text-[10px] font-medium uppercase tracking-[0.06em] text-danger">
                  {classifiedError.providerLabel}
                </span>
                <span className="inline-flex items-center rounded-sm border border-border bg-surface-2 px-2 py-0.5 font-mono text-[10px] uppercase tracking-[0.06em] text-ink-muted">
                  {classifiedError.category}
                </span>
                <span className="font-mono text-[11px] text-ink-muted break-all">
                  {classifiedError.code}
                </span>
              </div>

              <h3 className="text-[14px] font-semibold text-danger break-words">
                {classifiedError.title}
              </h3>
              <p className="leading-relaxed text-ink break-words [overflow-wrap:anywhere]">
                {classifiedError.message}
              </p>
              <p className="text-[12px] leading-relaxed text-ink-muted break-words [overflow-wrap:anywhere]">
                {classifiedError.hint}
              </p>
            </div>
          </div>

          <ProviderEventHistory
            events={fallback.events}
            open={showProviderEvents}
            onToggle={() => setShowProviderEvents((prev) => !prev)}
            id="job-error-provider-events"
            tone="danger"
          />

          {classifiedError.sanitizedDetail && (
            <div className="border-t border-danger/25 pt-2.5 space-y-2 min-w-0">
              <button
                type="button"
                aria-expanded={showTechDetails}
                aria-controls="job-error-technical-details"
                onClick={() => setShowTechDetails((prev) => !prev)}
                className="inline-flex items-center gap-1.5 font-mono text-[11px] font-medium text-danger transition-colors hover:opacity-80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-danger focus-visible:ring-offset-2 focus-visible:ring-offset-bg rounded-sm"
              >
                {showTechDetails ? (
                  <ChevronUp className="h-3.5 w-3.5 shrink-0" strokeWidth={1.75} />
                ) : (
                  <ChevronDown className="h-3.5 w-3.5 shrink-0" strokeWidth={1.75} />
                )}
                <span>
                  {showTechDetails ? 'Hide technical details' : 'Show technical details'}
                </span>
              </button>

              {showTechDetails && (
                <pre
                  id="job-error-technical-details"
                  className="max-h-40 overflow-y-auto overflow-x-auto rounded-sm border border-border bg-surface p-2.5 font-mono text-[11px] leading-relaxed text-ink-muted whitespace-pre-wrap break-words [overflow-wrap:anywhere]"
                >
                  {classifiedError.sanitizedDetail}
                </pre>
              )}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2 pt-0.5">
            <Button
              size="sm"
              variant="secondary"
              loading={isRetrying}
              leftIcon={<RotateCcw className="h-3.5 w-3.5" strokeWidth={1.5} />}
              onClick={onRetry}
            >
              Retry
            </Button>
            {classifiedError.needsProviderConfig && (
              <Link
                to="/settings/api-providers"
                className="inline-flex items-center gap-1.5 rounded-sm border border-border bg-surface px-3 py-1.5 text-[12px] font-medium text-ink transition-colors hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-2 focus-visible:ring-offset-bg"
              >
                <Settings className="h-3.5 w-3.5 shrink-0 text-ink-muted" strokeWidth={1.5} />
                <span>Configure providers</span>
              </Link>
            )}
          </div>
        </div>
      )}

      {(done || !hideContinueButton) && (
        <div className="flex justify-end pt-1">
          {done ? (
            <Button variant="primary" className="w-full sm:w-auto" onClick={onOpenCourse}>
              Open Course
            </Button>
          ) : (
            <Button variant="secondary" disabled className="w-full sm:w-auto">
              Continue to course
            </Button>
          )}
        </div>
      )}
    </Card>
  );
}
