import {
  fetchTranscript as defaultFetchTranscript,
  YoutubeTranscriptDisabledError,
  YoutubeTranscriptNotAvailableError,
  YoutubeTranscriptNotAvailableLanguageError,
  YoutubeTranscriptTooManyRequestError,
  YoutubeTranscriptVideoUnavailableError,
} from 'youtube-transcript';
import { detectXmlUnit, errorResult, normalizeSegments } from './normalize.mjs';

function mapYtTranscriptError(err, observedState) {
  if (observedState.sawBotCheck) {
    return errorResult('bot_check', 'YouTube requested CAPTCHA / bot verification.', false);
  }
  if (err instanceof YoutubeTranscriptTooManyRequestError || observedState.sawRateLimit) {
    return errorResult('rate_limited', 'YouTube rate limited transcript requests.', false);
  }
  if (err instanceof YoutubeTranscriptVideoUnavailableError) {
    return errorResult('video_unavailable', 'Video is unavailable or private.', false);
  }
  if (
    err instanceof YoutubeTranscriptDisabledError ||
    err instanceof YoutubeTranscriptNotAvailableError
  ) {
    return errorResult('captions_unavailable', 'No captions are available for this video.', false);
  }
  if (err instanceof YoutubeTranscriptNotAvailableLanguageError) {
    return errorResult('language_unavailable', 'Requested caption language is unavailable.', false);
  }

  const msg = String(err?.message || err || '');
  const lower = msg.toLowerCase();
  if (lower.includes('timeout') || lower.includes('timed out') || lower.includes('aborted')) {
    return errorResult('timeout', 'Request to YouTube timed out.', true);
  }
  if (lower.includes('recaptcha') || lower.includes('unusual traffic') || lower.includes('captcha')) {
    return errorResult('bot_check', 'YouTube requested CAPTCHA / bot verification.', false);
  }
  if (lower.includes('429') || lower.includes('too many requests')) {
    return errorResult('rate_limited', 'YouTube rate limited transcript requests.', false);
  }
  return errorResult('network_error', msg || 'Failed to fetch transcript via youtube-transcript.', true);
}

function parseAvailableLanguagesFromError(message) {
  const match = String(message || '').match(/Available languages:\s*(.+)$/i);
  if (!match) return [];
  return match[1]
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean);
}

export async function extractWithYtTranscript(videoId, language = 'en', deps = {}) {
  const fetchTranscriptFn = deps.fetchTranscript || defaultFetchTranscript;
  const baseFetch = deps.fetch || globalThis.fetch;
  const desired = String(language || 'en').toLowerCase();
  const baseDesired = desired.split('-')[0];

  const observedState = {
    unit: 's',
    sawRateLimit: false,
    sawBotCheck: false,
  };

  const wrappedFetch = async (url, init) => {
    const resp = await baseFetch(url, init);
    const urlStr = String(url);

    if (resp && resp.status === 429) {
      observedState.sawRateLimit = true;
    }

    if (urlStr.includes('timedtext') && resp && resp.ok && typeof resp.text === 'function') {
      const xmlBody = await resp.text();
      observedState.unit = detectXmlUnit(xmlBody);
      return {
        ok: resp.ok,
        status: resp.status,
        headers: resp.headers,
        text: async () => xmlBody,
        json: async () => JSON.parse(xmlBody),
      };
    }

    if (urlStr.includes('/watch?') && resp && typeof resp.text === 'function') {
      const htmlBody = await resp.text();
      if (
        htmlBody.includes('class="g-recaptcha"') ||
        htmlBody.toLowerCase().includes('unusual traffic')
      ) {
        observedState.sawBotCheck = true;
      }
      return {
        ok: resp.ok,
        status: resp.status,
        headers: resp.headers,
        text: async () => htmlBody,
        json: async () => JSON.parse(htmlBody),
      };
    }

    return resp;
  };

  let rawRows;
  let actualLang = desired;

  try {
    rawRows = await fetchTranscriptFn(videoId, { lang: desired, fetch: wrappedFetch });
  } catch (err) {
    if (err instanceof YoutubeTranscriptNotAvailableLanguageError) {
      const available = parseAvailableLanguagesFromError(err.message);
      const prefixMatch = available.find((code) => {
        const lower = code.toLowerCase();
        return lower === baseDesired || lower.startsWith(`${baseDesired}-`);
      });
      if (prefixMatch && prefixMatch.toLowerCase() !== desired) {
        actualLang = prefixMatch.toLowerCase();
        try {
          rawRows = await fetchTranscriptFn(videoId, { lang: prefixMatch, fetch: wrappedFetch });
        } catch (retryErr) {
          return mapYtTranscriptError(retryErr, observedState);
        }
      } else {
        return mapYtTranscriptError(err, observedState);
      }
    } else {
      return mapYtTranscriptError(err, observedState);
    }
  }

  if (!Array.isArray(rawRows)) {
    return errorResult('malformed_response', 'youtube-transcript returned non-array output.', false);
  }

  const segments = normalizeSegments(
    rawRows.map((row) => ({
      text: row?.text,
      start_time: row?.offset,
      duration: row?.duration,
    })),
    observedState.unit,
  );

  if (segments.length === 0) {
    return errorResult('transcript_empty', 'youtube-transcript returned an empty transcript.', false);
  }

  const detectedLang =
    rawRows.find((r) => typeof r?.lang === 'string' && r.lang.trim())?.lang?.toLowerCase() ||
    actualLang;

  return {
    ok: true,
    data: {
      video_id: videoId,
      title: null,
      author: null,
      thumbnail_url: null,
      duration_seconds: null,
      language: detectedLang,
      chapters: [],
      segments,
    },
  };
}
