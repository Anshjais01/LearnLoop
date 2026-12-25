import Innertube, { Utils } from 'youtubei.js';
import { errorResult, normalizeSegments, normalizeWhitespace } from './normalize.mjs';

function classifyPlayability(playability) {
  if (!playability || typeof playability !== 'object') return null;
  const status = String(playability.status || '').toUpperCase();
  const reason = String(playability.reason || '').toLowerCase();

  if (status === 'OK' || status === '') return null;

  if (
    status === 'LOGIN_REQUIRED' ||
    reason.includes('sign in to confirm your age') ||
    reason.includes('age-restricted') ||
    reason.includes('confirm your age')
  ) {
    if (reason.includes('not a bot') || reason.includes('unusual traffic')) {
      return errorResult('bot_check', playability.reason || 'YouTube requested bot verification.', false);
    }
    return errorResult(
      'age_restricted',
      playability.reason || 'Video requires sign-in or age verification.',
      false,
    );
  }

  if (
    status === 'UNPLAYABLE' &&
    (reason.includes('country') ||
      reason.includes('region') ||
      reason.includes('not available in your'))
  ) {
    return errorResult(
      'region_restricted',
      playability.reason || 'Video is not available in this region.',
      false,
    );
  }

  if (reason.includes('private') || reason.includes('removed') || reason.includes('terminated')) {
    return errorResult('video_unavailable', playability.reason || 'Video is unavailable.', false);
  }

  if (status === 'ERROR' || status === 'UNPLAYABLE') {
    return errorResult('video_unavailable', playability.reason || 'Video is unavailable.', false);
  }

  return null;
}

function classifyThrownError(err) {
  const msg = String(err?.message || err || '');
  const lower = msg.toLowerCase();

  if (
    lower.includes('transcript panel not found') ||
    lower.includes('engagement panels not found') ||
    lower.includes('likely has no transcript') ||
    lower.includes('transcript continuation not found') ||
    lower.includes('no transcript')
  ) {
    return errorResult('captions_unavailable', 'No transcript panel available for this video.', false);
  }

  if (lower.includes('not a bot') || lower.includes('captcha') || lower.includes('unusual traffic')) {
    return errorResult('bot_check', 'YouTube requested bot verification.', false);
  }

  if (lower.includes('429') || lower.includes('too many requests') || lower.includes('rate limit')) {
    return errorResult('rate_limited', 'YouTube rate limited this request.', false);
  }

  if (lower.includes('page needs to be reloaded') || lower.includes('reload')) {
    return errorResult('network_error', msg || 'YouTube requested a page reload.', true);
  }

  if (
    lower.includes('this video is unavailable') ||
    lower.includes('video unavailable') ||
    lower.includes('private video')
  ) {
    return errorResult('video_unavailable', 'Video is unavailable or private.', false);
  }

  if (lower.includes('age') && lower.includes('sign in')) {
    return errorResult('age_restricted', 'Video is age-restricted.', false);
  }

  if (lower.includes('country') || lower.includes('region')) {
    return errorResult('region_restricted', 'Video is region-restricted.', false);
  }

  if (
    lower.includes('timeout') ||
    lower.includes('timed out') ||
    lower.includes('aborted') ||
    lower.includes('etimedout')
  ) {
    return errorResult('timeout', 'Request to YouTube timed out.', true);
  }

  if (
    lower.includes('fetch failed') ||
    lower.includes('econnreset') ||
    lower.includes('enotfound') ||
    lower.includes('eai_again') ||
    lower.includes('network')
  ) {
    return errorResult('network_error', 'Network error contacting YouTube.', true);
  }

  if (err instanceof Utils.InnertubeError) {
    const infoStatus = err?.info?.status;
    if (infoStatus) {
      const mapped = classifyPlayability(err.info);
      if (mapped) return mapped;
    }
    return errorResult('video_unavailable', msg || 'YouTube InnerTube error.', false);
  }

  return errorResult('network_error', msg || 'Unexpected youtubei.js error.', true);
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

export async function extractWithYoutubei(videoId, language = 'en', deps = {}) {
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

  let innertube;
  let info;
  try {
    innertube = await createInnertube({});
    info = await innertube.getInfo(videoId);
  } catch (err) {
    return classifyThrownError(err);
  }

  const playabilityErr = classifyPlayability(info?.playability_status);
  if (playabilityErr) return playabilityErr;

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
    return classifyThrownError(err);
  }

  const { targetTitle, actualLang } = resolveTranscriptLanguage(language, info, txInfo);
  if (targetTitle && txInfo.selectedLanguage !== targetTitle && typeof txInfo.selectLanguage === 'function') {
    try {
      txInfo = await txInfo.selectLanguage(targetTitle);
    } catch {
      // Fall back to the already-selected transcript track if switching fails.
    }
  }

  const rawInitial = txInfo?.transcript?.content?.body?.initial_segments;
  if (!Array.isArray(rawInitial)) {
    return errorResult('malformed_response', 'youtubei.js returned no initial_segments array.', false);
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

  const segments = normalizeSegments(mapped, 'ms');
  if (segments.length === 0) {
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

export async function extractPlaylistWithYoutubei(playlistId) {
  let yt;
  try {
    yt = await Innertube.create({ retrieve_player: false });
  } catch (err) {
    return classifyThrownError(err);
  }

  let playlist;
  try {
    playlist = await yt.getPlaylist(playlistId);
  } catch (err) {
    return classifyThrownError(err);
  }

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
