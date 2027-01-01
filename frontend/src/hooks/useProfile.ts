import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, setAccessToken } from '@/lib/api';
import { useUiStore } from '@/stores/uiStore';
import type { ThemeMode } from '@/types';
import { AUTH_KEYS } from './useAuth';
import type { HealthConfigDTO, UserDTO, UserPreferencesDTO } from './apiTypes';

export const PROFILE_KEYS = {
  profile: ['profile'] as const,
  preferences: ['profile', 'preferences'] as const,
  healthConfig: ['health', 'config'] as const,
};

export function useHealthConfig() {
  return useQuery({
    queryKey: PROFILE_KEYS.healthConfig,
    queryFn: async () => {
      const res = await fetch('/api/health/config', { headers: { Accept: 'application/json' } });
      if (!res.ok) throw new Error('Health check unavailable');
      return (await res.json()) as HealthConfigDTO;
    },
    staleTime: 60_000,
    retry: false,
  });
}

export function useProfile() {
  return useQuery({
    queryKey: PROFILE_KEYS.profile,
    queryFn: () => api.get<UserDTO>('/profile'),
    staleTime: 5 * 60_000,
  });
}

export function useUpdateProfile() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: { display_name: string }) => api.patch<UserDTO>('/profile', payload),
    onSuccess: (user) => {
      qc.setQueryData(AUTH_KEYS.me, user);
      qc.setQueryData(PROFILE_KEYS.profile, user);
    },
  });
}

export function useUpdatePreferences() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: {
      timezone?: string;
      daily_goal_minutes?: number;
      weekly_goal_days?: number;
      schedule_tolerance_pct?: number;
      preferred_study_days?: number[];
      theme?: ThemeMode;
      playback_rate_default?: number;
      auto_generate_notes?: boolean;
      auto_generate_quizzes?: boolean;
      reminder_enabled?: boolean;
      reminder_time_local?: string | null;
    }) => api.patch<UserPreferencesDTO>('/profile/preferences', payload),
    onSuccess: (prefs) => {
      qc.setQueryData(PROFILE_KEYS.preferences, prefs);
      qc.invalidateQueries({ queryKey: AUTH_KEYS.me });
      qc.invalidateQueries({ queryKey: PROFILE_KEYS.profile });
      qc.invalidateQueries({ queryKey: ['streaks'] });
      if (prefs.theme && prefs.theme !== useUiStore.getState().theme) {
        useUiStore.getState().setTheme(prefs.theme);
      }
    },
  });
}

export function useExportUserData() {
  return useMutation({
    mutationFn: () => api.get<Record<string, unknown>>('/profile/export'),
  });
}

export function useDeleteAccount() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.delete<{ message: string }>('/profile'),
    onSuccess: () => {
      setAccessToken(null);
      qc.clear();
    },
  });
}
