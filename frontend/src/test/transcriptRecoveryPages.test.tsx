import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { CourseDetailDTO, CoursePreviewDTO, ProcessingJobDTO } from '@/hooks/apiTypes';

const mockPreviewMutateAsync = vi.fn();
const mockCreateMutateAsync = vi.fn();
const mockPasteMutateAsync = vi.fn();
const mockUploadMutateAsync = vi.fn();
let mockLiveJob: ProcessingJobDTO | null = null;
let mockCourse: CourseDetailDTO | null = null;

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
    useCourseDetail: () => ({ data: mockCourse, isLoading: false, error: null }),
    useCourseSchedule: () => ({ data: undefined }),
    useCourseProgress: () => ({ data: { completion_pct: 0 } }),
    useDeleteCourse: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useJobProgress: () => mockLiveJob,
    useRetryJob: () => ({ mutate: vi.fn(), isPending: false }),
    usePasteTranscript: () => ({ mutateAsync: mockPasteMutateAsync, isPending: false }),
    useUploadTranscriptFile: () => ({ mutateAsync: mockUploadMutateAsync, isPending: false }),
  };
});

import { CourseOverviewPage } from '@/pages/CourseOverviewPage';
import { NewCoursePage } from '@/pages/NewCoursePage';

const PREVIEW: CoursePreviewDTO = {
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

function makeJob(overrides: Partial<ProcessingJobDTO> = {}): ProcessingJobDTO {
  return {
    id: 'job-rec-1',
    user_id: 'u-1',
    course_id: 'course-1',
    stage: 'failed',
    status: 'failed',
    progress_pct: 10,
    message: 'Failed',
    error_code: 'ip_blocked',
    error_detail: 'YouTube blocked server IP',
    attempts: 1,
    cache_key: null,
    checkpoint: null,
    started_at: '2026-12-27T12:00:00Z',
    completed_at: null,
    created_at: '2026-12-27T12:00:00Z',
    updated_at: '2026-12-27T12:01:00Z',
    ...overrides,
  };
}

function makeCourse(overrides: Partial<CourseDetailDTO> = {}): CourseDetailDTO {
  return {
    id: 'course-1',
    user_id: 'u-1',
    playlist_id: null,
    source_type: 'video',
    source_url: PREVIEW.canonical_url,
    title: PREVIEW.title,
    description: null,
    thumbnail_url: null,
    channel_title: '3Blue1Brown',
    status: 'needs_transcript',
    total_duration_seconds: 1200,
    daily_target_minutes: 45,
    error_message: null,
    created_at: '2026-12-27T12:00:00Z',
    updated_at: '2026-12-27T12:01:00Z',
    videos: [],
    topics: [],
    jobs: [],
    ...overrides,
  };
}

async function advanceNewCourseToGenerate(job: ProcessingJobDTO) {
  mockPreviewMutateAsync.mockResolvedValue(PREVIEW);
  mockCreateMutateAsync.mockResolvedValue({
    course: { id: 'course-1', title: PREVIEW.title },
    job,
    deduplicated: false,
  });
  mockLiveJob = job;

  render(
    <MemoryRouter initialEntries={['/courses/new']}>
      <Routes>
        <Route path="/courses/new" element={<NewCoursePage />} />
        <Route path="/courses/:courseId" element={<div>Course overview</div>} />
      </Routes>
    </MemoryRouter>,
  );

  fireEvent.change(screen.getByLabelText(/youtube video or playlist url/i), {
    target: { value: PREVIEW.canonical_url },
  });
  fireEvent.click(screen.getByRole('button', { name: /preview/i }));
  await waitFor(() => screen.getByRole('button', { name: /continue to study plan/i }));
  fireEvent.click(screen.getByRole('button', { name: /continue to study plan/i }));
  fireEvent.click(screen.getByRole('button', { name: /generate course/i }));
  await waitFor(() => screen.getByText(/step 3 · generate course/i));
}

describe('Transcript recovery pages', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockLiveJob = null;
    mockCourse = null;
  });

  it('NewCoursePage hides TranscriptPanel while running', async () => {
    await advanceNewCourseToGenerate(
      makeJob({ status: 'running', stage: 'analyzing_video', error_code: null, error_detail: null }),
    );
    expect(screen.queryByText(/upload \.srt, \.vtt, or \.txt transcript/i)).not.toBeInTheDocument();
  });

  it.each(['ip_blocked', 'bot_check', 'captions_unavailable', 'llm_video_region_unsupported'])(
    'NewCoursePage renders TranscriptPanel when job fails with %s',
    async (errorCode) => {
      await advanceNewCourseToGenerate(makeJob({ error_code: errorCode }));
      expect(screen.getByText(/upload \.srt, \.vtt, or \.txt transcript/i)).toBeInTheDocument();
      expect(screen.getByLabelText(/transcript content/i)).toBeInTheDocument();
    },
  );

  it('NewCoursePage does not render TranscriptPanel for non-transcript errors', async () => {
    await advanceNewCourseToGenerate(makeJob({ error_code: 'llm_auth_failed', error_detail: 'bad key' }));
    expect(screen.queryByText(/upload \.srt, \.vtt, or \.txt transcript/i)).not.toBeInTheDocument();
  });

  it('CourseOverviewPage renders TranscriptPanel when liveJob failed with ip_blocked and hides Continue to course button', () => {
    const failedJob = makeJob({ error_code: 'ip_blocked' });
    mockCourse = makeCourse({ status: 'needs_transcript', jobs: [failedJob] });
    mockLiveJob = failedJob;

    render(
      <MemoryRouter initialEntries={['/courses/course-1']}>
        <Routes>
          <Route path="/courses/:courseId" element={<CourseOverviewPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(screen.getByRole('alert')).toHaveTextContent(
      /automatic transcript extraction is currently unavailable/i,
    );
    expect(screen.getByText(/upload \.srt, \.vtt, or \.txt transcript/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /continue to course/i })).not.toBeInTheDocument();
  });

  it('CourseOverviewPage hides TranscriptPanel while job is running', () => {
    const runningJob = makeJob({
      status: 'running',
      stage: 'analyzing_video',
      error_code: null,
      error_detail: null,
    });
    mockCourse = makeCourse({ status: 'needs_transcript', jobs: [runningJob] });
    mockLiveJob = runningJob;

    render(
      <MemoryRouter initialEntries={['/courses/course-1']}>
        <Routes>
          <Route path="/courses/:courseId" element={<CourseOverviewPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(screen.queryByText(/upload \.srt, \.vtt, or \.txt transcript/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /continue to course/i })).not.toBeInTheDocument();
  });
});
