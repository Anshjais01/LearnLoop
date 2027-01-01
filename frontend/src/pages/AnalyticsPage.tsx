import { Link } from 'react-router-dom';
import { AppShell } from '@/components/layout';
import { Button, Card, Skeleton } from '@/components/ui';
import { SimpleBarChart } from '@/features/analytics/SimpleBarChart';
import { formatShortDate, useAnalytics } from '@/hooks';
import { formatDuration } from '@/lib/time';

export function AnalyticsPage() {
  const { data, isLoading, error } = useAnalytics(30);

  if (isLoading) {
    return (
      <AppShell>
        <div className="space-y-4">
          <Skeleton className="h-10 w-52" />
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
            {Array.from({ length: 5 }).map((_, i) => (
              <Skeleton key={i} className="h-24 w-full" />
            ))}
          </div>
          <Skeleton className="h-72 w-full" />
        </div>
      </AppShell>
    );
  }

  if (error || !data) {
    return (
      <AppShell>
        <Card className="p-6">
          <p className="text-[14px] text-danger">Unable to load analytics right now.</p>
        </Card>
      </AppShell>
    );
  }

  const metrics = [
    { label: 'Total hours', value: `${data.total_hours}h` },
    { label: 'Courses', value: String(data.total_courses) },
    { label: 'Lessons done', value: String(data.total_lessons_completed) },
    { label: 'Topics mastered', value: String(data.topics_mastered) },
    { label: 'Avg daily', value: `${Math.round(data.avg_daily_study_minutes)}m` },
  ];

  const hasActivity = data.total_unique_watched_minutes > 0 || data.total_lessons_completed > 0;
  const chartData = data.daily_trend.map((p) => ({
    label: formatShortDate(p.local_date),
    fullLabel: formatShortDate(p.local_date),
    value: Math.round(p.watched_minutes),
  }));

  return (
    <AppShell>
      <div className="space-y-5 lg:space-y-6 min-w-0">
        <header className="space-y-1 border-b border-border pb-3.5 lg:pb-4">
          <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-ink-muted">
            Last 30 days
          </p>
          <h1 className="font-serif text-[clamp(1.625rem,1.25rem+1.2vw,2rem)] font-medium leading-tight text-ink">
            Learning analytics
          </h1>
        </header>

        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
          {metrics.map((m) => (
            <Card key={m.label} variant="index" className="p-3.5 sm:p-4 space-y-1 min-w-0">
              <p className="font-mono text-[11px] uppercase tracking-[0.06em] text-ink-muted truncate">
                {m.label}
              </p>
              <p className="font-serif text-[clamp(1.375rem,1.1rem+0.9vw,1.75rem)] font-medium leading-none tabular-nums text-ink break-words">
                {m.value}
              </p>
            </Card>
          ))}
        </div>

        {!hasActivity ? (
          <Card variant="surface" className="p-6 sm:p-8 text-center space-y-3">
            <h2 className="font-serif text-[22px] font-medium text-ink">No study data yet</h2>
            <p className="text-[14px] text-ink-muted max-w-[min(100%,44ch)] mx-auto">
              Metrics populate strictly from verified watch time, completed lessons, and graded
              quizzes. Start a course to see your study rhythm here.
            </p>
            <Link to="/courses/new" className="inline-block w-full sm:w-auto">
              <Button variant="primary" className="w-full sm:w-auto">Import a lecture</Button>
            </Link>
          </Card>
        ) : (
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 xl:gap-6 min-w-0">
            <Card className="lg:col-span-7 p-4 sm:p-5 space-y-3 min-w-0">
              <h2 className="font-serif text-[20px] font-medium text-ink">Daily study minutes</h2>
              <div className="h-[clamp(13rem,30vh,17rem)] w-full min-w-0">
                <SimpleBarChart
                  data={chartData}
                  barColor="var(--accent)"
                  valueSuffix="m"
                  ariaLabel="Daily study minutes over the last 30 days"
                />
              </div>
            </Card>

            <Card className="lg:col-span-5 p-4 sm:p-5 space-y-3 min-w-0">
              <h2 className="font-serif text-[20px] font-medium text-ink">Course progress</h2>
              <ul className="space-y-3 min-w-0">
                {data.courses.map((c) => (
                  <li key={c.course_id} className="space-y-1.5 min-w-0">
                    <div className="flex items-center justify-between gap-2 text-[14px] min-w-0">
                      <Link to={`/courses/${c.course_id}`} className="truncate min-w-0 font-medium text-ink hover:text-accent-text">
                        {c.title}
                      </Link>
                      <span className="font-mono text-[12px] text-ink-muted tabular-nums shrink-0">
                        {Math.round(c.completion_pct)}%
                      </span>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-surface-2 border border-border">
                      <div
                        className="h-full bg-done"
                        style={{ width: `${Math.min(100, Math.max(0, c.completion_pct))}%` }}
                      />
                    </div>
                    <p className="font-mono text-[11px] text-ink-muted tabular-nums break-words">
                      {c.lessons_completed}/{c.lessons_total} lessons · {formatDuration(c.watched_seconds)} watched
                    </p>
                  </li>
                ))}
              </ul>
            </Card>
          </div>
        )}

        {data.quiz_performance_by_topic.length > 0 && (
          <Card className="p-4 sm:p-5 space-y-3 min-w-0">
            <h2 className="font-serif text-[20px] font-medium text-ink">
              Quiz performance by topic
            </h2>
            <p className="font-mono text-[11px] text-ink-muted break-words">
              A topic counts as mastered once completed and scored 70% or higher on its quiz.
            </p>
            <div className="h-[clamp(13rem,28vh,16rem)] w-full min-w-0">
              <SimpleBarChart
                data={data.quiz_performance_by_topic.slice(0, 10).map((t) => ({
                  label: t.topic_title,
                  fullLabel: t.topic_title,
                  value: Math.round(t.best_score_pct),
                }))}
                barColor="var(--done)"
                yDomainMax={100}
                valueSuffix="%"
                ariaLabel="Quiz performance percentage by topic"
              />
            </div>
          </Card>
        )}
      </div>
    </AppShell>
  );
}

export default AnalyticsPage;
