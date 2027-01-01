import { memo } from 'react';
import { Link } from 'react-router-dom';
import { Check } from 'lucide-react';
import type { StudyScheduleDTO, TopicDTO } from '@/hooks';
import { formatDuration } from '@/lib/time';
import { cn } from '@/lib/cn';

export const ScheduleSidebar = memo(function ScheduleSidebar({
  courseId,
  activeLessonId,
  schedule,
  topics,
  onNavigate,
}: {
  courseId: string;
  activeLessonId: string;
  schedule: StudyScheduleDTO | null | undefined;
  topics: TopicDTO[];
  onNavigate?: () => void;
}) {
  if (schedule && schedule.days.length > 0) {
    return (
      <div className="min-w-0 space-y-5">
        {schedule.days.map((day) => (
          <div key={day.id} className="min-w-0 space-y-1.5">
            <div className="flex items-center justify-between gap-2 px-2 min-w-0">
              <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-text-muted tabular-nums whitespace-nowrap">
                DAY {String(day.day_number).padStart(2, '0')}
              </span>
              <span className="text-[11px] text-text-muted tabular-nums whitespace-nowrap shrink-0">
                {formatDuration(day.total_duration_seconds)}
              </span>
            </div>
            <ul className="space-y-0.5 min-w-0">
              {day.items.map((item) => {
                const targetId = item.lesson_id;
                const active = targetId === activeLessonId;
                return (
                  <li key={item.id} className="min-w-0">
                    {targetId ? (
                      <Link
                        to={`/courses/${courseId}/lessons/${targetId}`}
                        onClick={onNavigate}
                        className={cn(
                          'flex items-start gap-2.5 rounded-r-sm border-l-2 px-2.5 py-2 text-[13.5px] transition-colors min-w-0',
                          active
                            ? 'border-l-accent bg-accent-soft text-text font-medium'
                            : 'border-l-transparent hover:bg-surface-2 text-text-secondary hover:text-text',
                        )}
                      >
                        <span
                          className={cn(
                            'mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border',
                            item.is_completed
                              ? 'border-success/50 bg-success-soft text-success'
                              : 'border-border-strong',
                          )}
                          aria-label={item.is_completed ? 'Completed' : undefined}
                        >
                          {item.is_completed && <Check className="h-2.5 w-2.5" strokeWidth={2.25} />}
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block leading-snug break-words [overflow-wrap:anywhere]">
                            {item.title}
                          </span>
                          <span className="text-[11.5px] text-text-muted tabular-nums">
                            {formatDuration(item.duration_seconds)}
                          </span>
                        </span>
                      </Link>
                    ) : (
                      <div className="min-w-0 px-2.5 py-2 text-[13px] text-text-muted break-words [overflow-wrap:anywhere]">
                        {item.title}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </div>
    );
  }

  return (
    <div className="min-w-0 space-y-4">
      {topics.map((topic, idx) => (
        <div key={topic.id} className="min-w-0 space-y-1">
          <p className="px-2 text-[11px] font-semibold uppercase tracking-[0.06em] text-text-muted tabular-nums break-words [overflow-wrap:anywhere]">
            TOPIC {String(idx + 1).padStart(2, '0')} · {topic.title}
          </p>
          <ul className="space-y-0.5 min-w-0">
            {topic.lessons.map((lesson) => {
              const active = lesson.id === activeLessonId;
              return (
                <li key={lesson.id} className="min-w-0">
                  <Link
                    to={`/courses/${courseId}/lessons/${lesson.id}`}
                    onClick={onNavigate}
                    className={cn(
                      'flex items-center gap-2.5 rounded-r-sm border-l-2 px-2.5 py-2 text-[13.5px] transition-colors min-w-0',
                      active
                        ? 'border-l-accent bg-accent-soft text-text font-medium'
                        : 'border-l-transparent hover:bg-surface-2 text-text-secondary hover:text-text',
                    )}
                  >
                    <span
                      className={cn(
                        'flex h-4 w-4 shrink-0 items-center justify-center rounded-full border',
                        lesson.is_completed
                          ? 'border-success/50 bg-success-soft text-success'
                          : 'border-border-strong',
                      )}
                      aria-label={lesson.is_completed ? 'Completed' : undefined}
                    >
                      {lesson.is_completed && <Check className="h-2.5 w-2.5" strokeWidth={2.25} />}
                    </span>
                    <span className="min-w-0 flex-1 truncate">{lesson.part_label ?? lesson.title}</span>
                    <span className="text-[11.5px] text-text-muted tabular-nums shrink-0">
                      {formatDuration(lesson.duration_seconds)}
                    </span>
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </div>
  );
});
