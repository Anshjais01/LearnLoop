import { Link } from 'react-router-dom';
import {
  AlertCircle,
  ArrowRight,
  BookOpen,
  CheckCircle2,
  Clock,
  FileText,
  Loader2,
  Plus,
} from 'lucide-react';
import { AppShell } from '@/components/layout';
import { Button, Card, Chip, Skeleton, type ChipTone } from '@/components/ui';
import { StreakPanel } from '@/features/dashboard/StreakPanel';
import { BYOKOnboardingBanner } from '@/features/byok/BYOKOnboardingBanner';
import { RotationReminderBanner } from '@/features/byok/RotationReminderBanner';
import { useBYOKStatus, useCourses, useCurrentUser, useStreaks } from '@/hooks';
import { formatDuration } from '@/lib/time';

const STATUS_META: Record<string, { label: string; tone: ChipTone }> = {
  ready: { label: 'Ready', tone: 'success' },
  processing: { label: 'Processing', tone: 'accent' },
  pending: { label: 'Queued', tone: 'warning' },
  needs_transcript: { label: 'Needs transcript', tone: 'warning' },
  failed: { label: 'Failed', tone: 'danger' },
  archived: { label: 'Archived', tone: 'neutral' },
};

function renderStatusIcon(status: string) {
  if (status === 'ready') return <CheckCircle2 className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />;
  if (status === 'processing') return <Loader2 className="h-3.5 w-3.5 animate-spin" strokeWidth={1.75} aria-hidden="true" />;
  if (status === 'pending') return <Clock className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />;
  if (status === 'needs_transcript') return <FileText className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />;
  if (status === 'failed') return <AlertCircle className="h-3.5 w-3.5" strokeWidth={1.75} aria-hidden="true" />;
  return null;
}

export function DashboardPage() {
  const { data: user } = useCurrentUser();
  const { data: courses, isLoading: coursesLoading, error: coursesError, refetch } = useCourses();
  const { data: streaks, isLoading: streaksLoading } = useStreaks(90);
  const { data: byokStatus } = useBYOKStatus();

  const firstName = user?.display_name?.split(' ')[0] ?? 'learner';
  const activeCourses = courses ?? [];

  return (
    <AppShell>
      <div className="space-y-6 lg:space-y-8 min-w-0">
        <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-4 border-b border-border pb-5">
          <div className="space-y-1 min-w-0">
            <p className="text-[12px] font-medium text-text-muted">
              Study desk
            </p>
            <h1 className="font-serif text-[clamp(2rem,2.6vw,2.75rem)] font-normal leading-[1.1] tracking-[-0.02em] text-text break-words">
              Welcome back, {firstName}
            </h1>
          </div>
          <Link to="/courses/new" className="block sm:inline-block shrink-0">
            <Button
              variant="primary"
              size="md"
              className="w-full sm:w-auto"
              leftIcon={<Plus className="h-[18px] w-[18px]" strokeWidth={1.75} />}
            >
              New course
            </Button>
          </Link>
        </div>

        {byokStatus && !byokStatus.setup_complete && (
          <BYOKOnboardingBanner status={byokStatus} compact />
        )}

        <RotationReminderBanner />

        <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_352px] gap-6 xl:gap-8 items-start">
          <div className="min-w-0 space-y-5">
            <section className="space-y-4 min-w-0 scroll-mt-[72px]">
              <div className="flex items-baseline justify-between gap-3">
                <h2 className="font-sans text-[18px] font-semibold text-text">
                  My courses
                </h2>
                <span className="text-[13px] text-text-muted tabular-nums shrink-0">
                  {activeCourses.length} {activeCourses.length === 1 ? 'course' : 'courses'}
                </span>
              </div>

              {coursesLoading ? (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
                  <Skeleton className="h-[320px] w-full rounded-card" />
                  <Skeleton className="h-[320px] w-full rounded-card" />
                </div>
              ) : coursesError ? (
                <Card className="p-6 border-danger/35 bg-danger-soft/40 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
                  <p className="text-[14px] text-danger">
                    Could not load your courses. Make sure the backend API is running.
                  </p>
                  <Button variant="secondary" size="sm" onClick={() => void refetch()}>
                    Try again
                  </Button>
                </Card>
              ) : activeCourses.length === 0 ? (
                <Card variant="surface" className="p-8 sm:p-10 text-center space-y-4">
                  <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-card bg-surface-2 border border-border text-text-muted">
                    <BookOpen className="h-5 w-5" strokeWidth={1.75} />
                  </div>
                  <div className="space-y-1.5 max-w-[min(100%,44ch)] mx-auto">
                    <h3 className="font-serif text-[24px] font-normal text-text">
                      Your desk is clear
                    </h3>
                    <p className="text-[15px] leading-relaxed text-text-secondary">
                      Paste a YouTube lecture or playlist link, and Kramet Learn will organize
                      topics into a day-by-day study plan.
                    </p>
                  </div>
                  <Link to="/courses/new" className="inline-block w-full sm:w-auto pt-1">
                    <Button
                      variant="primary"
                      size="md"
                      className="w-full sm:w-auto"
                      rightIcon={<ArrowRight className="h-[18px] w-[18px]" strokeWidth={1.75} />}
                    >
                      Add your first lecture
                    </Button>
                  </Link>
                </Card>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-5">
                  {activeCourses.map((course, idx) => {
                    const meta = STATUS_META[course.status] ?? {
                      label: course.status.replace(/_/g, ' '),
                      tone: 'neutral' as ChipTone,
                    };
                    return (
                      <Link
                        key={course.id}
                        to={`/courses/${course.id}`}
                        className="group block min-w-0 rounded-card focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
                      >
                        <Card
                          variant="surface"
                          padding="none"
                          interactive
                          className="h-full overflow-hidden flex flex-col"
                        >
                          {course.thumbnail_url ? (
                            <div className="aspect-video w-full overflow-hidden border-b border-border bg-surface-2">
                              <img
                                src={course.thumbnail_url}
                                alt=""
                                width={480}
                                height={270}
                                loading={idx < 2 ? 'eager' : 'lazy'}
                                decoding="async"
                                fetchPriority={idx === 0 ? 'high' : undefined}
                                className="h-full w-full max-w-full object-cover"
                              />
                            </div>
                          ) : (
                            <div className="aspect-video w-full border-b border-border bg-surface-2 flex items-center justify-center text-text-muted">
                              <BookOpen className="h-6 w-6" strokeWidth={1.75} />
                            </div>
                          )}

                          <div className="p-5 flex-1 flex flex-col justify-between gap-4 min-w-0">
                            <div className="space-y-2 min-w-0">
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <Chip tone={meta.tone} icon={renderStatusIcon(course.status)}>
                                  {meta.label}
                                </Chip>
                                <span className="text-[12px] text-text-muted tabular-nums shrink-0">
                                  {course.total_duration_seconds > 0
                                    ? formatDuration(course.total_duration_seconds)
                                    : 'Duration pending'}
                                </span>
                              </div>
                              <h3 className="font-sans text-[19px] font-semibold leading-[1.35] text-text line-clamp-2 break-words">
                                {course.title}
                              </h3>
                              {course.channel_title && (
                                <p className="text-[13px] text-text-muted truncate">
                                  {course.channel_title}
                                </p>
                              )}
                            </div>

                            <div className="flex items-center justify-between gap-2 pt-3 border-t border-border text-[13px]">
                              <span className="text-[12px] text-text-muted tabular-nums">
                                {course.daily_target_minutes}m/day target
                              </span>
                              <span className="inline-flex items-center gap-1 font-medium text-text-secondary group-hover:text-accent-text transition-colors shrink-0">
                                Open <ArrowRight className="h-4 w-4" strokeWidth={1.75} />
                              </span>
                            </div>
                          </div>
                        </Card>
                      </Link>
                    );
                  })}
                </div>
              )}
            </section>
          </div>

          <aside className="min-w-0 lg:sticky lg:top-[96px]">
            {streaksLoading ? (
              <Skeleton className="h-96 w-full rounded-card" />
            ) : streaks ? (
              <StreakPanel summary={streaks} />
            ) : (
              <Card className="p-5">
                <p className="text-[14px] text-text-muted">
                  Streak data will appear once you start watching lessons.
                </p>
              </Card>
            )}
          </aside>
        </div>
      </div>
    </AppShell>
  );
}

export default DashboardPage;
