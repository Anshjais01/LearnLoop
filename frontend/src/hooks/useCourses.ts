import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, API_BASE_URL, getAccessToken } from '@/lib/api';
import type {
  CourseCreateResponseDTO,
  CourseDetailDTO,
  CourseDTO,
  CoursePreviewDTO,
  ProcessingJobDTO,
  SubtopicDTO,
  TopicDTO,
  TranscriptUploadResponseDTO,
} from './apiTypes';

export const COURSE_KEYS = {
  all: ['courses'] as const,
  detail: (id: string) => ['courses', id] as const,
  job: (id: string) => ['jobs', id] as const,
};

export function useCourses() {
  return useQuery({
    queryKey: COURSE_KEYS.all,
    queryFn: () => api.get<CourseDTO[]>('/courses'),
    staleTime: 2 * 60_000,
  });
}

export function useCourseDetail(courseId: string | undefined) {
  return useQuery({
    queryKey: COURSE_KEYS.detail(courseId ?? ''),
    queryFn: () => api.get<CourseDetailDTO>(`/courses/${courseId}`),
    enabled: Boolean(courseId),
    staleTime: 2 * 60_000,
  });
}

export function usePreviewCourse() {
  return useMutation({
    mutationFn: (source_url: string) =>
      api.post<CoursePreviewDTO>('/courses/preview', { source_url }),
  });
}

export function useCreateCourse() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: {
      source_url: string;
      daily_target_minutes: number;
      study_weekdays?: number[];
      start_time_seconds?: number;
      title_override?: string;
      regenerate?: boolean;
    }) =>
      api.post<CourseCreateResponseDTO>('/courses', payload, {
        query: { run_worker: true },
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: COURSE_KEYS.all });
    },
  });
}

export function useDeleteCourse() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (courseId: string) => api.delete<{ message: string }>(`/courses/${courseId}`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: COURSE_KEYS.all });
      qc.invalidateQueries({ queryKey: ['analytics'] });
    },
  });
}

export function usePasteTranscript(courseId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: {
      content: string;
      format: 'auto' | 'srt' | 'vtt' | 'plain_text';
      language?: string;
    }) =>
      api.post<TranscriptUploadResponseDTO>(`/courses/${courseId}/transcript`, payload, {
        query: { run_worker: true },
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: COURSE_KEYS.detail(courseId) });
    },
  });
}

export function useUploadTranscriptFile(courseId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ file, language = 'en' }: { file: File; language?: string }) => {
      const form = new FormData();
      form.append('file', file);
      form.append('language', language);
      return api.post<TranscriptUploadResponseDTO>(`/courses/${courseId}/transcript/upload`, form, {
        query: { run_worker: true },
      });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: COURSE_KEYS.detail(courseId) });
    },
  });
}

function isTerminalJobStatus(status: ProcessingJobDTO['status'] | undefined): boolean {
  return status === 'completed' || status === 'failed' || status === 'cancelled';
}

function pickNewerJob(
  streamJob: ProcessingJobDTO | null,
  polledJob: ProcessingJobDTO | undefined,
): ProcessingJobDTO | null {
  if (!streamJob) return polledJob ?? null;
  if (!polledJob) return streamJob;
  if (streamJob.id !== polledJob.id) return polledJob;
  if (isTerminalJobStatus(streamJob.status) && !isTerminalJobStatus(polledJob.status)) {
    return polledJob;
  }
  const streamTs = Date.parse(streamJob.updated_at || streamJob.created_at || '');
  const polledTs = Date.parse(polledJob.updated_at || polledJob.created_at || '');
  if (!Number.isNaN(polledTs) && !Number.isNaN(streamTs) && polledTs > streamTs) {
    return polledJob;
  }
  return streamJob;
}

export function useJobProgress(jobId: string | null | undefined) {
  const qc = useQueryClient();
  const [streamJob, setStreamJob] = useState<ProcessingJobDTO | null>(null);
  const invalidatedTerminalRef = useRef<string | null>(null);
  const query = useQuery({
    queryKey: COURSE_KEYS.job(jobId ?? ''),
    queryFn: () => api.get<ProcessingJobDTO>(`/jobs/${jobId}`),
    enabled: Boolean(jobId),
    refetchInterval: (q) => {
      if (isTerminalJobStatus(q.state.data?.status)) return false;
      return 2500;
    },
  });

  const polledStatus = query.data?.status;
  const shouldStream = Boolean(jobId) && !isTerminalJobStatus(polledStatus);

  useEffect(() => {
    if (!jobId) {
      setStreamJob(null);
      return;
    }
    if (!shouldStream) {
      return;
    }
    const token = getAccessToken();
    const controller = new AbortController();

    fetch(`${API_BASE_URL}/jobs/${jobId}/stream`, {
      headers: token ? { Authorization: `Bearer ${token}` } : undefined,
      credentials: 'include',
      signal: controller.signal,
    })
      .then(async (res) => {
        if (!res.ok || !res.body) return;
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const events = buffer.split('\n\n');
          buffer = events.pop() ?? '';
          for (const block of events) {
            const lines = block.split('\n');
            const eventLine = lines.find((l) => l.startsWith('event:'));
            const eventName = eventLine ? eventLine.slice(6).trim() : 'message';
            if (eventName === 'warning' || eventName === 'timeout' || eventName === 'error') {
              continue;
            }
            const dataLine = lines.find((l) => l.startsWith('data:'));
            if (!dataLine) continue;
            try {
              const parsed = JSON.parse(dataLine.slice(5).trim()) as ProcessingJobDTO;
              if (parsed.id) setStreamJob(parsed);
            } catch {
              // Ignore malformed SSE keepalives.
            }
          }
        }
      })
      .catch(() => {
        // Fallback polling via TanStack Query remains active.
      });

    return () => controller.abort();
  }, [jobId, shouldStream]);

  const activeJob = pickNewerJob(streamJob, query.data);
  const activeJobId = activeJob?.id;
  const activeJobStatus = activeJob?.status;
  const activeJobCourseId = activeJob?.course_id;

  useEffect(() => {
    if (!activeJobId || !activeJobStatus) return;
    if (activeJobStatus === 'completed' || activeJobStatus === 'failed') {
      const key = `${activeJobId}:${activeJobStatus}`;
      if (activeJobCourseId && invalidatedTerminalRef.current !== key) {
        invalidatedTerminalRef.current = key;
        qc.invalidateQueries({ queryKey: COURSE_KEYS.detail(activeJobCourseId) });
      }
    } else {
      invalidatedTerminalRef.current = null;
    }
  }, [activeJobId, activeJobStatus, activeJobCourseId, qc]);

  return activeJob;
}

export function useRetryJob() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (jobId: string) =>
      api.post<ProcessingJobDTO>(`/jobs/${jobId}/retry`, undefined, { query: { run_worker: true } }),
    onSuccess: (job) => {
      qc.setQueryData(COURSE_KEYS.job(job.id), job);
    },
  });
}

export function useTopicMutations(courseId: string) {
  const qc = useQueryClient();
  const invalidate = () => qc.invalidateQueries({ queryKey: COURSE_KEYS.detail(courseId) });

  const createTopic = useMutation({
    mutationFn: (payload: { title: string; summary?: string; start_seconds: number; end_seconds: number }) =>
      api.post<TopicDTO>(`/courses/${courseId}/topics`, payload),
    onSuccess: invalidate,
  });

  const updateTopic = useMutation({
    mutationFn: ({
      topicId,
      ...payload
    }: {
      topicId: string;
      title?: string;
      summary?: string | null;
      start_seconds?: number;
      end_seconds?: number;
      is_completed?: boolean;
    }) => api.patch<TopicDTO>(`/courses/${courseId}/topics/${topicId}`, payload),
    onSuccess: invalidate,
  });

  const deleteTopic = useMutation({
    mutationFn: (topicId: string) => api.delete<{ message: string }>(`/courses/${courseId}/topics/${topicId}`),
    onSuccess: invalidate,
  });

  const createSubtopic = useMutation({
    mutationFn: ({
      topicId,
      ...payload
    }: {
      topicId: string;
      title: string;
      summary?: string;
      start_seconds: number;
      end_seconds: number;
    }) => api.post<SubtopicDTO>(`/courses/${courseId}/topics/${topicId}/subtopics`, payload),
    onSuccess: invalidate,
  });

  const updateSubtopic = useMutation({
    mutationFn: ({
      topicId,
      subtopicId,
      ...payload
    }: {
      topicId: string;
      subtopicId: string;
      title?: string;
      start_seconds?: number;
      end_seconds?: number;
    }) => api.patch<SubtopicDTO>(`/courses/${courseId}/topics/${topicId}/subtopics/${subtopicId}`, payload),
    onSuccess: invalidate,
  });

  const deleteSubtopic = useMutation({
    mutationFn: ({ topicId, subtopicId }: { topicId: string; subtopicId: string }) =>
      api.delete<{ message: string }>(`/courses/${courseId}/topics/${topicId}/subtopics/${subtopicId}`),
    onSuccess: invalidate,
  });

  return { createTopic, updateTopic, deleteTopic, createSubtopic, updateSubtopic, deleteSubtopic };
}
