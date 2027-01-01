import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/lib/api';
import type { StudyScheduleDTO } from './apiTypes';

export const SCHEDULE_KEYS = {
  course: (courseId: string) => ['courses', courseId, 'schedule'] as const,
};

export function useCourseSchedule(courseId: string | undefined) {
  return useQuery({
    queryKey: SCHEDULE_KEYS.course(courseId ?? ''),
    queryFn: () => api.get<StudyScheduleDTO>(`/courses/${courseId}/schedule`),
    enabled: Boolean(courseId),
    staleTime: 2 * 60_000,
    retry: false,
  });
}

export function useScheduleMutations(courseId: string) {
  const qc = useQueryClient();
  const onSuccess = (data: StudyScheduleDTO) => {
    qc.setQueryData(SCHEDULE_KEYS.course(courseId), data);
    qc.invalidateQueries({ queryKey: ['courses', courseId] });
  };

  const generate = useMutation({
    mutationFn: (payload: {
      target_daily_minutes: number;
      tolerance_pct?: number;
      study_weekdays?: number[];
      start_date?: string | null;
      recompute_uncompleted_only?: boolean;
    }) => api.post<StudyScheduleDTO>(`/courses/${courseId}/schedule/generate`, payload),
    onSuccess,
  });

  const moveTopic = useMutation({
    mutationFn: (payload: { topic_id: string; target_day_number: number }) =>
      api.post<StudyScheduleDTO>(`/courses/${courseId}/schedule/move`, payload),
    onSuccess,
  });

  const reset = useMutation({
    mutationFn: () => api.post<StudyScheduleDTO>(`/courses/${courseId}/schedule/reset`),
    onSuccess,
  });

  const updateTarget = useMutation({
    mutationFn: (payload: { target_daily_minutes: number; study_weekdays?: number[] }) =>
      api.patch<StudyScheduleDTO>(`/courses/${courseId}/schedule/target`, payload),
    onSuccess,
  });

  return { generate, moveTopic, reset, updateTarget };
}
