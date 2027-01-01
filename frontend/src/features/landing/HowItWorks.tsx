const STEPS = [
  {
    number: '01',
    title: 'Paste a YouTube lecture or playlist',
    description:
      'Drop in any standard watch URL, short link, or playlist. If captions are unavailable, upload an SRT or VTT file—or paste a plain transcript yourself.',
  },
  {
    number: '02',
    title: 'Choose your daily study target',
    description:
      'Pick how many minutes you want to study per session and which weekdays you plan to show up. Kramet Learn records progress in your local IANA timezone.',
  },
  {
    number: '03',
    title: 'Review the extracted topic outline',
    description:
      'Inspect topics, subtopics, and snapped timestamps before you begin. Rename lessons, adjust boundaries, reorder items, or merge short segments freely.',
  },
  {
    number: '04',
    title: 'Study one boundary-aware day at a time',
    description:
      'The player opens straight to the lesson start timestamp and pauses at the end, paired with structured notes, timestamped personal notes, and a grounded assistant.',
  },
  {
    number: '05',
    title: 'Verify retention and keep your streak',
    description:
      'Take short quizzes anchored to exact quotes from the lecture, replay explanations in one click, and close your daily loop ring as unique watch coverage builds.',
  },
] as const;

export function HowItWorks() {
  return (
    <section id="how-it-works" className="kl-cv-auto scroll-mt-[72px] border-b border-border bg-bg py-[clamp(3rem,6vw,5rem)]">
      <div className="mx-auto w-full max-w-[1440px] 2xl:max-w-[1600px] px-4 sm:px-6 lg:px-8 xl:px-12">
        <div className="grid gap-8 sm:gap-10 lg:grid-cols-12 lg:gap-12 xl:gap-16">
          <div className="min-w-0 lg:col-span-4 lg:sticky lg:top-24 self-start">
            <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-ink-muted mb-2.5">
              How it works
            </p>
            <h2 className="font-serif text-[clamp(1.65rem,2.2vw+0.9rem,2.5rem)] font-medium leading-[1.14] text-ink">
              Five steps from raw link to steady habit.
            </h2>
            <p className="mt-3 text-[clamp(0.9375rem,0.2vw+0.875rem,1rem)] leading-[1.6] text-ink-muted max-w-[42ch]">
              No bloated setup wizard. You stay in control of the transcript, the outline, and the
              pace.
            </p>
          </div>

          <ol className="min-w-0 lg:col-span-8 relative flex flex-col">
            {STEPS.map((step, idx) => {
              const isLast = idx === STEPS.length - 1;
              return (
                <li key={step.number} className="relative flex gap-4 sm:gap-6 pb-8 sm:pb-9 last:pb-0 min-w-0">
                  <div className="flex flex-col items-center shrink-0">
                    <span className="inline-flex h-10 w-10 items-center justify-center rounded-sm border border-border-strong bg-surface-1 text-[13px] font-semibold text-text tabular-nums">
                      {step.number}
                    </span>
                    {!isLast && (
                      <span
                        className="mt-2 w-px flex-1 bg-border"
                        aria-hidden="true"
                      />
                    )}
                  </div>
                  <div className="pt-1 pb-2 max-w-[65ch] min-w-0">
                    <h3 className="font-serif text-[clamp(1.15rem,0.6vw+0.95rem,1.4rem)] font-medium text-ink leading-snug">
                      {step.title}
                    </h3>
                    <p className="mt-1.5 text-[clamp(0.9375rem,0.2vw+0.875rem,1rem)] leading-[1.6] text-ink-muted">
                      {step.description}
                    </p>
                  </div>
                </li>
              );
            })}
          </ol>
        </div>
      </div>
    </section>
  );
}
