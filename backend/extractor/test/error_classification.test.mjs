import { describe, it } from 'node:test';
import assert from 'node:assert/strict';

import { Utils } from 'youtubei.js';
import {
  YoutubeTranscriptDisabledError,
  YoutubeTranscriptNotAvailableError,
  YoutubeTranscriptNotAvailableLanguageError,
  YoutubeTranscriptTooManyRequestError,
  YoutubeTranscriptVideoUnavailableError,
} from 'youtube-transcript';

import {
  classifyPlayability,
  classifyThrownError,
  extractPlaylistWithYoutubei,
  extractWithYoutubei,
} from '../src/youtubei.mjs';
import { extractWithYtTranscript, mapYtTranscriptError } from '../src/ytTranscript.mjs';

function mockResponse(
  body,
  {
    status = 200,
    statusText = status === 200 ? 'OK' : 'Error',
    url = '',
    redirected = false,
    contentType = 'application/json',
    withClone = false,
  } = {},
) {
  const textBody = typeof body === 'string' ? body : JSON.stringify(body);
  const resp = {
    ok: status >= 200 && status < 300,
    status,
    statusText,
    url,
    redirected,
    headers: new Headers({ 'content-type': contentType }),
    text: async () => textBody,
    json: async () => JSON.parse(textBody),
  };
  if (withClone) {
    resp.clone = () => mockResponse(textBody, { status, statusText, url, redirected, contentType, withClone: false });
  }
  return resp;
}

function makeFakeYoutubeiInfo(overrides = {}) {
  return {
    playability_status: { status: 'OK', reason: '' },
    basic_info: {
      id: 'abc12345678',
      title: 'Test Video',
      author: 'Test Author',
      duration: 60,
      thumbnail: [{ url: 'https://i.ytimg.com/vi/abc12345678/hqdefault.jpg' }],
    },
    captions: {
      caption_tracks: [{ language_code: 'en', name: { toString: () => 'English' } }],
    },
    async getTranscript() {
      return {
        languages: ['English'],
        selectedLanguage: 'English',
        transcript: {
          content: {
            body: {
              initial_segments: [
                {
                  type: 'TranscriptSegment',
                  start_ms: '0',
                  end_ms: '2500',
                  snippet: { toString: () => 'Hello world' },
                },
              ],
            },
          },
        },
      };
    },
    ...overrides,
  };
}

describe('youtubei.mjs classifyPlayability', () => {
  it('returns null for OK or empty playability status', () => {
    assert.equal(classifyPlayability({ status: 'OK', reason: '' }), null);
    assert.equal(classifyPlayability({ status: '' }), null);
    assert.equal(classifyPlayability(null), null);
  });

  it('classifies bot_check for LOGIN_REQUIRED variants', () => {
    const reasons = [
      "Sign in to confirm you're not a bot",
      'Unusual traffic detected from your network',
      'The page needs to be reloaded.',
      'Please complete reCAPTCHA to continue',
      'Automated requests detected',
      'Missing PO token for request',
      'Sign in to confirm your identity',
      'Verify you are human',
      '',
    ];
    for (const reason of reasons) {
      const res = classifyPlayability({ status: 'LOGIN_REQUIRED', reason });
      assert.equal(res.ok, false);
      assert.equal(res.error.code, 'bot_check', `Expected bot_check for reason: ${reason}`);
      assert.equal(res.error.retryable, false);
    }
  });

  it('classifies ip_blocked for explicit IP/cloud-provider block reasons', () => {
    for (const reason of [
      'Your IP address has been blocked by YouTube.',
      'Requests from this IP are blocked',
      'Blocked cloud provider IP range',
    ]) {
      const res = classifyPlayability({ status: 'ERROR', reason });
      assert.equal(res.error.code, 'ip_blocked', `Expected ip_blocked for reason: ${reason}`);
      assert.equal(res.error.retryable, false);
    }
  });

  it('classifies geo_restricted', () => {
    for (const reason of [
      'The uploader has not made this video available in your country.',
      'Geo-restricted content',
      'Not available in this region',
    ]) {
      const res = classifyPlayability({ status: 'UNPLAYABLE', reason });
      assert.equal(res.error.code, 'geo_restricted', `Expected geo_restricted for reason: ${reason}`);
    }
  });

  it('classifies unsupported_video and age_restricted', () => {
    assert.equal(
      classifyPlayability({ status: 'LIVE_STREAM_OFFLINE', reason: 'Live event will begin in 2 hours' }).error.code,
      'unsupported_video',
    );
    assert.equal(
      classifyPlayability({ status: 'UNPLAYABLE', reason: 'Premieres in 30 minutes' }).error.code,
      'unsupported_video',
    );
    assert.equal(
      classifyPlayability({ status: 'UNPLAYABLE', reason: "Join this channel to get access to members-only content" }).error.code,
      'unsupported_video',
    );
    assert.equal(
      classifyPlayability({ status: 'UNPLAYABLE', reason: 'This video requires payment (DRM protected)' }).error.code,
      'unsupported_video',
    );
    assert.equal(
      classifyPlayability({ status: 'LOGIN_REQUIRED', reason: 'Sign in to confirm your age' }).error.code,
      'age_restricted',
    );
  });

  it('classifies video_unavailable for deleted/private/terminated/removed', () => {
    for (const reason of ['Private video', 'This video has been removed by the uploader', 'Account terminated', 'Deleted video']) {
      const res = classifyPlayability({ status: 'ERROR', reason });
      assert.equal(res.error.code, 'video_unavailable');
    }
  });
});

describe('youtubei.mjs classifyThrownError', () => {
  it('classifies timeout, network_error, and defaults unknown errors to provider_unavailable', () => {
    const abortErr = new Error('The operation was aborted');
    abortErr.name = 'AbortError';
    assert.equal(classifyThrownError(abortErr).error.code, 'timeout');
    assert.equal(classifyThrownError(abortErr).error.retryable, true);

    assert.equal(classifyThrownError(new Error('fetch failed')).error.code, 'network_error');
    assert.equal(classifyThrownError(new Error('fetch failed')).error.retryable, true);

    const dnsErr = new Error('getaddrinfo failed');
    dnsErr.code = 'ENOTFOUND';
    assert.equal(classifyThrownError(dnsErr).error.code, 'network_error');

    const unknownErr = new Error('Cannot read properties of undefined (reading foo)');
    const unknownRes = classifyThrownError(unknownErr);
    assert.equal(unknownRes.error.code, 'provider_unavailable');
    assert.equal(unknownRes.error.retryable, false);

    const unknownInnertube = new Utils.InnertubeError('Unexpected parser mismatch');
    assert.equal(classifyThrownError(unknownInnertube).error.code, 'provider_unavailable');
  });

  it('classifies reload, recaptcha, automated, po token, 403, consent, 429', () => {
    assert.equal(classifyThrownError(new Error('The page needs to be reloaded.')).error.code, 'bot_check');
    assert.equal(classifyThrownError(new Error('reCAPTCHA required')).error.code, 'bot_check');
    assert.equal(classifyThrownError(new Error('Automated query detected')).error.code, 'bot_check');
    assert.equal(classifyThrownError(new Error('Invalid PO token')).error.code, 'bot_check');
    assert.equal(classifyThrownError(new Error('Redirected to consent.youtube.com')).error.code, 'bot_check');
    assert.equal(classifyThrownError(new Error('HTTP 403 Forbidden')).error.code, 'ip_blocked');
    assert.equal(classifyThrownError(new Error('IP block detected on datacenter')).error.code, 'ip_blocked');
    assert.equal(classifyThrownError(new Error('HTTP 429 Too Many Requests')).error.code, 'rate_limited');
  });

  it('overrides transcript panel not found when sawBotCheck / sawIpBlocked / sawRateLimited fired', () => {
    const panelErr = new Utils.InnertubeError('Transcript panel not found. Video likely has no transcript.');
    assert.equal(classifyThrownError(panelErr, { sawIpBlocked: true }).error.code, 'ip_blocked');
    assert.equal(classifyThrownError(panelErr, { sawBotCheck: true }).error.code, 'bot_check');
    assert.equal(classifyThrownError(panelErr, { sawRateLimited: true }).error.code, 'rate_limited');
    assert.equal(classifyThrownError(panelErr, { sawGeoRestricted: true }).error.code, 'geo_restricted');
    assert.equal(classifyThrownError(panelErr, { sawUnsupportedVideo: true }).error.code, 'unsupported_video');
    assert.equal(classifyThrownError(panelErr, {}).error.code, 'captions_unavailable');
  });
});

describe('extractWithYoutubei wrapped fetch & edge cases', () => {
  it('passes generate_session_locally=true, enable_session_cache=false, and wrapped fetch', async () => {
    let capturedOpts = null;
    const res = await extractWithYoutubei('abc12345678', 'en', {
      fetch: async () => mockResponse({ ok: true }),
      createInnertube: async (opts) => {
        capturedOpts = opts;
        return { getInfo: async () => makeFakeYoutubeiInfo() };
      },
    });

    assert.equal(res.ok, true);
    assert.equal(capturedOpts.generate_session_locally, true);
    assert.equal(capturedOpts.enable_session_cache, false);
    assert.equal(typeof capturedOpts.fetch, 'function');
    assert.equal(res.data.segments[0].text, 'Hello world');
  });

  it('overrides downstream transcript panel not found when wrapped fetch saw HTTP 403 /sorry/', async () => {
    const res = await extractWithYoutubei('abc12345678', 'en', {
      fetch: async () =>
        mockResponse('<html>Access denied</html>', {
          status: 403,
          url: 'https://www.google.com/sorry/index?continue=https://www.youtube.com/watch?v=abc12345678',
          redirected: true,
          contentType: 'text/html',
        }),
      createInnertube: async (opts) => ({
        getInfo: async () => {
          await opts.fetch('https://www.youtube.com/youtubei/v1/player');
          return makeFakeYoutubeiInfo({
            async getTranscript() {
              throw new Utils.InnertubeError('Transcript panel not found.');
            },
          });
        },
      }),
    });

    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'ip_blocked');
  });

  it('overrides downstream transcript panel not found when wrapped fetch saw consent.youtube.com redirect', async () => {
    const res = await extractWithYoutubei('abc12345678', 'en', {
      fetch: async () =>
        mockResponse('<html>consent</html>', {
          status: 200,
          url: 'https://consent.youtube.com/m?continue=https://www.youtube.com/watch?v=abc12345678',
          redirected: true,
          contentType: 'text/html',
        }),
      createInnertube: async (opts) => ({
        getInfo: async () => {
          await opts.fetch('https://www.youtube.com/watch?v=abc12345678');
          return makeFakeYoutubeiInfo({
            async getTranscript() {
              throw new Utils.InnertubeError('Transcript panel not found.');
            },
          });
        },
      }),
    });

    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'bot_check');
  });

  it('overrides downstream transcript panel not found when wrapped fetch saw HTTP 429', async () => {
    const res = await extractWithYoutubei('abc12345678', 'en', {
      fetch: async () => mockResponse({ error: { message: 'Too Many Requests' } }, { status: 429 }),
      createInnertube: async (opts) => ({
        getInfo: async () => {
          await opts.fetch('https://www.youtube.com/youtubei/v1/player');
          return makeFakeYoutubeiInfo({
            async getTranscript() {
              throw new Utils.InnertubeError('Transcript panel not found.');
            },
          });
        },
      }),
    });

    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'rate_limited');
  });

  it('uses resp.clone() when available without consuming caller response body', async () => {
    let wrappedResp = null;
    const res = await extractWithYoutubei('abc12345678', 'en', {
      fetch: async () =>
        mockResponse(
          { playabilityStatus: { status: 'OK' } },
          {
            status: 200,
            statusText: 'OK',
            url: 'https://www.youtube.com/youtubei/v1/player',
            redirected: false,
            withClone: true,
          },
        ),
      createInnertube: async (opts) => ({
        getInfo: async () => {
          wrappedResp = await opts.fetch('https://www.youtube.com/youtubei/v1/player');
          const json = await wrappedResp.json();
          assert.equal(json.playabilityStatus.status, 'OK');
          return makeFakeYoutubeiInfo();
        },
      }),
    });

    assert.equal(res.ok, true);
    assert.equal(wrappedResp.url, 'https://www.youtube.com/youtubei/v1/player');
    assert.equal(wrappedResp.statusText, 'OK');
  });

  it('does not swallow selectLanguage error when no usable transcript remains', async () => {
    const res = await extractWithYoutubei('abc12345678', 'en', {
      createInnertube: async () => ({
        getInfo: async () =>
          makeFakeYoutubeiInfo({
            captions: {
              caption_tracks: [
                { language_code: 'es', name: { toString: () => 'Spanish' } },
                { language_code: 'en', name: { toString: () => 'English' } },
              ],
            },
            async getTranscript() {
              return {
                languages: ['Spanish', 'English'],
                selectedLanguage: 'Spanish',
                async selectLanguage() {
                  throw new Error('The page needs to be reloaded.');
                },
              };
            },
          }),
      }),
    });

    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'bot_check');
  });

  it('returns provider_unavailable when initial_segments is malformed', async () => {
    const res = await extractWithYoutubei('abc12345678', 'en', {
      createInnertube: async () => ({
        getInfo: async () =>
          makeFakeYoutubeiInfo({
            async getTranscript() {
              return { languages: ['English'], selectedLanguage: 'English', transcript: {} };
            },
          }),
      }),
    });

    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'provider_unavailable');
  });
});

describe('extractPlaylistWithYoutubei', () => {
  it('passes generate_session_locally=true, enable_session_cache=false, and returns playlist items', async () => {
    let capturedOpts = null;
    const res = await extractPlaylistWithYoutubei('PL1234567890', {
      fetch: async () => mockResponse({}),
      createInnertube: async (opts) => {
        capturedOpts = opts;
        return {
          getPlaylist: async () => ({
            info: { title: 'My Course', description: 'Learn stuff', author: { name: 'Instructor' } },
            items: [
              { id: 'vid12345678', title: 'Lesson 1', thumbnails: [{ url: 'https://i.ytimg.com/vi/vid12345678/hqdefault.jpg' }] },
            ],
          }),
        };
      },
    });

    assert.equal(capturedOpts.generate_session_locally, true);
    assert.equal(capturedOpts.enable_session_cache, false);
    assert.equal(typeof capturedOpts.fetch, 'function');
    assert.equal(res.ok, true);
    assert.equal(res.data.title, 'My Course');
    assert.equal(res.data.items.length, 1);
  });

  it('classifies HTTP 403 block during playlist extraction as ip_blocked', async () => {
    const res = await extractPlaylistWithYoutubei('PL1234567890', {
      fetch: async () => mockResponse('Forbidden', { status: 403, contentType: 'text/plain' }),
      createInnertube: async (opts) => ({
        getPlaylist: async () => {
          await opts.fetch('https://www.youtube.com/youtubei/v1/browse');
          throw new Error('Failed to load playlist');
        },
      }),
    });

    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'ip_blocked');
  });
});

describe('extractWithYtTranscript error classification & response wrapping', () => {
  it('preserves url, redirected, and statusText on wrapped responses', async () => {
    let seenResp = null;
    const classicXml = '<transcript><text start="0" dur="1">Hi</text></transcript>';
    const res = await extractWithYtTranscript('abc12345678', 'en', {
      fetch: async (url) => {
        if (String(url).includes('/youtubei/v1/player')) {
          return mockResponse(
            {
              playabilityStatus: { status: 'OK' },
              captions: {
                playerCaptionsTracklistRenderer: {
                  captionTracks: [{ languageCode: 'en', baseUrl: 'https://www.youtube.com/api/timedtext?v=abc12345678' }],
                },
              },
            },
            { status: 200, statusText: 'OK Custom', url: 'https://www.youtube.com/youtubei/v1/player', redirected: true },
          );
        }
        return mockResponse(classicXml, {
          status: 200,
          statusText: 'OK XML',
          url: 'https://www.youtube.com/api/timedtext?v=abc12345678',
          redirected: false,
          contentType: 'text/xml',
        });
      },
      fetchTranscript: async (_id, { fetch }) => {
        seenResp = await fetch('https://www.youtube.com/api/timedtext?v=abc12345678');
        assert.equal(seenResp.url, 'https://www.youtube.com/api/timedtext?v=abc12345678');
        assert.equal(seenResp.statusText, 'OK XML');
        assert.equal(seenResp.redirected, false);
        return [{ text: 'Hi', offset: 0, duration: 1, lang: 'en' }];
      },
    });

    assert.equal(res.ok, true);
    assert.equal(res.data.segments[0].text, 'Hi');
  });

  it('classifies HTTP 403 block on /youtubei/v1/player as ip_blocked overriding disabled error', async () => {
    const res = await extractWithYtTranscript('abc12345678', 'en', {
      fetch: async (url) => {
        if (String(url).includes('/youtubei/v1/player')) {
          return mockResponse('<html>IP blocked</html>', {
            status: 403,
            url: 'https://www.google.com/sorry/index',
            redirected: true,
            contentType: 'text/html',
          });
        }
        return mockResponse('<script>var ytInitialPlayerResponse = {"playabilityStatus":{"status":"OK"}};</script>', {
          contentType: 'text/html',
        });
      },
    });

    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'ip_blocked');
  });

  it('classifies LOGIN_REQUIRED in /youtubei/v1/player JSON as bot_check overriding disabled error', async () => {
    const res = await extractWithYtTranscript('abc12345678', 'en', {
      fetch: async (url) => {
        if (String(url).includes('/youtubei/v1/player')) {
          return mockResponse({
            playabilityStatus: {
              status: 'LOGIN_REQUIRED',
              reason: "Sign in to confirm you're not a bot",
            },
          });
        }
        return mockResponse('<script>var ytInitialPlayerResponse = {"playabilityStatus":{"status":"OK"}};</script>', {
          contentType: 'text/html',
        });
      },
    });

    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'bot_check');
  });

  it('detects g-recaptcha, /sorry/, consent.youtube.com, and reload prompt in watch HTML', async () => {
    for (const [label, resp] of [
      ['g-recaptcha', mockResponse('<div class="g-recaptcha"></div>', { contentType: 'text/html' })],
      ['unusual traffic', mockResponse('<html>Our systems have detected unusual traffic</html>', { contentType: 'text/html' })],
      ['reload prompt', mockResponse('<html>The page needs to be reloaded.</html>', { contentType: 'text/html' })],
      [
        'consent redirect',
        mockResponse('<html>consent</html>', {
          url: 'https://consent.youtube.com/m?continue=x',
          redirected: true,
          contentType: 'text/html',
        }),
      ],
      [
        'sorry redirect',
        mockResponse('<html>sorry</html>', {
          url: 'https://www.google.com/sorry/index?continue=x',
          redirected: true,
          contentType: 'text/html',
        }),
      ],
    ]) {
      const res = await extractWithYtTranscript('abc12345678', 'en', {
        fetch: async (url) => {
          if (String(url).includes('/youtubei/v1/player')) {
            return mockResponse({ playabilityStatus: { status: 'OK' } });
          }
          return resp;
        },
      });
      assert.equal(res.ok, false);
      assert.equal(res.error.code, 'bot_check', `Expected bot_check for ${label}`);
    }
  });

  it('detects geo_restricted, unsupported_video, age_restricted, and video_unavailable from player JSON', async () => {
    const cases = [
      [{ status: 'UNPLAYABLE', reason: 'Not available in your country' }, 'geo_restricted'],
      [{ status: 'LIVE_STREAM_OFFLINE', reason: 'Live event will begin soon' }, 'unsupported_video'],
      [{ status: 'UNPLAYABLE', reason: 'Members-only content' }, 'unsupported_video'],
      [{ status: 'LOGIN_REQUIRED', reason: 'Sign in to confirm your age' }, 'age_restricted'],
      [{ status: 'ERROR', reason: 'Video unavailable' }, 'video_unavailable'],
    ];
    for (const [playabilityStatus, expectedCode] of cases) {
      const res = await extractWithYtTranscript('abc12345678', 'en', {
        fetch: async (url) => {
          if (String(url).includes('/youtubei/v1/player')) {
            return mockResponse({ playabilityStatus });
          }
          return mockResponse('<script>var ytInitialPlayerResponse = {"playabilityStatus":{"status":"OK"}};</script>', {
            contentType: 'text/html',
          });
        },
      });
      assert.equal(res.ok, false);
      assert.equal(res.error.code, expectedCode, `Expected ${expectedCode} for ${JSON.stringify(playabilityStatus)}`);
    }
  });

  it('distinguishes genuine captions_disabled vs captions_unavailable vs language_unavailable', () => {
    assert.equal(
      mapYtTranscriptError(new YoutubeTranscriptDisabledError('abc12345678'), {}).error.code,
      'captions_disabled',
    );
    assert.equal(
      mapYtTranscriptError(new YoutubeTranscriptNotAvailableError('abc12345678'), {}).error.code,
      'captions_unavailable',
    );
    assert.equal(
      mapYtTranscriptError(new YoutubeTranscriptNotAvailableLanguageError('fr', ['es'], 'abc12345678'), {}).error.code,
      'language_unavailable',
    );
    assert.equal(
      mapYtTranscriptError(new YoutubeTranscriptVideoUnavailableError('abc12345678'), {}).error.code,
      'video_unavailable',
    );
    assert.equal(
      mapYtTranscriptError(new YoutubeTranscriptTooManyRequestError(), {}).error.code,
      'rate_limited',
    );
  });

  it('overrides captions_disabled / captions_unavailable when sawIpBlocked or sawBotCheck is set', () => {
    assert.equal(
      mapYtTranscriptError(new YoutubeTranscriptDisabledError('abc12345678'), { sawBotCheck: true }).error.code,
      'bot_check',
    );
    assert.equal(
      mapYtTranscriptError(new YoutubeTranscriptNotAvailableError('abc12345678'), { sawIpBlocked: true }).error.code,
      'ip_blocked',
    );
    assert.equal(
      mapYtTranscriptError(new YoutubeTranscriptDisabledError('abc12345678'), { sawRateLimited: true }).error.code,
      'rate_limited',
    );
  });

  it('maps timeout, network_error, and unknown fatal errors to provider_unavailable', () => {
    const abortErr = new Error('aborted');
    abortErr.name = 'AbortError';
    assert.equal(mapYtTranscriptError(abortErr, {}).error.code, 'timeout');
    assert.equal(mapYtTranscriptError(new Error('ECONNRESET socket hang up'), {}).error.code, 'network_error');
    assert.equal(mapYtTranscriptError(new Error('Unexpected JSON syntax bug'), {}).error.code, 'provider_unavailable');
  });

  it('returns provider_unavailable for non-array output', async () => {
    const res = await extractWithYtTranscript('abc12345678', 'en', {
      fetchTranscript: async () => ({ bad: true }),
    });
    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'provider_unavailable');
  });

  it('returns captions_disabled for genuine OK playability with no captionTracks', async () => {
    const res = await extractWithYtTranscript('abc12345678', 'en', {
      fetch: async (url) => {
        if (String(url).includes('/youtubei/v1/player')) {
          return mockResponse({ playabilityStatus: { status: 'OK' } });
        }
        return mockResponse(
          '<script>var ytInitialPlayerResponse = {"playabilityStatus":{"status":"OK"}};</script>',
          { contentType: 'text/html' },
        );
      },
    });
    assert.equal(res.ok, false);
    assert.equal(res.error.code, 'captions_disabled');
  });
});
