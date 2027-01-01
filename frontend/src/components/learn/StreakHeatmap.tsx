import { memo, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { cn } from '@/lib/cn';
import type { StreakDayCell } from '@/types';

export interface StreakHeatmapProps {
  cells: StreakDayCell[];
  cellSize?: number;
  className?: string;
}

const LEVEL_CLASSES: Record<StreakDayCell['level'], string> = {
  0: 'bg-heat-0',
  1: 'bg-heat-1',
  2: 'bg-heat-2',
  3: 'bg-heat-3',
  4: 'bg-heat-4',
};

const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function parseLocalDate(isoDate: string): Date {
  const [y, m, d] = isoDate.split('-').map((n) => Number.parseInt(n, 10));
  return new Date(y ?? 2026, (m ?? 1) - 1, d ?? 1);
}

function formatReadableDate(isoDate: string): string {
  const dt = parseLocalDate(isoDate);
  const month = MONTH_NAMES[dt.getMonth()] ?? '';
  return `${month} ${dt.getDate()}`;
}

interface TooltipState {
  cell: StreakDayCell;
  x: number;
  y: number;
  below: boolean;
}

/**
 * GitHub-inspired consistency grid using Ember & Sage honey tokens (--heatmap-0..4).
 * Accessible by hover, keyboard focus, and touch/click without clipping.
 * Only newly recorded study days animate (fade + scale 0.9 -> 1 over 240ms);
 * the full grid never replays.
 */
export const StreakHeatmap = memo(function StreakHeatmap({ cells, cellSize = 12, className }: StreakHeatmapProps) {
  const tooltipId = useId();
  const [tooltip, setTooltip] = useState<TooltipState | null>(null);
  const [newlyRecorded, setNewlyRecorded] = useState<Set<string>>(() => new Set());
  const prevMinutesRef = useRef<Map<string, number> | null>(null);

  useEffect(() => {
    const prevMap = prevMinutesRef.current;
    const nextMap = new Map(cells.map((c) => [c.local_date, c.watched_minutes]));
    if (prevMap) {
      const added: string[] = [];
      for (const cell of cells) {
        const before = prevMap.get(cell.local_date) ?? 0;
        if (before <= 0 && cell.watched_minutes > 0) {
          added.push(cell.local_date);
        }
      }
      if (added.length > 0) {
        setNewlyRecorded((curr) => {
          const updated = new Set(curr);
          for (const d of added) updated.add(d);
          return updated;
        });
      }
    }
    prevMinutesRef.current = nextMap;
  }, [cells]);

  const { columns, monthLabels } = useMemo(() => {
    if (cells.length === 0) {
      return {
        columns: [] as Array<Array<StreakDayCell | null>>,
        monthLabels: [] as Array<{ colIndex: number; label: string }>,
      };
    }

    const sorted = [...cells].sort((a, b) => a.local_date.localeCompare(b.local_date));
    const first = sorted[0];
    const leadingBlanks = first ? parseLocalDate(first.local_date).getDay() : 0;

    const padded: Array<StreakDayCell | null> = [
      ...Array.from({ length: leadingBlanks }, () => null),
      ...sorted,
    ];

    const cols: Array<Array<StreakDayCell | null>> = [];
    for (let i = 0; i < padded.length; i += 7) {
      cols.push(padded.slice(i, i + 7));
    }

    const labels: Array<{ colIndex: number; label: string }> = [];
    let lastMonth = -1;
    cols.forEach((col, colIndex) => {
      const firstCell = col.find((c): c is StreakDayCell => c !== null);
      if (!firstCell) return;
      const month = parseLocalDate(firstCell.local_date).getMonth();
      if (month !== lastMonth) {
        const label = MONTH_NAMES[month] ?? '';
        if (labels.length === 0 || colIndex - (labels[labels.length - 1]?.colIndex ?? 0) >= 2) {
          labels.push({ colIndex, label });
        }
        lastMonth = month;
      }
    });

    return { columns: cols, monthLabels: labels };
  }, [cells]);

  // Dismiss floating tooltip on scroll, resize, or outside pointer tap
  useEffect(() => {
    if (!tooltip) return;
    const hide = () => setTooltip(null);
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as HTMLElement | null;
      if (!target?.closest('[data-heatmap-cell="true"]')) {
        setTooltip(null);
      }
    };
    window.addEventListener('scroll', hide, { passive: true, capture: true });
    window.addEventListener('resize', hide, { passive: true });
    document.addEventListener('pointerdown', onPointerDown);
    return () => {
      window.removeEventListener('scroll', hide, { capture: true });
      window.removeEventListener('resize', hide);
      document.removeEventListener('pointerdown', onPointerDown);
    };
  }, [tooltip]);

  if (columns.length === 0) {
    return (
      <p className={cn('font-mono text-[12px] text-text-muted', className)}>
        No learning activity yet.
      </p>
    );
  }

  const colStep = cellSize + 3;

  function showTooltipFor(el: HTMLElement, cell: StreakDayCell) {
    const rect = el.getBoundingClientRect();
    const below = rect.top < 52;
    const halfWidth = 88;
    const clampedX = Math.min(
      Math.max(rect.left + rect.width / 2, halfWidth),
      Math.max(halfWidth, window.innerWidth - halfWidth),
    );
    setTooltip({
      cell,
      x: clampedX,
      y: below ? rect.bottom + 8 : rect.top - 8,
      below,
    });
  }

  function handleKeyDown(e: KeyboardEvent<HTMLButtonElement>) {
    if (e.key === 'Escape') {
      setTooltip(null);
    }
  }

  const formatTipText = (cell: StreakDayCell) =>
    cell.freeze_used
      ? `${formatReadableDate(cell.local_date)} · Freeze used (${cell.watched_minutes}m)`
      : `${formatReadableDate(cell.local_date)} · ${cell.watched_minutes}m / ${cell.goal_minutes}m`;

  return (
    <div className={cn('flex w-full min-w-0 max-w-full flex-col gap-1.5', className)}>
      <div className="w-full max-w-full overflow-x-auto overscroll-x-contain py-1 px-0.5 -mx-0.5">
        <div className="inline-flex min-w-max flex-col gap-1.5">
          <div className="relative h-4" style={{ width: columns.length * colStep }}>
            {monthLabels.map((m) => (
              <span
                key={`${m.label}-${m.colIndex}`}
                style={{ left: m.colIndex * colStep }}
                className="absolute top-0 font-mono text-[10px] uppercase tracking-[0.06em] text-text-muted select-none"
              >
                {m.label}
              </span>
            ))}
          </div>

          <div
            className="flex gap-[3px]"
            role="grid"
            aria-label="Daily learning heatmap"
            onMouseLeave={() => setTooltip(null)}
          >
            {columns.map((col, colIdx) => (
              <div key={colIdx} className="flex flex-col gap-[3px]" role="row">
                {col.map((cell, rowIdx) => {
                  if (!cell) {
                    return (
                      <span
                        key={`empty-${colIdx}-${rowIdx}`}
                        style={{ width: cellSize, height: cellSize }}
                        aria-hidden="true"
                      />
                    );
                  }

                  const label = cell.freeze_used
                    ? `${cell.local_date}: streak freeze used (${cell.watched_minutes}m)`
                    : `${cell.local_date}: ${cell.watched_minutes}m / ${cell.goal_minutes}m goal`;
                  const isActiveTip = tooltip?.cell.local_date === cell.local_date;
                  const isNew = newlyRecorded.has(cell.local_date);

                  return (
                    <button
                      key={cell.local_date}
                      type="button"
                      role="gridcell"
                      data-heatmap-cell="true"
                      aria-label={label}
                      aria-describedby={isActiveTip ? tooltipId : undefined}
                      onMouseEnter={(e) => showTooltipFor(e.currentTarget, cell)}
                      onFocus={(e) => showTooltipFor(e.currentTarget, cell)}
                      onBlur={() => setTooltip(null)}
                      onClick={(e) => {
                        if (isActiveTip) {
                          setTooltip(null);
                        } else {
                          showTooltipFor(e.currentTarget, cell);
                        }
                      }}
                      onKeyDown={handleKeyDown}
                      style={{ width: cellSize, height: cellSize }}
                      className={cn(
                        'block rounded-[3px] border border-transparent transition-[border-color,background-color] duration-fast ease-paper',
                        'focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus focus-visible:outline-offset-1',
                        'hover:border-border-strong',
                        LEVEL_CLASSES[cell.level],
                        cell.freeze_used && 'border-dashed border-border-strong',
                        cell.is_today && 'outline outline-2 outline-offset-[1px] outline-streak',
                        isNew && 'kl-heat-enter',
                      )}
                    />
                  );
                })}
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="flex items-center justify-end gap-1.5 font-mono text-[10px] text-text-muted">
        <span>Less</span>
        {([0, 1, 2, 3, 4] as const).map((lvl) => (
          <span
            key={lvl}
            style={{ width: 10, height: 10 }}
            className={cn('inline-block rounded-[2px]', LEVEL_CLASSES[lvl])}
            aria-hidden="true"
          />
        ))}
        <span>More</span>
      </div>

      {tooltip &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            id={tooltipId}
            role="tooltip"
            style={{ left: tooltip.x, top: tooltip.y }}
            className={cn(
              'pointer-events-none fixed z-50 -translate-x-1/2 whitespace-nowrap rounded-sm border border-border-strong bg-surface-2 px-2.5 py-1 text-[11px] font-medium tabular-nums text-text shadow-popover',
              tooltip.below ? 'translate-y-0' : '-translate-y-full',
            )}
          >
            {formatTipText(tooltip.cell)}
          </div>,
          document.body,
        )}
    </div>
  );
});
