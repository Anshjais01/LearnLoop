import { useId, useMemo, useState } from 'react';

export interface SimpleBarDatum {
  label: string;
  fullLabel?: string;
  value: number;
}

export interface SimpleBarChartProps {
  data: SimpleBarDatum[];
  barColor: string;
  yDomainMax?: number;
  valueSuffix?: string;
  ariaLabel: string;
  className?: string;
}

const VIEW_W = 600;
const VIEW_H = 240;
const PAD_TOP = 16;
const PAD_RIGHT = 16;
const PAD_BOTTOM = 36;
const PAD_LEFT = 42;

function computeNiceMax(maxVal: number): number {
  if (maxVal <= 0) return 10;
  const roughStep = maxVal / 4;
  const magnitude = Math.pow(10, Math.floor(Math.log10(roughStep)));
  const normalized = roughStep / magnitude;
  const niceStep =
    normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 2.5 ? 2.5 : normalized <= 5 ? 5 : 10;
  return Math.ceil(maxVal / (niceStep * magnitude)) * (niceStep * magnitude);
}

function truncateLabel(text: string, maxLen = 14): string {
  return text.length > maxLen ? `${text.slice(0, maxLen - 2)}…` : text;
}

export function SimpleBarChart({
  data,
  barColor,
  yDomainMax,
  valueSuffix = '',
  ariaLabel,
  className,
}: SimpleBarChartProps) {
  const titleId = useId();
  const [activeIndex, setActiveIndex] = useState<number | null>(null);

  const plotW = VIEW_W - PAD_LEFT - PAD_RIGHT;
  const plotH = VIEW_H - PAD_TOP - PAD_BOTTOM;

  const { yMax, yTicks, bars, labelStep } = useMemo(() => {
    const rawMax = data.reduce((m, d) => Math.max(m, Number.isFinite(d.value) ? d.value : 0), 0);
    const max = yDomainMax && yDomainMax > 0 ? yDomainMax : computeNiceMax(rawMax);
    const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => Math.round(max * f));
    const count = Math.max(1, data.length);
    const slotW = plotW / count;
    const barW = Math.min(36, Math.max(4, slotW * 0.64));
    const step = count <= 10 ? 1 : Math.ceil(count / 8);

    const computedBars = data.map((d, i) => {
      const clamped = Math.max(0, Math.min(max, Number.isFinite(d.value) ? d.value : 0));
      const height = max > 0 ? (clamped / max) * plotH : 0;
      const x = PAD_LEFT + i * slotW + (slotW - barW) / 2;
      const y = PAD_TOP + plotH - height;
      const centerX = PAD_LEFT + i * slotW + slotW / 2;
      return { ...d, i, x, y, width: barW, height, centerX, clamped };
    });

    return { yMax: max, yTicks: ticks, bars: computedBars, labelStep: step };
  }, [data, plotH, plotW, yDomainMax]);

  if (data.length === 0) {
    return (
      <div className="flex h-full w-full items-center justify-center text-[13px] text-ink-muted">
        No data to display.
      </div>
    );
  }

  const activeBar = activeIndex !== null ? bars[activeIndex] ?? null : null;

  return (
    <div
      className={`relative h-full w-full min-w-0 ${className ?? ''}`}
      onMouseLeave={() => setActiveIndex(null)}
    >
      <svg
        viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
        role="img"
        aria-labelledby={titleId}
        className="h-full w-full overflow-visible"
        preserveAspectRatio="xMidYMid meet"
      >
        <title id={titleId}>{ariaLabel}</title>

        {/* Horizontal dashed gridlines & Y-axis ticks */}
        {yTicks.map((tick) => {
          const y = PAD_TOP + plotH - (tick / yMax) * plotH;
          return (
            <g key={tick}>
              {tick > 0 && (
                <line
                  x1={PAD_LEFT}
                  x2={VIEW_W - PAD_RIGHT}
                  y1={y}
                  y2={y}
                  stroke="var(--border)"
                  strokeDasharray="3 3"
                  strokeWidth={1}
                />
              )}
              <text
                x={PAD_LEFT - 8}
                y={y + 4}
                textAnchor="end"
                fill="var(--ink-muted)"
                fontSize={11}
                style={{ fontVariantNumeric: 'tabular-nums' }}
              >
                {tick}
              </text>
            </g>
          );
        })}

        {/* Baseline */}
        <line
          x1={PAD_LEFT}
          x2={VIEW_W - PAD_RIGHT}
          y1={PAD_TOP + plotH}
          y2={PAD_TOP + plotH}
          stroke="var(--border)"
          strokeWidth={1}
        />

        {/* Bars & X-axis labels */}
        {bars.map((bar) => {
          const isHovered = activeIndex === bar.i;
          const showLabel = bar.i % labelStep === 0 || bar.i === bars.length - 1;
          const displayLabel = truncateLabel(bar.label, labelStep > 1 ? 10 : 14);
          const itemLabel = `${bar.fullLabel ?? bar.label}: ${bar.value}${valueSuffix}`;

          return (
            <g key={`${bar.label}-${bar.i}`}>
              <rect
                x={bar.x}
                y={bar.y}
                width={bar.width}
                height={Math.max(0, bar.height)}
                rx={Math.min(4, bar.width / 2, Math.max(0, bar.height))}
                fill={barColor}
                fillOpacity={activeIndex === null || isHovered ? 1 : 0.6}
                tabIndex={0}
                role="graphics-symbol"
                aria-label={itemLabel}
                onMouseEnter={() => setActiveIndex(bar.i)}
                onFocus={() => setActiveIndex(bar.i)}
                onBlur={() => setActiveIndex(null)}
                className="cursor-pointer outline-none transition-opacity duration-150 focus-visible:stroke-[var(--color-focus)] focus-visible:stroke-2"
              />
              {showLabel && (
                <text
                  x={bar.centerX}
                  y={VIEW_H - 12}
                  textAnchor="middle"
                  fill="var(--ink-muted)"
                  fontSize={11}
                >
                  {displayLabel}
                </text>
              )}
            </g>
          );
        })}
      </svg>

      {activeBar && (
        <div
          role="tooltip"
          style={{
            left: `${Math.min(82, Math.max(18, (activeBar.centerX / VIEW_W) * 100))}%`,
            top: `${Math.max(4, ((activeBar.y - 8) / VIEW_H) * 100)}%`,
            backgroundColor: 'var(--surface)',
            borderColor: 'var(--border)',
            color: 'var(--ink)',
          }}
          className="pointer-events-none absolute -translate-x-1/2 -translate-y-full rounded-md border px-2.5 py-1.5 text-[12px] shadow-sm whitespace-nowrap z-10"
        >
          <p className="font-medium leading-tight">{activeBar.fullLabel ?? activeBar.label}</p>
          <p className="font-mono text-[11px] tabular-nums text-ink-muted">
            {activeBar.value}
            {valueSuffix}
          </p>
        </div>
      )}
    </div>
  );
}
