import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useParams } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { CoursePreviewDTO, ProcessingJobDTO } from '@/hooks/apiTypes';

const mockPreviewMutateAsync = vi.fn();
const mockCreateMutateAsync = vi.fn();
const mockRetryMutate = vi.fn();
let mockLiveJob: ProcessingJobDTO | null = null;

vi.mock('@/hooks', async () => {
  const actual = await vi.importActual<typeof import('@/hooks')>('@/hooks');
  return {
    ...actual,
    useCurrentUser: () => ({
      data: {
        id: 'u-1',
        email: 'learner@example.com',
        display_name: 'Ada',
        is_active: true,
        is_verified: true,
        last_login_at: null,
        preferences: {
          daily_goal_minutes: 45,
          preferred_study_days: [0, 1, 2, 3, 4],
          theme: 'light',
          timezone: 'UTC',
        },
      },
      isLoading: false,
    }),
    useLogout: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useBYOKStatus: () => ({ data: undefined, isLoading: false }),
    usePreviewCourse: () => ({ mutateAsync: mockPreviewMutateAsync, isPending: false }),
    useCreateCourse: () => ({ mutateAsync: mockCreateMutateAsync, isPending: false }),
    useJobProgress: () => mockLiveJob,
    useRetryJob: () => ({ mutate: mockRetryMutate, isPending: false }),
    usePasteTranscript: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useUploadTranscriptFile: () => ({ mutateAsync: vi.fn(), isPending: false }),
  };
});

import { NewCoursePage } from '@/pages/NewCoursePage';

function CourseEcho() {
  const { courseId } = useParams();
  return <div data-testid="course-page">Course {courseId}</div>;
}

function renderWizard(initialEntry = '/courses/new') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path="/courses/new" element={<NewCoursePage />} />
        <Route path="/courses/:courseId" element={<CourseEcho />} />
        <Route path="/settings" element={<div>Settings view</div>} />
        <Route path="/dashboard" element={<div>Dashboard view</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

const SAMPLE_VIDEO_PREVIEW: CoursePreviewDTO = {
  kind: 'video',
  canonical_url: 'https://www.youtube.com/watch?v=aircAruvnKk',
  youtube_id: 'aircAruvnKk',
  title: 'But what is a neural network?',
  description: 'Deep learning chapter 1',
  channel_title: '3Blue1Brown',
  published_at: '2017-10-05T15:11:25Z',
  duration_seconds: 10800,
  thumbnail_url: 'https://img.youtube.com/vi/aircAruvnKk/hqdefault.jpg',
  chapter_count: 12,
  duplicate_course_id: null,
};

const SAMPLE_JOB_RUNNING: ProcessingJobDTO = {
  id: 'job-1',
  user_id: 'u-1',
  course_id: 'course-1',
  stage: 'analyzing_video',
  status: 'running',
  progress_pct: 40,
  message: 'Analyzing video segments with AI...',
  error_code: null,
  error_detail: null,
  attempts: 1,
  cache_key: null,
  checkpoint: { playlist_completed_count: 1, playlist_total: 2 },
  started_at: '2026-12-19T12:00:00Z',
  completed_at: null,
  created_at: '2026-12-19T12:00:00Z',
  updated_at: '2026-12-19T12:00:10Z',
};

async function advanceToGenerateStep(job: ProcessingJobDTO, courseId = 'course-1') {
  mockPreviewMutateAsync.mockResolvedValue(SAMPLE_VIDEO_PREVIEW);
  mockCreateMutateAsync.mockResolvedValue({
    course: { id: courseId, title: SAMPLE_VIDEO_PREVIEW.title },
    job,
    deduplicated: false,
  });
  mockLiveJob = job;

  const result = renderWizard();
  fireEvent.change(screen.getByLabelText(/youtube video or playlist url/i), {
    target: { value: SAMPLE_VIDEO_PREVIEW.canonical_url },
  });
  fireEvent.click(screen.getByRole('button', { name: /preview/i }));
  await waitFor(() => screen.getByRole('button', { name: /continue to study plan/i }));
  fireEvent.click(screen.getByRole('button', { name: /continue to study plan/i }));
  fireEvent.click(screen.getByRole('button', { name: /generate course/i }));

  await waitFor(() => {
    expect(screen.getByText(/step 3 · generate course/i)).toBeInTheDocument();
  });
  return result;
}

const SECONDARY_STAGES = [
  'Extracting topics & subtopics',
  'Generating notes & quizzes',
  'Building daily schedule',
  'Ready',
];

describe('NewCoursePage 3-step transcript-free wizard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockLiveJob = null;
  });

  it('validates YouTube URL inline and never renders transcript upload UI', () => {
    renderWizard();
    expect(screen.getByText('01')).toBeInTheDocument();
    expect(screen.getByText('URL')).toBeInTheDocument();
    expect(screen.queryByText(/upload \.srt/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/paste a transcript/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/attach the lecture transcript/i)).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/youtube video or playlist url/i), {
      target: { value: 'https://example.com/not-youtube' },
    });
    fireEvent.click(screen.getByRole('button', { name: /preview/i }));

    expect(
      screen.getByText('Please paste a valid YouTube video or playlist URL.'),
    ).toBeInTheDocument();
    expect(mockPreviewMutateAsync).not.toHaveBeenCalled();
  });

  it('walks through Step 1 -> Step 2 -> Step 3 with linear progress bar and hidden secondary stages', async () => {
    mockPreviewMutateAsync.mockResolvedValue(SAMPLE_VIDEO_PREVIEW);
    mockCreateMutateAsync.mockResolvedValue({
      course: { id: 'course-1', title: SAMPLE_VIDEO_PREVIEW.title },
      job: SAMPLE_JOB_RUNNING,
      deduplicated: false,
    });
    mockLiveJob = SAMPLE_JOB_RUNNING;

    renderWizard();
    fireEvent.change(screen.getByLabelText(/youtube video or playlist url/i), {
      target: { value: SAMPLE_VIDEO_PREVIEW.canonical_url },
    });
    fireEvent.click(screen.getByRole('button', { name: /preview/i }));

    await waitFor(() => {
      expect(screen.getByText('But what is a neural network?')).toBeInTheDocument();
    });
    expect(screen.getByText('3Blue1Brown')).toBeInTheDocument();
    expect(screen.getByText('12 chapters')).toBeInTheDocument();
    expect(screen.queryByText(/upload \.srt/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /continue to study plan/i }));

    expect(screen.getByText(/step 2 · study availability/i)).toBeInTheDocument();
    expect(screen.getByText(/~4 study days estimated/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '60m' }));
    expect(screen.getByText(/~3 study days estimated/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Sat' }));
    fireEvent.click(screen.getByRole('button', { name: /generate course/i }));

    await waitFor(() => {
      expect(mockCreateMutateAsync).toHaveBeenCalledWith({
        source_url: SAMPLE_VIDEO_PREVIEW.canonical_url,
        daily_target_minutes: 60,
        study_weekdays: [0, 1, 2, 3, 4, 5],
        start_time_seconds: 0,
        regenerate: false,
      });
    });

    expect(screen.getByText(/step 3 · generate course/i)).toBeInTheDocument();

    // Linear progress bar & percentage readout
    const progressbar = screen.getByRole('progressbar');
    expect(progressbar).toHaveAttribute('aria-valuemin', '0');
    expect(progressbar).toHaveAttribute('aria-valuemax', '100');
    expect(progressbar).toHaveAttribute('aria-valuenow', '40');
    expect(screen.getByText('40%')).toBeInTheDocument();

    // Truncated active video title, short status label, playlist progress
    const titleEl = screen.getByTitle('But what is a neural network?');
    expect(titleEl).toBeInTheDocument();
    expect(titleEl).toHaveClass('truncate');
    expect(screen.getByText('Analyzing video with AI')).toBeInTheDocument();
    expect(screen.getByText('Playlist progress: 1 of 2 videos')).toBeInTheDocument();
    expect(screen.queryByText(/upload \.srt/i)).not.toBeInTheDocument();

    // 4 secondary stages hidden by default
    for (const label of SECONDARY_STAGES) {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }

    const detailsToggle = screen.getByRole('button', { name: /show stage details/i });
    expect(detailsToggle).toHaveAttribute('aria-expanded', 'false');

    // Expand stage details -> all 4 secondary stages visible
    fireEvent.click(detailsToggle);
    expect(screen.getByRole('button', { name: /hide stage details/i })).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    for (const label of SECONDARY_STAGES) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }

    // Collapse stage details -> hidden again
    fireEvent.click(screen.getByRole('button', { name: /hide stage details/i }));
    for (const label of SECONDARY_STAGES) {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }

    // Continue button disabled while running; Open Course not available
    expect(screen.getByRole('button', { name: /continue to course/i })).toBeDisabled();
    expect(screen.queryByRole('button', { name: /open course/i })).not.toBeInTheDocument();
  });

  it('shows playlist ordered preview and duplicate course actions', async () => {
    mockPreviewMutateAsync.mockResolvedValue({
      ...SAMPLE_VIDEO_PREVIEW,
      kind: 'playlist',
      canonical_url: 'https://www.youtube.com/playlist?list=PLZHQObOWTQDNU6R1_67000Dx_ZCJB-3pi',
      youtube_id: 'PLZHQObOWTQDNU6R1_67000Dx_ZCJB-3pi',
      title: 'Neural networks',
      video_count: 2,
      duplicate_course_id: 'existing-42',
      videos: [
        { youtube_video_id: 'v1', title: 'Episode 1: Intro', duration_seconds: 600, position: 0 },
        { youtube_video_id: 'v2', title: 'Episode 2: Backprop', duration_seconds: 900, position: 1 },
      ],
    } satisfies CoursePreviewDTO);

    renderWizard();
    fireEvent.change(screen.getByLabelText(/youtube video or playlist url/i), {
      target: { value: 'https://www.youtube.com/playlist?list=PLZHQObOWTQDNU6R1_67000Dx_ZCJB-3pi' },
    });
    fireEvent.click(screen.getByRole('button', { name: /preview/i }));

    await waitFor(() => {
      expect(screen.getByText('Ordered playlist (2)')).toBeInTheDocument();
    });
    expect(screen.getByText('Episode 1: Intro')).toBeInTheDocument();
    expect(screen.getByText('Episode 2: Backprop')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /open existing course/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /regenerate anyway/i })).toBeInTheDocument();
  });

  it('validates custom study minutes and keeps at least one weekday selected', async () => {
    mockPreviewMutateAsync.mockResolvedValue(SAMPLE_VIDEO_PREVIEW);
    renderWizard();
    fireEvent.change(screen.getByLabelText(/youtube video or playlist url/i), {
      target: { value: SAMPLE_VIDEO_PREVIEW.canonical_url },
    });
    fireEvent.click(screen.getByRole('button', { name: /preview/i }));
    await waitFor(() => screen.getByRole('button', { name: /continue to study plan/i }));
    fireEvent.click(screen.getByRole('button', { name: /continue to study plan/i }));

    fireEvent.change(screen.getByLabelText(/custom minutes per day/i), { target: { value: '2' } });
    expect(
      screen.getByText('Enter a daily study time between 5 and 600 minutes.'),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '45m' }));
    for (const day of ['Mon', 'Tue', 'Wed', 'Thu']) {
      fireEvent.click(screen.getByRole('button', { name: day }));
    }
    fireEvent.click(screen.getByRole('button', { name: 'Fri' }));
    expect(screen.getByText('Select at least one study day per week.')).toBeInTheDocument();
  });

  it('shows enabled Open Course button and navigates when completed', async () => {
    const completedJob: ProcessingJobDTO = {
      ...SAMPLE_JOB_RUNNING,
      status: 'completed',
      stage: 'completed',
      progress_pct: 100,
      message: 'Course ready.',
      completed_at: '2026-12-19T12:05:00Z',
    };
    const { container } = await advanceToGenerateStep(completedJob, 'course-done');

    expect(screen.getByRole('heading', { name: 'Course is ready' })).toBeInTheDocument();
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '100');
    expect(screen.getByText('100%')).toBeInTheDocument();
    expect(container.querySelector('.animate-spin')).not.toBeInTheDocument();

    const openBtn = screen.getByRole('button', { name: /open course/i });
    expect(openBtn).toBeEnabled();
    expect(screen.queryByRole('button', { name: /continue to course/i })).not.toBeInTheDocument();

    fireEvent.click(openBtn);
    expect(screen.getByTestId('course-page')).toHaveTextContent('Course course-done');
  });

  it('handles Gemini 503 high demand with explicit error UI, no spinner, sanitized detail, and Retry', async () => {
    const failedJob: ProcessingJobDTO = {
      ...SAMPLE_JOB_RUNNING,
      status: 'failed',
      stage: 'failed',
      error_code: 'llm_high_demand',
      error_detail: 'HTTP 503 UNAVAILABLE: model overloaded for request req-99',
      checkpoint: { ...SAMPLE_JOB_RUNNING.checkpoint, failed_stage: 'analyzing_video' },
    };
    const { container } = await advanceToGenerateStep(failedJob, 'course-9');

    expect(screen.getByRole('heading', { name: 'Generation failed' })).toBeInTheDocument();
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Gemini');
    expect(alert).toHaveTextContent(/high demand/i);
    expect(alert).toHaveTextContent('llm_high_demand');
    expect(container.querySelector('.animate-spin')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /continue to course/i })).toBeDisabled();

    // Also verify no spinner appears inside expanded stage list when failed
    fireEvent.click(screen.getByRole('button', { name: /show stage details/i }));
    expect(container.querySelector('.animate-spin')).not.toBeInTheDocument();

    // Technical details hidden until expanded
    expect(screen.queryByText(/model overloaded for request req-99/i)).not.toBeInTheDocument();
    const techToggle = screen.getByRole('button', { name: /show technical details/i });
    expect(techToggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(techToggle);
    expect(screen.getByRole('button', { name: /hide technical details/i })).toHaveAttribute(
      'aria-expanded',
      'true',
    );
    expect(screen.getByText(/model overloaded for request req-99/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /^retry$/i }));
    expect(mockRetryMutate).toHaveBeenCalledWith('job-1');
  });

  it('classifies Gemini quota/rate limit (llm_rate_limited) explicitly without spinning', async () => {
    const rateLimitJob: ProcessingJobDTO = {
      ...SAMPLE_JOB_RUNNING,
      status: 'failed',
      stage: 'failed',
      error_code: 'llm_rate_limited',
      error_detail: '429 RESOURCE_EXHAUSTED: Quota exceeded per minute',
    };
    const { container } = await advanceToGenerateStep(rateLimitJob, 'course-rl');

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Gemini');
    expect(alert).toHaveTextContent(/quota or rate limit/i);
    expect(alert).toHaveTextContent(/429/i);
    expect(container.querySelector('.animate-spin')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /continue to course/i })).toBeDisabled();
  });

  it('classifies invalid Gemini key (llm_auth_failed) and masks API secrets in technical details', async () => {
    const fakeSecret = `${'AIza'}0000000000000000`;
    const authFailJob: ProcessingJobDTO = {
      ...SAMPLE_JOB_RUNNING,
      status: 'failed',
      stage: 'failed',
      error_code: 'llm_auth_failed',
      error_detail: `403 PERMISSION_DENIED: invalid key ${fakeSecret} on generativelanguage.googleapis.com`,
    };
    const { container } = await advanceToGenerateStep(authFailJob, 'course-auth');

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Gemini');
    expect(alert).toHaveTextContent(/invalid gemini api key/i);
    expect(container.querySelector('.animate-spin')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /show technical details/i }));
    const techBox = document.getElementById('job-error-technical-details');
    expect(techBox).toBeInTheDocument();
    expect(techBox).not.toHaveTextContent(fakeSecret);
    expect(techBox).toHaveTextContent('[REDACTED_KEY]');
    expect(screen.queryByText(new RegExp(fakeSecret))).not.toBeInTheDocument();
  });

  it('classifies YouTube transcript unavailable (llm_video_unsupported)', async () => {
    const transcriptJob: ProcessingJobDTO = {
      ...SAMPLE_JOB_RUNNING,
      status: 'failed',
      stage: 'failed',
      error_code: 'llm_video_unsupported',
      error_detail: 'No captions or transcript available for this YouTube video.',
    };
    const { container } = await advanceToGenerateStep(transcriptJob, 'course-yt-tx');

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('YouTube');
    expect(alert).toHaveTextContent(/youtube transcript unavailable/i);
    expect(alert).toHaveTextContent('llm_video_unsupported');
    expect(container.querySelector('.animate-spin')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /continue to course/i })).toBeDisabled();
  });

  it('classifies YouTube private video (youtube_video_private)', async () => {
    const privateJob: ProcessingJobDTO = {
      ...SAMPLE_JOB_RUNNING,
      status: 'failed',
      stage: 'failed',
      error_code: 'youtube_video_private',
      error_detail: 'YouTube API returned private video status.',
    };
    const { container } = await advanceToGenerateStep(privateJob, 'course-yt-priv');

    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('YouTube');
    expect(alert).toHaveTextContent(/youtube video is private/i);
    expect(alert).toHaveTextContent('youtube_video_private');
    expect(container.querySelector('.animate-spin')).not.toBeInTheDocument();
  });

  it('classifies Gemini/network connection errors (llm_connection_error) and unknown error fallback', async () => {
    const connJob: ProcessingJobDTO = {
      ...SAMPLE_JOB_RUNNING,
      status: 'failed',
      stage: 'failed',
      error_code: 'llm_connection_error',
      error_detail: 'ECONNREFUSED connecting to upstream API',
    };
    const first = await advanceToGenerateStep(connJob, 'course-conn');

    const connAlert = screen.getByRole('alert');
    expect(connAlert).toHaveTextContent('Gemini');
    expect(connAlert).toHaveTextContent(/could not reach gemini api/i);
    expect(first.container.querySelector('.animate-spin')).not.toBeInTheDocument();
    first.unmount();

    const unknownJob: ProcessingJobDTO = {
      ...SAMPLE_JOB_RUNNING,
      status: 'failed',
      stage: 'failed',
      error_code: 'unexpected_vendor_fault',
      error_detail: 'fetch failed: socket hang up',
    };
    const second = await advanceToGenerateStep(unknownJob, 'course-unknown');

    const unknownAlert = screen.getByRole('alert');
    expect(unknownAlert).toHaveTextContent('Network');
    expect(unknownAlert).toHaveTextContent(/network connection error/i);
    expect(unknownAlert).toHaveTextContent('unexpected_vendor_fault');
    expect(second.container.querySelector('.animate-spin')).not.toBeInTheDocument();
  });

  it('shows Waiting for worker, disabled continue button, and stall warning for queued unclaimed jobs', async () => {
    const oldIso = new Date(Date.now() - 30_000).toISOString();
    const queuedJob: ProcessingJobDTO = {
      ...SAMPLE_JOB_RUNNING,
      status: 'queued',
      stage: 'queued',
      progress_pct: 0,
      attempts: 0,
      message: 'Queued for automatic AI video analysis.',
      checkpoint: { playlist_completed_count: 1, playlist_total_count: 3 },
      started_at: null,
      created_at: oldIso,
      updated_at: oldIso,
    };
    await advanceToGenerateStep(queuedJob, 'course-queued');

    expect(screen.getByRole('heading', { name: 'Waiting for worker' })).toBeInTheDocument();
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '0');
    expect(screen.getByText('0%')).toBeInTheDocument();
    expect(screen.getByText('Playlist progress: 1 of 3 videos')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(/waiting in the queue/i);
    expect(screen.getByRole('button', { name: /continue to course/i })).toBeDisabled();
  });
});
