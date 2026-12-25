import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  BYOKSetupStatusDTO,
  CredentialDTO,
  ProviderCatalogItemDTO,
  UsageResponseDTO,
  UserAIConfigDTO,
  UserNotificationDTO,
} from '@/hooks/byokTypes';

const mockUpsert = vi.fn();
const mockTest = vi.fn();
const mockDelete = vi.fn();
const mockUpdateConfig = vi.fn();
const mockMarkRotated = vi.fn();
const mockDismissReminder = vi.fn();
const mockDismissNotification = vi.fn();

const CATALOG: ProviderCatalogItemDTO[] = [
  {
    slug: 'youtube',
    display_name: 'YouTube Data API v3',
    credential_type: 'youtube',
    description: 'Fetches metadata.',
    default_base_url: 'https://www.googleapis.com/youtube/v3',
    requires_base_url: false,
    supports_base_url_override: false,
    supports_model_discovery: false,
    supports_video_analysis: false,
    supports_structured_output: false,
    recommended_role: 'required',
    suggested_models: [],
    docs_url: null,
    key_placeholder: 'AIza...',
  },
  {
    slug: 'gemini',
    display_name: 'Google Gemini',
    credential_type: 'llm',
    description: 'Primary video-capable provider.',
    default_base_url: null,
    requires_base_url: false,
    supports_base_url_override: false,
    supports_model_discovery: true,
    supports_video_analysis: true,
    supports_structured_output: true,
    recommended_role: 'primary',
    suggested_models: ['gemini-2.5-flash'],
    docs_url: null,
    key_placeholder: 'AIza...',
  },
  {
    slug: 'groq',
    display_name: 'Groq',
    credential_type: 'llm',
    description: 'Fast backup provider.',
    default_base_url: 'https://api.groq.com/openai/v1',
    requires_base_url: false,
    supports_base_url_override: false,
    supports_model_discovery: true,
    supports_video_analysis: false,
    supports_structured_output: true,
    recommended_role: 'backup',
    suggested_models: ['llama-3.3-70b-versatile'],
    docs_url: null,
    key_placeholder: 'gsk_...',
  },
];

const CREDS: CredentialDTO[] = [
  {
    id: 'cred-yt',
    provider: 'youtube',
    credential_type: 'youtube',
    display_label: null,
    key_hint: 'AIza••••1234',
    base_url_host: null,
    is_active: true,
    validation_status: 'valid',
    last_validated_at: '2026-12-24T00:00:00Z',
    last_validation_error: null,
    last_used_at: '2026-12-23T00:00:00Z',
    last_rotated_at: '2026-09-20T00:00:00Z',
    last_rotation_reminder_at: '2026-12-20T00:00:00Z',
    rotation_reminder_dismissed_at: null,
    age_days: 95,
    rotation_due: true,
    next_rotation_due_at: '2026-12-19T00:00:00Z',
    created_at: '2026-09-20T00:00:00Z',
    updated_at: '2026-12-24T00:00:00Z',
  },
];

const NOTIFICATIONS: UserNotificationDTO[] = [
  {
    id: 'notif-1',
    credential_id: 'cred-yt',
    kind: 'api_key_rotation_reminder',
    provider: 'gemini',
    title: 'Rotate your Google Gemini API key',
    message:
      'Security reminder: Your Google Gemini API key was connected 95 days ago. We recommend rotating it to maintain account security. Visit API Provider Settings to update your key.',
    action_url: '/settings/api-providers',
    is_read: false,
    dismissed_at: null,
    created_at: '2026-12-20T00:00:00Z',
  },
];

const CONFIG: UserAIConfigDTO = {
  primary_provider_id: null,
  backup_provider_id: null,
  primary_provider: 'gemini',
  backup_provider: 'groq',
  primary_model: 'gemini-2.5-flash',
  backup_model: 'llama-3.3-70b-versatile',
  fallback_enabled: true,
};

const STATUS_INCOMPLETE: BYOKSetupStatusDTO = {
  setup_complete: false,
  encryption_configured: true,
  platform_api_keys_enabled: false,
  youtube_configured: true,
  youtube_validated: true,
  youtube_status: 'valid',
  primary_configured: false,
  primary_validated: false,
  primary_provider: null,
  primary_model: null,
  backup_configured: false,
  backup_validated: false,
  backup_provider: null,
  backup_model: null,
  fallback_enabled: true,
  missing_steps: ['Configure your primary AI provider key', 'Configure your backup AI provider key'],
};

const USAGE: UsageResponseDTO = {
  summary: [
    {
      provider: 'gemini',
      model: 'gemini-2.5-flash',
      request_count: 4,
      input_tokens: 1200,
      output_tokens: 450,
      fallback_count: 1,
    },
  ],
  recent: [],
};

vi.mock('@/hooks', async () => {
  const actual = await vi.importActual<typeof import('@/hooks')>('@/hooks');
  return {
    ...actual,
    useCurrentUser: () => ({
      data: {
        id: 'u-1',
        email: 'user@example.com',
        display_name: 'Ada',
        is_active: true,
        is_verified: true,
        last_login_at: null,
        preferences: { daily_goal_minutes: 45, preferred_study_days: [0, 1], theme: 'dark', timezone: 'UTC' },
      },
      isLoading: false,
    }),
    useLogout: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useBYOKProviders: () => ({ data: CATALOG, isLoading: false }),
    useBYOKCredentials: () => ({ data: CREDS, isLoading: false }),
    useBYOKConfig: () => ({ data: CONFIG, isLoading: false }),
    useBYOKStatus: () => ({ data: STATUS_INCOMPLETE, isLoading: false }),
    useBYOKUsage: () => ({ data: USAGE, isFetching: false, refetch: vi.fn() }),
    useBYOKModels: () => ({ data: [], isFetching: false, refetch: vi.fn() }),
    useBYOKNotifications: () => ({ data: NOTIFICATIONS, isLoading: false }),
    useBYOKMutations: () => ({
      upsertCredential: { mutateAsync: mockUpsert, isPending: false },
      updateCredential: { mutateAsync: vi.fn(), isPending: false },
      deleteCredential: { mutateAsync: mockDelete, isPending: false },
      testCredential: { mutateAsync: mockTest, isPending: false },
      updateConfig: { mutateAsync: mockUpdateConfig, isPending: false },
      markRotated: { mutateAsync: mockMarkRotated, isPending: false },
      dismissReminder: { mutateAsync: mockDismissReminder, isPending: false },
      dismissNotification: { mutateAsync: mockDismissNotification, isPending: false, variables: undefined },
    }),
  };
});

vi.mock('@/stores/uiStore', () => ({
  useUiStore: (selector: (s: { pushToast: () => void; theme: 'dark'; setTheme: () => void; toasts: []; dismissToast: () => void }) => unknown) =>
    selector({ pushToast: vi.fn(), theme: 'dark', setTheme: vi.fn(), toasts: [], dismissToast: vi.fn() }),
}));

import { ApiProvidersPage } from '@/pages/ApiProvidersPage';
import { BYOKOnboardingBanner } from '@/features/byok/BYOKOnboardingBanner';
import { RotationReminderBanner } from '@/features/byok/RotationReminderBanner';

describe('BYOK API Providers UI', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders YouTube, Primary AI, Backup AI sections, masked hint, and usage summary', async () => {
    mockUpdateConfig.mockResolvedValueOnce({ ...CONFIG, fallback_enabled: false });
    render(
      <MemoryRouter initialEntries={['/settings/api-providers']}>
        <Routes>
          <Route path="/settings/api-providers" element={<ApiProvidersPage />} />
          <Route path="/settings" element={<div>Settings</div>} />
        </Routes>
      </MemoryRouter>,
    );

    expect(screen.getByRole('heading', { name: 'API Providers' })).toBeInTheDocument();
    expect(screen.getByText('A. YouTube Data API v3')).toBeInTheDocument();
    expect(screen.getByText('B. Primary AI Provider')).toBeInTheDocument();
    expect(screen.getByText('C. Backup AI Provider')).toBeInTheDocument();
    expect(screen.getByText('Saved key: AIza••••1234')).toBeInTheDocument();
    expect(screen.getAllByText('gemini-2.5-flash').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('1,200')).toBeInTheDocument();

    const fallbackCheckbox = screen.getByRole('checkbox');
    fireEvent.click(fallbackCheckbox);
    expect(mockUpdateConfig).toHaveBeenCalledWith({ fallback_enabled: false });
  });

  it('renders BYOK onboarding banner linking to Settings -> API Providers', () => {
    render(
      <MemoryRouter>
        <BYOKOnboardingBanner status={STATUS_INCOMPLETE} />
      </MemoryRouter>,
    );
    expect(screen.getByText('Connect your API keys to generate courses')).toBeInTheDocument();
    expect(screen.getByText('Configure your primary AI provider key')).toBeInTheDocument();
    expect(
      screen.getByText(/YouTube Data API v3 key and backup AI key are optional/i),
    ).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /configure api keys/i })).toHaveAttribute(
      'href',
      '/settings/api-providers',
    );
  });

  it('offers Add backup key or Skip for now when only backup AI is missing', () => {
    const onSkipBackup = vi.fn();
    const readyNoBackup = {
      ...STATUS_INCOMPLETE,
      setup_complete: true,
      youtube_configured: true,
      youtube_validated: true,
      primary_configured: true,
      primary_validated: true,
      backup_configured: false,
      backup_validated: false,
      missing_steps: [],
    };
    render(
      <MemoryRouter>
        <BYOKOnboardingBanner status={readyNoBackup} onSkipBackup={onSkipBackup} />
      </MemoryRouter>,
    );
    expect(screen.getByText('Add a backup AI key (optional)')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /add backup key/i })).toHaveAttribute(
      'href',
      '/settings/api-providers',
    );
    fireEvent.click(screen.getByRole('button', { name: /skip for now/i }));
    expect(onSkipBackup).toHaveBeenCalledTimes(1);
  });

  it('does not block setup or list YouTube as missing when primary AI is validated without YouTube or backup keys', () => {
    const readyPrimaryOnly: BYOKSetupStatusDTO = {
      ...STATUS_INCOMPLETE,
      setup_complete: true,
      primary_configured: true,
      primary_validated: true,
      primary_provider: 'gemini',
      primary_model: 'gemini-2.5-flash',
      youtube_configured: false,
      youtube_validated: false,
      youtube_status: null,
      backup_configured: false,
      backup_validated: false,
      backup_provider: null,
      backup_model: null,
      missing_steps: [],
    };
    const { container } = render(
      <MemoryRouter>
        <BYOKOnboardingBanner status={readyPrimaryOnly} />
      </MemoryRouter>,
    );
    expect(container).toBeEmptyDOMElement();
    expect(screen.queryByText(/Connect your API keys to generate courses/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Add your YouTube Data API v3 key/i)).not.toBeInTheDocument();
  });

  it('displays lifecycle metadata dates, 90-day reminder, mark rotated, and dismiss actions', () => {
    mockMarkRotated.mockResolvedValueOnce({ ...CREDS[0], rotation_due: false, age_days: 0 });
    mockDismissReminder.mockResolvedValueOnce({ ...CREDS[0], rotation_due: false });

    render(
      <MemoryRouter initialEntries={['/settings/api-providers']}>
        <Routes>
          <Route path="/settings/api-providers" element={<ApiProvidersPage />} />
          <Route path="/settings" element={<div>Settings</div>} />
        </Routes>
      </MemoryRouter>,
    );

    expect(screen.getByText('Connected', { selector: 'dt' })).toBeInTheDocument();
    expect(screen.getByText('Last validated', { selector: 'dt' })).toBeInTheDocument();
    expect(screen.getByText('Last used', { selector: 'dt' })).toBeInTheDocument();
    expect(screen.getByText('Last rotated', { selector: 'dt' })).toBeInTheDocument();
    expect(screen.getByText(/95 days old\. Consider rotating it\./i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /mark as rotated/i }));
    expect(mockMarkRotated).toHaveBeenCalledWith('cred-yt');

    fireEvent.click(screen.getByRole('button', { name: /^dismiss$/i }));
    expect(mockDismissReminder).toHaveBeenCalledWith('cred-yt');
  });

  it('renders RotationReminderBanner with link and dismiss action', () => {
    const onDismiss = vi.fn();
    render(
      <MemoryRouter>
        <RotationReminderBanner notifications={NOTIFICATIONS} onDismiss={onDismiss} />
      </MemoryRouter>,
    );

    expect(screen.getByText('Gemini API key rotation reminder')).toBeInTheDocument();
    expect(screen.getByText(/connected 95 days ago/i)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /api providers/i })).toHaveAttribute(
      'href',
      '/settings/api-providers',
    );

    fireEvent.click(screen.getByRole('button', { name: /dismiss/i }));
    expect(onDismiss).toHaveBeenCalledWith('notif-1');
  });

  it('hides RotationReminderBanner when all reminders are dismissed', () => {
    const dismissed = [{ ...NOTIFICATIONS[0]!, dismissed_at: '2026-12-24T00:00:00Z' }];
    const { container } = render(
      <MemoryRouter>
        <RotationReminderBanner notifications={dismissed} />
      </MemoryRouter>,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
