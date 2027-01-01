import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import type { ProcessingJobDTO } from '@/hooks/apiTypes';
import {
  classifyJobError,
  extractProviderEvents,
  formatProviderName,
  getFallbackStatusSummary,
} from '@/features/course-new/jobErrors';
import { JobProgressStepper } from '@/features/course-new/JobProgressStepper';

function makeJob(overrides: Partial<ProcessingJobDTO> = {}): ProcessingJobDTO {
  return {
    id: 'job-fb-1',
    user_id: 'u-1',
    course_id: 'course-1',
    stage: 'generating_notes',
    status: 'running',
    progress_pct: 55,
    message: 'Generating with groq: generating notes (Topic 2, Lesson 1).',
    error_code: null,
    error_detail: null,
    attempts: 1,
    cache_key: null,
    checkpoint: null,
    started_at: '2026-12-25T18:00:00Z',
    completed_at: null,
    created_at: '2026-12-25T18:00:00Z',
    updated_at: '2026-12-25T18:02:00Z',
    ...overrides,
  };
}

function renderStepper(job: ProcessingJobDTO, onRetry = vi.fn(), onOpenCourse = vi.fn()) {
  return {
    onRetry,
    onOpenCourse,
    ...render(
      <MemoryRouter>
        <JobProgressStepper
          job={job}
          videoTitle="Deep Learning Lecture"
          isRetrying={false}
          onRetry={onRetry}
          onOpenCourse={onOpenCourse}
        />
      </MemoryRouter>,
    ),
  };
}

describe('JobProgressStepper automatic fallback vs terminal failures', () => {
  it('shows informational active fallback status (no alert or Retry button) during Gemini 503 failover to Groq', () => {
    const leakedKey = `${'gsk_'}1234567890abcdef`;
    const job = makeJob({
      status: 'running',
      stage: 'generating_notes',
      // Stale transient error code on the job must not render a failure banner while running
      error_code: 'llm_high_demand',
      error_detail: 'Gemini HTTP 503 UNAVAILABLE',
      checkpoint: {
        active_provider: 'groq',
        used_fallback: true,
        last_failure_reason: 'llm_high_demand',
        provider_events: [
          {
            from_provider: 'gemini',
            to_provider: 'groq',
            reason: 'llm_high_demand',
            message: `Gemini unavailable (llm_high_demand). Switching to Groq with key ${leakedKey}`,
            at: '2026-12-25T18:01:30Z',
          },
        ],
      },
    });

    renderStepper(job);

    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^retry$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Generation failed' })).not.toBeInTheDocument();

    const status = screen.getByRole('status');
    expect(status).toHaveTextContent(/automatic fallback/i);
    expect(status).toHaveTextContent(/switched to groq automatically/i);
    expect(status).toHaveTextContent(/no manual retry needed/i);
    expect(status).toHaveTextContent(/high demand/i);

    const toggle = screen.getByRole('button', { name: /show provider events \(1\)/i });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);

    const list = document.getElementById('job-provider-events');
    expect(list).toBeInTheDocument();
    expect(list).toHaveTextContent('Gemini');
    expect(list).toHaveTextContent('Groq');
    expect(list).toHaveTextContent('llm_high_demand');
    expect(list).not.toHaveTextContent(leakedKey);
    expect(list).toHaveTextContent('[REDACTED_KEY]');
  });

  it('shows recovered backup status (no failure alert or Retry button) when completed via backup provider', () => {
    const job = makeJob({
      status: 'completed',
      stage: 'completed',
      progress_pct: 100,
      message: 'Course processing completed.',
      completed_at: '2026-12-25T18:05:00Z',
      checkpoint: {
        active_provider: 'groq',
        provider_used: 'groq',
        model_used: 'llama-3.3-70b-versatile',
        used_fallback: true,
        last_failure_reason: 'llm_high_demand',
        provider_events: [
          {
            from_provider: 'gemini',
            to_provider: 'groq',
            reason: 'llm_high_demand',
            message: 'Gemini unavailable (llm_high_demand). Switching to Groq.',
            at: '2026-12-25T18:01:30Z',
          },
        ],
      },
    });

    const { onOpenCourse } = renderStepper(job);

    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^retry$/i })).not.toBeInTheDocument();

    const status = screen.getByRole('status');
    expect(status).toHaveTextContent(/recovered via backup/i);
    expect(status).toHaveTextContent(/completed with backup provider \(groq\)/i);
    expect(status).toHaveTextContent(/llama-3\.3-70b-versatile/i);

    const openBtn = screen.getByRole('button', { name: /open course/i });
    expect(openBtn).toBeEnabled();
    fireEvent.click(openBtn);
    expect(onOpenCourse).toHaveBeenCalledTimes(1);
  });

  it('shows actionable backup failure alert with provider events when both primary and backup fail', () => {
    const job = makeJob({
      status: 'failed',
      stage: 'failed',
      error_code: 'llm_rate_limited',
      error_detail: 'Groq HTTP 429 rate limit exceeded',
      checkpoint: {
        active_provider: 'groq',
        provider_used: 'groq',
        used_fallback: true,
        last_failure_reason: 'llm_high_demand',
        provider_events: [
          {
            from_provider: 'gemini',
            to_provider: 'groq',
            reason: 'llm_high_demand',
            message: 'Gemini unavailable (llm_high_demand). Switching to Groq.',
            at: '2026-12-25T18:01:30Z',
          },
        ],
      },
    });

    const { onRetry } = renderStepper(job);

    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Groq');
    expect(alert).toHaveTextContent(/backup provider \(groq\) failed/i);
    expect(alert).toHaveTextContent(/switched from gemini/i);
    expect(alert).toHaveTextContent('llm_rate_limited');

    fireEvent.click(screen.getByRole('button', { name: /show provider events \(1\)/i }));
    expect(document.getElementById('job-error-provider-events')).toHaveTextContent('Gemini');

    const configLink = screen.getByRole('link', { name: /configure providers/i });
    expect(configLink).toHaveAttribute('href', '/settings/api-providers');

    fireEvent.click(screen.getByRole('button', { name: /^retry$/i }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('does not claim backup ran when a failed direct-video 503 job has a stale switch event without provider_used', () => {
    // Mirrors historical job a80c039d-580b-48e0-b2ba-ef253eef3979
    const job = makeJob({
      status: 'failed',
      stage: 'failed',
      progress_pct: 0,
      error_code: 'llm_high_demand',
      error_detail: 'Gemini is temporarily experiencing high demand (HTTP 503 UNAVAILABLE).',
      checkpoint: {
        active_provider: 'openai_compatible',
        used_fallback: true,
        last_failure_reason: 'llm_high_demand',
        provider_events: [
          {
            from_provider: 'gemini',
            to_provider: 'openai_compatible',
            reason: 'llm_high_demand',
            message: 'Gemini unavailable (llm_high_demand). Switching to Openai_compatible.',
            at: '2026-12-25T18:42:56Z',
          },
        ],
      },
    });

    renderStepper(job);

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Gemini');
    expect(alert).toHaveTextContent(/temporarily overloaded \(503\)/i);
    expect(alert).toHaveTextContent(/did not complete/i);
    expect(alert).not.toHaveTextContent(/backup provider \(.*\) failed/i);
    expect(alert).not.toHaveTextContent(/recovered via backup/i);
    expect(screen.getByRole('link', { name: /configure providers/i })).toHaveAttribute(
      'href',
      '/settings/api-providers',
    );
    expect(screen.getByRole('button', { name: /^retry$/i })).toBeEnabled();
  });

  it('shows clear Retry and Configure providers guidance when fallback is disabled or backup is missing', () => {
    const job = makeJob({
      status: 'failed',
      stage: 'failed',
      error_code: 'llm_high_demand',
      error_detail: 'HTTP 503 high demand. Fallback is disabled and no backup provider is configured.',
      checkpoint: { used_fallback: false },
    });

    renderStepper(job);

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Gemini');
    expect(alert).toHaveTextContent(/no backup provider is enabled/i);
    expect(screen.getByRole('link', { name: /configure providers/i })).toHaveAttribute(
      'href',
      '/settings/api-providers',
    );
    expect(screen.getByRole('button', { name: /^retry$/i })).toBeEnabled();
  });

  it('shows clear transcript guidance when direct-video 503 fails with no transcript available', () => {
    const job = makeJob({
      status: 'failed',
      stage: 'failed',
      error_code: 'llm_high_demand',
      error_detail:
        'Gemini returned HTTP 503 during direct video analysis and no transcript was available for backup.',
      checkpoint: { used_fallback: false },
    });

    renderStepper(job);

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent(/gemini overloaded and no transcript available/i);
    expect(alert).toHaveTextContent(/upload an srt\/vtt\/plain-text transcript/i);
    expect(screen.getByRole('button', { name: /^retry$/i })).toBeEnabled();
  });
});

describe('jobErrors fallback & BYOK helpers', () => {
  it('formats known and unknown provider slugs cleanly', () => {
    expect(formatProviderName('gemini')).toBe('Gemini');
    expect(formatProviderName('groq')).toBe('Groq');
    expect(formatProviderName('openai_compatible')).toBe('OpenAI-Compatible');
    expect(formatProviderName('custom_llm')).toBe('Custom Llm');
  });

  it('classifies BYOK setup errors with provider configuration guidance', () => {
    const classified = classifyJobError(
      'byok_setup_incomplete',
      'Primary key missing',
    );
    expect(classified.title).toMatch(/setup incomplete/i);
    expect(classified.needsProviderConfig).toBe(true);
    expect(classified.retryable).toBe(false);
  });

  it('sanitizes invalid entries and extracts valid provider events', () => {
    const events = extractProviderEvents({
      provider_events: [
        null,
        {},
        {
          from_provider: 'gemini',
          to_provider: 'groq',
          reason: 'llm_high_demand',
          message: 'Switched after key=supersecret',
        },
      ],
    });
    expect(events).toHaveLength(1);
    expect(events[0]?.message).not.toContain('supersecret');
    expect(events[0]?.message).toContain('[REDACTED]');

    const summary = getFallbackStatusSummary({
      status: 'running',
      checkpoint: { used_fallback: true, active_provider: 'groq', last_failure_reason: 'llm_high_demand' },
    });
    expect(summary.isActiveFallback).toBe(true);
    expect(summary.isRecoveredFallback).toBe(false);
  });
});
