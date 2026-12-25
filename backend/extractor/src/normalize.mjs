const VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const PLAYLIST_ID_RE = /^[A-Za-z0-9_-]{2,128}$/;
const LANGUAGE_RE = /^[a-z]{2,3}(-[A-Za-z]{2,4})?$/;
const ALLOWED_STRATEGIES = new Set(['youtubei', 'youtube_transcript', 'youtubei_playlist']);

export function validateRequest(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    return {
      ok: false,
      error: {
        code: 'invalid_request',
        message: 'Request payload must be a JSON object.',
        retryable: false,
      },
    };
  }

  const strategy = typeof raw.strategy === 'string' ? raw.strategy.trim() : '';
  if (!ALLOWED_STRATEGIES.has(strategy)) {
    return {
      ok: false,
      error: {
        code: 'invalid_strategy',
        message: `Unsupported extraction strategy: ${strategy || '(empty)'}.`,
        retryable: false,
      },
    };
  }

  if (strategy === 'youtubei_playlist') {
    const playlistId = typeof raw.playlist_id === 'string' ? raw.playlist_id.trim() : '';
    if (!PLAYLIST_ID_RE.test(playlistId)) {
      return {
        ok: false,
        error: {
          code: 'invalid_playlist_id',
          message: 'playlist_id must be a valid YouTube playlist identifier.',
          retryable: false,
        },
      };
    }
    return {
      ok: true,
      request: {
        playlist_id: playlistId,
        strategy,
        language: 'en',
      },
    };
  }

  const videoId = typeof raw.video_id === 'string' ? raw.video_id.trim() : '';
  if (!VIDEO_ID_RE.test(videoId)) {
    return {
      ok: false,
      error: {
        code: 'invalid_video_id',
        message: 'video_id must be an 11-character YouTube video identifier.',
        retryable: false,
      },
    };
  }

  const rawLang =
    raw.language === undefined || raw.language === null || raw.language === ''
      ? 'en'
      : String(raw.language).trim();
  const normalizedLang = rawLang.toLowerCase();
  if (!LANGUAGE_RE.test(normalizedLang)) {
    return {
      ok: false,
      error: {
        code: 'invalid_language',
        message: 'language must be a valid ISO code (e.g. en, en-US, es).',
        retryable: false,
      },
    };
  }

  return {
    ok: true,
    request: {
      video_id: videoId,
      strategy,
      language: normalizedLang,
    },
  };
}

export function decodeHtmlEntities(input) {
  if (typeof input !== 'string') return '';
  return input
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&apos;/g, "'")
    .replace(/&nbsp;/g, ' ')
    .replace(/&#x([0-9a-fA-F]+);/g, (_, hex) => {
      const code = Number.parseInt(hex, 16);
      return Number.isFinite(code) && code >= 0 && code <= 0x10ffff
        ? String.fromCodePoint(code)
        : '';
    })
    .replace(/&#(\d+);/g, (_, dec) => {
      const code = Number.parseInt(dec, 10);
      return Number.isFinite(code) && code >= 0 && code <= 0x10ffff
        ? String.fromCodePoint(code)
        : '';
    });
}

export function normalizeWhitespace(input) {
  if (typeof input !== 'string') return '';
  return input.replace(/[\r\n\t]+/g, ' ').replace(/\s+/g, ' ').trim();
}

export function round3(value) {
  return Math.round(value * 1000) / 1000;
}

export function normalizeSegments(rawSegments, unit = 's') {
  if (!Array.isArray(rawSegments)) return [];
  const scale = unit === 'ms' ? 0.001 : 1;
  const cleaned = [];

  for (let i = 0; i < rawSegments.length; i += 1) {
    const seg = rawSegments[i];
    if (!seg || typeof seg !== 'object') continue;
    const text = normalizeWhitespace(decodeHtmlEntities(String(seg.text ?? '')));
    if (!text) continue;

    const rawStart = Number(seg.start_time);
    const rawDuration = seg.duration === undefined || seg.duration === null ? 0 : Number(seg.duration);
    if (!Number.isFinite(rawStart) || rawStart < 0) continue;

    const startTime = round3(rawStart * scale);
    const duration =
      Number.isFinite(rawDuration) && rawDuration > 0 ? round3(rawDuration * scale) : 0;

    cleaned.push({
      _idx: i,
      text,
      start_time: startTime,
      duration,
    });
  }

  cleaned.sort((a, b) => a.start_time - b.start_time || a._idx - b._idx);
  return cleaned.map(({ text, start_time, duration }) => ({ text, start_time, duration }));
}

export function detectXmlUnit(xmlText) {
  if (typeof xmlText !== 'string') return 's';
  if (/<p\s+[^>]*t="\d+"/.test(xmlText)) return 'ms';
  return 's';
}

export function errorResult(code, message, retryable = false) {
  return {
    ok: false,
    error: {
      code,
      message: String(message || code).slice(0, 400),
      retryable: Boolean(retryable),
    },
  };
}
