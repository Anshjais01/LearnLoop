import type {
  JobProviderEventDTO,
  ProcessingJobDTO,
  TranscriptExtractionInfo,
} from '@/hooks/apiTypes';

export type JobErrorProvider =
  | 'gemini'
  | 'groq'
  | 'openai'
  | 'anthropic'
  | 'youtube'
  | 'network'
  | 'general';

export interface ClassifiedJobError {
  provider: JobErrorProvider;
  providerLabel: string;
  category: string;
  title: string;
  message: string;
  hint: string;
  code: string;
  sanitizedDetail: string | null;
  retryable: boolean;
  needsProviderConfig: boolean;
  fallbackAttempted: boolean;
  transcriptActionable?: boolean;
}

export interface SanitizedProviderEvent {
  fromProvider: string | null;
  fromProviderLabel: string;
  toProvider: string | null;
  toProviderLabel: string;
  reason: string | null;
  reasonLabel: string;
  message: string | null;
  at: string | null;
}

export interface FallbackStatusSummary {
  hasFallback: boolean;
  isActiveFallback: boolean;
  isRecoveredFallback: boolean;
  activeProvider: string | null;
  activeProviderLabel: string;
  modelUsed: string | null;
  fromProvider: string | null;
  fromProviderLabel: string;
  toProvider: string | null;
  toProviderLabel: string;
  lastReason: string | null;
  lastReasonLabel: string;
  events: SanitizedProviderEvent[];
}

const MSG_TRANSCRIPT_INFRA =
  'Automatic transcript extraction is currently unavailable. YouTube may be restricting requests from our server. You can upload an SRT/VTT transcript or paste transcript text to continue.';
const MSG_TRANSCRIPT_NO_CAPTIONS =
  'This video does not have accessible YouTube captions. You can upload an SRT/VTT/TXT transcript or paste transcript text to continue.';
const MSG_TRANSCRIPT_VIDEO_UNAVAILABLE =
  'This YouTube video is unavailable or private. Verify the link or upload an SRT/VTT/TXT transcript or paste transcript text if you have one.';
const MSG_TRANSCRIPT_RESTRICTED =
  'This video cannot be automatically transcribed due to video or regional restrictions. You can upload an SRT/VTT/TXT transcript or paste transcript text to continue.';

const FRIENDLY_MESSAGES = {
  youtube_api_key_missing:
    'YouTube API key is not configured on the server. Set YOUTUBE_API_KEY in backend/.env to fetch video metadata.',
  youtube_video_private: 'This video is private and cannot be imported.',
  youtube_video_deleted: 'This video appears to be deleted or unavailable.',
  youtube_video_region_blocked: 'This video is blocked in the server region.',
  youtube_video_live: 'Live streams cannot be scheduled until the broadcast ends.',
  youtube_video_age_restricted:
    'This video is age-restricted and cannot be accessed through the public API.',
  youtube_playlist_not_found: 'This playlist could not be found or is private.',
  youtube_quota_exceeded:
    'YouTube API quota has been exceeded on the server. Please try again later.',
  youtube_timeout:
    'YouTube metadata request timed out. Please check your network and retry.',
  youtube_api_error:
    'Could not fetch metadata from YouTube right now. Please try again.',
  ip_blocked: MSG_TRANSCRIPT_INFRA,
  bot_check: MSG_TRANSCRIPT_INFRA,
  rate_limited: MSG_TRANSCRIPT_INFRA,
  provider_unavailable: MSG_TRANSCRIPT_INFRA,
  network_error: MSG_TRANSCRIPT_INFRA,
  llm_video_region_unsupported: MSG_TRANSCRIPT_INFRA,
  captions_disabled: MSG_TRANSCRIPT_NO_CAPTIONS,
  captions_unavailable: MSG_TRANSCRIPT_NO_CAPTIONS,
  video_unavailable: MSG_TRANSCRIPT_VIDEO_UNAVAILABLE,
  geo_restricted: MSG_TRANSCRIPT_RESTRICTED,
  region_restricted: MSG_TRANSCRIPT_RESTRICTED,
  unsupported_video: MSG_TRANSCRIPT_RESTRICTED,
  age_restricted: MSG_TRANSCRIPT_RESTRICTED,
  llm_api_key_missing:
    'No API key is configured for the active LLM provider. Set GEMINI_API_KEY in backend/.env and retry.',
  llm_video_provider_required:
    'Automatic YouTube video analysis requires LLM_PROVIDER=gemini with a valid GEMINI_API_KEY. Switch to Google Gemini in Settings → API Providers, or upload/paste a transcript to continue.',
  llm_video_fallback_disabled:
    'Gemini direct-video fallback is disabled. Upload an SRT/VTT/TXT transcript or paste transcript text to continue.',
  llm_video_unsupported:
    'Gemini could not analyze this video URL directly, and no transcript/audio fallback succeeded. Upload an SRT/VTT/plain-text transcript to build this course.',
  llm_video_offset_exceeded:
    'This video exceeds Gemini’s 16:39:59 (59,999s) YouTube URL offset limit, and no transcript fallback was available. Upload an SRT/VTT/plain-text transcript or choose a shorter video.',
  unofficial_transcripts_disabled:
    'Automatic YouTube transcript fetching is disabled by default (ENABLE_UNOFFICIAL_TRANSCRIPTS=false). Upload an SRT/VTT/plain-text transcript instead.',
  llm_video_inaccessible:
    'Gemini could not access this video. It may be private, age-restricted, or region-locked.',
  llm_auth_failed:
    'Gemini rejected the configured API key or permissions. Verify GEMINI_API_KEY in backend/.env.',
  llm_model_not_found:
    'The configured Gemini model was not found or is unavailable for your API key.',
  llm_connection_error:
    'Could not reach the Gemini API. Check server network connectivity and retry.',
  llm_high_demand:
    'Gemini is temporarily experiencing high demand (HTTP 503). Your progress is saved — wait a moment and click Retry, or configure a backup AI provider in Settings → API Providers for automatic failover.',
  llm_rate_limited:
    'Rate limit reached for the AI provider (HTTP 429). Wait a minute and click Retry.',
  llm_daily_quota_exceeded:
    'Gemini daily quota has been exhausted. Your progress is saved — configure a backup AI provider (such as Groq) in Settings → API Providers and click Retry to resume from the exact checkpoint.',
  llm_token_quota_exceeded:
    'Gemini token-per-minute quota was reached. Your progress is saved — wait a moment or configure a backup AI provider (such as Groq) in Settings → API Providers, then click Retry to resume.',
  llm_quota_exceeded:
    'AI provider quota or billing limit was reached. Your progress is saved — configure a backup AI provider (such as Groq) in Settings → API Providers and click Retry to resume.',
  llm_timeout: 'The AI analysis request timed out. Click Retry to resume from the last checkpoint.',
  max_retries_exceeded:
    'This job exceeded maximum automatic retry attempts. Click Retry to start again.',
  pipeline_error:
    'Course analysis encountered an unexpected error. Click Retry to resume from checkpoint.',
  persist_error:
    'Analysis finished, but saving the generated course failed. Click Retry to recover.',
  byok_setup_incomplete:
    'Complete your BYOK setup in Settings → API Providers (primary AI key) before generating YouTube courses.',
  byok_youtube_required:
    'Add and validate your YouTube Data API v3 key in Settings → API Providers before importing videos.',
  byok_llm_required:
    'Add and validate your primary AI provider key in Settings → API Providers before generating courses.',
  byok_encryption_key_missing:
    'The server is missing BYOK_ENCRYPTION_KEY. Configure the encryption master key before saving or using credentials.',
  byok_encryption_key_invalid:
    'BYOK_ENCRYPTION_KEY is invalid on the server. Provide a valid 32-byte base64 or 64-character hex key.',
  byok_decryption_failed:
    'Your stored API credential could not be decrypted. Please re-save your key in Settings → API Providers.',
} satisfies Record<string, string>;

export const FRIENDLY_ERROR_BY_CODE: Record<string, string> = FRIENDLY_MESSAGES;

const MAX_ERROR_DETAIL_LENGTH = 500;

export function resolveFriendlyError(
  code: string | null | undefined,
  fallback: string | null | undefined,
  defaultMessage = 'Something went wrong. Please try again.',
): string {
  if (code && FRIENDLY_ERROR_BY_CODE[code]) {
    return FRIENDLY_ERROR_BY_CODE[code];
  }
  return fallback || defaultMessage;
}

export function sanitizeErrorDetail(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;

  let cleaned = trimmed
    .replace(/\bAIza[0-9A-Za-z\-_]{10,}\b/g, '[REDACTED_KEY]')
    .replace(/\bgsk_[0-9A-Za-z\-_]{10,}\b/g, '[REDACTED_KEY]')
    .replace(/\bsk-(?:ant-|proj-)?[0-9A-Za-z\-_]{10,}\b/g, '[REDACTED_KEY]')
    .replace(/\bBearer\s+[A-Za-z0-9\-._~+/]+=*/gi, 'Bearer [REDACTED]')
    .replace(
      /([?&]|\b)(api[_-]?key|x-goog-api-key|key|token|secret|password)(\s*[=:]\s*)([^\s&'",;)}\]]+)/gi,
      '$1$2$3[REDACTED]',
    )
    .replace(/[ \t]{2,}/g, ' ')
    .replace(/\n{3,}/g, '\n\n')
    .trim();

  if (!cleaned) return null;
  if (cleaned.length > MAX_ERROR_DETAIL_LENGTH) {
    cleaned = `${cleaned.slice(0, MAX_ERROR_DETAIL_LENGTH - 3).trimEnd()}...`;
  }
  return cleaned;
}

const PROVIDER_DISPLAY_NAMES: Record<string, string> = {
  gemini: 'Gemini',
  groq: 'Groq',
  openai: 'OpenAI',
  anthropic: 'Anthropic',
  claude: 'Anthropic',
  openai_compatible: 'OpenAI-Compatible',
  openrouter: 'OpenRouter',
  youtube: 'YouTube',
  network: 'Network',
  general: 'System',
};

const FALLBACK_REASON_LABELS: Record<string, string> = {
  llm_high_demand: 'temporary high demand (HTTP 503)',
  llm_daily_quota_exceeded: 'daily quota exhausted',
  llm_token_quota_exceeded: 'token limit reached',
  llm_rate_limited: 'rate limit reached (HTTP 429)',
  llm_quota_exceeded: 'quota or billing limit reached',
  llm_timeout: 'request timed out',
  llm_connection_error: 'connection error',
  llm_auth_failed: 'authentication error',
  llm_video_unsupported: 'direct video unsupported',
  llm_video_offset_exceeded: 'video duration limit exceeded',
};

export function formatProviderName(slug: string | null | undefined): string {
  const normalized = (slug ?? '').trim().toLowerCase();
  if (!normalized) return 'AI provider';
  if (PROVIDER_DISPLAY_NAMES[normalized]) return PROVIDER_DISPLAY_NAMES[normalized];
  return normalized
    .split(/[_\s-]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}

function normalizeJobProvider(slug: string | null | undefined): JobErrorProvider {
  const normalized = (slug ?? '').trim().toLowerCase();
  if (normalized === 'gemini') return 'gemini';
  if (normalized === 'groq') return 'groq';
  if (normalized === 'openai' || normalized === 'openai_compatible') return 'openai';
  if (normalized === 'anthropic' || normalized === 'claude') return 'anthropic';
  if (normalized === 'youtube') return 'youtube';
  if (normalized === 'network') return 'network';
  return 'general';
}

export function formatFallbackReason(reason: string | null | undefined): string {
  const normalized = (reason ?? '').trim().toLowerCase();
  if (!normalized) return 'provider unavailable';
  if (FALLBACK_REASON_LABELS[normalized]) return FALLBACK_REASON_LABELS[normalized];
  return sanitizeErrorDetail(reason)?.replace(/_/g, ' ') ?? 'provider unavailable';
}

export function extractProviderEvents(
  checkpoint: Record<string, unknown> | null | undefined,
): SanitizedProviderEvent[] {
  const raw = checkpoint?.provider_events;
  if (!Array.isArray(raw)) return [];
  const events: SanitizedProviderEvent[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const entry = item as JobProviderEventDTO;
    const fromProvider =
      typeof entry.from_provider === 'string' && entry.from_provider.trim()
        ? entry.from_provider.trim()
        : null;
    const toProvider =
      typeof entry.to_provider === 'string' && entry.to_provider.trim()
        ? entry.to_provider.trim()
        : null;
    const reason =
      typeof entry.reason === 'string' && entry.reason.trim() ? entry.reason.trim() : null;
    const message =
      typeof entry.message === 'string' ? sanitizeErrorDetail(entry.message) : null;
    const at = typeof entry.at === 'string' && entry.at.trim() ? entry.at.trim() : null;
    if (!fromProvider && !toProvider && !reason && !message) continue;
    events.push({
      fromProvider,
      fromProviderLabel: formatProviderName(fromProvider),
      toProvider,
      toProviderLabel: formatProviderName(toProvider),
      reason,
      reasonLabel: formatFallbackReason(reason),
      message,
      at,
    });
  }
  return events;
}

export function getFallbackStatusSummary(
  job: Pick<ProcessingJobDTO, 'status' | 'checkpoint'>,
): FallbackStatusSummary {
  const cp = job.checkpoint ?? null;
  const events = extractProviderEvents(cp);
  const latestEvent = events.length > 0 ? events[events.length - 1] : null;
  const usedFallbackFlag = cp?.used_fallback === true;
  const hasFallback = usedFallbackFlag || events.length > 0;

  const activeProvider =
    (typeof cp?.active_provider === 'string' && cp.active_provider.trim()) ||
    (typeof cp?.provider_used === 'string' && cp.provider_used.trim()) ||
    latestEvent?.toProvider ||
    null;
  const modelUsed =
    typeof cp?.model_used === 'string' && cp.model_used.trim() ? cp.model_used.trim() : null;
  const fromProvider = latestEvent?.fromProvider ?? null;
  const toProvider = latestEvent?.toProvider ?? activeProvider;
  const lastReason =
    latestEvent?.reason ??
    (typeof cp?.last_failure_reason === 'string' && cp.last_failure_reason.trim()
      ? cp.last_failure_reason.trim()
      : null);

  const failed = job.status === 'failed';
  const done = job.status === 'completed';

  return {
    hasFallback,
    isActiveFallback: hasFallback && !failed && !done,
    isRecoveredFallback: hasFallback && done,
    activeProvider,
    activeProviderLabel: formatProviderName(activeProvider),
    modelUsed,
    fromProvider,
    fromProviderLabel: formatProviderName(fromProvider),
    toProvider,
    toProviderLabel: formatProviderName(toProvider),
    lastReason,
    lastReasonLabel: formatFallbackReason(lastReason),
    events,
  };
}

interface ClassificationRule {
  provider: JobErrorProvider;
  category: string;
  title: string;
  message: string;
  hint: string;
  retryable: boolean;
  needsProviderConfig?: boolean;
  transcriptActionable?: boolean;
}

const EXACT_CODE_MAP = {
  // Gemini / LLM errors
  llm_rate_limited: {
    provider: 'gemini',
    category: 'Quota & Rate Limit',
    title: 'Gemini quota or rate limit reached',
    message: FRIENDLY_MESSAGES.llm_rate_limited,
    hint: 'Wait 1–2 minutes for quota to reset, or configure a backup provider (Groq) in Settings → API Providers and click Retry to resume.',
    retryable: true,
    needsProviderConfig: true,
  },
  llm_daily_quota_exceeded: {
    provider: 'gemini',
    category: 'Daily Quota Exhausted',
    title: 'Gemini daily quota exhausted',
    message: FRIENDLY_MESSAGES.llm_daily_quota_exceeded,
    hint: 'Completed topics and lessons are saved in PostgreSQL. Add a Groq backup key in Settings → API Providers and click Retry to resume from the exact incomplete lesson.',
    retryable: true,
    needsProviderConfig: true,
  },
  llm_token_quota_exceeded: {
    provider: 'gemini',
    category: 'Token Quota Reached',
    title: 'Gemini token limit reached',
    message: FRIENDLY_MESSAGES.llm_token_quota_exceeded,
    hint: 'Completed topics and lessons are saved. Wait a minute or add a Groq backup key in Settings → API Providers, then click Retry to resume.',
    retryable: true,
    needsProviderConfig: true,
  },
  llm_quota_exceeded: {
    provider: 'gemini',
    category: 'Quota & Billing',
    title: 'AI provider quota exhausted',
    message: FRIENDLY_MESSAGES.llm_quota_exceeded,
    hint: 'Completed progress is saved. Check your provider billing/quota or add a Groq backup key in Settings → API Providers, then click Retry to resume.',
    retryable: true,
    needsProviderConfig: true,
  },
  llm_high_demand: {
    provider: 'gemini',
    category: 'High Demand (503)',
    title: 'Gemini is temporarily overloaded (503)',
    message: FRIENDLY_MESSAGES.llm_high_demand,
    hint: 'Automatic failover did not switch providers. Wait a moment and click Retry to resume from your checkpoint, or enable a backup provider (such as Groq) in Settings → API Providers.',
    retryable: true,
    needsProviderConfig: true,
  },
  llm_auth_failed: {
    provider: 'gemini',
    category: 'Authentication',
    title: 'Invalid Gemini API key',
    message: FRIENDLY_MESSAGES.llm_auth_failed,
    hint: 'Check that GEMINI_API_KEY in backend/.env is valid, active, and has Generative Language API access enabled.',
    retryable: false,
  },
  llm_api_key_missing: {
    provider: 'gemini',
    category: 'Configuration',
    title: 'Gemini API key missing',
    message: FRIENDLY_MESSAGES.llm_api_key_missing,
    hint: 'Add GEMINI_API_KEY to backend/.env, restart the backend and worker, then click Retry.',
    retryable: false,
  },
  llm_video_provider_required: {
    provider: 'gemini',
    category: 'Configuration',
    title: 'Gemini provider required',
    message: FRIENDLY_MESSAGES.llm_video_provider_required,
    hint: 'Switch to Google Gemini in Settings → API Providers (or configure LLM_PROVIDER=gemini), or upload an SRT/VTT/TXT transcript or paste transcript text below to continue.',
    retryable: false,
    needsProviderConfig: true,
    transcriptActionable: true,
  },
  llm_video_fallback_disabled: {
    provider: 'gemini',
    category: 'Configuration',
    title: 'Direct video fallback disabled',
    message: FRIENDLY_MESSAGES.llm_video_fallback_disabled,
    hint: 'Upload an SRT/VTT/TXT transcript or paste transcript text below to continue, or enable ENABLE_GEMINI_VIDEO_FALLBACK on the server.',
    retryable: false,
    transcriptActionable: true,
  },
  llm_timeout: {
    provider: 'gemini',
    category: 'Timeout',
    title: 'Gemini analysis timed out',
    message: FRIENDLY_MESSAGES.llm_timeout,
    hint: 'Large or dense videos can occasionally time out. Click Retry to resume from the last saved checkpoint.',
    retryable: true,
  },
  llm_model_not_found: {
    provider: 'gemini',
    category: 'Model',
    title: 'Gemini model not found',
    message: FRIENDLY_MESSAGES.llm_model_not_found,
    hint: 'Verify GEMINI_MODEL in backend/.env matches a model available to your API key, then retry.',
    retryable: false,
  },
  llm_connection_error: {
    provider: 'gemini',
    category: 'Connection',
    title: 'Could not reach Gemini API',
    message: FRIENDLY_MESSAGES.llm_connection_error,
    hint: 'Confirm your server has outbound internet access to Google APIs (no firewall/proxy block) and click Retry.',
    retryable: true,
  },

  // YouTube errors (metadata, access, quota, transcripts)
  youtube_api_key_missing: {
    provider: 'youtube',
    category: 'Configuration',
    title: 'YouTube API key missing',
    message: FRIENDLY_MESSAGES.youtube_api_key_missing,
    hint: 'Add YOUTUBE_API_KEY to backend/.env, restart the backend and worker, then retry.',
    retryable: false,
  },
  youtube_video_private: {
    provider: 'youtube',
    category: 'Video Access',
    title: 'YouTube video is private',
    message: FRIENDLY_MESSAGES.youtube_video_private,
    hint: 'Use a public or unlisted video URL that can be accessed without signing in.',
    retryable: false,
  },
  youtube_video_deleted: {
    provider: 'youtube',
    category: 'Video Access',
    title: 'YouTube video unavailable',
    message: FRIENDLY_MESSAGES.youtube_video_deleted,
    hint: 'Verify the video URL still exists on YouTube and is publicly accessible.',
    retryable: false,
  },
  youtube_video_region_blocked: {
    provider: 'youtube',
    category: 'Video Access',
    title: 'YouTube video region-blocked',
    message: FRIENDLY_MESSAGES.youtube_video_region_blocked,
    hint: 'Choose a video without regional restrictions or verify server location.',
    retryable: false,
  },
  youtube_video_live: {
    provider: 'youtube',
    category: 'Video Access',
    title: 'Live stream not supported',
    message: FRIENDLY_MESSAGES.youtube_video_live,
    hint: 'Wait until the live broadcast ends and finishes processing on YouTube, then retry.',
    retryable: false,
  },
  youtube_video_age_restricted: {
    provider: 'youtube',
    category: 'Video Access',
    title: 'YouTube video is age-restricted',
    message: FRIENDLY_MESSAGES.youtube_video_age_restricted,
    hint: 'Age-restricted videos cannot be analyzed through the public API. Try a different video.',
    retryable: false,
  },
  youtube_playlist_not_found: {
    provider: 'youtube',
    category: 'Playlist Access',
    title: 'YouTube playlist not found',
    message: FRIENDLY_MESSAGES.youtube_playlist_not_found,
    hint: 'Make sure the playlist URL is correct and set to Public or Unlisted.',
    retryable: false,
  },
  youtube_quota_exceeded: {
    provider: 'youtube',
    category: 'Quota & Rate Limit',
    title: 'YouTube API quota exceeded',
    message: FRIENDLY_MESSAGES.youtube_quota_exceeded,
    hint: 'YouTube Data API daily quota resets at midnight Pacific Time. Retry once quota is available.',
    retryable: true,
  },
  youtube_timeout: {
    provider: 'youtube',
    category: 'Timeout',
    title: 'YouTube request timed out',
    message: FRIENDLY_MESSAGES.youtube_timeout,
    hint: 'Check network connectivity and click Retry.',
    retryable: true,
  },
  youtube_api_error: {
    provider: 'youtube',
    category: 'API Error',
    title: 'YouTube fetch error',
    message: FRIENDLY_MESSAGES.youtube_api_error,
    hint: 'YouTube may be temporarily unavailable. Wait a moment and click Retry.',
    retryable: true,
  },
  ip_blocked: {
    provider: 'youtube',
    category: 'Extraction Blocked',
    title: 'Automatic transcript extraction unavailable',
    message: FRIENDLY_MESSAGES.ip_blocked,
    hint: 'YouTube may be blocking requests from our server. Retry later, or upload an SRT/VTT/TXT transcript or paste transcript text below to continue.',
    retryable: true,
    transcriptActionable: true,
  },
  bot_check: {
    provider: 'youtube',
    category: 'Extraction Blocked',
    title: 'Automatic transcript extraction unavailable',
    message: FRIENDLY_MESSAGES.bot_check,
    hint: 'YouTube returned a verification check for our server. Retry later, or upload an SRT/VTT/TXT transcript or paste transcript text below to continue.',
    retryable: true,
    transcriptActionable: true,
  },
  rate_limited: {
    provider: 'youtube',
    category: 'Rate Limited',
    title: 'Automatic transcript extraction unavailable',
    message: FRIENDLY_MESSAGES.rate_limited,
    hint: 'YouTube temporarily rate-limited transcript requests. Wait a bit and retry, or upload an SRT/VTT/TXT transcript or paste transcript text below to continue.',
    retryable: true,
    transcriptActionable: true,
  },
  provider_unavailable: {
    provider: 'youtube',
    category: 'Extraction Unavailable',
    title: 'Automatic transcript extraction unavailable',
    message: FRIENDLY_MESSAGES.provider_unavailable,
    hint: 'The transcript extraction service is temporarily unavailable. Retry later, or upload an SRT/VTT/TXT transcript or paste transcript text below to continue.',
    retryable: true,
    transcriptActionable: true,
  },
  network_error: {
    provider: 'youtube',
    category: 'Connection',
    title: 'Automatic transcript extraction unavailable',
    message: FRIENDLY_MESSAGES.network_error,
    hint: 'A network error interrupted automatic transcript extraction. Retry later, or upload an SRT/VTT/TXT transcript or paste transcript text below to continue.',
    retryable: true,
    transcriptActionable: true,
  },
  llm_video_region_unsupported: {
    provider: 'youtube',
    category: 'Extraction Unavailable',
    title: 'Automatic transcript extraction unavailable',
    message: FRIENDLY_MESSAGES.llm_video_region_unsupported,
    hint: 'Automatic processing is currently restricted for this request. Retry later, or upload an SRT/VTT/TXT transcript or paste transcript text below to continue.',
    retryable: true,
    transcriptActionable: true,
  },
  captions_disabled: {
    provider: 'youtube',
    category: 'Transcript',
    title: 'YouTube captions disabled',
    message: FRIENDLY_MESSAGES.captions_disabled,
    hint: 'Upload an SRT/VTT/TXT transcript file or paste transcript text below to continue.',
    retryable: false,
    transcriptActionable: true,
  },
  captions_unavailable: {
    provider: 'youtube',
    category: 'Transcript',
    title: 'YouTube captions unavailable',
    message: FRIENDLY_MESSAGES.captions_unavailable,
    hint: 'Upload an SRT/VTT/TXT transcript file or paste transcript text below to continue.',
    retryable: false,
    transcriptActionable: true,
  },
  video_unavailable: {
    provider: 'youtube',
    category: 'Video Access',
    title: 'YouTube video unavailable',
    message: FRIENDLY_MESSAGES.video_unavailable,
    hint: 'Verify the YouTube link is public and active, or upload an SRT/VTT/TXT transcript or paste transcript text below if you have one.',
    retryable: false,
    transcriptActionable: true,
  },
  geo_restricted: {
    provider: 'youtube',
    category: 'Video Restriction',
    title: 'Video restricted from automatic transcription',
    message: FRIENDLY_MESSAGES.geo_restricted,
    hint: 'Upload an SRT/VTT/TXT transcript file or paste transcript text below to continue.',
    retryable: false,
    transcriptActionable: true,
  },
  region_restricted: {
    provider: 'youtube',
    category: 'Video Restriction',
    title: 'Video restricted from automatic transcription',
    message: FRIENDLY_MESSAGES.region_restricted,
    hint: 'Upload an SRT/VTT/TXT transcript file or paste transcript text below to continue.',
    retryable: false,
    transcriptActionable: true,
  },
  unsupported_video: {
    provider: 'youtube',
    category: 'Video Restriction',
    title: 'Video restricted from automatic transcription',
    message: FRIENDLY_MESSAGES.unsupported_video,
    hint: 'Upload an SRT/VTT/TXT transcript file or paste transcript text below to continue.',
    retryable: false,
    transcriptActionable: true,
  },
  age_restricted: {
    provider: 'youtube',
    category: 'Video Restriction',
    title: 'Video restricted from automatic transcription',
    message: FRIENDLY_MESSAGES.age_restricted,
    hint: 'Upload an SRT/VTT/TXT transcript file or paste transcript text below to continue.',
    retryable: false,
    transcriptActionable: true,
  },
  llm_video_unsupported: {
    provider: 'youtube',
    category: 'Transcript',
    title: 'YouTube transcript unavailable',
    message: FRIENDLY_MESSAGES.llm_video_unsupported,
    hint: 'This video could not be processed directly and has no accessible transcript fallback. Try another video or provide captions.',
    retryable: false,
    transcriptActionable: true,
  },
  llm_video_offset_exceeded: {
    provider: 'youtube',
    category: 'Video Limit',
    title: 'YouTube video exceeds duration limit',
    message: FRIENDLY_MESSAGES.llm_video_offset_exceeded,
    hint: 'Gemini supports direct YouTube URLs up to 16h 39m 59s. Choose a shorter video or split the topic.',
    retryable: false,
    transcriptActionable: true,
  },
  unofficial_transcripts_disabled: {
    provider: 'youtube',
    category: 'Transcript',
    title: 'YouTube transcripts disabled',
    message: FRIENDLY_MESSAGES.unofficial_transcripts_disabled,
    hint: 'Automatic transcript fetching is disabled in server configuration. Enable it or choose a supported video.',
    retryable: false,
    transcriptActionable: true,
  },
  llm_video_inaccessible: {
    provider: 'youtube',
    category: 'Video Access',
    title: 'YouTube video inaccessible',
    message: FRIENDLY_MESSAGES.llm_video_inaccessible,
    hint: 'Confirm the video is public, not age-restricted, and available in your region.',
    retryable: false,
    transcriptActionable: true,
  },

  // BYOK setup & credential errors
  byok_setup_incomplete: {
    provider: 'general',
    category: 'Provider Setup',
    title: 'AI provider setup incomplete',
    message: FRIENDLY_MESSAGES.byok_setup_incomplete,
    hint: 'Open Settings → API Providers to add and validate your primary AI key, then click Retry.',
    retryable: false,
    needsProviderConfig: true,
  },
  byok_youtube_required: {
    provider: 'youtube',
    category: 'Provider Setup',
    title: 'YouTube API key required',
    message: FRIENDLY_MESSAGES.byok_youtube_required,
    hint: 'Open Settings → API Providers to add and validate your YouTube Data API v3 key, then click Retry.',
    retryable: false,
    needsProviderConfig: true,
  },
  byok_llm_required: {
    provider: 'general',
    category: 'Provider Setup',
    title: 'Primary AI key required',
    message: FRIENDLY_MESSAGES.byok_llm_required,
    hint: 'Open Settings → API Providers to add and validate a primary AI provider key, then click Retry.',
    retryable: false,
    needsProviderConfig: true,
  },
  byok_encryption_key_missing: {
    provider: 'general',
    category: 'Server Configuration',
    title: 'Encryption key missing',
    message: FRIENDLY_MESSAGES.byok_encryption_key_missing,
    hint: 'Contact the server administrator to configure BYOK_ENCRYPTION_KEY before retrying.',
    retryable: false,
  },
  byok_encryption_key_invalid: {
    provider: 'general',
    category: 'Server Configuration',
    title: 'Encryption key invalid',
    message: FRIENDLY_MESSAGES.byok_encryption_key_invalid,
    hint: 'Contact the server administrator to fix BYOK_ENCRYPTION_KEY before retrying.',
    retryable: false,
  },
  byok_decryption_failed: {
    provider: 'general',
    category: 'Credential Error',
    title: 'Stored API key could not be read',
    message: FRIENDLY_MESSAGES.byok_decryption_failed,
    hint: 'Re-save your API keys in Settings → API Providers, then click Retry.',
    retryable: false,
    needsProviderConfig: true,
  },

  // General pipeline errors
  max_retries_exceeded: {
    provider: 'general',
    category: 'Retries Exhausted',
    title: 'Maximum retries reached',
    message: FRIENDLY_MESSAGES.max_retries_exceeded,
    hint: 'Wait a moment and click Retry to run the job again from the latest checkpoint.',
    retryable: true,
  },
  persist_error: {
    provider: 'general',
    category: 'Save Error',
    title: 'Failed to save generated course',
    message: FRIENDLY_MESSAGES.persist_error,
    hint: 'Analysis finished successfully. Click Retry to persist the generated course without losing progress.',
    retryable: true,
  },
} satisfies Record<string, ClassificationRule>;

const EXACT_CODE_RULES: Record<string, ClassificationRule> = EXACT_CODE_MAP;

function resolveRuleFromTranscriptExtraction(
  checkpoint: Record<string, unknown> | null | undefined,
): ClassificationRule | null {
  const raw = checkpoint?.transcript_extraction;
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;

  const statuses = new Set<string>();
  const codes = new Set<string>();

  for (const value of Object.values(raw)) {
    if (!value || typeof value !== 'object') continue;
    const entry = value as TranscriptExtractionInfo;
    if (typeof entry.status === 'string' && entry.status.trim()) {
      statuses.add(entry.status.trim().toUpperCase());
    }
    if (typeof entry.code === 'string' && entry.code.trim()) {
      codes.add(entry.code.trim().toLowerCase());
    }
  }

  if (statuses.size === 0 && codes.size === 0) return null;

  // Strict precedence: infrastructure/block errors must never be masked as missing captions.
  if (statuses.has('IP_BLOCKED') || codes.has('ip_blocked')) {
    return EXACT_CODE_MAP.ip_blocked;
  }
  if (statuses.has('BOT_CHECK') || codes.has('bot_check')) {
    return EXACT_CODE_MAP.bot_check;
  }
  if (statuses.has('RATE_LIMITED') || codes.has('rate_limited')) {
    return EXACT_CODE_MAP.rate_limited;
  }
  if (statuses.has('NETWORK_ERROR') || codes.has('network_error') || codes.has('timeout')) {
    return EXACT_CODE_MAP.network_error;
  }
  if (
    statuses.has('PROVIDER_UNAVAILABLE') ||
    codes.has('provider_unavailable') ||
    codes.has('extractor_unavailable') ||
    codes.has('provider_crash') ||
    codes.has('malformed_response')
  ) {
    return EXACT_CODE_MAP.provider_unavailable;
  }
  if (
    statuses.has('GEO_RESTRICTED') ||
    codes.has('geo_restricted') ||
    codes.has('region_restricted')
  ) {
    return EXACT_CODE_MAP.geo_restricted;
  }
  if (
    statuses.has('UNSUPPORTED_VIDEO') ||
    codes.has('unsupported_video') ||
    codes.has('age_restricted')
  ) {
    return EXACT_CODE_MAP.unsupported_video;
  }
  if (statuses.has('VIDEO_UNAVAILABLE') || codes.has('video_unavailable')) {
    return EXACT_CODE_MAP.video_unavailable;
  }
  if (statuses.has('CAPTIONS_DISABLED') || codes.has('captions_disabled')) {
    return EXACT_CODE_MAP.captions_disabled;
  }
  if (
    statuses.has('CAPTIONS_UNAVAILABLE') ||
    codes.has('captions_unavailable') ||
    codes.has('language_unavailable') ||
    codes.has('transcript_empty') ||
    codes.has('invalid_quality')
  ) {
    return EXACT_CODE_MAP.captions_unavailable;
  }
  if (codes.has('llm_video_fallback_disabled')) {
    return EXACT_CODE_MAP.llm_video_fallback_disabled;
  }
  return null;
}

function classifyFromDetail(
  normalizedCode: string,
  detailLower: string,
): ClassificationRule | null {
  if (!detailLower) return null;

  const isYouTubeContext =
    normalizedCode.startsWith('youtube') ||
    /\b(youtube|youtu\.be|transcript|caption|subtitle|yt-dlp|playlist)\b/.test(detailLower);

  const isGeminiContext =
    normalizedCode.startsWith('llm_') ||
    /\b(gemini|generativelanguage|google\.genai|vertex|resource_exhausted|aiza)\b/.test(
      detailLower,
    );

  // YouTube-specific classification (avoid overbroad caption regex that masks infra/block errors)
  if (isYouTubeContext) {
    if (/\bprivate\b/.test(detailLower)) return EXACT_CODE_MAP.youtube_video_private;
    if (/\b(age[- ]?restricted|confirm your age|sign in to confirm)\b/.test(detailLower)) {
      return EXACT_CODE_MAP.youtube_video_age_restricted;
    }
    if (/\b(region[- ]?block|not available in your country|geo[- ]?block)\b/.test(detailLower)) {
      return EXACT_CODE_MAP.youtube_video_region_blocked;
    }
    if (/\b(live stream|live broadcast|premiere|is live)\b/.test(detailLower)) {
      return EXACT_CODE_MAP.youtube_video_live;
    }
    if (/\b(deleted|removed|video unavailable|not found|404)\b/.test(detailLower)) {
      return EXACT_CODE_MAP.youtube_video_deleted;
    }
    if (/\b(api[_ ]?key|youtube_api_key|missing key|401|403|forbidden)\b/.test(detailLower)) {
      return EXACT_CODE_MAP.youtube_api_key_missing;
    }
    if (/\b(429|quota|rate[- ]?limit|too many requests)\b/.test(detailLower)) {
      return EXACT_CODE_MAP.youtube_quota_exceeded;
    }
    if (/\b(timeout|timed out|deadline)\b/.test(detailLower)) {
      return EXACT_CODE_MAP.youtube_timeout;
    }
    return EXACT_CODE_MAP.youtube_api_error;
  }

  // Gemini / LLM-specific classification
  if (
    /\b(429|quota|rate[- ]?limit|resource_exhausted|too many requests)\b/.test(detailLower)
  ) {
    return EXACT_CODE_MAP.llm_rate_limited;
  }
  if (
    /\b(503|high demand|overload(?:ed)?|service unavailable|temporarily unavailable|capacity)\b/.test(
      detailLower,
    )
  ) {
    return EXACT_CODE_MAP.llm_high_demand;
  }
  if (
    /\b(401|403|api[_ ]?key|invalid key|unauthenticated|unauthorized|permission[_ ]?denied|auth(?:entication)? failed)\b/.test(
      detailLower,
    )
  ) {
    return EXACT_CODE_MAP.llm_auth_failed;
  }
  if (/\b(model not found|unknown model|404.*model|models\/.*not found)\b/.test(detailLower)) {
    return EXACT_CODE_MAP.llm_model_not_found;
  }
  if (isGeminiContext && /\b(timeout|timed out|deadline|504)\b/.test(detailLower)) {
    return EXACT_CODE_MAP.llm_timeout;
  }
  if (
    isGeminiContext &&
    /\b(connection|econnrefused|econnreset|enotfound|dns|getaddrinfo|network|unreachable|socket)\b/.test(
      detailLower,
    )
  ) {
    return EXACT_CODE_MAP.llm_connection_error;
  }

  // Generic network & timeout errors
  if (/\b(timeout|timed out|deadline|etimedout|504|gateway timeout)\b/.test(detailLower)) {
    return {
      provider: 'network',
      category: 'Timeout',
      title: 'Request timed out',
      message: 'A network request took too long to complete while building your course.',
      hint: 'Check your connection stability and click Retry to resume from the last checkpoint.',
      retryable: true,
    };
  }
  if (
    /\b(network|econnrefused|econnreset|enotfound|dns|getaddrinfo|fetch failed|socket hang up|connection refused|connection reset|offline|502|bad gateway)\b/.test(
      detailLower,
    )
  ) {
    return {
      provider: 'network',
      category: 'Connection',
      title: 'Network connection error',
      message: 'Could not reach an external service needed to generate your course.',
      hint: 'Verify server internet connectivity, then click Retry to resume from the last checkpoint.',
      retryable: true,
    };
  }

  return null;
}

export function classifyJobError(
  code: string | null | undefined,
  detail: string | null | undefined,
  fallback?: string,
  options?: { checkpoint?: Record<string, unknown> | null },
): ClassifiedJobError {
  const rawCode = (code ?? '').trim();
  const normalizedCode = rawCode.toLowerCase();
  const sanitizedDetail = sanitizeErrorDetail(detail);
  const detailLower = (detail ?? '').toLowerCase();
  const finalCode = rawCode || 'processing_failed';

  const cp = options?.checkpoint ?? null;
  const fallbackSummary = getFallbackStatusSummary({ status: 'failed', checkpoint: cp });
  const fallbackAttempted = fallbackSummary.hasFallback;
  const mentionsBackupUnavailable =
    /\b(fallback(?:\s+is)?\s+disabled|no\s+backup|backup\s+(?:provider\s+)?(?:missing|not\s+configured|disabled)|configure\s+a\s+backup)\b/.test(
      detailLower,
    );
  const mentionsNoTranscript =
    /\b(no\s+(?:partial\s+)?transcript|transcript\s+(?:unavailable|not\s+available|missing|required)|without\s+a?\s*transcript|cannot\s+analyze(?:\s+the)?\s+video\s+directly|does\s+not\s+support\s+(?:direct\s+)?video)\b/.test(
      detailLower,
    );
  const mentionsBackupNotExecuted =
    /\b(backup\s+(?:provider\s+)?(?:was\s+not|could\s+not\s+be|not)\s+(?:invoked|run|executed|used|called)|did\s+not\s+support\s+video|lacks\s+generate_structured_from_video)\b/.test(
      detailLower,
    );
  const providerUsedSlug =
    typeof cp?.provider_used === 'string' && cp.provider_used.trim()
      ? cp.provider_used.trim().toLowerCase()
      : null;
  const backupSlugLower = (fallbackSummary.toProvider ?? fallbackSummary.activeProvider ?? '')
    .trim()
    .toLowerCase();
  const primarySlugLower = (fallbackSummary.fromProvider ?? '').trim().toLowerCase();
  const backupMentionedInDetail =
    Boolean(backupSlugLower && detailLower.includes(backupSlugLower.replace(/_/g, ' '))) ||
    Boolean(backupSlugLower && detailLower.includes(backupSlugLower)) ||
    /\bbackup\s+(?:provider\s+)?(?:failed|error|rate|quota|auth|timeout|unavailable)\b/.test(
      detailLower,
    );
  const sameFailureAsPrimarySwitch =
    Boolean(fallbackSummary.lastReason) &&
    normalizedCode === (fallbackSummary.lastReason ?? '').trim().toLowerCase();
  const backupConfirmedExecuted =
    fallbackAttempted &&
    !mentionsBackupNotExecuted &&
    !mentionsNoTranscript &&
    (Boolean(providerUsedSlug && providerUsedSlug !== primarySlugLower) ||
      backupMentionedInDetail ||
      !sameFailureAsPrimarySwitch);

  const exactRule = normalizedCode ? EXACT_CODE_RULES[normalizedCode] : undefined;
  const transcriptExtractionRule = resolveRuleFromTranscriptExtraction(cp);
  const shouldOverrideWithExtraction =
    Boolean(transcriptExtractionRule) &&
    (!exactRule ||
      normalizedCode === 'llm_video_unsupported' ||
      normalizedCode === 'llm_video_region_unsupported' ||
      normalizedCode === 'unofficial_transcripts_disabled');
  const detailRule =
    exactRule || shouldOverrideWithExtraction
      ? undefined
      : classifyFromDetail(normalizedCode, detailLower);
  const baseRule = shouldOverrideWithExtraction
    ? transcriptExtractionRule
    : exactRule ?? detailRule;

  if (baseRule) {
    let provider = baseRule.provider;
    let providerLabel = formatProviderName(provider);
    let title = baseRule.title;
    let message = baseRule.message;
    let hint = baseRule.hint;
    let needsProviderConfig = Boolean(baseRule.needsProviderConfig);
    let transcriptActionable = Boolean(baseRule.transcriptActionable);

    // If direct-video failed with no transcript available, make the guidance explicit even when paired with 503.
    if (
      !shouldOverrideWithExtraction &&
      (normalizedCode === 'llm_video_unsupported' ||
        normalizedCode === 'llm_video_offset_exceeded' ||
        (mentionsNoTranscript && normalizedCode === 'llm_high_demand'))
    ) {
      transcriptActionable = true;
      if (mentionsNoTranscript && normalizedCode === 'llm_high_demand') {
        title = 'Gemini overloaded and no transcript available';
        message =
          'Gemini returned temporary high demand (HTTP 503) during direct video analysis, and no transcript was available for a backup provider to take over.';
        hint =
          'Your progress is saved. Wait a moment and click Retry, or upload an SRT/VTT/plain-text transcript so a text backup provider can continue.';
        needsProviderConfig = false;
      } else {
        hint =
          'Direct video analysis failed and no transcript was available for a backup provider. Upload an SRT/VTT/plain-text transcript or try a video with captions.';
      }
    } else if (backupConfirmedExecuted && baseRule.provider !== 'youtube' && baseRule.provider !== 'network') {
      const backupSlug = fallbackSummary.activeProvider ?? fallbackSummary.toProvider;
      const backupLabel = backupSlug ? formatProviderName(backupSlug) : 'backup provider';
      const primaryLabel = fallbackSummary.fromProvider
        ? formatProviderName(fallbackSummary.fromProvider)
        : 'primary provider';
      const primaryReason = fallbackSummary.lastReasonLabel;
      provider = backupSlug ? normalizeJobProvider(backupSlug) : baseRule.provider;
      providerLabel = backupSlug ? backupLabel : formatProviderName(baseRule.provider);
      title = `Backup provider (${backupLabel}) failed`;
      message = `Automatic fallback switched from ${primaryLabel} (${primaryReason}) to ${backupLabel}, but ${backupLabel} also failed.`;
      hint =
        'Your completed progress is saved. Verify your backup provider key, model, and quota in Settings → API Providers, then click Retry to resume from your checkpoint.';
      needsProviderConfig = true;
    } else if (fallbackAttempted && !backupConfirmedExecuted && baseRule.provider !== 'youtube' && baseRule.provider !== 'network') {
      const backupSlug = fallbackSummary.toProvider ?? fallbackSummary.activeProvider;
      const backupLabel = backupSlug ? formatProviderName(backupSlug) : 'your backup provider';
      const primaryLabel = fallbackSummary.fromProvider
        ? formatProviderName(fallbackSummary.fromProvider)
        : formatProviderName(baseRule.provider);
      message = `${primaryLabel} encountered ${fallbackSummary.lastReasonLabel}, and automatic fallback to ${backupLabel} did not complete.`;
      hint =
        'Your completed progress is saved. Wait a moment and click Retry, upload a transcript if direct video analysis is unavailable, or check Settings → API Providers.';
      needsProviderConfig = true;
    } else if (mentionsBackupUnavailable && baseRule.provider !== 'youtube') {
      hint =
        'Automatic fallback could not run because no backup provider is enabled. Configure and enable a backup provider (such as Groq) in Settings → API Providers, or wait a moment and click Retry.';
      needsProviderConfig = true;
    }

    return {
      provider,
      providerLabel,
      category: baseRule.category,
      title,
      message,
      hint,
      code: finalCode,
      sanitizedDetail,
      retryable: baseRule.retryable,
      needsProviderConfig,
      fallbackAttempted,
      transcriptActionable,
    };
  }

  const defaultMsg =
    'Course analysis encountered an unexpected error. Click Retry to resume from checkpoint.';
  if (fallbackAttempted) {
    const backupSlug = fallbackSummary.activeProvider ?? fallbackSummary.toProvider;
    const backupLabel = backupSlug ? formatProviderName(backupSlug) : 'backup provider';
    const primaryLabel = fallbackSummary.fromProvider
      ? formatProviderName(fallbackSummary.fromProvider)
      : 'primary provider';
    return {
      provider: backupConfirmedExecuted && backupSlug ? normalizeJobProvider(backupSlug) : 'general',
      providerLabel: backupConfirmedExecuted && backupSlug ? backupLabel : 'System',
      category: backupConfirmedExecuted ? 'Fallback Failed' : 'Processing Error',
      title: backupConfirmedExecuted
        ? `Backup provider (${backupLabel}) failed`
        : 'Course generation failed after provider switch attempt',
      message: backupConfirmedExecuted
        ? `Automatic fallback switched from ${primaryLabel} (${fallbackSummary.lastReasonLabel}) to ${backupLabel}, but generation still failed.`
        : `${primaryLabel} encountered ${fallbackSummary.lastReasonLabel}, and automatic fallback to ${backupLabel} did not complete.`,
      hint: 'Your completed progress is saved. Check your provider configuration in Settings → API Providers and click Retry to resume.',
      code: finalCode,
      sanitizedDetail,
      retryable: true,
      needsProviderConfig: true,
      fallbackAttempted: true,
      transcriptActionable: false,
    };
  }

  return {
    provider: 'general',
    providerLabel: formatProviderName('general'),
    category: 'Processing Error',
    title: 'Course generation failed',
    message: resolveFriendlyError(rawCode || null, fallback ?? sanitizedDetail, defaultMsg),
    hint: 'Click Retry to resume from the last saved checkpoint. If this persists, check the technical details and server logs.',
    code: finalCode,
    sanitizedDetail,
    retryable: true,
    needsProviderConfig: mentionsBackupUnavailable,
    fallbackAttempted: false,
    transcriptActionable: false,
  };
}
