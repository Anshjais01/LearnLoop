import { useState } from 'react';
import {
  AlertCircle,
  ArrowRight,
  Calendar,
  ChevronDown,
  ChevronUp,
  Clock,
  ListVideo,
} from 'lucide-react';
import { Button, Card, Chip } from '@/components/ui';
import type { CoursePreviewDTO } from '@/hooks';
import { formatDuration } from '@/lib/time';

function formatPublishedDate(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return null;
  return parsed.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

export function PreviewCard({
  preview,
  onContinue,
  onOpenExisting,
  onRegenerate,
}: {
  preview: CoursePreviewDTO;
  onContinue: () => void;
  onOpenExisting: (id: string) => void;
  onRegenerate: () => void;
}) {
  const [videosExpanded, setVideosExpanded] = useState(true);
  const publishedLabel = formatPublishedDate(preview.published_at);
  const playlistVideos = preview.kind === 'playlist' ? (preview.videos ?? []) : [];
  const totalCount = preview.video_count ?? playlistVideos.length;

  return (
    <Card variant="index" className="p-4 sm:p-5 space-y-4 sm:space-y-5 min-w-0">
      <div className="flex flex-col sm:flex-row gap-4 min-w-0">
        {preview.thumbnail_url && (
          <img
            src={preview.thumbnail_url}
            alt=""
            width={320}
            height={180}
            decoding="async"
            className="w-full max-w-full sm:w-48 md:w-56 aspect-video rounded-sm object-cover border border-border shrink-0"
          />
        )}
        <div className="min-w-0 space-y-2 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <Chip tone="accent">{preview.kind === 'playlist' ? 'Playlist' : 'Video'}</Chip>
            {typeof preview.duration_seconds === 'number' && preview.duration_seconds > 0 && (
              <span className="inline-flex items-center gap-1 font-mono text-[12px] text-ink-muted tabular-nums">
                <Clock className="h-3.5 w-3.5" strokeWidth={1.5} />
                {formatDuration(preview.duration_seconds)}
              </span>
            )}
            {preview.kind === 'playlist' && totalCount > 0 && (
              <span className="inline-flex items-center gap-1 font-mono text-[12px] text-ink-muted tabular-nums">
                <ListVideo className="h-3.5 w-3.5" strokeWidth={1.5} />
                {totalCount} {totalCount === 1 ? 'video' : 'videos'}
              </span>
            )}
            {publishedLabel && (
              <span className="inline-flex items-center gap-1 font-mono text-[12px] text-ink-muted tabular-nums">
                <Calendar className="h-3.5 w-3.5" strokeWidth={1.5} />
                {publishedLabel}
              </span>
            )}
            {typeof preview.chapter_count === 'number' && preview.chapter_count > 0 && (
              <Chip tone="done">{preview.chapter_count} chapters</Chip>
            )}
          </div>
          <h2 className="font-serif text-[clamp(1.2rem,1.05rem+0.5vw,1.375rem)] font-medium leading-snug text-ink break-words">
            {preview.title}
          </h2>
          {preview.channel_title && (
            <p className="text-[14px] text-ink-muted break-words">{preview.channel_title}</p>
          )}
        </div>
      </div>

      {playlistVideos.length > 0 && (
        <div className="rounded-sm border border-border bg-bg">
          <button
            type="button"
            onClick={() => setVideosExpanded((v) => !v)}
            aria-expanded={videosExpanded}
            className="flex w-full items-center justify-between px-3.5 py-2.5 text-left text-[13px] font-medium text-ink hover:bg-surface-2/60 transition-colors"
          >
            <span className="font-mono text-[11px] uppercase tracking-[0.06em] text-ink-muted tabular-nums">
              Ordered playlist ({playlistVideos.length})
            </span>
            {videosExpanded ? (
              <ChevronUp className="h-4 w-4 text-ink-muted" strokeWidth={1.5} />
            ) : (
              <ChevronDown className="h-4 w-4 text-ink-muted" strokeWidth={1.5} />
            )}
          </button>
          {videosExpanded && (
            <ol className="max-h-[min(14rem,35vh)] overflow-y-auto divide-y divide-border border-t border-border">
              {playlistVideos.map((vid, idx) => (
                <li
                  key={`${vid.youtube_video_id}-${idx}`}
                  className="flex items-center justify-between gap-3 px-3.5 py-2 text-[13px] min-w-0"
                >
                  <div className="flex items-center gap-2.5 min-w-0 flex-1">
                    <span className="font-mono text-[11px] text-ink-muted tabular-nums shrink-0 w-5 text-right">
                      {String((vid.position ?? idx) + 1).padStart(2, '0')}
                    </span>
                    <span className="truncate min-w-0 text-ink">{vid.title}</span>
                  </div>
                  {vid.duration_seconds > 0 && (
                    <span className="font-mono text-[11px] text-ink-muted tabular-nums shrink-0">
                      {formatDuration(vid.duration_seconds)}
                    </span>
                  )}
                </li>
              ))}
            </ol>
          )}
        </div>
      )}

      {preview.duplicate_course_id ? (
        <div className="space-y-3 rounded-sm border border-border bg-surface-2 p-3.5">
          <div className="flex items-start gap-2 text-[13px] text-ink min-w-0">
            <AlertCircle className="h-4 w-4 shrink-0 mt-0.5 text-accent-text" strokeWidth={1.5} />
            <span className="min-w-0 break-words">
              You already imported this lecture. Open it or regenerate a fresh course.
            </span>
          </div>
          <div className="flex flex-col sm:flex-row flex-wrap gap-2">
            <Button
              variant="primary"
              className="w-full sm:w-auto"
              onClick={() => onOpenExisting(preview.duplicate_course_id!)}
            >
              Open existing course
            </Button>
            <Button variant="secondary" className="w-full sm:w-auto" onClick={onRegenerate}>
              Regenerate anyway
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex justify-end border-t border-dashed border-border pt-4">
          <Button
            variant="primary"
            className="w-full sm:w-auto"
            rightIcon={<ArrowRight className="h-4 w-4" strokeWidth={1.5} />}
            onClick={onContinue}
          >
            Continue to Study Plan
          </Button>
        </div>
      )}
    </Card>
  );
}
