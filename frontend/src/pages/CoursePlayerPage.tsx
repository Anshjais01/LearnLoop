import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import {
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Keyboard,
  PanelLeft,
  PanelRight,
  X,
} from 'lucide-react';
import { AppShell } from '@/components/layout';
import { Button, Card, Dialog, PanelFallback, Skeleton, Tabs } from '@/components/ui';
import { NotesPanel } from '@/features/player/NotesPanel';
import { ScheduleSidebar } from '@/features/player/ScheduleSidebar';

const GoalCelebration = lazy(() =>
  import('@/components/learn/GoalCelebration').then((m) => ({ default: m.GoalCelebration })),
);
const AssistantPanel = lazy(() =>
  import('@/features/assistant/AssistantPanel').then((m) => ({ default: m.AssistantPanel })),
);
const ShortcutsDialog = lazy(() =>
  import('@/features/player/ShortcutsDialog').then((m) => ({ default: m.ShortcutsDialog })),
);
const QuizPanel = lazy(() =>
  import('@/features/quiz/QuizPanel').then((m) => ({ default: m.QuizPanel })),
);
import {
  detectBrowserTimezone,
  useCompleteLesson,
  useCourseDetail,
  useCourseSchedule,
  useCurrentUser,
  useLessonDetail,
  useSendHeartbeat,
  useYouTubePlayer,
} from '@/hooks';
import { formatTimeRange } from '@/lib/time';
import { useUiStore } from '@/stores/uiStore';
import { cn } from '@/lib/cn';

type RightTab = 'ai' | 'mine' | 'concepts' | 'timestamps' | 'quiz' | 'assistant';

const COMPANION_TABS: ReadonlyArray<{ value: RightTab; label: string }> = [
  { value: 'ai', label: 'AI' },
  { value: 'mine', label: 'My notes' },
  { value: 'concepts', label: 'Concepts' },
  { value: 'timestamps', label: 'Times' },
  { value: 'quiz', label: 'Quiz' },
  { value: 'assistant', label: 'Ask' },
];

export function CoursePlayerPage() {
  const { courseId = '', lessonId = '' } = useParams<{ courseId: string; lessonId: string }>();
  const navigate = useNavigate();
  const pushToast = useUiStore((s) => s.pushToast);

  const [isXl, setIsXl] = useState<boolean>(() =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(min-width: 1280px)').matches
      : true,
  );
  const [isNavUp, setIsNavUp] = useState<boolean>(() =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(min-width: 960px)').matches
      : true,
  );

  // Desktop inline panel toggles
  const [leftOpen, setLeftOpen] = useState(true);
  const [rightOpen, setRightOpen] = useState(true);
  // Slide-over drawer toggles (mutually exclusive so drawers never overlap)
  const [leftDrawerOpen, setLeftDrawerOpen] = useState(false);
  const [rightDrawerOpen, setRightDrawerOpen] = useState(false);

  const [rightTab, setRightTab] = useState<RightTab>('ai');
  const [focusNewNote, setFocusNewNote] = useState(0);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [lessonEnded, setLessonEnded] = useState(false);
  const [celebrationStreak, setCelebrationStreak] = useState<number | null>(null);

  const { data: user } = useCurrentUser();
  const { data: course } = useCourseDetail(courseId);
  const { data: schedule } = useCourseSchedule(courseId);
  const { data: lesson, isLoading } = useLessonDetail(lessonId);
  const completeLesson = useCompleteLesson(courseId);
  const sendHeartbeat = useSendHeartbeat(courseId);

  const sessionIdRef = useRef(`sess-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`);
  const seqRef = useRef(0);
  const lastSampleRef = useRef<{ time: number; wallMs: number } | null>(null);
  const goalCelebratedRef = useRef(false);

  const orderedLessons = useMemo(
    () => (course?.topics ?? []).flatMap((t) => t.lessons),
    [course?.topics],
  );
  const currentIdx = orderedLessons.findIndex((l) => l.id === lessonId);
  const prevLesson = currentIdx > 0 ? orderedLessons[currentIdx - 1] : null;
  const nextLesson =
    currentIdx >= 0 && currentIdx < orderedLessons.length - 1 ? orderedLessons[currentIdx + 1] : null;

  const youtubeVideoId = useMemo(() => {
    const match = course?.videos?.find((cv) => cv.video_id === lesson?.video_id);
    return match?.video?.youtube_video_id ?? '';
  }, [course?.videos, lesson?.video_id]);

  const handleTick = useCallback(
    (state: {
      currentTime: number;
      playbackRate: number;
      isPlaying: boolean;
      isMuted: boolean;
      isVisible: boolean;
    }) => {
      if (!lesson) return;
      const eligible = state.isPlaying && state.isVisible && !state.isMuted;
      if (!eligible) {
        lastSampleRef.current = null;
        return;
      }
      const nowMs = Date.now();
      const prev = lastSampleRef.current;
      if (!prev) {
        lastSampleRef.current = { time: state.currentTime, wallMs: nowMs };
        return;
      }
      const wallSeconds = (nowMs - prev.wallMs) / 1000;
      const delta = state.currentTime - prev.time;
      if (wallSeconds >= 10 && delta > 0.5) {
        lastSampleRef.current = { time: state.currentTime, wallMs: nowMs };
        seqRef.current += 1;
        sendHeartbeat.mutate(
          {
            video_id: lesson.video_id,
            lesson_id: lesson.id,
            session_id: sessionIdRef.current,
            sequence_num: seqRef.current,
            start_seconds: Math.max(0, prev.time),
            end_seconds: state.currentTime,
            playback_rate: state.playbackRate,
            wall_clock_seconds: wallSeconds,
            event_timezone: user?.preferences?.timezone ?? detectBrowserTimezone(),
          },
          {
            onSuccess: (res) => {
              if (res.goal_met_today && !goalCelebratedRef.current) {
                goalCelebratedRef.current = true;
                setCelebrationStreak(res.current_streak ?? 1);
              }
            },
          },
        );
      }
    },
    [lesson, sendHeartbeat, user?.preferences?.timezone],
  );

  const player = useYouTubePlayer({
    videoId: youtubeVideoId,
    startSeconds: lesson?.start_seconds ?? 0,
    endSeconds: lesson?.end_seconds ?? 0,
    onLessonEnd: () => setLessonEnded(true),
    onTick: handleTick,
  });

  useEffect(() => {
    setLessonEnded(false);
    lastSampleRef.current = null;
  }, [lessonId]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const mqXl = window.matchMedia('(min-width: 1280px)');
    const mqNav = window.matchMedia('(min-width: 960px)');
    const sync = () => {
      setIsXl(mqXl.matches);
      setIsNavUp(mqNav.matches);
      if (mqXl.matches) setRightDrawerOpen(false);
      if (mqNav.matches) setLeftDrawerOpen(false);
    };
    sync();
    mqXl.addEventListener('change', sync);
    mqNav.addEventListener('change', sync);
    return () => {
      mqXl.removeEventListener('change', sync);
      mqNav.removeEventListener('change', sync);
    };
  }, []);

  const anyDrawerOpen = leftDrawerOpen || rightDrawerOpen;
  useEffect(() => {
    if (!anyDrawerOpen) return;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setLeftDrawerOpen(false);
        setRightDrawerOpen(false);
      }
    };
    window.addEventListener('keydown', onEsc);
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener('keydown', onEsc);
    };
  }, [anyDrawerOpen]);

  const openLeft = useCallback(() => {
    if (isNavUp) {
      setLeftOpen(true);
    } else {
      setRightDrawerOpen(false);
      setLeftDrawerOpen(true);
    }
  }, [isNavUp]);

  const openRight = useCallback(() => {
    if (isXl) {
      setRightOpen(true);
    } else {
      setLeftDrawerOpen(false);
      setRightDrawerOpen(true);
    }
  }, [isXl]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return;
      const key = e.key.toLowerCase();
      if (key === 'f') {
        if (isNavUp) setLeftOpen((v) => !v);
        else setLeftDrawerOpen(false);
        if (isXl) setRightOpen((v) => !v);
        else setRightDrawerOpen(false);
      } else if (key === 'j' && prevLesson) {
        navigate(`/courses/${courseId}/lessons/${prevLesson.id}`);
      } else if (key === 'k' && nextLesson) {
        navigate(`/courses/${courseId}/lessons/${nextLesson.id}`);
      } else if (key === 'n') {
        openRight();
        setRightTab('mine');
        setFocusNewNote((c) => c + 1);
      } else if (e.key === '?') {
        setShortcutsOpen(true);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [courseId, isNavUp, isXl, prevLesson, nextLesson, navigate, openRight]);

  const handleComplete = async () => {
    if (!lesson) return;
    await completeLesson.mutateAsync(lesson.id);
    pushToast({ title: 'Lesson marked complete', tone: 'success' });
  };

  if (isLoading || !lesson) {
    return (
      <AppShell fullWidth hideBottomBar>
        <div className="mx-auto w-full max-w-[1600px] px-6 py-6 space-y-5">
          <Skeleton className="h-7 w-56 max-w-full" />
          <Skeleton className="aspect-video w-full max-w-[min(100%,calc(56dvh*16/9))] rounded-card" />
        </div>
      </AppShell>
    );
  }

  const showInlineLeft = isNavUp && leftOpen;
  const showInlineRight = isXl && rightOpen;

  const companionContent = (
    <div className="flex h-full min-h-0 min-w-0 flex-col">
      <div className="flex items-center justify-between gap-2 px-4 pt-4 pb-2 shrink-0">
        <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-text-muted">
          Study companion
        </span>
        <button
          type="button"
          aria-label="Hide study panel"
          onClick={() => {
            if (isXl) setRightOpen(false);
            else setRightDrawerOpen(false);
          }}
          className="shrink-0 inline-flex h-8 w-8 items-center justify-center rounded-sm text-text-muted hover:text-text hover:bg-surface-2 transition-colors"
        >
          <X className="h-[18px] w-[18px]" strokeWidth={1.75} />
        </button>
      </div>

      <div className="px-4 shrink-0 min-w-0">
        <Tabs
          fit
          value={rightTab}
          onValueChange={setRightTab}
          ariaLabel="Study companion tabs"
          items={COMPANION_TABS}
        />
      </div>

      <div
        className={cn(
          'flex-1 min-h-0 min-w-0 px-4 py-4 scrollbar-thin',
          rightTab === 'assistant'
            ? 'flex flex-col overflow-hidden'
            : 'overflow-y-auto overscroll-contain',
        )}
      >
        {rightTab === 'quiz' ? (
          <Suspense fallback={<PanelFallback />}>
            <QuizPanel lessonId={lesson.id} onSeek={player.seekTo} />
          </Suspense>
        ) : rightTab === 'assistant' ? (
          <Suspense fallback={<PanelFallback />}>
            <AssistantPanel lessonId={lesson.id} onSeek={player.seekTo} />
          </Suspense>
        ) : (
          <NotesPanel
            courseId={courseId}
            lesson={lesson}
            currentTime={player.currentTime}
            mode={rightTab}
            onSeek={player.seekTo}
            focusNewNote={focusNewNote}
          />
        )}
      </div>
    </div>
  );

  // Explicit desktop grid tracks: 264px | minmax(0, 1fr) | 360px with 24px gaps
  const desktopGridCols =
    showInlineLeft && showInlineRight
      ? 'xl:grid-cols-[264px_minmax(0,1fr)_360px] nav:grid-cols-[264px_minmax(0,1fr)]'
      : showInlineLeft
        ? 'nav:grid-cols-[264px_minmax(0,1fr)]'
        : showInlineRight
          ? 'xl:grid-cols-[minmax(0,1fr)_360px]'
          : 'grid-cols-1';

  return (
    <AppShell fullWidth hideBottomBar>
      <div
        className={cn(
          'mx-auto w-full max-w-[1600px] px-4 sm:px-6 py-4 sm:py-5',
          'grid grid-cols-1 gap-6 min-w-0',
          'nav:h-[calc(100dvh-72px)] nav:overflow-hidden',
          desktopGridCols,
        )}
      >
        {/* Course Outline (inline >= 960px) */}
        {showInlineLeft && (
          <aside className="hidden nav:flex nav:flex-col min-h-0 min-w-0 rounded-card border border-border bg-surface-1 overflow-hidden">
            <div className="flex items-center justify-between gap-2 px-4 py-3.5 border-b border-border shrink-0">
              <Link
                to={`/courses/${courseId}`}
                className="min-w-0 text-[13px] font-semibold text-text hover:text-accent transition-colors truncate"
              >
                {course?.title ?? 'Course'}
              </Link>
              <button
                type="button"
                aria-label="Hide schedule"
                onClick={() => setLeftOpen(false)}
                className="shrink-0 inline-flex h-8 w-8 items-center justify-center rounded-sm text-text-muted hover:text-text hover:bg-surface-2 transition-colors"
              >
                <X className="h-[18px] w-[18px]" strokeWidth={1.75} />
              </button>
            </div>
            <div className="flex-1 min-h-0 overflow-y-auto scrollbar-thin overscroll-contain p-3.5">
              <ScheduleSidebar
                courseId={courseId}
                activeLessonId={lesson.id}
                schedule={schedule}
                topics={course?.topics ?? []}
              />
            </div>
          </aside>
        )}

        {/* Central Lesson Content: always minmax(0, 1fr) */}
        <section className="min-w-0 min-h-0 nav:overflow-y-auto scrollbar-thin overscroll-contain nav:pr-1">
          <div className="mx-auto w-full max-w-[960px] space-y-5 pb-6">
            <div className="flex flex-wrap items-center justify-between gap-2 min-w-0">
              <div className="flex items-center gap-2.5 min-w-0">
                {!showInlineLeft && (
                  <Button
                    size="sm"
                    variant="secondary"
                    className="h-10"
                    onClick={openLeft}
                    leftIcon={<PanelLeft className="h-[18px] w-[18px]" strokeWidth={1.75} />}
                  >
                    Outline
                  </Button>
                )}
                <span className="text-[12px] font-medium text-text-muted tabular-nums whitespace-nowrap">
                  {formatTimeRange(lesson.start_seconds, lesson.end_seconds)}
                </span>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                <Button
                  size="sm"
                  variant="ghost"
                  className="h-10 w-10 px-0"
                  aria-label="Keyboard shortcuts"
                  onClick={() => setShortcutsOpen(true)}
                >
                  <Keyboard className="h-[18px] w-[18px]" strokeWidth={1.75} />
                </Button>
                {!showInlineRight && (
                  <Button
                    size="sm"
                    variant="secondary"
                    className="h-10"
                    onClick={openRight}
                    leftIcon={<PanelRight className="h-[18px] w-[18px]" strokeWidth={1.75} />}
                  >
                    Study companion
                  </Button>
                )}
              </div>
            </div>

            {/* 16:9 YouTube Player */}
            <div className="relative aspect-video w-full max-w-full overflow-hidden rounded-card border border-border bg-bg-subtle">
              {youtubeVideoId ? (
                <div ref={player.containerRef} className="h-full w-full" />
              ) : (
                <div className="flex h-full items-center justify-center p-6 text-center text-[14px] text-text-secondary">
                  Video embed unavailable for this lesson.
                </div>
              )}
              {(player.loadError || player.errorCode) && (
                <div className="absolute inset-0 flex items-center justify-center bg-bg/95 p-6 text-center text-[14px] text-text-secondary">
                  {player.loadError ?? `YouTube player reported error code ${player.errorCode}.`}
                </div>
              )}
            </div>

            {lessonEnded && (
              <Card className="p-4 border-success/35 bg-success-soft flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div className="min-w-0">
                  <p className="font-sans text-[15px] font-semibold text-text">Lesson segment complete</p>
                  <p className="text-[13px] text-text-secondary">
                    Mark complete or jump right to the next lesson.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  {!lesson.is_completed && (
                    <Button size="sm" variant="primary" onClick={handleComplete}>
                      Mark as completed
                    </Button>
                  )}
                  {nextLesson && (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => navigate(`/courses/${courseId}/lessons/${nextLesson.id}`)}
                    >
                      Next lesson
                    </Button>
                  )}
                </div>
              </Card>
            )}

            {/* Lesson heading + controls */}
            <div className="space-y-4 border-b border-border pb-5 min-w-0">
              <div className="space-y-2 min-w-0">
                <h1 className="font-serif text-[clamp(1.75rem,2.3vw,2.5rem)] font-normal leading-[1.15] tracking-[-0.015em] text-text break-words [overflow-wrap:anywhere]">
                  {lesson.title}
                </h1>
                {lesson.topic_summary && (
                  <p className="text-[15px] leading-[1.65] text-text-secondary max-w-[70ch] break-words [overflow-wrap:anywhere]">
                    {lesson.topic_summary}
                  </p>
                )}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                  <Button
                    variant="secondary"
                    size="md"
                    disabled={!prevLesson}
                    leftIcon={<ChevronLeft className="h-[18px] w-[18px]" strokeWidth={1.75} />}
                    onClick={() => prevLesson && navigate(`/courses/${courseId}/lessons/${prevLesson.id}`)}
                  >
                    Previous
                  </Button>
                  <Button
                    variant="secondary"
                    size="md"
                    disabled={!nextLesson}
                    rightIcon={<ChevronRight className="h-[18px] w-[18px]" strokeWidth={1.75} />}
                    onClick={() => nextLesson && navigate(`/courses/${courseId}/lessons/${nextLesson.id}`)}
                  >
                    Next
                  </Button>
                </div>

                {/* Fixed min-width prevents layout shift between active and completed states */}
                <Button
                  variant={lesson.is_completed ? 'secondary' : 'primary'}
                  size="md"
                  loading={completeLesson.isPending}
                  disabled={lesson.is_completed}
                  className={cn(
                    'min-w-[180px]',
                    lesson.is_completed &&
                      'border-success/35 bg-success-soft text-success disabled:opacity-100',
                  )}
                  leftIcon={
                    <CheckCircle2
                      className={cn('h-[18px] w-[18px]', lesson.is_completed && 'text-success')}
                      strokeWidth={1.75}
                    />
                  }
                  onClick={handleComplete}
                >
                  {lesson.is_completed ? 'Completed' : 'Mark as completed'}
                </Button>
              </div>
            </div>

            {lesson.learning_objectives.length > 0 && (
              <div className="space-y-2.5 min-w-0">
                <p className="text-[11px] font-semibold uppercase tracking-[0.06em] text-text-muted">
                  Objectives
                </p>
                <ul className="list-disc pl-5 space-y-1.5 text-[15px] leading-[1.6] text-text-secondary marker:text-text-muted break-words [overflow-wrap:anywhere]">
                  {lesson.learning_objectives.map((obj) => (
                    <li key={obj}>{obj}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </section>

        {/* Study Companion (inline >= 1280px) */}
        {showInlineRight && (
          <aside className="hidden xl:flex xl:flex-col min-h-0 min-w-0 rounded-card border border-border bg-surface-1 overflow-hidden">
            {companionContent}
          </aside>
        )}
      </div>

      {/* Course Outline Drawer (< 960px) */}
      {leftDrawerOpen && (
        <div
          className="fixed inset-0 z-40 nav:hidden"
          role="dialog"
          aria-modal="true"
          aria-label="Course outline"
        >
          <div
            className="fixed inset-0 bg-[var(--scrim)] transition-opacity duration-drawer"
            onClick={() => setLeftDrawerOpen(false)}
            aria-hidden="true"
          />
          <aside className="fixed inset-y-0 left-0 z-50 flex w-[min(90vw,320px)] max-w-full flex-col border-r border-border-strong bg-surface-1 shadow-overlay">
            <div className="flex items-center justify-between gap-2 px-4 py-4 border-b border-border shrink-0">
              <Link
                to={`/courses/${courseId}`}
                onClick={() => setLeftDrawerOpen(false)}
                className="min-w-0 text-[14px] font-semibold text-text hover:text-accent transition-colors truncate"
              >
                {course?.title ?? 'Course'}
              </Link>
              <button
                type="button"
                aria-label="Close outline"
                onClick={() => setLeftDrawerOpen(false)}
                className="shrink-0 inline-flex h-9 w-9 items-center justify-center rounded-sm text-text-muted hover:text-text hover:bg-surface-2"
              >
                <X className="h-[18px] w-[18px]" strokeWidth={1.75} />
              </button>
            </div>
            <div className="flex-1 min-h-0 overflow-y-auto scrollbar-thin overscroll-contain p-3.5">
              <ScheduleSidebar
                courseId={courseId}
                activeLessonId={lesson.id}
                schedule={schedule}
                topics={course?.topics ?? []}
                onNavigate={() => setLeftDrawerOpen(false)}
              />
            </div>
          </aside>
        </div>
      )}

      {/* Study Companion Drawer (< 1280px) */}
      {rightDrawerOpen && (
        <div
          className="fixed inset-0 z-40 xl:hidden"
          role="dialog"
          aria-modal="true"
          aria-label="Study companion"
        >
          <div
            className="fixed inset-0 bg-[var(--scrim)] transition-opacity duration-drawer"
            onClick={() => setRightDrawerOpen(false)}
            aria-hidden="true"
          />
          <aside className="fixed inset-y-0 right-0 z-50 flex w-[min(94vw,360px)] max-w-full flex-col border-l border-border-strong bg-surface-1 shadow-overlay">
            {companionContent}
          </aside>
        </div>
      )}

      {shortcutsOpen && (
        <Suspense fallback={null}>
          <ShortcutsDialog open={shortcutsOpen} onOpenChange={setShortcutsOpen} />
        </Suspense>
      )}

      <Dialog
        open={celebrationStreak !== null}
        onOpenChange={(open) => !open && setCelebrationStreak(null)}
        title="Goal reached"
        size="sm"
        footer={<Button variant="primary" onClick={() => setCelebrationStreak(null)}>Keep going</Button>}
      >
        {celebrationStreak !== null && (
          <Suspense fallback={<PanelFallback />}>
            <GoalCelebration
              streakDays={celebrationStreak}
              title="Daily loop closed"
              subtitle="You hit today's study target with verified watch time."
            />
          </Suspense>
        )}
      </Dialog>
    </AppShell>
  );
}

export default CoursePlayerPage;
