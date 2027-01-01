import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, API_BASE_URL, getAccessToken } from '@/lib/api';
import type { AssistantCitationDTO, AssistantConversationDTO, LessonDTO, NoteDTO } from './apiTypes';
import type {
  AnalyticsResponseDTO,
  CourseProgressDTO,
  HeartbeatResponseDTO,
  LessonDetailDTO,
  PublicQuizDTO,
  QuizSubmitResultDTO,
  StreakSummaryResponseDTO,
} from './learningTypes';

export const LEARN_KEYS = {
  lesson: (id: string) => ['lessons', id] as const,
  quiz: (lessonId: string) => ['lessons', lessonId, 'quiz'] as const,
  notes: (courseId: string, lessonId?: string) => ['notes', courseId, lessonId ?? 'all'] as const,
  courseProgress: (courseId: string) => ['progress', 'courses', courseId] as const,
  streaks: (days: number) => ['streaks', days] as const,
  analytics: (days: number) => ['analytics', days] as const,
  assistant: (lessonId: string) => ['assistant', lessonId] as const,
};

export function useLessonDetail(lessonId: string | undefined) {
  return useQuery({
    queryKey: LEARN_KEYS.lesson(lessonId ?? ''),
    queryFn: () => api.get<LessonDetailDTO>(`/lessons/${lessonId}`),
    enabled: Boolean(lessonId),
  });
}

export function useCompleteLesson(courseId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (lessonId: string) => api.post<LessonDTO>(`/lessons/${lessonId}/complete`),
    onSuccess: (_data, lessonId) => {
      qc.invalidateQueries({ queryKey: LEARN_KEYS.lesson(lessonId) });
      qc.invalidateQueries({ queryKey: ['courses', courseId] });
      qc.invalidateQueries({ queryKey: ['courses', courseId, 'schedule'] });
      qc.invalidateQueries({ queryKey: ['streaks'] });
      qc.invalidateQueries({ queryKey: ['analytics'] });
    },
  });
}

export function useCourseNotes(courseId: string, lessonId?: string) {
  return useQuery({
    queryKey: LEARN_KEYS.notes(courseId, lessonId),
    queryFn: () =>
      api.get<NoteDTO[]>('/notes', { query: { course_id: courseId, lesson_id: lessonId } }),
    enabled: Boolean(courseId),
  });
}

export function useNoteMutations(courseId: string, lessonId?: string) {
  const qc = useQueryClient();
  const invalidate = () => {
    qc.invalidateQueries({ queryKey: LEARN_KEYS.notes(courseId, lessonId) });
    if (lessonId) qc.invalidateQueries({ queryKey: LEARN_KEYS.lesson(lessonId) });
  };

  const createNote = useMutation({
    mutationFn: (payload: {
      video_id?: string;
      topic_id?: string;
      lesson_id?: string;
      title: string;
      content_markdown: string;
      timestamp_seconds?: number | null;
      key_terms?: string[];
    }) => api.post<NoteDTO>('/notes', { course_id: courseId, ...payload }),
    onSuccess: invalidate,
  });

  const updateNote = useMutation({
    mutationFn: ({
      noteId,
      ...payload
    }: {
      noteId: string;
      title?: string;
      content_markdown?: string;
      timestamp_seconds?: number | null;
      is_pinned?: boolean;
    }) => api.patch<NoteDTO>(`/notes/${noteId}`, payload),
    onSuccess: invalidate,
  });

  const deleteNote = useMutation({
    mutationFn: (noteId: string) => api.delete<{ message: string }>(`/notes/${noteId}`),
    onSuccess: invalidate,
  });

  const exportMarkdown = useMutation({
    mutationFn: () => api.get<string>('/notes/export', { query: { course_id: courseId } }),
  });

  return { createNote, updateNote, deleteNote, exportMarkdown };
}

export function useLessonQuiz(lessonId: string | undefined) {
  return useQuery({
    queryKey: LEARN_KEYS.quiz(lessonId ?? ''),
    queryFn: () => api.get<PublicQuizDTO>(`/lessons/${lessonId}/quiz`),
    enabled: Boolean(lessonId),
    retry: false,
  });
}

export function useSubmitQuiz(lessonId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ quizId, answers }: { quizId: string; answers: Record<string, string> }) =>
      api.post<QuizSubmitResultDTO>(`/quizzes/${quizId}/submit`, { answers }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: LEARN_KEYS.quiz(lessonId) });
      qc.invalidateQueries({ queryKey: LEARN_KEYS.lesson(lessonId) });
      qc.invalidateQueries({ queryKey: ['analytics'] });
    },
  });
}

export function useCourseProgress(courseId: string | undefined) {
  return useQuery({
    queryKey: LEARN_KEYS.courseProgress(courseId ?? ''),
    queryFn: () => api.get<CourseProgressDTO>(`/progress/courses/${courseId}`),
    enabled: Boolean(courseId),
  });
}

export function useSendHeartbeat(courseId?: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: {
      video_id: string;
      lesson_id?: string | null;
      session_id: string;
      sequence_num: number;
      start_seconds: number;
      end_seconds: number;
      playback_rate: number;
      wall_clock_seconds: number;
      event_timezone: string;
    }) => api.post<HeartbeatResponseDTO>('/progress/heartbeat', payload),
    onSuccess: (res) => {
      if (courseId) {
        qc.invalidateQueries({ queryKey: LEARN_KEYS.courseProgress(courseId) });
      }
      if (res.goal_met_today) {
        qc.invalidateQueries({ queryKey: ['streaks'] });
      }
    },
  });
}

export function useStreaks(heatmapDays = 90) {
  return useQuery({
    queryKey: LEARN_KEYS.streaks(heatmapDays),
    queryFn: () =>
      api.get<StreakSummaryResponseDTO>('/streaks/summary', {
        query: { heatmap_days: heatmapDays },
      }),
    staleTime: 2 * 60_000,
  });
}

export function useAnalytics(days = 30) {
  return useQuery({
    queryKey: LEARN_KEYS.analytics(days),
    queryFn: () => api.get<AnalyticsResponseDTO>('/analytics', { query: { days } }),
    staleTime: 2 * 60_000,
  });
}

export function useAssistantConversation(lessonId: string | undefined) {
  return useQuery({
    queryKey: LEARN_KEYS.assistant(lessonId ?? ''),
    queryFn: () => api.get<AssistantConversationDTO>(`/lessons/${lessonId}/assistant`),
    enabled: Boolean(lessonId),
    retry: false,
  });
}

export async function streamAssistantMessage(
  lessonId: string,
  content: string,
  callbacks: {
    onDelta: (text: string) => void;
    onDone: (fullText: string, citations: AssistantCitationDTO[]) => void;
    onError: (message: string, status?: number) => void;
  },
  signal?: AbortSignal,
): Promise<void> {
  const token = getAccessToken();
  const res = await fetch(`${API_BASE_URL}/lessons/${lessonId}/assistant/messages`, {
    method: 'POST',
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ content }),
    signal,
  });

  if (!res.ok) {
    let msg = 'Unable to reach study assistant.';
    try {
      const errBody = (await res.json()) as { message?: string; error?: { message?: string } };
      msg = errBody.error?.message ?? errBody.message ?? msg;
    } catch {
      // Keep default error message.
    }
    callbacks.onError(msg, res.status);
    return;
  }
  if (!res.body) {
    callbacks.onError('Empty response stream from assistant.');
    return;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let fullText = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split('\n\n');
    buffer = blocks.pop() ?? '';
    for (const block of blocks) {
      const lines = block.split('\n');
      const eventName = lines.find((l) => l.startsWith('event:'))?.slice(6).trim() ?? 'message';
      const dataRaw = lines.find((l) => l.startsWith('data:'))?.slice(5).trim();
      if (!dataRaw) continue;
      try {
        const parsed = JSON.parse(dataRaw) as {
          text?: string;
          citations?: AssistantCitationDTO[];
          message?: string;
        };
        if (eventName === 'delta' && parsed.text) {
          fullText += parsed.text;
          callbacks.onDelta(parsed.text);
        } else if (eventName === 'done') {
          callbacks.onDone(parsed.text ?? fullText, parsed.citations ?? []);
        } else if (eventName === 'error') {
          callbacks.onError(parsed.message ?? 'Assistant error.');
        }
      } catch {
        // Ignore malformed SSE chunks.
      }
    }
  }
}
