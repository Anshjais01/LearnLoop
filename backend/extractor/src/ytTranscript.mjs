import {
  fetchTranscript as defaultFetchTranscript,
  YoutubeTranscriptDisabledError,
  YoutubeTranscriptNotAvailableError,
  YoutubeTranscriptNotAvailableLanguageError,
  YoutubeTranscriptTooManyRequestError,
  YoutubeTranscriptVideoUnavailableError,
} from 'youtube-transcript';
import { detectXmlUnit, errorResult, normalizeSegments } from './normalize.mjs';

const IP_BLOCK_RE =
  /\b(?:ip[\s_-]*(?:address[\s_-]*)?(?:is[\s_-]*|has[\s_-]*been[\s_-]*)?block(?:ed)?|blocked[\s_-]*(?:your[\s_-]*|this[\s_-]*)?ip|requests? from this ip|cloud[\s_-]*provider|data[\s_-]*center|datacenter|request(?:s)? (?:is|are|was|were) blocked)\b/i;

const BOT_CHECK_RE =
  /\b(?:not a bot|unusual traffic|g-recaptcha|recaptcha|captcha|verify you are human|sign in to confirm(?!\s+your\s+age)|po[\s_-]?token|potoken|automated|page needs to be reloaded|needs to be reloaded|please reload|reload the page|reload)\b/i;

const WATCH_HTML_BOT_CHECK_RE =
  /class="g-recaptcha"|g-recaptcha|unusual traffic|not a bot|verify you are human|sign in to confirm you['’]?re not a bot|sign in to confirm you are not a bot|automated (?:queries|traffic|requests|access|systems)|page needs to be reloaded|needs to be reloaded|please reload|reload the page|\/sorry\/index/i;

const WATCH_HTML_IP_BLOCK_RE =
  /\b(?:your ip (?:address )?(?:is|has been) blocked|ip[\s_-]*(?:is[\s_-]*|has[\s_-]*been[\s_-]*)?blocked|blocked[\s_-]*by[\s_-]*youtube|requests? from this ip|cloud[\s_-]*provider)\b/i;

const RATE_LIMIT_RE =
  /\b(?:429|too many requests|rate[\s_-]*limit(?:ed|ing)?)\b/i;

const GEO_RESTRICTED_RE =
  /\b(?:not available in your country|not available in this country|geo[\s_-]*restrict(?:ed)?|geo[\s_-]*block(?:ed)?|country|region)\b/i;

const AGE_RESTRICTED_RE =
  /\b(?:sign in to confirm your age|confirm your age|age[\s_-]*restricted|inappropriate for some users)\b/i;

const UNSUPPORTED_VIDEO_RE =
  /\b(?:live[\s_-]*stream[\s_-]*offline|live event|live stream|livestream|premiere[sd]?|premieres in|upcoming|members[\s_-]*only|channel['’]?s members|join this channel|drm|requires payment|paid content|purchase|rent or buy|music premium)\b/i;

const VIDEO_UNAVAILABLE_RE =
  /\b(?:this video is unavailable|video unavailable|private video|removed by the uploader|account associated|terminated|deleted)\b/i;

const TIMEOUT_RE =
  /\b(?:timeout|timed out|aborted|etimedout|abort_err)\b/i;

const NETWORK_ERROR_RE =
  /\b(?:fetch failed|econnreset|econnrefused|enotfound|eai_again|ehostunreach|enetunreach|socket|dns|network)\b/i;

const TIMEOUT_CODES = new Set(['ETIMEDOUT', 'ABORT_ERR', 'UND_ERR_CONNECT_TIMEOUT', 'UND_ERR_HEADERS_TIMEOUT', 'UND_ERR_BODY_TIMEOUT']);
const NETWORK_CODES = new Set(['ECONNRESET', 'ECONNREFUSED', 'ENOTFOUND', 'EAI_AGAIN', 'EHOSTUNREACH', 'ENETUNREACH', 'EPIPE', 'UND_ERR_SOCKET']);

function getRequestUrl(input) {
  if (typeof input === 'string') return input;
  if (input && typeof input.url === 'string') return input.url;
  return String(input ?? '');
}

function isSorryOrConsentUrl(urlStr) {
  const lower = String(urlStr || '').toLowerCase();
  return lower.includes('/sorry/') || lower.includes('consent.youtube.com');
}

function recordFlag(observedState, flag, reason) {
  observedState[flag] = true;
  if (!observedState.reason && reason) {
    observedState.reason = String(reason).slice(0, 300);
  }
}

function extractText(val) {
  if (val === undefined || val === null) return '';
  if (typeof val === 'string') return val;
  if (Array.isArray(val?.runs)) {
    return val.runs.map((r) => (typeof r?.text === 'string' ? r.text : '')).join('');
  }
  if (typeof val?.simpleText === 'string') return val.simpleText;
  if (typeof val?.text === 'string') return val.text;
  return String(val);
}

function buildWrappedResponse(resp, bodyText) {
  return {
    ok: resp.ok,
    status: resp.status,
    statusText: resp.statusText ?? '',
    url: resp.url ?? '',
    redirected: Boolean(resp.redirected),
    headers: resp.headers,
    text: async () => bodyText,
    json: async () => JSON.parse(bodyText),
  };
}

function parseInlineJsonSafe(html, globalName) {
  const startToken = `var ${globalName} = `;
  const startIndex = html.indexOf(startToken);
  if (startIndex === -1) return null;
  const jsonStart = startIndex + startToken.length;
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let i = jsonStart; i < html.length; i += 1) {
    const ch = html[i];
    if (inString) {
      if (escaped) {
        escaped = false;
      } else if (ch === '\\') {
        escaped = true;
      } else if (ch === '"') {
        inString = false;
      }
      continue;
    }
    if (ch === '"') {
      inString = true;
    } else if (ch === '{') {
      depth += 1;
    } else if (ch === '}') {
      depth -= 1;
      if (depth === 0) {
        try {
          return JSON.parse(html.slice(jsonStart, i + 1));
        } catch {
          return null;
        }
      }
    }
  }
  return null;
}

function inspectPlayabilityStatus(playability, observedState) {
  if (!playability || typeof playability !== 'object') return;
  const status = String(playability.status || '').toUpperCase();
  const reason = extractText(
    playability.reason ||
      playability.errorScreen?.playerErrorMessageRenderer?.reason ||
      playability.subreason ||
      '',
  ).trim();
  const lower = reason.toLowerCase();

  if (status === 'OK' || status === '') return;

  if (IP_BLOCK_RE.test(lower)) {
    recordFlag(observedState, 'sawIpBlocked', reason || 'YouTube blocked requests from this IP address.');
  } else if (RATE_LIMIT_RE.test(lower)) {
    recordFlag(observedState, 'sawRateLimited', reason || 'YouTube rate limited transcript requests.');
  } else if (AGE_RESTRICTED_RE.test(lower)) {
    recordFlag(observedState, 'sawAgeRestricted', reason || 'Video requires age verification.');
  } else if (status === 'LOGIN_REQUIRED') {
    recordFlag(observedState, 'sawBotCheck', reason || 'YouTube requested sign-in / bot verification.');
  } else if (BOT_CHECK_RE.test(lower)) {
    recordFlag(observedState, 'sawBotCheck', reason || 'YouTube requested bot verification.');
  } else if (status === 'LIVE_STREAM_OFFLINE') {
    recordFlag(observedState, 'sawUnsupportedVideo', reason || 'Live stream or upcoming premiere is not supported.');
  } else if (GEO_RESTRICTED_RE.test(lower)) {
    recordFlag(observedState, 'sawGeoRestricted', reason || 'Video is not available in this region.');
  } else if (UNSUPPORTED_VIDEO_RE.test(lower)) {
    recordFlag(observedState, 'sawUnsupportedVideo', reason || 'Video type is unsupported for transcript extraction.');
  } else if (status === 'ERROR' || status === 'UNPLAYABLE' || VIDEO_UNAVAILABLE_RE.test(lower)) {
    recordFlag(observedState, 'sawVideoUnavailable', reason || 'Video is unavailable or private.');
  }
}

function inspectPlayerResponseBody(bodyText, observedState) {
  if (!bodyText || typeof bodyText !== 'string') return;
  const trimmed = bodyText.trim();
  if (!trimmed) return;

  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    try {
      const data = JSON.parse(trimmed);
      if (data && typeof data === 'object') {
        inspectPlayabilityStatus(data.playabilityStatus, observedState);
        const errMsg = extractText(data.error?.message || data.error?.status || '').trim();
        if (errMsg) {
          const lower = errMsg.toLowerCase();
          if (IP_BLOCK_RE.test(lower)) {
            recordFlag(observedState, 'sawIpBlocked', errMsg);
          } else if (RATE_LIMIT_RE.test(lower)) {
            recordFlag(observedState, 'sawRateLimited', errMsg);
          } else if (BOT_CHECK_RE.test(lower)) {
            recordFlag(observedState, 'sawBotCheck', errMsg);
          } else if (GEO_RESTRICTED_RE.test(lower)) {
            recordFlag(observedState, 'sawGeoRestricted', errMsg);
          }
        }
        return;
      }
    } catch {
      // Fall through to text hint scan.
    }
  }

  const lower = trimmed.toLowerCase();
  if (IP_BLOCK_RE.test(lower)) {
    recordFlag(observedState, 'sawIpBlocked', trimmed.slice(0, 200));
  } else if (RATE_LIMIT_RE.test(lower)) {
    recordFlag(observedState, 'sawRateLimited', trimmed.slice(0, 200));
  } else if (BOT_CHECK_RE.test(lower)) {
    recordFlag(observedState, 'sawBotCheck', trimmed.slice(0, 200));
  } else if (GEO_RESTRICTED_RE.test(lower)) {
    recordFlag(observedState, 'sawGeoRestricted', trimmed.slice(0, 200));
  }
}

function inspectWatchHtmlBody(htmlBody, observedState) {
  if (!htmlBody || typeof htmlBody !== 'string') return;
  if (WATCH_HTML_IP_BLOCK_RE.test(htmlBody)) {
    recordFlag(observedState, 'sawIpBlocked', 'YouTube blocked requests from this IP address.');
  }
  if (WATCH_HTML_BOT_CHECK_RE.test(htmlBody)) {
    recordFlag(observedState, 'sawBotCheck', 'YouTube requested CAPTCHA / bot verification.');
  }
  const playerResponse = parseInlineJsonSafe(htmlBody, 'ytInitialPlayerResponse');
  if (playerResponse?.playabilityStatus) {
    inspectPlayabilityStatus(playerResponse.playabilityStatus, observedState);
  }
}

function dominantObservedError(observedState) {
  const detail = observedState.reason || '';
  if (observedState.sawIpBlocked) {
    return errorResult('ip_blocked', detail || 'YouTube blocked requests from this IP address.', false);
  }
  if (observedState.sawBotCheck) {
    return errorResult('bot_check', detail || 'YouTube requested CAPTCHA / bot verification.', false);
  }
  if (observedState.sawRateLimited) {
    return errorResult('rate_limited', detail || 'YouTube rate limited transcript requests.', false);
  }
  if (observedState.sawGeoRestricted) {
    return errorResult('geo_restricted', detail || 'Video is not available in this region.', false);
  }
  if (observedState.sawUnsupportedVideo) {
    return errorResult('unsupported_video', detail || 'Video type is unsupported for transcript extraction.', false);
  }
  if (observedState.sawAgeRestricted) {
    return errorResult('age_restricted', detail || 'Video requires age verification.', false);
  }
  return null;
}

export function mapYtTranscriptError(err, observedState = {}) {
  const dominant = dominantObservedError(observedState);
  if (dominant) return dominant;

  if (observedState.sawVideoUnavailable) {
    return errorResult('video_unavailable', observedState.reason || 'Video is unavailable or private.', false);
  }

  if (err instanceof YoutubeTranscriptTooManyRequestError) {
    return errorResult('rate_limited', 'YouTube rate limited transcript requests.', false);
  }
  if (err instanceof YoutubeTranscriptVideoUnavailableError) {
    return errorResult('video_unavailable', 'Video is unavailable or private.', false);
  }
  if (err instanceof YoutubeTranscriptDisabledError) {
    return errorResult('captions_disabled', 'Captions are disabled on this video.', false);
  }
  if (err instanceof YoutubeTranscriptNotAvailableError) {
    return errorResult('captions_unavailable', 'No captions are available for this video.', false);
  }
  if (err instanceof YoutubeTranscriptNotAvailableLanguageError) {
    return errorResult('language_unavailable', 'Requested caption language is unavailable.', false);
  }

  const msg = String(err?.message || err || '');
  const lower = msg.toLowerCase();
  const errName = String(err?.name || '');
  const errCode = String(err?.code || err?.cause?.code || '').toUpperCase();

  if (errName === 'AbortError' || errName === 'TimeoutError' || TIMEOUT_CODES.has(errCode) || TIMEOUT_RE.test(lower)) {
    return errorResult('timeout', msg || 'Request to YouTube timed out.', true);
  }
  if (RATE_LIMIT_RE.test(lower)) {
    return errorResult('rate_limited', msg || 'YouTube rate limited transcript requests.', false);
  }
  if (
    IP_BLOCK_RE.test(lower) ||
    (lower.includes('403') && (lower.includes('/sorry/') || lower.includes('block') || lower.includes('forbidden') || lower.includes('denied') || lower.includes('ip'))) ||
    /\bhttp\s*403\b/i.test(lower)
  ) {
    return errorResult('ip_blocked', msg || 'YouTube blocked requests from this IP address.', false);
  }
  if (AGE_RESTRICTED_RE.test(lower)) {
    return errorResult('age_restricted', msg || 'Video requires age verification.', false);
  }
  if (BOT_CHECK_RE.test(lower) || isSorryOrConsentUrl(lower) || lower.includes('consent')) {
    return errorResult('bot_check', msg || 'YouTube requested CAPTCHA / bot verification.', false);
  }
  if (GEO_RESTRICTED_RE.test(lower)) {
    return errorResult('geo_restricted', msg || 'Video is not available in this region.', false);
  }
  if (UNSUPPORTED_VIDEO_RE.test(lower)) {
    return errorResult('unsupported_video', msg || 'Video type is unsupported for transcript extraction.', false);
  }
  if (VIDEO_UNAVAILABLE_RE.test(lower)) {
    return errorResult('video_unavailable', msg || 'Video is unavailable or private.', false);
  }
  if (NETWORK_CODES.has(errCode) || NETWORK_ERROR_RE.test(lower)) {
    return errorResult('network_error', msg || 'Failed to fetch transcript via youtube-transcript.', true);
  }

  return errorResult('provider_unavailable', msg || 'Unexpected youtube-transcript extractor error.', false);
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
    sawIpBlocked: false,
    sawBotCheck: false,
    sawRateLimited: false,
    sawGeoRestricted: false,
    sawUnsupportedVideo: false,
    sawAgeRestricted: false,
    sawVideoUnavailable: false,
    reason: null,
  };

  const wrappedFetch = async (input, init) => {
    const resp = await baseFetch(input, init);
    if (!resp) return resp;

    const reqUrl = getRequestUrl(input);
    const respUrl = typeof resp.url === 'string' ? resp.url : '';
    const effectiveUrl = respUrl || reqUrl;
    const status = Number(resp.status || 0);
    const hitSorryOrConsent = isSorryOrConsentUrl(reqUrl) || isSorryOrConsentUrl(respUrl);

    if (status === 429) {
      recordFlag(observedState, 'sawRateLimited', `HTTP 429 from YouTube (${effectiveUrl}).`);
    } else if (status === 403 && hitSorryOrConsent) {
      recordFlag(observedState, 'sawIpBlocked', `HTTP 403 block/sorry page from YouTube (${effectiveUrl}).`);
    } else if (hitSorryOrConsent) {
      recordFlag(observedState, 'sawBotCheck', `Redirected to YouTube verification/consent page (${effectiveUrl}).`);
    }

    let finalResp = resp;

    if (reqUrl.includes('/youtubei/v1/player') && typeof resp.text === 'function') {
      const bodyText = await resp.text();
      inspectPlayerResponseBody(bodyText, observedState);
      finalResp = buildWrappedResponse(resp, bodyText);
    } else if (reqUrl.includes('timedtext') && typeof resp.text === 'function') {
      const bodyText = await resp.text();
      if (resp.ok) {
        observedState.unit = detectXmlUnit(bodyText);
        if (WATCH_HTML_IP_BLOCK_RE.test(bodyText)) {
          recordFlag(observedState, 'sawIpBlocked', 'YouTube blocked requests from this IP address.');
        } else if (WATCH_HTML_BOT_CHECK_RE.test(bodyText)) {
          recordFlag(observedState, 'sawBotCheck', 'YouTube requested CAPTCHA / bot verification.');
        }
      } else {
        inspectPlayerResponseBody(bodyText, observedState);
      }
      finalResp = buildWrappedResponse(resp, bodyText);
    } else if (reqUrl.includes('/watch?') && typeof resp.text === 'function') {
      const htmlBody = await resp.text();
      inspectWatchHtmlBody(htmlBody, observedState);
      finalResp = buildWrappedResponse(resp, htmlBody);
    } else if (status === 403 && typeof resp.text === 'function') {
      const bodyText = await resp.text();
      inspectPlayerResponseBody(bodyText, observedState);
      finalResp = buildWrappedResponse(resp, bodyText);
    }

    if (status === 403) {
      const hasSpecificBlock =
        observedState.sawIpBlocked ||
        observedState.sawBotCheck ||
        observedState.sawRateLimited ||
        observedState.sawGeoRestricted ||
        observedState.sawUnsupportedVideo ||
        observedState.sawAgeRestricted ||
        observedState.sawVideoUnavailable;
      if (!hasSpecificBlock) {
        recordFlag(observedState, 'sawIpBlocked', `HTTP 403 Forbidden from YouTube (${effectiveUrl}).`);
      }
    }

    return finalResp;
  };

  let rawRows;
  let actualLang = desired;

  try {
    rawRows = await fetchTranscriptFn(videoId, { lang: desired, fetch: wrappedFetch });
  } catch (err) {
    if (err instanceof YoutubeTranscriptNotAvailableLanguageError) {
      const dominant = dominantObservedError(observedState);
      if (dominant) return dominant;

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

  const dominantAfterFetch = dominantObservedError(observedState);
  if (dominantAfterFetch) return dominantAfterFetch;

  if (!Array.isArray(rawRows)) {
    return errorResult('provider_unavailable', 'youtube-transcript returned non-array output.', false);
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
