export type JobErrorProvider = 'gemini' | 'youtube' | 'network' | 'general';

export interface ClassifiedJobError {
  provider: JobErrorProvider;
  category: string;
  title: string;
  message: string;
  hint: string;
  code: string;
  sanitizedDetail: string | null;
  retryable: boolean;
}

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
  llm_api_key_missing:
    'No API key is configured for the active LLM provider. Set GEMINI_API_KEY in backend/.env and retry.',
  llm_video_provider_required:
    'Automatic YouTube video analysis requires LLM_PROVIDER=gemini with a valid GEMINI_API_KEY.',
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
    'Gemini is temporarily experiencing high demand (HTTP 503). Wait a moment and click Retry.',
  llm_rate_limited:
    'Rate limit reached for the AI provider (HTTP 429). Wait a minute and click Retry.',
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

interface ClassificationRule {
  provider: JobErrorProvider;
  category: string;
  title: string;
  message: string;
  hint: string;
  retryable: boolean;
}

const EXACT_CODE_MAP = {
  // Gemini / LLM errors
  llm_rate_limited: {
    provider: 'gemini',
    category: 'Quota & Rate Limit',
    title: 'Gemini quota or rate limit reached',
    message: FRIENDLY_MESSAGES.llm_rate_limited,
    hint: 'Wait 1–2 minutes for quota to reset, or check your Gemini billing/quota limits before retrying.',
    retryable: true,
  },
  llm_high_demand: {
    provider: 'gemini',
    category: 'High Demand (503)',
    title: 'Gemini is temporarily overloaded (503)',
    message: FRIENDLY_MESSAGES.llm_high_demand,
    hint: 'This is a temporary upstream capacity spike. Wait a few seconds and click Retry to resume from your checkpoint.',
    retryable: true,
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
    hint: 'Set LLM_PROVIDER=gemini with a valid GEMINI_API_KEY in backend/.env, restart the worker, and retry.',
    retryable: false,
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
  llm_video_unsupported: {
    provider: 'youtube',
    category: 'Transcript',
    title: 'YouTube transcript unavailable',
    message: FRIENDLY_MESSAGES.llm_video_unsupported,
    hint: 'This video could not be processed directly and has no accessible transcript fallback. Try another video or provide captions.',
    retryable: false,
  },
  llm_video_offset_exceeded: {
    provider: 'youtube',
    category: 'Video Limit',
    title: 'YouTube video exceeds duration limit',
    message: FRIENDLY_MESSAGES.llm_video_offset_exceeded,
    hint: 'Gemini supports direct YouTube URLs up to 16h 39m 59s. Choose a shorter video or split the topic.',
    retryable: false,
  },
  unofficial_transcripts_disabled: {
    provider: 'youtube',
    category: 'Transcript',
    title: 'YouTube transcripts disabled',
    message: FRIENDLY_MESSAGES.unofficial_transcripts_disabled,
    hint: 'Automatic transcript fetching is disabled in server configuration. Enable it or choose a supported video.',
    retryable: false,
  },
  llm_video_inaccessible: {
    provider: 'youtube',
    category: 'Video Access',
    title: 'YouTube video inaccessible',
    message: FRIENDLY_MESSAGES.llm_video_inaccessible,
    hint: 'Confirm the video is public, not age-restricted, and available in your region.',
    retryable: false,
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

  // YouTube-specific classification
  if (isYouTubeContext) {
    if (
      /\b(transcript|caption|subtitle)\b/.test(detailLower) &&
      /\b(unavailable|disabled|not available|missing|none|no transcript|not found|failed|cannot)\b/.test(
        detailLower,
      )
    ) {
      return EXACT_CODE_MAP.llm_video_unsupported;
    }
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
): ClassifiedJobError {
  const rawCode = (code ?? '').trim();
  const normalizedCode = rawCode.toLowerCase();
  const sanitizedDetail = sanitizeErrorDetail(detail);
  const detailLower = (detail ?? '').toLowerCase();
  const finalCode = rawCode || 'processing_failed';

  const exactRule = normalizedCode ? EXACT_CODE_RULES[normalizedCode] : undefined;
  if (exactRule) {
    return {
      ...exactRule,
      code: finalCode,
      sanitizedDetail,
    };
  }

  const detailRule = classifyFromDetail(normalizedCode, detailLower);
  if (detailRule) {
    return {
      ...detailRule,
      code: finalCode,
      sanitizedDetail,
    };
  }

  const defaultMsg =
    'Course analysis encountered an unexpected error. Click Retry to resume from checkpoint.';
  return {
    provider: 'general',
    category: 'Processing Error',
    title: 'Course generation failed',
    message: resolveFriendlyError(rawCode || null, fallback ?? sanitizedDetail, defaultMsg),
    hint: 'Click Retry to resume from the last saved checkpoint. If this persists, check the technical details and server logs.',
    code: finalCode,
    sanitizedDetail,
    retryable: true,
  };
}
