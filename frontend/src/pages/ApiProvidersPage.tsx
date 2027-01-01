import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowLeft,
  CheckCircle2,
  Circle,
  KeyRound,
  RefreshCw,
  ShieldCheck,
  Trash2,
} from 'lucide-react';
import { AppShell } from '@/components/layout';
import { Button, Card, Chip, Skeleton } from '@/components/ui';
import { BYOKKeySection } from '@/features/byok/ProviderConfigCard';
import {
  extractApiErrorMessage,
  useBYOKConfig,
  useBYOKCredentials,
  useBYOKModels,
  useBYOKMutations,
  useBYOKProviders,
  useBYOKStatus,
  useBYOKUsage,
} from '@/hooks';
import { useUiStore } from '@/stores/uiStore';

export function ApiProvidersPage() {
  const pushToast = useUiStore((s) => s.pushToast);

  const { data: catalog, isLoading: catalogLoading } = useBYOKProviders();
  const { data: credentials, isLoading: credsLoading } = useBYOKCredentials();
  const { data: config, isLoading: configLoading } = useBYOKConfig();
  const { data: status } = useBYOKStatus();
  const { data: usage, refetch: refetchUsage, isFetching: usageFetching } = useBYOKUsage(25);
  const {
    upsertCredential,
    deleteCredential,
    testCredential,
    updateConfig,
    markRotated,
    dismissReminder,
  } = useBYOKMutations();

  const [primaryProvider, setPrimaryProvider] = useState('gemini');
  const [backupProvider, setBackupProvider] = useState('groq');
  const [primaryModel, setPrimaryModel] = useState('');
  const [backupModel, setBackupModel] = useState('');
  const [testFeedback, setTestFeedback] = useState<
    Record<string, { ok: boolean; message: string } | null>
  >({});

  const youtubeProviders = useMemo(
    () => (catalog ?? []).filter((p) => p.credential_type === 'youtube'),
    [catalog],
  );
  const llmProviders = useMemo(
    () => (catalog ?? []).filter((p) => p.credential_type === 'llm'),
    [catalog],
  );

  useEffect(() => {
    if (config?.primary_provider) {
      setPrimaryProvider(config.primary_provider);
    }
    if (config?.backup_provider) {
      setBackupProvider(config.backup_provider);
    }
    if (config?.primary_model) {
      setPrimaryModel(config.primary_model);
    }
    if (config?.backup_model) {
      setBackupModel(config.backup_model);
    }
  }, [
    config?.primary_provider,
    config?.backup_provider,
    config?.primary_model,
    config?.backup_model,
  ]);

  const ytCredential = useMemo(
    () => (credentials ?? []).find((c) => c.credential_type === 'youtube') ?? null,
    [credentials],
  );
  const primaryCredential = useMemo(
    () =>
      (credentials ?? []).find(
        (c) => c.credential_type === 'llm' && c.provider === primaryProvider,
      ) ?? null,
    [credentials, primaryProvider],
  );
  const backupCredential = useMemo(
    () =>
      (credentials ?? []).find(
        (c) => c.credential_type === 'llm' && c.provider === backupProvider,
      ) ?? null,
    [credentials, backupProvider],
  );

  const primaryModelsQuery = useBYOKModels(primaryCredential?.id, Boolean(primaryCredential));
  const backupModelsQuery = useBYOKModels(backupCredential?.id, Boolean(backupCredential));

  const isLoading = catalogLoading || credsLoading || configLoading;

  const handleSaveYouTube = async (payload: {
    provider: string;
    apiKey: string;
    baseUrl: string;
  }) => {
    try {
      const saved = await upsertCredential.mutateAsync({
        provider: payload.provider,
        credential_type: 'youtube',
        api_key: payload.apiKey,
      });
      setTestFeedback((prev) => ({ ...prev, youtube: null }));
      pushToast({ title: 'YouTube API key saved (encrypted)', tone: 'success' });
      const tested = await testCredential.mutateAsync(saved.id);
      setTestFeedback((prev) => ({
        ...prev,
        youtube: { ok: tested.ok, message: tested.message },
      }));
    } catch (err) {
      pushToast({
        title: 'Could not save YouTube key',
        description: extractApiErrorMessage(err),
        tone: 'danger',
      });
    }
  };

  const handleSaveLLM = async (
    role: 'primary' | 'backup',
    payload: { provider: string; apiKey: string; baseUrl: string; model?: string },
  ) => {
    try {
      const saved = await upsertCredential.mutateAsync({
        provider: payload.provider,
        credential_type: 'llm',
        api_key: payload.apiKey,
        base_url: payload.baseUrl || null,
      });
      const chosenModel = payload.model?.trim() || null;
      await updateConfig.mutateAsync(
        role === 'primary'
          ? { primary_provider_id: saved.id, primary_model: chosenModel }
          : { backup_provider_id: saved.id, backup_model: chosenModel },
      );
      setTestFeedback((prev) => ({ ...prev, [role]: null }));
      pushToast({
        title: `${role === 'primary' ? 'Primary' : 'Backup'} provider saved (encrypted)`,
        tone: 'success',
      });
      const tested = await testCredential.mutateAsync(saved.id);
      setTestFeedback((prev) => ({
        ...prev,
        [role]: { ok: tested.ok, message: tested.message },
      }));
    } catch (err) {
      pushToast({
        title: `Could not save ${role} provider`,
        description: extractApiErrorMessage(err),
        tone: 'danger',
      });
    }
  };

  const handleSaveModelOnly = async (role: 'primary' | 'backup', model: string) => {
    const cred = role === 'primary' ? primaryCredential : backupCredential;
    if (!cred) return;
    try {
      await updateConfig.mutateAsync(
        role === 'primary'
          ? { primary_provider_id: cred.id, primary_model: model }
          : { backup_provider_id: cred.id, backup_model: model },
      );
      pushToast({
        title: `${role === 'primary' ? 'Primary' : 'Backup'} model updated`,
        tone: 'success',
      });
    } catch (err) {
      pushToast({
        title: 'Could not update model',
        description: extractApiErrorMessage(err),
        tone: 'danger',
      });
    }
  };

  const handleTest = async (slot: 'youtube' | 'primary' | 'backup', credentialId: string) => {
    try {
      const res = await testCredential.mutateAsync(credentialId);
      setTestFeedback((prev) => ({
        ...prev,
        [slot]: { ok: res.ok, message: res.message },
      }));
      pushToast({
        title: res.ok ? 'Connection verified' : 'Validation failed',
        description: res.message,
        tone: res.ok ? 'success' : 'danger',
      });
    } catch (err) {
      const msg = extractApiErrorMessage(err);
      setTestFeedback((prev) => ({ ...prev, [slot]: { ok: false, message: msg } }));
      pushToast({ title: 'Test failed', description: msg, tone: 'danger' });
    }
  };

  const handleDelete = async (credentialId: string) => {
    try {
      await deleteCredential.mutateAsync(credentialId);
      pushToast({ title: 'Credential disconnected', tone: 'info' });
    } catch (err) {
      pushToast({
        title: 'Disconnect failed',
        description: extractApiErrorMessage(err),
        tone: 'danger',
      });
    }
  };

  const handleMarkRotated = async (credentialId: string) => {
    try {
      await markRotated.mutateAsync(credentialId);
      pushToast({ title: 'Key marked as rotated', tone: 'success' });
    } catch (err) {
      pushToast({
        title: 'Could not mark key as rotated',
        description: extractApiErrorMessage(err),
        tone: 'danger',
      });
    }
  };

  const handleDismissReminder = async (credentialId: string) => {
    try {
      await dismissReminder.mutateAsync(credentialId);
      pushToast({ title: 'Rotation reminder dismissed', tone: 'info' });
    } catch (err) {
      pushToast({
        title: 'Could not dismiss reminder',
        description: extractApiErrorMessage(err),
        tone: 'danger',
      });
    }
  };

  const handleToggleFallback = async () => {
    try {
      const next = !(config?.fallback_enabled ?? true);
      await updateConfig.mutateAsync({ fallback_enabled: next });
      pushToast({
        title: next ? 'Automatic backup fallback enabled' : 'Backup fallback disabled',
        tone: 'success',
      });
    } catch (err) {
      pushToast({
        title: 'Could not update fallback setting',
        description: extractApiErrorMessage(err),
        tone: 'danger',
      });
    }
  };

  const fallbackEnabled = config?.fallback_enabled ?? true;
  const checklist = [
    { label: 'YouTube Data API v3 · Optional', done: Boolean(status?.youtube_validated) },
    {
      label: `Primary AI (${status?.primary_provider ?? primaryProvider})`,
      done: Boolean(status?.primary_validated),
    },
    {
      label: `Backup AI (${status?.backup_provider ?? backupProvider}) · Optional`,
      done: Boolean(status?.backup_validated),
    },
  ];

  return (
    <AppShell>
      <div className="mx-auto w-full max-w-[min(100%,54rem)] space-y-5 lg:space-y-6 min-w-0">
        <header className="space-y-3 border-b border-border pb-4 min-w-0">
          <Link
            to="/settings"
            className="inline-flex items-center gap-1.5 font-mono text-[11px] uppercase tracking-[0.06em] text-ink-muted hover:text-ink"
          >
            <ArrowLeft className="h-3.5 w-3.5" strokeWidth={1.75} />
            Back to Settings
          </Link>
          <div className="flex flex-wrap items-end justify-between gap-3 min-w-0">
            <div className="space-y-1 min-w-0">
              <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-ink-muted">
                BYOK · Strict User-Owned Keys
              </p>
              <h1 className="font-serif text-[clamp(1.625rem,1.25rem+1.2vw,2rem)] font-medium leading-tight text-ink">
                API Providers
              </h1>
            </div>
            <Chip tone={status?.setup_complete ? 'done' : 'accent'} mono>
              <KeyRound className="h-3.5 w-3.5" strokeWidth={1.75} />
              {status?.setup_complete ? 'BYOK Ready' : 'Setup required'}
            </Chip>
          </div>
          <p className="text-[14px] text-ink-muted leading-relaxed max-w-[65ch]">
            Every key is encrypted at rest with AES-256-GCM and bound to your account. Kramet AI
            never shares keys between users or uses developer-owned API keys for course processing.
          </p>
        </header>

        {status && !status.encryption_configured && (
          <Card className="border-danger/50 bg-[var(--danger-wash)] p-4 text-[13px] text-danger">
            Server encryption master key (<code className="font-mono">BYOK_ENCRYPTION_KEY</code>) is
            not configured. Ask your administrator to set it before saving API keys.
          </Card>
        )}

        <Card variant="subtle" className="p-4 min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <span className="font-mono text-[11px] uppercase tracking-[0.08em] text-ink-muted">
              Onboarding checklist
            </span>
            <div className="flex flex-wrap items-center gap-3">
              {checklist.map((item) => (
                <span
                  key={item.label}
                  className="inline-flex items-center gap-1.5 text-[13px] text-ink"
                >
                  {item.done ? (
                    <CheckCircle2 className="h-4 w-4 text-done shrink-0" strokeWidth={1.75} />
                  ) : (
                    <Circle className="h-4 w-4 text-ink-muted shrink-0" strokeWidth={1.5} />
                  )}
                  <span className="capitalize">{item.label}</span>
                </span>
              ))}
            </div>
          </div>
        </Card>

        {isLoading ? (
          <div className="space-y-4">
            <Skeleton className="h-52 w-full" />
            <Skeleton className="h-64 w-full" />
            <Skeleton className="h-64 w-full" />
          </div>
        ) : (
          <div className="space-y-5">
            <BYOKKeySection
              title="A. YouTube Data API v3"
              subtitle="Optional: enriches video and playlist metadata (exact durations, descriptions, chapters). Public videos and playlists work without it using transcript-first extraction."
              badge="Optional"
              providers={youtubeProviders}
              selectedProvider="youtube"
              credential={ytCredential}
              onSave={handleSaveYouTube}
              onTest={(id) => handleTest('youtube', id)}
              onDelete={handleDelete}
              onMarkRotated={handleMarkRotated}
              onDismissReminder={handleDismissReminder}
              isSaving={upsertCredential.isPending}
              isTesting={testCredential.isPending}
              isDeleting={deleteCredential.isPending}
              isMarkingRotated={markRotated.isPending && markRotated.variables === ytCredential?.id}
              isDismissingReminder={
                dismissReminder.isPending && dismissReminder.variables === ytCredential?.id
              }
              testFeedback={testFeedback.youtube ?? null}
            />

            <BYOKKeySection
              title="B. Primary AI Provider"
              subtitle="Used first for topic extraction, lesson notes, quizzes, and study chat. Google Gemini is recommended because it also supports direct YouTube video analysis."
              badge="Default: Gemini"
              providers={llmProviders}
              selectedProvider={primaryProvider}
              onProviderChange={setPrimaryProvider}
              credential={primaryCredential}
              showModelSelector
              selectedModel={
                config?.primary_provider === primaryProvider ? primaryModel : ''
              }
              discoveredModels={primaryModelsQuery.data ?? []}
              isLoadingModels={primaryModelsQuery.isFetching}
              onRefreshModels={() => primaryModelsQuery.refetch()}
              onModelChange={setPrimaryModel}
              onSave={(p) => handleSaveLLM('primary', p)}
              onSaveModelOnly={(m) => handleSaveModelOnly('primary', m)}
              onTest={(id) => handleTest('primary', id)}
              onDelete={handleDelete}
              onMarkRotated={handleMarkRotated}
              onDismissReminder={handleDismissReminder}
              isSaving={upsertCredential.isPending || updateConfig.isPending}
              isTesting={testCredential.isPending}
              isDeleting={deleteCredential.isPending}
              isMarkingRotated={
                markRotated.isPending && markRotated.variables === primaryCredential?.id
              }
              isDismissingReminder={
                dismissReminder.isPending && dismissReminder.variables === primaryCredential?.id
              }
              testFeedback={testFeedback.primary ?? null}
            />

            <BYOKKeySection
              title="C. Backup AI Provider"
              subtitle="Optional. Automatically takes over from the exact saved checkpoint when your primary provider hits quota limits (RPM, TPM, daily), overload, timeouts, or auth errors with fallback enabled."
              badge="Optional · Default: Groq"
              providers={llmProviders}
              selectedProvider={backupProvider}
              onProviderChange={setBackupProvider}
              credential={backupCredential}
              showModelSelector
              selectedModel={
                config?.backup_provider === backupProvider ? backupModel : ''
              }
              discoveredModels={backupModelsQuery.data ?? []}
              isLoadingModels={backupModelsQuery.isFetching}
              onRefreshModels={() => backupModelsQuery.refetch()}
              onModelChange={setBackupModel}
              onSave={(p) => handleSaveLLM('backup', p)}
              onSaveModelOnly={(m) => handleSaveModelOnly('backup', m)}
              onTest={(id) => handleTest('backup', id)}
              onDelete={handleDelete}
              onMarkRotated={handleMarkRotated}
              onDismissReminder={handleDismissReminder}
              isSaving={upsertCredential.isPending || updateConfig.isPending}
              isTesting={testCredential.isPending}
              isDeleting={deleteCredential.isPending}
              isMarkingRotated={
                markRotated.isPending && markRotated.variables === backupCredential?.id
              }
              isDismissingReminder={
                dismissReminder.isPending && dismissReminder.variables === backupCredential?.id
              }
              testFeedback={testFeedback.backup ?? null}
              footerSlot={
                <label className="flex cursor-pointer items-center justify-between gap-3 rounded-sm border border-border bg-bg px-3 py-2.5 text-[13px]">
                  <span className="min-w-0">
                    <span className="font-medium text-ink block">Enable automatic fallback</span>
                    <span className="text-[12px] text-ink-muted block">
                      Switch to backup provider on quota limits, overload, timeouts, or auth errors and resume from the last checkpoint.
                    </span>
                  </span>
                  <input
                    type="checkbox"
                    checked={fallbackEnabled}
                    onChange={handleToggleFallback}
                    className="h-4 w-4 accent-[var(--accent)] shrink-0"
                  />
                </label>
              }
            />

            {(credentials?.length ?? 0) > 0 && (
              <Card className="p-4 sm:p-5 space-y-3 min-w-0">
                <h2 className="font-serif text-[20px] font-medium text-ink">
                  Connected credentials
                </h2>
                <div className="divide-y divide-border border-t border-border">
                  {(credentials ?? []).map((cred) => (
                    <div
                      key={cred.id}
                      className="flex flex-wrap items-center justify-between gap-3 py-2.5 text-[13px] min-w-0"
                    >
                      <div className="min-w-0 flex items-center gap-2 flex-wrap">
                        <ShieldCheck className="h-4 w-4 text-ink-muted shrink-0" strokeWidth={1.5} />
                        <span className="font-medium capitalize text-ink">{cred.provider}</span>
                        <span className="font-mono text-[12px] text-ink-muted">{cred.key_hint}</span>
                        <Chip
                          tone={cred.validation_status === 'valid' ? 'done' : 'neutral'}
                          mono
                        >
                          {cred.validation_status}
                        </Chip>
                      </div>
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        onClick={() => handleDelete(cred.id)}
                        className="text-danger hover:text-danger"
                        leftIcon={<Trash2 className="h-3.5 w-3.5" strokeWidth={1.5} />}
                      >
                        Disconnect
                      </Button>
                    </div>
                  ))}
                </div>
              </Card>
            )}

            <Card className="p-4 sm:p-5 space-y-3 min-w-0">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="font-serif text-[20px] font-medium text-ink">API usage summary</h2>
                  <p className="text-[12px] text-ink-muted">
                    Aggregated token counts per provider and model (no prompts or keys are stored).
                  </p>
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  loading={usageFetching}
                  leftIcon={<RefreshCw className="h-3.5 w-3.5" strokeWidth={1.5} />}
                  onClick={() => refetchUsage()}
                >
                  Refresh
                </Button>
              </div>
              {!usage || usage.summary.length === 0 ? (
                <p className="text-[13px] text-ink-muted">
                  No provider usage recorded yet. Usage appears after generating courses or using
                  the study assistant.
                </p>
              ) : (
                <div className="w-full max-w-full overflow-x-auto">
                  <table className="w-full text-left text-[13px] border-collapse">
                    <thead>
                      <tr className="border-b border-border font-mono text-[11px] uppercase tracking-[0.06em] text-ink-muted">
                        <th className="py-2 pr-4">Provider</th>
                        <th className="py-2 pr-4">Model</th>
                        <th className="py-2 pr-4 text-right">Requests</th>
                        <th className="py-2 pr-4 text-right">Input tok</th>
                        <th className="py-2 pr-4 text-right">Output tok</th>
                        <th className="py-2 text-right">Fallbacks</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border font-mono text-[12px] tabular-nums">
                      {usage.summary.map((row) => (
                        <tr key={`${row.provider}:${row.model}`}>
                          <td className="py-2 pr-4 capitalize text-ink">{row.provider}</td>
                          <td className="py-2 pr-4 text-ink-muted">{row.model}</td>
                          <td className="py-2 pr-4 text-right text-ink">{row.request_count}</td>
                          <td className="py-2 pr-4 text-right text-ink-muted">
                            {row.input_tokens.toLocaleString()}
                          </td>
                          <td className="py-2 pr-4 text-right text-ink-muted">
                            {row.output_tokens.toLocaleString()}
                          </td>
                          <td className="py-2 text-right text-accent-text">{row.fallback_count}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          </div>
        )}
      </div>
    </AppShell>
  );
}

export default ApiProvidersPage;
