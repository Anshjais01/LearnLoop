import { describe, it } from 'node:test';
import assert from 'node:assert/strict';

import Innertube, { Innertube as NamedInnertube, Utils } from 'youtubei.js';
import {
  fetchTranscript,
  YoutubeTranscript,
  YoutubeTranscriptError,
  YoutubeTranscriptTooManyRequestError,
  YoutubeTranscriptVideoUnavailableError,
  YoutubeTranscriptDisabledError,
  YoutubeTranscriptNotAvailableError,
  YoutubeTranscriptNotAvailableLanguageError,
} from 'youtube-transcript';

function mapYoutubeiSegments(initialSegments = []) {
  return initialSegments
    .filter((seg) => seg && seg.type === 'TranscriptSegment' && seg.snippet)
    .map((seg) => {
      const startMs = Number(seg.start_ms);
      const endMs = Number(seg.end_ms);
      const text = seg.snippet.toString().replace(/\s+/g, ' ').trim();
      return {
        text,
        start_time: Number((startMs / 1000).toFixed(3)),
        duration: Number((Math.max(0, endMs - startMs) / 1000).toFixed(3)),
      };
    })
    .filter((seg) => seg.text.length > 0);
}

function mapYoutubeiChapters(videoInfo) {
  const markers =
    videoInfo?.player_overlays?.decorated_player_bar?.player_bar?.markers_map ?? [];
  const chapters = [];
  for (const marker of markers) {
    for (const ch of marker?.value?.chapters ?? []) {
      chapters.push({
        title: ch.title.toString(),
        start_seconds: Math.round(Number(ch.time_range_start_millis) / 1000),
      });
    }
  }
  return chapters;
}

function mapYoutubeiPlayability(statusObj) {
  const status = statusObj?.status;
  const reason = String(statusObj?.reason ?? '').toLowerCase();
  if (status === 'LOGIN_REQUIRED' || reason.includes('age')) {
    return { code: 'age_restricted', retryable: false };
  }
  if (status === 'UNPLAYABLE' && (reason.includes('country') || reason.includes('region'))) {
    return { code: 'region_restricted', retryable: false };
  }
  if (status === 'ERROR' || status === 'UNPLAYABLE') {
    return { code: 'video_unavailable', retryable: false };
  }
  return null;
}

function mapYtTranscriptError(err) {
  if (err instanceof YoutubeTranscriptTooManyRequestError) {
    return { code: 'rate_limited', retryable: false };
  }
  if (err instanceof YoutubeTranscriptVideoUnavailableError) {
    return { code: 'video_unavailable', retryable: false };
  }
  if (
    err instanceof YoutubeTranscriptDisabledError ||
    err instanceof YoutubeTranscriptNotAvailableError
  ) {
    return { code: 'captions_unavailable', retryable: false };
  }
  if (err instanceof YoutubeTranscriptNotAvailableLanguageError) {
    return { code: 'language_unavailable', retryable: false };
  }
  return { code: 'network_error', retryable: true };
}

function mockResponse(body, { status = 200, contentType = 'application/json' } = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ 'content-type': contentType }),
    text: async () => (typeof body === 'string' ? body : JSON.stringify(body)),
    json: async () => (typeof body === 'string' ? JSON.parse(body) : body),
  };
}

describe('NPM export resolution', () => {
  it('resolves youtubei.js ESM exports under Node', () => {
    assert.equal(typeof Innertube.create, 'function');
    assert.equal(Innertube, NamedInnertube);
    assert.equal(typeof Utils.InnertubeError, 'function');
  });

  it('resolves youtube-transcript ESM exports and error classes', () => {
    assert.equal(typeof fetchTranscript, 'function');
    assert.equal(typeof YoutubeTranscript.fetchTranscript, 'function');
    assert.ok(new YoutubeTranscriptTooManyRequestError() instanceof YoutubeTranscriptError);
    assert.ok(new YoutubeTranscriptVideoUnavailableError('abc12345678') instanceof YoutubeTranscriptError);
    assert.ok(new YoutubeTranscriptDisabledError('abc12345678') instanceof YoutubeTranscriptError);
    assert.ok(new YoutubeTranscriptNotAvailableError('abc12345678') instanceof YoutubeTranscriptError);
    assert.ok(
      new YoutubeTranscriptNotAvailableLanguageError('fr', ['en'], 'abc12345678') instanceof
        YoutubeTranscriptError,
    );
  });
});

describe('youtubei.js mocked contract', () => {
  it('maps basic_info, chapters, and TranscriptSegment (skipping headers, ms -> s)', async () => {
    const fakeInfo = {
      playability_status: { status: 'OK', reason: '' },
      basic_info: {
        id: 'abc12345678',
        title: 'Sample Lecture',
        author: 'Sample Channel',
        duration: 120,
        thumbnail: [{ url: 'https://i.ytimg.com/vi/abc12345678/hqdefault.jpg' }],
      },
      player_overlays: {
        decorated_player_bar: {
          player_bar: {
            markers_map: [
              {
                marker_key: 'DESCRIPTION_CHAPTERS',
                value: {
                  chapters: [
                    { title: { toString: () => 'Intro' }, time_range_start_millis: 0 },
                    { title: { toString: () => 'Deep Dive' }, time_range_start_millis: 60500 },
                  ],
                },
              },
            ],
          },
        },
      },
      captions: {
        caption_tracks: [
          { language_code: 'en', name: { toString: () => 'English' } },
        ],
      },
      async getTranscript() {
        return {
          languages: ['English'],
          selectedLanguage: 'English',
          transcript: {
            content: {
              body: {
                initial_segments: [
                  { type: 'TranscriptSectionHeader', text: 'Section 1' },
                  {
                    type: 'TranscriptSegment',
                    start_ms: '1500',
                    end_ms: '5250',
                    snippet: { toString: () => 'Hello   world' },
                  },
                ],
              },
            },
          },
        };
      },
    };

    const tx = await fakeInfo.getTranscript();
    const segments = mapYoutubeiSegments(tx.transcript.content.body.initial_segments);
    const chapters = mapYoutubeiChapters(fakeInfo);

    assert.equal(fakeInfo.basic_info.title, 'Sample Lecture');
    assert.equal(fakeInfo.basic_info.author, 'Sample Channel');
    assert.equal(fakeInfo.basic_info.duration, 120);
    assert.deepEqual(chapters, [
      { title: 'Intro', start_seconds: 0 },
      { title: 'Deep Dive', start_seconds: 61 },
    ]);
    assert.deepEqual(segments, [{ text: 'Hello world', start_time: 1.5, duration: 3.75 }]);
  });

  it('classifies playability errors properly', () => {
    assert.deepEqual(mapYoutubeiPlayability({ status: 'LOGIN_REQUIRED', reason: 'Sign in' }), {
      code: 'age_restricted',
      retryable: false,
    });
    assert.deepEqual(
      mapYoutubeiPlayability({ status: 'UNPLAYABLE', reason: 'Not available in your country' }),
      { code: 'region_restricted', retryable: false },
    );
    assert.deepEqual(mapYoutubeiPlayability({ status: 'ERROR', reason: 'Video unavailable' }), {
      code: 'video_unavailable',
      retryable: false,
    });
    assert.equal(mapYoutubeiPlayability({ status: 'OK', reason: '' }), null);
  });

  it('surfaces missing transcript panel error cleanly', async () => {
    const fakeInfo = {
      playability_status: { status: 'OK', reason: '' },
      async getTranscript() {
        throw new Utils.InnertubeError('Transcript panel not found. Video likely has no transcript.');
      },
    };
    await assert.rejects(() => fakeInfo.getTranscript(), /Transcript panel not found/);
  });
});

describe('youtube-transcript@1.3.1 mocked contract & unit detection', () => {
  it('returns milliseconds for srv3 XML (<p t="ms" d="ms">)', async () => {
    let detectedUnit = 'unknown';
    const srv3Xml =
      '<?xml version="1.0"?><timedtext><body><p t="1500" d="2500"><s>Hello </s><s>srv3</s></p></body></timedtext>';

    const fakeFetch = async (url) => {
      if (String(url).includes('/youtubei/v1/player')) {
        return mockResponse({
          captions: {
            playerCaptionsTracklistRenderer: {
              captionTracks: [
                { languageCode: 'en', baseUrl: 'https://www.youtube.com/api/timedtext?v=abc' },
              ],
            },
          },
        });
      }
      if (String(url).includes('timedtext')) {
        detectedUnit = /<p\s+t="\d+"/.test(srv3Xml) ? 'ms' : 's';
        return mockResponse(srv3Xml, { contentType: 'text/xml' });
      }
      throw new Error(`Unexpected URL: ${url}`);
    };

    const rows = await fetchTranscript('abc12345678', { lang: 'en', fetch: fakeFetch });
    assert.equal(detectedUnit, 'ms');
    assert.deepEqual(rows, [{ text: 'Hello srv3', offset: 1500, duration: 2500, lang: 'en' }]);
  });

  it('returns seconds for classic XML (<text start="s" dur="s">)', async () => {
    let detectedUnit = 'unknown';
    const classicXml =
      '<?xml version="1.0"?><transcript><text start="1.5" dur="2.5">Hello &amp; world</text></transcript>';

    const fakeFetch = async (url) => {
      if (String(url).includes('/youtubei/v1/player')) {
        return mockResponse({
          captions: {
            playerCaptionsTracklistRenderer: {
              captionTracks: [
                { languageCode: 'en', baseUrl: 'https://www.youtube.com/api/timedtext?v=abc' },
              ],
            },
          },
        });
      }
      if (String(url).includes('timedtext')) {
        detectedUnit = /<p\s+t="\d+"/.test(classicXml) ? 'ms' : 's';
        return mockResponse(classicXml, { contentType: 'text/xml' });
      }
      throw new Error(`Unexpected URL: ${url}`);
    };

    const rows = await fetchTranscript('abc12345678', { lang: 'en', fetch: fakeFetch });
    assert.equal(detectedUnit, 's');
    assert.deepEqual(rows, [{ text: 'Hello & world', offset: 1.5, duration: 2.5, lang: 'en' }]);
  });

  it('throws YoutubeTranscriptTooManyRequestError on recaptcha HTML page', async () => {
    const fakeFetch = async (url) => {
      if (String(url).includes('/youtubei/v1/player')) {
        return mockResponse({}, { status: 429 });
      }
      return mockResponse('<div class="g-recaptcha"></div>', { contentType: 'text/html' });
    };

    await assert.rejects(
      () => fetchTranscript('abc12345678', { fetch: fakeFetch }),
      (err) => {
        assert.deepEqual(mapYtTranscriptError(err), { code: 'rate_limited', retryable: false });
        return err instanceof YoutubeTranscriptTooManyRequestError;
      },
    );
  });

  it('throws YoutubeTranscriptVideoUnavailableError when playabilityStatus is absent', async () => {
    const fakeFetch = async (url) => {
      if (String(url).includes('/youtubei/v1/player')) {
        return mockResponse({}, { status: 404 });
      }
      return mockResponse('<html><body>Not found</body></html>', { contentType: 'text/html' });
    };

    await assert.rejects(
      () => fetchTranscript('abc12345678', { fetch: fakeFetch }),
      (err) => {
        assert.deepEqual(mapYtTranscriptError(err), {
          code: 'video_unavailable',
          retryable: false,
        });
        return err instanceof YoutubeTranscriptVideoUnavailableError;
      },
    );
  });

  it('throws YoutubeTranscriptDisabledError when captionTracks are empty', async () => {
    const html =
      '<script>var ytInitialPlayerResponse = {"playabilityStatus":{"status":"OK"}};</script>';
    const fakeFetch = async (url) => {
      if (String(url).includes('/youtubei/v1/player')) {
        return mockResponse({ playabilityStatus: { status: 'OK' } });
      }
      return mockResponse(html, { contentType: 'text/html' });
    };

    await assert.rejects(
      () => fetchTranscript('abc12345678', { fetch: fakeFetch }),
      (err) => {
        assert.deepEqual(mapYtTranscriptError(err), {
          code: 'captions_unavailable',
          retryable: false,
        });
        return err instanceof YoutubeTranscriptDisabledError;
      },
    );
  });

  it('throws YoutubeTranscriptNotAvailableLanguageError on exact lang mismatch', async () => {
    const fakeFetch = async (url) => {
      if (String(url).includes('/youtubei/v1/player')) {
        return mockResponse({
          captions: {
            playerCaptionsTracklistRenderer: {
              captionTracks: [
                { languageCode: 'en-US', baseUrl: 'https://www.youtube.com/api/timedtext?v=abc' },
              ],
            },
          },
        });
      }
      const html =
        '<script>var ytInitialPlayerResponse = {"playabilityStatus":{"status":"OK"},"captions":{"playerCaptionsTracklistRenderer":{"captionTracks":[{"languageCode":"en-US","baseUrl":"https://www.youtube.com/api/timedtext?v=abc"}]}}};</script>';
      return mockResponse(html, { contentType: 'text/html' });
    };

    await assert.rejects(
      () => fetchTranscript('abc12345678', { lang: 'en', fetch: fakeFetch }),
      (err) => {
        assert.deepEqual(mapYtTranscriptError(err), {
          code: 'language_unavailable',
          retryable: false,
        });
        return err instanceof YoutubeTranscriptNotAvailableLanguageError;
      },
    );
  });
});
