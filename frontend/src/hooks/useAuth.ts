import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  api,
  ApiError,
  API_BASE_URL,
  getAccessToken,
  setAccessToken,
  setUnauthorizedHandler,
} from '@/lib/api';
import { useUiStore } from '@/stores/uiStore';
import { useEffect } from 'react';
import type { AuthTokenResponseDTO, UserDTO, UserPreferencesDTO } from './apiTypes';

export const AUTH_KEYS = {
  me: ['auth', 'me'] as const,
};

function readCookie(name: string): string | null {
  if (typeof document === 'undefined') return null;
  for (const part of document.cookie.split(';')) {
    const trimmed = part.trim();
    if (trimmed.startsWith(`${name}=`)) {
      return decodeURIComponent(trimmed.slice(name.length + 1));
    }
  }
  return null;
}

async function bootstrapSession(): Promise<UserDTO | null> {
  if (getAccessToken()) {
    try {
      const user = await api.get<UserDTO>('/profile', { skipAuthRefresh: true });
      if (user.preferences?.theme && user.preferences.theme !== useUiStore.getState().theme) {
        useUiStore.getState().setTheme(user.preferences.theme);
      }
      return user;
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        setAccessToken(null);
      } else {
        throw err;
      }
    }
  }
  const csrf = readCookie('ll_csrf') ?? readCookie('csrf_token');
  if (!csrf) {
    return null;
  }
  const res = await fetch(`${API_BASE_URL}/auth/refresh`, {
    method: 'POST',
    credentials: 'include',
    headers: {
      Accept: 'application/json',
      'X-CSRF-Token': csrf,
    },
  });
  if (!res.ok) {
    if (res.status === 401 || res.status === 403) {
      const secureFlag =
        typeof window !== 'undefined' && window.location.protocol === 'https:' ? '; Secure' : '';
      document.cookie = `ll_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/; SameSite=Lax${secureFlag}`;
      return null;
    }
    throw new ApiError(res.status, `HTTP_${res.status}`, res.statusText || 'Refresh failed.');
  }
  const data = (await res.json()) as AuthTokenResponseDTO;
  setAccessToken(data.access_token);
  if (data.user.preferences?.theme && data.user.preferences.theme !== useUiStore.getState().theme) {
    useUiStore.getState().setTheme(data.user.preferences.theme);
  }
  return data.user;
}

export function useCurrentUser() {
  const qc = useQueryClient();

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setAccessToken(null);
      qc.clear();
      qc.setQueryData(AUTH_KEYS.me, null);
    });
    return () => setUnauthorizedHandler(null);
  }, [qc]);

  return useQuery({
    queryKey: AUTH_KEYS.me,
    queryFn: bootstrapSession,
    staleTime: 5 * 60_000,
    retry: false,
  });
}

export function useLogin() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: { email: string; password: string }) =>
      api.post<AuthTokenResponseDTO>('/auth/login', payload, { skipAuthRefresh: true }),
    onSuccess: (data) => {
      setAccessToken(data.access_token);
      qc.clear();
      qc.setQueryData(AUTH_KEYS.me, data.user);
      if (data.user.preferences?.theme && data.user.preferences.theme !== useUiStore.getState().theme) {
        useUiStore.getState().setTheme(data.user.preferences.theme);
      }
    },
  });
}

export function useSignup() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: {
      email: string;
      password: string;
      display_name: string;
      timezone: string;
    }) => api.post<AuthTokenResponseDTO>('/auth/signup', payload, { skipAuthRefresh: true }),
    onSuccess: (data) => {
      setAccessToken(data.access_token);
      qc.clear();
      qc.setQueryData(AUTH_KEYS.me, data.user);
      const localTheme = useUiStore.getState().theme;
      if (localTheme && localTheme !== data.user.preferences?.theme) {
        void api
          .patch<UserPreferencesDTO>('/profile/preferences', { theme: localTheme })
          .then((prefs) => {
            qc.setQueryData<UserDTO | null>(AUTH_KEYS.me, (prev) =>
              prev ? { ...prev, preferences: prefs } : prev,
            );
          })
          .catch(() => {
            // Non-blocking: local preference remains saved in localStorage.
          });
      }
    },
  });
}

export function useLogout() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<{ message: string }>('/auth/logout', undefined, { skipAuthRefresh: true }),
    onSettled: () => {
      setAccessToken(null);
      qc.setQueryData(AUTH_KEYS.me, null);
      qc.clear();
    },
  });
}

export function useForgotPassword() {
  return useMutation({
    mutationFn: (email: string) =>
      api.post<{ message: string }>('/auth/forgot-password', { email }, { skipAuthRefresh: true }),
  });
}

export function useResetPassword() {
  return useMutation({
    mutationFn: (payload: { token: string; new_password: string }) =>
      api.post<{ message: string }>('/auth/reset-password', payload, { skipAuthRefresh: true }),
  });
}
