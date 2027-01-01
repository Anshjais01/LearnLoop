import Innertube, { Utils } from 'youtubei.js';
import { errorResult, normalizeSegments, normalizeWhitespace } from './normalize.mjs';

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

const CAPTIONS_DISABLED_RE =
  /\b(?:captions? (?:are |is )?disabled|transcripts? (?:are |is )?disabled|subtitles? (?:are |is )?disabled)\b/i;

const CAPTIONS_UNAVAILABLE_RE =
  /\b(?:transcript panel not found|engagement panels not found|likely has no transcript|transcript continuation not found|no transcript(?:s)?(?: available)?|no captions?(?: available)?)\b/i;

const LANGUAGE_UNAVAILABLE_RE =
  /\b(?:language (?:is )?unavailable|requested(?: caption)? language|no transcripts? are available in)\b/i;

const TIMEOUT_RE =
  /\b(?:timeout|timed out|aborted|etimedout|abort_err)\b/i;

const NETWORK_ERROR_RE =
  /\b(?:fetch failed|econnreset|econnrefused|enotfound|eai_again|ehostunreach|enetunreach|socket|dns|network)\b/i;

const TIMEOUT_CODES = new Set(['ETIMEDOUT', 'ABORT_ERR', 'UND_ERR_CONNECT_TIMEOUT', 'UND_ERR_HEADERS_TIMEOUT', 'UND_ERR_BODY_TIMEOUT']);
const NETWORK_CODES = new Set(['ECONNRESET', 'ECONNREFUSED', 'ENOTFOUND', 'EAI_AGAIN', 'EHOSTUNREACH', 'ENETUNREACH', 'EPIPE', 'UND_ERR_SOCKET']);

function extractText(val) {
  if (val === undefined || val === null) return '';
  if (typeof val === 'string') return val;
  if (Array.isArray(val?.runs)) {
    return val.runs.map((r) => (typeof r?.text === 'string' ? r.text : '')).join('');
  }
  if (typeof val?.simpleText === 'string') return val.simpleText;
  if (typeof val?.text === 'string') return val.text;
  if (typeof val?.toString === 'function') {
    const s = val.toString();
    return s === '[object Object]' ? '' : s;
  }
  return String(val);
}

function getRequestUrl(input) {
  if (typeof input === 'string') return input;
  if (input && typeof input.url === 'string') return input.url;
  return String(input ?? '');
}

function isSorryOrConsentUrl(urlStr) {
  const lower = String(urlStr || '').toLowerCase();
  return lower.includes('/sorry/') || lower.includes('consent.youtube.com');
}

function isTextLikeResponse(resp, urlStr) {
  const status = Number(resp?.status || 0);
  if (status === 403 || status === 429) return true;
  const ct = String(resp?.headers?.get?.('content-type') || '').toLowerCase();
  if (!ct) return urlStr.includes('/youtubei/') || urlStr.includes('/watch?') || urlStr.includes('timedtext');
  return ct.includes('json') || ct.includes('text') || ct.includes('html') || ct.includes('xml');
}

export function createObservedState() {
  return {
    sawIpBlocked: false,
    sawBotCheck: false,
    sawRateLimited: false,
    sawGeoRestricted: false,
    sawUnsupportedVideo: false,
    sawAgeRestricted: false,
    sawVideoUnavailable: false,
    reason: null,
  };
}

function recordFlag(observedState, flag, reason) {
  if (!observedState) return;
  observedState[flag] = true;
  if (!observedState.reason && reason) {
    observedState.reason = String(reason).slice(0, 300);
  }
}

export function dominantObservedError(observedState) {
  if (!observedState || typeof observedState !== 'object') return null;
  const detail = observedState.reason || '';
  if (observedState.sawIpBlocked) {
    return errorResult('ip_blocked', detail || 'YouTube blocked requests from this IP address.', false);
  }
  if (observedState.sawBotCheck) {
    return errorResult('bot_check', detail || 'YouTube requested bot verification.', false);
  }
  if (observedState.sawRateLimited) {
    return errorResult('rate_limited', detail || 'YouTube rate limited this request.', false);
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

export function classifyPlayability(playability, observedState = null) {
  if (!playability || typeof playability !== 'object') return null;
  const status = String(playability.status || '').toUpperCase();
  const reasonRaw =
    extractText(playability.reason) ||
    extractText(playability.error_screen?.player_error_message_renderer?.reason) ||
    extractText(playability.errorScreen?.playerErrorMessageRenderer?.reason) ||
    extractText(playability.subreason) ||
    '';
  const reason = reasonRaw.trim();
  const lower = reason.toLowerCase();

  if (status === 'OK' || status === '') return null;

  if (IP_BLOCK_RE.test(lower)) {
    recordFlag(observedState, 'sawIpBlocked', reason || 'YouTube blocked requests from this IP address.');
    return errorResult('ip_blocked', reason || 'YouTube blocked requests from this IP address.', false);
  }

  if (RATE_LIMIT_RE.test(lower)) {
    recordFlag(observedState, 'sawRateLimited', reason || 'YouTube rate limited this request.');
    return errorResult('rate_limited', reason || 'YouTube rate limited this request.', false);
  }

  if (AGE_RESTRICTED_RE.test(lower)) {
    recordFlag(observedState, 'sawAgeRestricted', reason || 'Video requires age verification.');
    return errorResult('age_restricted', reason || 'Video requires age verification.', false);
  }

  if (status === 'LOGIN_REQUIRED') {
    const msg = reason || 'YouTube requested sign-in / bot verification.';
    recordFlag(observedState, 'sawBotCheck', msg);
    return errorResult('bot_check', msg, false);
  }

  if (BOT_CHECK_RE.test(lower)) {
    const msg = reason || 'YouTube requested bot verification.';
    recordFlag(observedState, 'sawBotCheck', msg);
    return errorResult('bot_check', msg, false);
  }

  if (status === 'CONTENT_CHECK_REQUIRED') {
    recordFlag(observedState, 'sawAgeRestricted', reason || 'Video requires age or content verification.');
    return errorResult('age_restricted', reason || 'Video requires age or content verification.', false);
  }

  if (status === 'LIVE_STREAM_OFFLINE') {
    const msg = reason || 'Live stream or upcoming premiere is not supported.';
    recordFlag(observedState, 'sawUnsupportedVideo', msg);
    return errorResult('unsupported_video', msg, false);
  }

  if (GEO_RESTRICTED_RE.test(lower)) {
    const msg = reason || 'Video is not available in this region.';
    recordFlag(observedState, 'sawGeoRestricted', msg);
    return errorResult('geo_restricted', msg, false);
  }

  if (UNSUPPORTED_VIDEO_RE.test(lower)) {
    const msg = reason || 'Video type is unsupported for transcript extraction.';
    recordFlag(observedState, 'sawUnsupportedVideo', msg);
    return errorResult('unsupported_video', msg, false);
  }

  if (
    lower.includes('private') ||
    lower.includes('removed') ||
    lower.includes('terminated') ||
    lower.includes('deleted') ||
    VIDEO_UNAVAILABLE_RE.test(lower)
  ) {
    recordFlag(observedState, 'sawVideoUnavailable', reason || 'Video is unavailable.');
    return errorResult('video_unavailable', reason || 'Video is unavailable.', false);
  }

  if (status === 'ERROR' || status === 'UNPLAYABLE') {
    recordFlag(observedState, 'sawVideoUnavailable', reason || 'Video is unavailable.');
    return errorResult('video_unavailable', reason || 'Video is unavailable.', false);
  }

  return errorResult('provider_unavailable', reason || `Unsupported playability status: ${status}.`, false);
}

function inspectJsonPayload(data, status, observedState) {
  if (!data || typeof data !== 'object') return;
  const playability = data.playabilityStatus || data.playability_status;
  if (playability && typeof playability === 'object') {
    classifyPlayability(playability, observedState);
  }
  const errMsg = extractText(data.error?.message || data.error?.status || '');
  if (errMsg) {
    inspectTextHint(errMsg, status, false, observedState);
  }
}

function inspectTextHint(text, status, isHtmlWatchPage, observedState) {
  if (!text) return;
  const trimmed = text.trim();
  if (!trimmed) return;

  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    try {
      const parsed = JSON.parse(trimmed);
      inspectJsonPayload(parsed, status, observedState);
      return;
    } catch {
      // Fall through to pattern inspection on truncated/invalid JSON.
    }
  }

  if (isHtmlWatchPage) {
    if (WATCH_HTML_IP_BLOCK_RE.test(trimmed)) {
      recordFlag(observedState, 'sawIpBlocked', 'YouTube blocked requests from this IP address.');
      return;
    }
    if (WATCH_HTML_BOT_CHECK_RE.test(trimmed)) {
      recordFlag(observedState, 'sawBotCheck', 'YouTube requested bot verification.');
      return;
    }
    return;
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
    arrayBuffer: async () => Buffer.from(bodyText, 'utf8'),
  };
}

function createInspectingFetch(baseFetch, observedState) {
  return async (input, init) => {
    const resp = await baseFetch(input, init);
    if (!resp) return resp;

    const reqUrl = getRequestUrl(input);
    const respUrl = typeof resp.url === 'string' ? resp.url : '';
    const status = Number(resp.status || 0);
    const hitSorryOrConsent = isSorryOrConsentUrl(reqUrl) || isSorryOrConsentUrl(respUrl);

    if (status === 429) {
      recordFlag(observedState, 'sawRateLimited', `HTTP 429 from YouTube (${respUrl || reqUrl}).`);
    } else if (status === 403 && hitSorryOrConsent) {
      recordFlag(observedState, 'sawIpBlocked', `HTTP 403 block/sorry page from YouTube (${respUrl || reqUrl}).`);
    } else if (hitSorryOrConsent) {
      recordFlag(observedState, 'sawBotCheck', `Redirected to YouTube verification/consent page (${respUrl || reqUrl}).`);
    }

    const canClone = typeof resp.clone === 'function';
    const shouldInspectBody = isTextLikeResponse(resp, respUrl || reqUrl);
    const isHtmlWatch =
      (respUrl || reqUrl).includes('/watch?') ||
      String(resp?.headers?.get?.('content-type') || '').toLowerCase().includes('text/html');

    let responseToReturn = resp;
    if (shouldInspectBody) {
      let bodyText = null;
      if (canClone) {
        try {
          bodyText = await resp.clone().text();
        } catch {
          bodyText = null;
        }
      } else if (typeof resp.text === 'function') {
        try {
          bodyText = await resp.text();
          responseToReturn = buildWrappedResponse(resp, bodyText);
        } catch {
          bodyText = null;
        }
      }

      if (typeof bodyText === 'string') {
        inspectTextHint(bodyText, status, isHtmlWatch, observedState);
      }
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
        recordFlag(observedState, 'sawIpBlocked', `HTTP 403 Forbidden from YouTube (${respUrl || reqUrl}).`);
      }
    }

    return responseToReturn;
  };
}

export function classifyThrownError(err, observedState = null) {
  const dominant = dominantObservedError(observedState);
  if (dominant) return dominant;

  const msg = String(err?.message || err || '');
  const lower = msg.toLowerCase();
  const errName = String(err?.name || '');
  const errCode = String(err?.code || err?.cause?.code || '').toUpperCase();

  if (errName === 'AbortError' || errName === 'TimeoutError' || TIMEOUT_CODES.has(errCode) || TIMEOUT_RE.test(lower)) {
    return errorResult('timeout', msg || 'Request to YouTube timed out.', true);
  }

  if (RATE_LIMIT_RE.test(lower)) {
    return errorResult('rate_limited', msg || 'YouTube rate limited this request.', false);
  }

  if (
    IP_BLOCK_RE.test(lower) ||
    (lower.includes('403') && (lower.includes('/sorry/') || lower.includes('block') || lower.includes('forbidden') || lower.includes('denied') || lower.includes('ip'))) ||
    /\bhttp\s*403\b/i.test(lower)
  ) {
    return errorResult('ip_blocked', msg || 'YouTube blocked requests from this IP address.', false);
  }

  if (AGE_RESTRICTED_RE.test(lower) || (lower.includes('age') && lower.includes('sign in'))) {
    return errorResult('age_restricted', msg || 'Video is age-restricted.', false);
  }

  if (BOT_CHECK_RE.test(lower) || isSorryOrConsentUrl(lower) || lower.includes('consent')) {
    return errorResult('bot_check', msg || 'YouTube requested bot verification.', false);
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

  if (CAPTIONS_DISABLED_RE.test(lower)) {
    return errorResult('captions_disabled', msg || 'Captions are disabled for this video.', false);
  }

  if (LANGUAGE_UNAVAILABLE_RE.test(lower)) {
    return errorResult('language_unavailable', msg || 'Requested caption language is unavailable.', false);
  }

  if (CAPTIONS_UNAVAILABLE_RE.test(lower)) {
    if (observedState?.sawVideoUnavailable) {
      return errorResult('video_unavailable', observedState.reason || 'Video is unavailable.', false);
    }
    return errorResult('captions_unavailable', 'No transcript panel available for this video.', false);
  }

  if (NETWORK_CODES.has(errCode) || NETWORK_ERROR_RE.test(lower)) {
    return errorResult('network_error', msg || 'Network error contacting YouTube.', true);
  }

  if (err instanceof Utils.InnertubeError) {
    if (err?.info?.status) {
      const mapped = classifyPlayability(err.info, observedState);
      if (mapped) return mapped;
    }
    return errorResult('provider_unavailable', msg || 'YouTube InnerTube extractor error.', false);
  }

  return errorResult('provider_unavailable', msg || 'Unexpected youtubei.js extractor error.', false);
}

function extractChapters(videoInfo) {
  const markers =
    videoInfo?.player_overlays?.decorated_player_bar?.player_bar?.markers_map ?? [];
  const chapters = [];
  for (const marker of markers) {
    const list = marker?.value?.chapters;
    if (!Array.isArray(list)) continue;
    for (const ch of list) {
      const title = normalizeWhitespace(String(ch?.title?.toString?.() ?? ch?.title ?? ''));
      const startMs = Number(ch?.time_range_start_millis);
      if (!title || !Number.isFinite(startMs) || startMs < 0) continue;
      chapters.push({
        title,
        start_seconds: Math.round(startMs / 1000),
      });
    }
  }
  chapters.sort((a, b) => a.start_seconds - b.start_seconds);
  return chapters;
}

function resolveTranscriptLanguage(requestedLang, info, txInfo) {
  const desired = String(requestedLang || 'en').toLowerCase();
  const baseDesired = desired.split('-')[0];
  const tracks = Array.isArray(info?.captions?.caption_tracks) ? info.captions.caption_tracks : [];
  const availableTitles = Array.isArray(txInfo?.languages) ? txInfo.languages : [];

  const matchedTrack =
    tracks.find((t) => String(t?.language_code || '').toLowerCase() === desired) ||
    tracks.find((t) => String(t?.language_code || '').toLowerCase().startsWith(`${baseDesired}-`)) ||
    tracks.find((t) => String(t?.language_code || '').toLowerCase() === baseDesired);

  let targetTitle = null;
  let actualLang = matchedTrack ? String(matchedTrack.language_code).toLowerCase() : desired;

  if (matchedTrack) {
    const trackName = String(matchedTrack.name?.toString?.() ?? matchedTrack.name ?? '').trim();
    if (trackName) {
      targetTitle =
        availableTitles.find((t) => t === trackName) ||
        availableTitles.find((t) => t.toLowerCase() === trackName.toLowerCase()) ||
        availableTitles.find((t) => t.toLowerCase().startsWith(trackName.toLowerCase())) ||
        null;
    }
  }

  return { targetTitle, actualLang };
}

function extractSegmentsFromTxInfo(txInfo) {
  const rawInitial = txInfo?.transcript?.content?.body?.initial_segments;
  if (!Array.isArray(rawInitial)) {
    return null;
  }

  const mapped = [];
  for (const seg of rawInitial) {
    if (!seg || seg.type !== 'TranscriptSegment' || !seg.snippet) continue;
    const startMs = Number(seg.start_ms);
    const endMs = Number(seg.end_ms);
    const text = seg.snippet?.toString?.() ?? String(seg.snippet);
    if (!Number.isFinite(startMs)) continue;
    const durationMs = Number.isFinite(endMs) && endMs >= startMs ? endMs - startMs : 0;
    mapped.push({
      text,
      start_time: startMs,
      duration: durationMs,
    });
  }

  return normalizeSegments(mapped, 'ms');
}

function resolveLangFromSelectedTitle(selectedTitle, info, fallbackLang) {
  if (!selectedTitle) return fallbackLang;
  const tracks = Array.isArray(info?.captions?.caption_tracks) ? info.captions.caption_tracks : [];
  const target = String(selectedTitle).trim().toLowerCase();
  const matched = tracks.find(
    (t) => String(t?.name?.toString?.() ?? t?.name ?? '').trim().toLowerCase() === target,
  );
  return matched?.language_code ? String(matched.language_code).toLowerCase() : fallbackLang;
}

export async function extractWithYoutubei(videoId, language = 'en', deps = {}) {
  const baseFetch = deps.fetch || globalThis.fetch;
  const observedState = createObservedState();
  const wrappedFetch = typeof baseFetch === 'function' ? createInspectingFetch(baseFetch, observedState) : undefined;

  const createInnertube =
    deps.createInnertube ||
    ((opts) =>
      Innertube.create({
        retrieve_player: false,
        generate_session_locally: true,
        lang: language,
        enable_session_cache: false,
        ...opts,
      }));

  const createOpts = {
    retrieve_player: false,
    generate_session_locally: true,
    enable_session_cache: false,
    ...(wrappedFetch ? { fetch: wrappedFetch } : {}),
  };

  let innertube;
  let info;
  try {
    innertube = await createInnertube(createOpts);
    info = await innertube.getInfo(videoId);
  } catch (err) {
    return classifyThrownError(err, observedState);
  }

  const playabilityErr = classifyPlayability(info?.playability_status, observedState);
  if (playabilityErr) return playabilityErr;

  const dominantBeforeTx = dominantObservedError(observedState);
  if (dominantBeforeTx) return dominantBeforeTx;

  const basic = info?.basic_info || {};
  const title = basic.title ? normalizeWhitespace(String(basic.title)) : null;
  const author = basic.author
    ? normalizeWhitespace(String(basic.author))
    : basic.channel?.name
      ? normalizeWhitespace(String(basic.channel.name))
      : null;
  const thumbnails = Array.isArray(basic.thumbnail) ? basic.thumbnail : [];
  const bestThumb = thumbnails.length > 0 ? String(thumbnails[0]?.url || '').trim() || null : null;
  const durationSeconds =
    Number.isFinite(Number(basic.duration)) && Number(basic.duration) > 0
      ? Math.round(Number(basic.duration))
      : null;
  const chapters = extractChapters(info);

  let txInfo;
  try {
    txInfo = await info.getTranscript();
  } catch (err) {
    return classifyThrownError(err, observedState);
  }

  const dominantAfterTx = dominantObservedError(observedState);
  if (dominantAfterTx) return dominantAfterTx;

  let { targetTitle, actualLang } = resolveTranscriptLanguage(language, info, txInfo);
  let selectLangError = null;

  if (targetTitle && txInfo.selectedLanguage !== targetTitle && typeof txInfo.selectLanguage === 'function') {
    try {
      txInfo = await txInfo.selectLanguage(targetTitle);
    } catch (err) {
      const dominantAfterSelect = dominantObservedError(observedState);
      if (dominantAfterSelect) return dominantAfterSelect;

      const fallbackSegments = extractSegmentsFromTxInfo(txInfo);
      if (!fallbackSegments || fallbackSegments.length === 0) {
        return classifyThrownError(err, observedState);
      }
      selectLangError = err;
      actualLang = resolveLangFromSelectedTitle(txInfo.selectedLanguage, info, actualLang);
    }
  }

  const dominantAfterSelect = dominantObservedError(observedState);
  if (dominantAfterSelect) return dominantAfterSelect;

  const segments = extractSegmentsFromTxInfo(txInfo);
  if (segments === null) {
    if (selectLangError) {
      return classifyThrownError(selectLangError, observedState);
    }
    return errorResult('provider_unavailable', 'youtubei.js returned no initial_segments array.', false);
  }

  if (segments.length === 0) {
    if (selectLangError) {
      return classifyThrownError(selectLangError, observedState);
    }
    return errorResult('transcript_empty', 'youtubei.js returned an empty transcript.', false);
  }

  return {
    ok: true,
    data: {
      video_id: videoId,
      title,
      author,
      thumbnail_url: bestThumb,
      duration_seconds: durationSeconds,
      language: actualLang,
      chapters,
      segments,
    },
  };
}

export async function extractPlaylistWithYoutubei(playlistId, deps = {}) {
  const baseFetch = deps.fetch || globalThis.fetch;
  const observedState = createObservedState();
  const wrappedFetch = typeof baseFetch === 'function' ? createInspectingFetch(baseFetch, observedState) : undefined;

  const createInnertube =
    deps.createInnertube ||
    ((opts) =>
      Innertube.create({
        retrieve_player: false,
        generate_session_locally: true,
        enable_session_cache: false,
        ...opts,
      }));

  const createOpts = {
    retrieve_player: false,
    generate_session_locally: true,
    enable_session_cache: false,
    ...(wrappedFetch ? { fetch: wrappedFetch } : {}),
  };

  let yt;
  try {
    yt = await createInnertube(createOpts);
  } catch (err) {
    return classifyThrownError(err, observedState);
  }

  let playlist;
  try {
    playlist = await yt.getPlaylist(playlistId);
  } catch (err) {
    return classifyThrownError(err, observedState);
  }

  const dominant = dominantObservedError(observedState);
  if (dominant) return dominant;

  const title = normalizeWhitespace(playlist?.info?.title?.toString?.() || playlist?.info?.title || '') || playlistId;
  const description = normalizeWhitespace(playlist?.info?.description?.toString?.() || playlist?.info?.description || '');
  const channelTitle = normalizeWhitespace(playlist?.info?.author?.name || '');
  const rawItems = Array.isArray(playlist?.items) ? playlist.items : [];
  const items = [];

  for (const item of rawItems) {
    const videoId = String(item?.id || '').trim();
    if (!/^[A-Za-z0-9_-]{11}$/.test(videoId)) continue;
    const itemTitle = normalizeWhitespace(item?.title?.toString?.() || item?.title?.text || '') || videoId;
    const thumbs = Array.isArray(item?.thumbnails) ? item.thumbnails : [];
    const thumbUrl = thumbs.length > 0 && thumbs[0]?.url
      ? String(thumbs[0].url)
      : `https://i.ytimg.com/vi/${videoId}/hqdefault.jpg`;
    items.push({
      video_id: videoId,
      title: itemTitle,
      position: items.length,
      thumbnail_url: thumbUrl,
    });
  }

  if (items.length === 0) {
    if (observedState.sawVideoUnavailable) {
      return errorResult('video_unavailable', observedState.reason || 'Playlist is unavailable.', false);
    }
    return errorResult('playlist_empty', 'Playlist is empty or has no accessible videos.', false);
  }

  return {
    ok: true,
    data: {
      playlist_id: playlistId,
      title,
      description,
      channel_title: channelTitle,
      items,
    },
  };
}
