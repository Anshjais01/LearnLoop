import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/lib/api';
import type {
  BYOKSetupStatusDTO,
  CredentialDTO,
  CredentialTestResponseDTO,
  CredentialType,
  ModelInfoDTO,
  ProviderCatalogItemDTO,
  UsageResponseDTO,
  UserAIConfigDTO,
  UserNotificationDTO,
} from './byokTypes';

export const BYOK_KEYS = {
  providers: ['byok', 'providers'] as const,
  status: ['byok', 'status'] as const,
  credentials: ['byok', 'credentials'] as const,
  config: ['byok', 'config'] as const,
  usage: ['byok', 'usage'] as const,
  notifications: ['byok', 'notifications'] as const,
  models: (credentialId: string) => ['byok', 'models', credentialId] as const,
};

export function useBYOKProviders() {
  return useQuery({
    queryKey: BYOK_KEYS.providers,
    queryFn: () => api.get<ProviderCatalogItemDTO[]>('/byok/providers'),
    staleTime: 5 * 60_000,
  });
}

export function useBYOKStatus(enabled = true) {
  return useQuery({
    queryKey: BYOK_KEYS.status,
    queryFn: () => api.get<BYOKSetupStatusDTO>('/byok/status'),
    enabled,
    staleTime: 0,
    refetchOnMount: 'always',
  });
}

export function useBYOKCredentials() {
  return useQuery({
    queryKey: BYOK_KEYS.credentials,
    queryFn: () => api.get<CredentialDTO[]>('/byok/credentials'),
  });
}

export function useBYOKConfig() {
  return useQuery({
    queryKey: BYOK_KEYS.config,
    queryFn: () => api.get<UserAIConfigDTO>('/byok/config'),
  });
}

export function useBYOKUsage(limit = 30) {
  return useQuery({
    queryKey: [...BYOK_KEYS.usage, limit] as const,
    queryFn: () => api.get<UsageResponseDTO>('/byok/usage', { query: { limit } }),
    staleTime: 30_000,
  });
}

export function useBYOKModels(credentialId: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: BYOK_KEYS.models(credentialId ?? 'none'),
    queryFn: () => api.get<ModelInfoDTO[]>(`/byok/credentials/${credentialId}/models`),
    enabled: Boolean(credentialId) && enabled,
    staleTime: 5 * 60_000,
    retry: false,
  });
}

export function useBYOKNotifications(enabled = true, limit = 50) {
  return useQuery({
    queryKey: [...BYOK_KEYS.notifications, limit] as const,
    queryFn: () =>
      api.get<UserNotificationDTO[]>('/byok/notifications', { query: { limit } }),
    enabled,
    staleTime: 60_000,
  });
}

export function useBYOKMutations() {
  const qc = useQueryClient();

  const invalidateAll = () => {
    qc.invalidateQueries({ queryKey: BYOK_KEYS.credentials });
    qc.invalidateQueries({ queryKey: BYOK_KEYS.config });
    qc.invalidateQueries({ queryKey: BYOK_KEYS.status });
    qc.invalidateQueries({ queryKey: BYOK_KEYS.usage });
    qc.invalidateQueries({ queryKey: BYOK_KEYS.notifications });
  };

  const upsertCredential = useMutation({
    mutationFn: (payload: {
      provider: string;
      credential_type: CredentialType;
      api_key: string;
      base_url?: string | null;
      display_label?: string | null;
      is_active?: boolean;
    }) => api.post<CredentialDTO>('/byok/credentials', payload),
    onSuccess: invalidateAll,
  });

  const updateCredential = useMutation({
    mutationFn: (payload: {
      id: string;
      api_key?: string;
      base_url?: string | null;
      display_label?: string | null;
      is_active?: boolean;
    }) => {
      const { id, ...body } = payload;
      return api.patch<CredentialDTO>(`/byok/credentials/${id}`, body);
    },
    onSuccess: invalidateAll,
  });

  const deleteCredential = useMutation({
    mutationFn: (id: string) => api.delete<{ message: string }>(`/byok/credentials/${id}`),
    onSuccess: invalidateAll,
  });

  const testCredential = useMutation({
    mutationFn: (id: string) =>
      api.post<CredentialTestResponseDTO>(`/byok/credentials/${id}/test`),
    onSuccess: (res) => {
      invalidateAll();
      if (res.available_models.length > 0) {
        qc.setQueryData(BYOK_KEYS.models(res.credential.id), res.available_models);
      }
    },
  });

  const updateConfig = useMutation({
    mutationFn: (payload: {
      primary_provider_id?: string | null;
      backup_provider_id?: string | null;
      primary_model?: string | null;
      backup_model?: string | null;
      fallback_enabled?: boolean;
    }) => api.patch<UserAIConfigDTO>('/byok/config', payload),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: BYOK_KEYS.config });
      qc.invalidateQueries({ queryKey: BYOK_KEYS.status });
    },
  });

  const markRotated = useMutation({
    mutationFn: (id: string) =>
      api.post<CredentialDTO>(`/byok/credentials/${id}/mark-rotated`),
    onSuccess: invalidateAll,
  });

  const dismissReminder = useMutation({
    mutationFn: (id: string) =>
      api.post<CredentialDTO>(`/byok/credentials/${id}/dismiss-reminder`),
    onSuccess: invalidateAll,
  });

  const dismissNotification = useMutation({
    mutationFn: (id: string) =>
      api.post<UserNotificationDTO>(`/byok/notifications/${id}/dismiss`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: BYOK_KEYS.notifications });
      qc.invalidateQueries({ queryKey: BYOK_KEYS.credentials });
      qc.invalidateQueries({ queryKey: BYOK_KEYS.status });
    },
  });

  return {
    upsertCredential,
    updateCredential,
    deleteCredential,
    testCredential,
    updateConfig,
    markRotated,
    dismissReminder,
    dismissNotification,
  };
}
