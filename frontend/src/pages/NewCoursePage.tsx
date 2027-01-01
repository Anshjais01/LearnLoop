import { useState, type FormEvent } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { AlertTriangle, Search } from 'lucide-react';
import { AppShell } from '@/components/layout';
import { Button, Card, Input } from '@/components/ui';
import { BYOKOnboardingBanner } from '@/features/byok/BYOKOnboardingBanner';
import { classifyJobError, resolveFriendlyError } from '@/features/course-new/jobErrors';
import { JobProgressStepper } from '@/features/course-new/JobProgressStepper';
import { PreviewCard } from '@/features/course-new/PreviewCard';
import { StartPointSelector } from '@/features/course-new/StartPointSelector';
import {
  computeStartTimeSeconds,
  validateStartPoint,
  type StartPointMode,
} from '@/features/course-new/startPoint';
import { StudyAvailabilityStep } from '@/features/course-new/StudyAvailabilityStep';
import { TranscriptPanel } from '@/features/course-new/TranscriptPanel';
import {
  WizardStepIndicator,
  type WizardStep,
} from '@/features/course-new/WizardStepIndicator';
import {
  extractApiErrorMessage,
  useBYOKStatus,
  useCreateCourse,
  useCurrentUser,
  useJobProgress,
  usePasteTranscript,
  usePreviewCourse,
  useRetryJob,
  useUploadTranscriptFile,
  type CoursePreviewDTO,
  type ProcessingJobDTO,
} from '@/hooks';
import { ApiError } from '@/lib/api';
import { isValidYouTubeUrl } from '@/lib/urlParser';

const ALL_WEEKDAYS = [0, 1, 2, 3, 4, 5, 6];

function TranscriptRecoverySection({
  courseId,
  onJobStarted,
}: {
  courseId: string;
  onJobStarted: (job: ProcessingJobDTO) => void;
}) {
  const [transcriptError, setTranscriptError] = useState<string | null>(null);
  const pasteTranscript = usePasteTranscript(courseId);
  const uploadTranscript = useUploadTranscriptFile(courseId);

  return (
    <TranscriptPanel
      heading="Upload or paste a transcript to continue"
      isBusy={pasteTranscript.isPending || uploadTranscript.isPending}
      error={transcriptError}
      onPaste={async (content, format) => {
        setTranscriptError(null);
        try {
          const res = await pasteTranscript.mutateAsync({ content, format });
          onJobStarted(res.job);
        } catch (err) {
          setTranscriptError(extractApiErrorMessage(err));
        }
      }}
      onUploadFile={async (file) => {
        setTranscriptError(null);
        try {
          const res = await uploadTranscript.mutateAsync({ file });
          onJobStarted(res.job);
        } catch (err) {
          setTranscriptError(extractApiErrorMessage(err));
        }
      }}
    />
  );
}

export function NewCoursePage() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const { data: user } = useCurrentUser();
  const { data: byokStatus } = useBYOKStatus();

  const [step, setStep] = useState<WizardStep>('url');
  const [backupPromptDismissed, setBackupPromptDismissed] = useState(false);
  const [url, setUrl] = useState(params.get('url') ?? '');
  const [startMode, setStartMode] = useState<StartPointMode>('beginning');
  const [startHours, setStartHours] = useState('');
  const [startMinutes, setStartMinutes] = useState('');
  const [preview, setPreview] = useState<CoursePreviewDTO | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [regenerate, setRegenerate] = useState(false);

  const [dailyTarget, setDailyTarget] = useState(user?.preferences?.daily_goal_minutes ?? 45);
  const [studyWeekdays, setStudyWeekdays] = useState<number[]>(
    user?.preferences?.preferred_study_days?.length
      ? user.preferences.preferred_study_days
      : ALL_WEEKDAYS,
  );
  const [createError, setCreateError] = useState<string | null>(null);

  const [courseId, setCourseId] = useState<string | null>(null);
  const [createdJob, setCreatedJob] = useState<ProcessingJobDTO | null>(null);

  const previewMutation = usePreviewCourse();
  const createMutation = useCreateCourse();
  const liveJob = useJobProgress(createdJob?.id);
  const retryJob = useRetryJob();

  const activeJob = liveJob ?? createdJob;
  const activeJobFailed = activeJob?.status === 'failed';
  const activeJobError = activeJobFailed
    ? classifyJobError(
        activeJob.error_code,
        activeJob.error_detail,
        undefined,
        { checkpoint: activeJob.checkpoint },
      )
    : null;
  const showTranscriptRecovery =
    step === 'generate' &&
    Boolean(courseId) &&
    activeJobFailed &&
    Boolean(activeJobError?.transcriptActionable);
  const isPlaylistPreview = preview?.kind === 'playlist';
  const effectiveStartSeconds = isPlaylistPreview
    ? 0
    : Math.max(0, computeStartTimeSeconds(startMode, startHours, startMinutes));
  const startPointError = isPlaylistPreview
    ? null
    : validateStartPoint(startMode, startHours, startMinutes, preview?.duration_seconds);

  const handlePreview = async (e: FormEvent) => {
    e.preventDefault();
    setPreviewError(null);
    setPreview(null);
    setRegenerate(false);
    if (!isValidYouTubeUrl(url)) {
      setPreviewError('Please paste a valid YouTube video or playlist URL.');
      return;
    }
    try {
      const data = await previewMutation.mutateAsync(url.trim());
      setPreview(data);
    } catch (err) {
      if (err instanceof ApiError) {
        setPreviewError(resolveFriendlyError(err.code, err.message, 'Could not fetch video metadata.'));
      } else {
        setPreviewError(extractApiErrorMessage(err, 'Could not fetch video metadata.'));
      }
    }
  };

  const handleGenerate = async () => {
    if (!preview) return;
    if (startPointError) {
      setStep('url');
      return;
    }
    setCreateError(null);
    try {
      const res = await createMutation.mutateAsync({
        source_url: preview.canonical_url || url.trim(),
        daily_target_minutes: dailyTarget,
        study_weekdays: studyWeekdays,
        start_time_seconds: effectiveStartSeconds,
        regenerate,
      });
      setCourseId(res.course.id);
      if (res.job) {
        setCreatedJob(res.job);
        setStep('generate');
      } else if (res.deduplicated) {
        navigate(`/courses/${res.course.id}`);
      } else {
        setStep('generate');
      }
    } catch (err) {
      if (err instanceof ApiError) {
        setCreateError(resolveFriendlyError(err.code, err.message, 'Could not start course generation.'));
      } else {
        setCreateError(extractApiErrorMessage(err, 'Could not start course generation.'));
      }
    }
  };

  return (
    <AppShell>
      <div className="mx-auto w-full max-w-[min(100%,52rem)] space-y-4 sm:space-y-5 lg:space-y-6 min-w-0">
        <header className="space-y-3 sm:space-y-4 border-b border-border pb-3.5 sm:pb-4">
          <div className="space-y-1 min-w-0">
            <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-ink-muted">
              Import course
            </p>
            <h1 className="font-serif text-[clamp(1.5rem,1.15rem+1.2vw,2rem)] font-medium leading-tight text-ink break-words">
              Turn a lecture into a plan
            </h1>
          </div>
          <WizardStepIndicator current={step} />
        </header>

        {byokStatus && !byokStatus.setup_complete && (
          <BYOKOnboardingBanner status={byokStatus} />
        )}

        {byokStatus &&
          byokStatus.setup_complete &&
          !byokStatus.backup_validated &&
          !backupPromptDismissed &&
          step === 'url' && (
            <BYOKOnboardingBanner
              status={byokStatus}
              onSkipBackup={() => setBackupPromptDismissed(true)}
            />
          )}

        {step === 'url' && !(byokStatus && !byokStatus.setup_complete) && (
          <div className="space-y-4 sm:space-y-5 min-w-0">
            <Card variant="surface" className="p-4 sm:p-5 space-y-4">
              <form onSubmit={handlePreview} className="space-y-3">
                <Input
                  label="YouTube video or playlist URL"
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                  placeholder="https://www.youtube.com/watch?v=..."
                  error={previewError ?? undefined}
                />
                {!isPlaylistPreview && (
                  <StartPointSelector
                    mode={startMode}
                    onModeChange={setStartMode}
                    hours={startHours}
                    onHoursChange={setStartHours}
                    minutes={startMinutes}
                    onMinutesChange={setStartMinutes}
                    durationSeconds={preview?.duration_seconds}
                    error={startPointError}
                  />
                )}
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <span className="font-mono text-[11px] text-ink-muted break-words min-w-0">
                    Supports watch, youtube, shorts, embed, and playlist URLs
                  </span>
                  <Button
                    type="submit"
                    variant="primary"
                    className="w-full sm:w-auto shrink-0"
                    loading={previewMutation.isPending}
                    leftIcon={<Search className="h-4 w-4" strokeWidth={1.5} />}
                  >
                    Preview
                  </Button>
                </div>
              </form>

              {previewError && (
                <div className="flex items-start gap-2 rounded-sm border border-border bg-surface-2 px-3 py-2.5 text-[13px] text-ink-muted min-w-0">
                  <AlertTriangle
                    className="h-4 w-4 shrink-0 mt-0.5 text-accent-text"
                    strokeWidth={1.5}
                  />
                  <span className="min-w-0 break-words">
                    Need help? Check server integration status in{' '}
                    <button
                      type="button"
                      onClick={() => navigate('/settings')}
                      className="underline text-ink hover:text-accent-text"
                    >
                      Settings
                    </button>
                    .
                  </span>
                </div>
              )}
            </Card>

            {preview && (
              <PreviewCard
                preview={preview}
                onContinue={() => {
                  if (startPointError) return;
                  setRegenerate(false);
                  setStep('availability');
                }}
                onRegenerate={() => {
                  if (startPointError) return;
                  setRegenerate(true);
                  setStep('availability');
                }}
                onOpenExisting={(id) => navigate(`/courses/${id}`)}
              />
            )}
          </div>
        )}

        {step === 'availability' && preview && (
          <StudyAvailabilityStep
            preview={preview}
            startTimeSeconds={effectiveStartSeconds}
            dailyTarget={dailyTarget}
            onDailyTargetChange={setDailyTarget}
            studyWeekdays={studyWeekdays}
            onStudyWeekdaysChange={setStudyWeekdays}
            onBack={() => setStep('url')}
            onGenerate={handleGenerate}
            isCreating={createMutation.isPending}
            error={createError}
          />
        )}

        {step === 'generate' && courseId && (
          activeJob ? (
            <div className="space-y-4 min-w-0">
              <JobProgressStepper
                job={activeJob}
                videoTitle={preview?.title}
                isRetrying={retryJob.isPending}
                onRetry={() => retryJob.mutate(activeJob.id)}
                onOpenCourse={() => navigate(`/courses/${courseId}`)}
              />
              {showTranscriptRecovery && (
                <TranscriptRecoverySection
                  courseId={courseId}
                  onJobStarted={(job) => setCreatedJob(job)}
                />
              )}
            </div>
          ) : (
            <Card variant="index" className="p-4 sm:p-5 space-y-4">
              <h2 className="font-serif text-[22px] font-medium text-ink">Course created</h2>
              <p className="text-[14px] text-ink-muted">
                No background job was returned by the server. Open the course to review its status.
              </p>
              <div className="flex justify-end">
                <Button variant="primary" className="w-full sm:w-auto" onClick={() => navigate(`/courses/${courseId}`)}>
                  Open Course
                </Button>
              </div>
            </Card>
          )
        )}
      </div>
    </AppShell>
  );
}

export default NewCoursePage;
