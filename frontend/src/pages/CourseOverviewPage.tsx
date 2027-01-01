import { lazy, Suspense, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ArrowLeft, CheckCircle2, Play, Trash2 } from 'lucide-react';
import { AppShell } from '@/components/layout';
import { Button, Card, Chip, Dialog, PanelFallback, ProgressBar, Skeleton, Tabs, type ChipTone } from '@/components/ui';
import { classifyJobError } from '@/features/course-new/jobErrors';
import { JobProgressStepper } from '@/features/course-new/JobProgressStepper';
import { TranscriptPanel } from '@/features/course-new/TranscriptPanel';

const TopicEditor = lazy(() =>
  import('@/features/course-editor/TopicEditor').then((m) => ({ default: m.TopicEditor })),
);
const SchedulePlanner = lazy(() =>
  import('@/features/schedule/SchedulePlanner').then((m) => ({ default: m.SchedulePlanner })),
);
import {
  extractApiErrorMessage,
  useCourseDetail,
  useCourseProgress,
  useCourseSchedule,
  useDeleteCourse,
  useJobProgress,
  usePasteTranscript,
  useRetryJob,
  useUploadTranscriptFile,
} from '@/hooks';
import { computeOutlineDurationBreakdown } from '@/lib/courseProgress';
import { formatDuration, formatTimeRange } from '@/lib/time';
import { useUiStore } from '@/stores/uiStore';

type OverviewTab = 'outline' | 'editor' | 'schedule';

const STATUS_TONE: Record<string, ChipTone> = {
  ready: 'success',
  processing: 'accent',
  pending: 'warning',
  needs_transcript: 'warning',
  failed: 'danger',
  archived: 'neutral',
};

export function CourseOverviewPage() {
  const { courseId = '' } = useParams<{ courseId: string }>();
  const navigate = useNavigate();
  const pushToast = useUiStore((s) => s.pushToast);

  const [tab, setTab] = useState<OverviewTab>('outline');
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [transcriptError, setTranscriptError] = useState<string | null>(null);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);

  const { data: course, isLoading, error } = useCourseDetail(courseId);
  const { data: schedule } = useCourseSchedule(courseId);
  const { data: progress } = useCourseProgress(courseId);
  const deleteCourse = useDeleteCourse();
  const pasteTranscript = usePasteTranscript(courseId);
  const uploadTranscript = useUploadTranscriptFile(courseId);
  const retryJob = useRetryJob();

  const latestJobId = activeJobId ?? course?.jobs?.[0]?.id ?? null;
  const liveJob = useJobProgress(latestJobId);

  const topics = useMemo(() => course?.topics ?? [], [course?.topics]);
  const totalLessons = useMemo(
    () => topics.reduce((sum, t) => sum + t.lessons.length, 0),
    [topics],
  );
  const completedLessons = useMemo(
    () => topics.reduce((sum, t) => sum + t.lessons.filter((l) => l.is_completed).length, 0),
    [topics],
  );
  const firstLessonId = topics[0]?.lessons?.[0]?.id ?? null;
  const completionPct = progress?.completion_pct ?? 0;
  const outlineBreakdown = useMemo(
    () => computeOutlineDurationBreakdown(topics),
    [topics],
  );
  const { outlineDurationSeconds, remainingSeconds } = outlineBreakdown;

  const handleDelete = async () => {
    try {
      await deleteCourse.mutateAsync(courseId);
      pushToast({ title: 'Course deleted', tone: 'success' });
      navigate('/dashboard', { replace: true });
    } catch (err) {
      pushToast({ title: 'Could not delete course', description: extractApiErrorMessage(err), tone: 'danger' });
    }
  };

  if (isLoading) {
    return (
      <AppShell>
        <div className="space-y-5">
          <Skeleton className="h-6 w-32" />
          <Skeleton className="h-24 w-full rounded-card" />
          <Skeleton className="h-72 w-full rounded-card" />
        </div>
      </AppShell>
    );
  }

  if (error || !course) {
    return (
      <AppShell>
        <Card className="p-6 space-y-3">
          <h1 className="font-serif text-[28px] font-medium text-text">Course not found</h1>
          <Link to="/dashboard">
            <Button variant="secondary">Back to dashboard</Button>
          </Link>
        </Card>
      </AppShell>
    );
  }

  const latestJobActive =
    liveJob?.status === 'queued' || liveJob?.status === 'running';
  const latestJobFailed = liveJob?.status === 'failed';
  const latestJobError = latestJobFailed
    ? classifyJobError(
        liveJob.error_code,
        liveJob.error_detail,
        undefined,
        { checkpoint: liveJob.checkpoint },
      )
    : null;
  const showTranscriptPanel =
    (course.status === 'needs_transcript' && !latestJobActive) ||
    (latestJobFailed &&
      Boolean(latestJobError?.transcriptActionable || course.status === 'failed'));

  const remainingLabel =
    topics.length > 0 && outlineDurationSeconds > 0
      ? (totalLessons > 0 && completedLessons >= totalLessons) || remainingSeconds === 0
        ? '0 min left'
        : `${formatDuration(remainingSeconds)} left to watch`
      : null;

  const progressLabel =
    totalLessons > 0
      ? remainingLabel
        ? `${completedLessons} of ${totalLessons} lessons completed · ${remainingLabel}`
        : `${completedLessons} of ${totalLessons} lessons completed`
      : remainingLabel ?? 'Course progress';

  return (
    <AppShell>
      <div className="space-y-6 min-w-0">
        <header className="scroll-mt-[72px] space-y-5 border-b border-border pb-6 min-w-0">
          <Link
            to="/dashboard"
            className="inline-flex items-center gap-1.5 text-[13px] font-medium text-text-muted hover:text-text transition-colors"
          >
            <ArrowLeft className="h-4 w-4" strokeWidth={1.75} /> Back to desk
          </Link>

          <div className="flex flex-col md:flex-row md:items-start justify-between gap-4 min-w-0">
            <div className="min-w-0 space-y-2.5 flex-1">
              <div className="flex items-center gap-2.5 flex-wrap">
                <Chip tone={STATUS_TONE[course.status] ?? 'neutral'}>
                  {course.status.replace(/_/g, ' ')}
                </Chip>
                <span className="text-[13px] text-text-muted tabular-nums">
                  {formatDuration(course.total_duration_seconds)}
                </span>
                {topics.length > 0 && (
                  <span className="text-[13px] text-text-muted tabular-nums">
                    {topics.length} {topics.length === 1 ? 'topic' : 'topics'}
                  </span>
                )}
              </div>
              <h1 className="font-serif text-[clamp(2rem,2.6vw,2.75rem)] font-normal leading-[1.1] tracking-[-0.02em] text-text break-words">
                {course.title}
              </h1>
              {course.channel_title && (
                <p className="text-[14px] text-text-secondary">{course.channel_title}</p>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-3 shrink-0 md:pt-1">
              {firstLessonId && (
                <Link to={`/courses/${course.id}/lessons/${firstLessonId}`}>
                  <Button
                    variant="primary"
                    size="md"
                    leftIcon={<Play className="h-[18px] w-[18px]" strokeWidth={1.75} />}
                  >
                    Start learning
                  </Button>
                </Link>
              )}
              <Button
                variant="danger"
                size="md"
                aria-label="Delete course"
                onClick={() => setConfirmDelete(true)}
                leftIcon={<Trash2 className="h-[18px] w-[18px]" strokeWidth={1.75} />}
              >
                Delete
              </Button>
            </div>
          </div>

          <ProgressBar
            value={completionPct}
            label={progressLabel}
            showValue
            size="md"
            className="max-w-[560px]"
          />
        </header>

        {liveJob && liveJob.status !== 'completed' && (
          <JobProgressStepper
            job={liveJob}
            isRetrying={retryJob.isPending}
            onRetry={() => retryJob.mutate(liveJob.id)}
            onOpenCourse={() => setActiveJobId(null)}
            hideContinueButton
          />
        )}

        {showTranscriptPanel && (
          <TranscriptPanel
            heading={
              latestJobFailed
                ? 'Upload or paste a transcript to continue'
                : 'Upload or paste a transcript'
            }
            isBusy={pasteTranscript.isPending || uploadTranscript.isPending}
            error={transcriptError}
            onPaste={async (content, format) => {
              setTranscriptError(null);
              try {
                const res = await pasteTranscript.mutateAsync({ content, format });
                setActiveJobId(res.job.id);
              } catch (err) {
                setTranscriptError(extractApiErrorMessage(err));
              }
            }}
            onUploadFile={async (file) => {
              setTranscriptError(null);
              try {
                const res = await uploadTranscript.mutateAsync({ file });
                setActiveJobId(res.job.id);
              } catch (err) {
                setTranscriptError(extractApiErrorMessage(err));
              }
            }}
          />
        )}

        <Tabs
          value={tab}
          onValueChange={setTab}
          items={[
            { value: 'outline', label: 'Outline', count: topics.length },
            { value: 'editor', label: 'Topic Editor' },
            { value: 'schedule', label: 'Schedule Planner', count: schedule?.total_days },
          ]}
        />

        {tab === 'outline' && (
          topics.length === 0 ? (
            <Card className="p-6 text-[15px] text-text-muted">
              No topics yet. Attach a transcript above or add topics manually in Topic Editor.
            </Card>
          ) : (
            <Card variant="surface" padding="none" className="divide-y divide-border overflow-hidden">
              {topics.map((topic, idx) => (
                <div
                  key={topic.id}
                  className="p-5 space-y-3 transition-colors duration-fast hover:bg-surface-2/50 min-w-0"
                >
                  <div className="flex items-start justify-between gap-4 min-w-0">
                    <div className="min-w-0 space-y-1">
                      <p className="text-[11px] font-semibold uppercase tracking-[0.06em] text-text-muted tabular-nums">
                        TOPIC {String(idx + 1).padStart(2, '0')}
                        <span className="mx-1.5 text-border-strong">·</span>
                        <span className="font-normal normal-case tracking-normal">
                          {formatTimeRange(topic.start_seconds, topic.end_seconds)}
                        </span>
                      </p>
                      <h3 className="font-sans text-[17px] font-semibold leading-snug text-text break-words">
                        {topic.title}
                      </h3>
                      {topic.summary && (
                        <p className="text-[14px] leading-relaxed text-text-secondary max-w-[75ch] break-words">
                          {topic.summary}
                        </p>
                      )}
                    </div>
                    {topic.is_completed && (
                      <Chip
                        tone="success"
                        icon={<CheckCircle2 className="h-3.5 w-3.5" strokeWidth={1.75} />}
                        className="shrink-0"
                      >
                        Done
                      </Chip>
                    )}
                  </div>

                  {topic.lessons.length > 0 && (
                    <div className="flex flex-wrap gap-2 pt-1">
                      {topic.lessons.map((lesson) => (
                        <Link key={lesson.id} to={`/courses/${course.id}/lessons/${lesson.id}`}>
                          <Button
                            size="sm"
                            variant="secondary"
                            leftIcon={
                              lesson.is_completed ? (
                                <CheckCircle2 className="h-3.5 w-3.5 text-success" strokeWidth={1.75} />
                              ) : undefined
                            }
                          >
                            {lesson.part_label ?? lesson.title}
                          </Button>
                        </Link>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </Card>
          )
        )}

        {tab === 'editor' && (
          <Suspense fallback={<PanelFallback />}>
            <TopicEditor courseId={course.id} topics={topics} />
          </Suspense>
        )}

        {tab === 'schedule' && (
          <Suspense fallback={<PanelFallback />}>
            <SchedulePlanner
              courseId={course.id}
              schedule={schedule}
              defaultTargetMinutes={course.daily_target_minutes}
              hasTopics={topics.length > 0}
            />
          </Suspense>
        )}
      </div>

      <Dialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        title="Delete course?"
        description="This permanently removes the course, its topics, schedule, notes, and quiz history."
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmDelete(false)}>Cancel</Button>
            <Button variant="danger" loading={deleteCourse.isPending} onClick={handleDelete}>
              Delete course
            </Button>
          </>
        }
      >
        <p className="text-[14px] text-text-secondary">
          Course: <strong className="text-text">{course.title}</strong>
        </p>
      </Dialog>
    </AppShell>
  );
}

export default CourseOverviewPage;
