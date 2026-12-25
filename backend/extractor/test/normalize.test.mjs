import { describe, it } from 'node:test';
import assert from 'node:assert/strict';

import {
  decodeHtmlEntities,
  detectXmlUnit,
  normalizeSegments,
  validateRequest,
} from '../src/normalize.mjs';
import { extractWithYoutubei } from '../src/youtubei.mjs';
import { extractWithYtTranscript } from '../src/ytTranscript.mjs';
import { Utils } from 'youtubei.js';

function mockResponse(body, { status = 200, contentType = 'application/json' } = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: new Headers({ 'content-type': contentType }),
    text: async () => (typeof body === 'string' ? body : JSON.stringify(body)),
    json: async () => (typeof body === 'string' ? JSON.parse(body) : body),
  };
}

describe('normalize helpers', () => {
  it('validates requests and rejects invalid video IDs / strategies / languages', () => {
    const ok = validateRequest({ video_id: '0sOvCWFmrtA', strategy: 'youtubei', language: 'EN' });
    assert.equal(ok.ok, true);
    assert.deepEqual(ok.request, {
      video_id: '0sOvCWFmrtA',
      strategy: 'youtubei',
      language: 'en',
    });

    assert.equal(validateRequest({ video_id: 'bad;rm -rf', strategy: 'youtubei' }).ok, false);
    assert.equal(validateRequest({ video_id: '0sOvCWFmrtA', strategy: 'shell' }).ok, false);
    assert.equal(
      validateRequest({ video_id: '0sOvCWFmrtA', strategy: 'youtubei', language: '../../etc' }).ok,
      false,
    );
  });

  it('decodes HTML entities and normalizes/sorts segments accurately', () => {
    assert.equal(decodeHtmlEntities('A &amp; B &#39;C&#39; &#x21;'), "A & B 'C' !");
    const segs = normalizeSegments(
      [
        { text: 'Second', start_time: 5000, duration: 2500 },
        { text: '   ', start_time: 1000, duration: 500 },
        { text: 'First\nline', start_time: 1250, duration: 1500 },
      ],
      'ms',
    );
    assert.deepEqual(segs, [
      { text: 'First line', start_time: 1.25, duration: 1.5 },
      { text: 'Second', start_time: 5, duration: 2.5 },
    ]);
  });

  it('detects srv3 ms vs classic s XML units unambiguously', () => {
    assert.equal(detectXmlUnit('<timedtext><body><p t="1000" d="500">Hi</p></body></timedtext>'), 'ms');
    assert.equal(detectXmlUnit('<transcript><text start="1.0" dur="0.5">Hi</text></transcript>'), 's');
  });
});

describe('extractWithYoutubei', () => {
  it('extracts metadata, chapters, selects display-name language, and converts ms -> s', async () => {
    let selectedLang = null;
    const fakeInfo = {
      playability_status: { status: 'OK', reason: '' },
      basic_info: {
        id: 'abc12345678',
        title: 'Intro to Systems',
        author: 'CS Lab',
        duration: 300,
        thumbnail: [{ url: 'https://i.ytimg.com/vi/abc12345678/hqdefault.jpg' }],
      },
      player_overlays: {
        decorated_player_bar: {
          player_bar: {
            markers_map: [
              {
                value: {
                  chapters: [
                    { title: { toString: () => 'Part 2' }, time_range_start_millis: 120000 },
                    { title: { toString: () => 'Part 1' }, time_range_start_millis: 0 },
                  ],
                },
              },
            ],
          },
        },
      },
      captions: {
        caption_tracks: [
          { language_code: 'es', name: { toString: () => 'Spanish' } },
          { language_code: 'en-US', name: { toString: () => 'English (United States)' } },
        ],
      },
      async getTranscript() {
        return {
          languages: ['Spanish', 'English (United States)'],
          selectedLanguage: 'Spanish',
          async selectLanguage(title) {
            selectedLang = title;
            return {
              languages: ['Spanish', 'English (United States)'],
              selectedLanguage: title,
              transcript: {
                content: {
                  body: {
                    initial_segments: [
                      { type: 'TranscriptSectionHeader', text: 'Header' },
                      {
                        type: 'TranscriptSegment',
                        start_ms: '1000',
                        end_ms: '4500',
                        snippet: { toString: () => 'Welcome everyone' },
                      },
                    ],
                  },
                },
              },
            };
          },
        };
      },
    };

    const res = await extractWithYoutubei('abc12345678', 'en', {
      createInnertube: async () => ({ getInfo: async () => fakeInfo }),
    });

    assert.equal(selectedLang, 'English (United States)');
    assert.equal(res.ok, true);
    assert.equal(res.data.language, 'en-us');
    assert.equal(res.data.duration_seconds, 300);
    assert.deepEqual(res.data.chapters, [
      { title: 'Part 1', start_seconds: 0 },
      { title: 'Part 2', start_seconds: 120 },
    ]);
    assert.deepEqual(res.data.segments, [
      { text: 'Welcome everyone', start_time: 1, duration: 3.5 },
    ]);
  });

  it('classifies thrown InnertubeError on unavailable video', async () => {
    const res = await extractWithYoutubei('abc12345678', 'en', {
      createInnertube: async () => ({
        getInfo: async () => {
          throw new Utils.InnertubeError('This video is unavailable', {
            status: 'ERROR',
            reason: 'Private video',
          });
        },
      }),
    });
    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'video_unavailable');
    assert.equal(res.error.retryable, false);
  });

  it('classifies missing transcript panel as captions_unavailable', async () => {
    const res = await extractWithYoutubei('abc12345678', 'en', {
      createInnertube: async () => ({
        getInfo: async () => ({
          playability_status: { status: 'OK' },
          basic_info: { title: 'Silent Video' },
          async getTranscript() {
            throw new Utils.InnertubeError('Transcript panel not found. Video likely has no transcript.');
          },
        }),
      }),
    });
    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'captions_unavailable');
  });
});

describe('extractWithYtTranscript', () => {
  it('converts srv3 XML timestamps from ms to s automatically', async () => {
    const srv3Xml = '<timedtext><body><p t="2000" d="3500"><s>Hello </s><s>world</s></p></body></timedtext>';
    const fakeFetch = async (url) => {
      if (String(url).includes('/youtubei/v1/player')) {
        return mockResponse({
          captions: {
            playerCaptionsTracklistRenderer: {
              captionTracks: [{ languageCode: 'en', baseUrl: 'https://www.youtube.com/api/timedtext?v=abc' }],
            },
          },
        });
      }
      return mockResponse(srv3Xml, { contentType: 'text/xml' });
    };

    const res = await extractWithYtTranscript('abc12345678', 'en', { fetch: fakeFetch });
    assert.equal(res.ok, true);
    assert.deepEqual(res.data.segments, [{ text: 'Hello world', start_time: 2, duration: 3.5 }]);
  });

  it('keeps classic XML timestamps in seconds', async () => {
    const classicXml = '<transcript><text start="2.25" dur="1.75">Hi &amp; bye</text></transcript>';
    const fakeFetch = async (url) => {
      if (String(url).includes('/youtubei/v1/player')) {
        return mockResponse({
          captions: {
            playerCaptionsTracklistRenderer: {
              captionTracks: [{ languageCode: 'en', baseUrl: 'https://www.youtube.com/api/timedtext?v=abc' }],
            },
          },
        });
      }
      return mockResponse(classicXml, { contentType: 'text/xml' });
    };

    const res = await extractWithYtTranscript('abc12345678', 'en', { fetch: fakeFetch });
    assert.equal(res.ok, true);
    assert.deepEqual(res.data.segments, [{ text: 'Hi & bye', start_time: 2.25, duration: 1.75 }]);
  });

  it('retries with prefix language match (en -> en-US)', async () => {
    const classicXml = '<transcript><text start="0" dur="2">Hello US</text></transcript>';
    const fakeFetch = async (url) => {
      if (String(url).includes('/youtubei/v1/player')) {
        return mockResponse({
          captions: {
            playerCaptionsTracklistRenderer: {
              captionTracks: [{ languageCode: 'en-US', baseUrl: 'https://www.youtube.com/api/timedtext?v=abc' }],
            },
          },
        });
      }
      return mockResponse(classicXml, { contentType: 'text/xml' });
    };

    const res = await extractWithYtTranscript('abc12345678', 'en', { fetch: fakeFetch });
    assert.equal(res.ok, true);
    assert.equal(res.data.language, 'en-us');
    assert.deepEqual(res.data.segments, [{ text: 'Hello US', start_time: 0, duration: 2 }]);
  });

  it('captures HTTP 429 swallowed by youtube-transcript InnerTube path as rate_limited', async () => {
    const fakeFetch = async (url) => {
      if (String(url).includes('/youtubei/v1/player')) {
        return mockResponse({}, { status: 429 });
      }
      return mockResponse('<script>var ytInitialPlayerResponse = {"playabilityStatus":{"status":"OK"}};</script>', {
        contentType: 'text/html',
      });
    };

    const res = await extractWithYtTranscript('abc12345678', 'en', { fetch: fakeFetch });
    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'rate_limited');
    assert.equal(res.error.retryable, false);
  });
});
