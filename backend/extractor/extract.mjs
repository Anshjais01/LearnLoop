import { errorResult, validateRequest } from './src/normalize.mjs';
import { extractPlaylistWithYoutubei, extractWithYoutubei } from './src/youtubei.mjs';
import { extractWithYtTranscript } from './src/ytTranscript.mjs';

const MAX_STDIN_BYTES = 4096;

async function readStdinLimited(maxBytes) {
  const chunks = [];
  let total = 0;
  for await (const chunk of process.stdin) {
    const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    total += buf.length;
    if (total > maxBytes) {
      throw new Error('Request payload exceeds maximum allowed size.');
    }
    chunks.push(buf);
  }
  return Buffer.concat(chunks).toString('utf8');
}

function writeJsonLine(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

async function main() {
  let rawText;
  try {
    rawText = await readStdinLimited(MAX_STDIN_BYTES);
  } catch (err) {
    writeJsonLine(errorResult('invalid_request', err.message, false));
    process.exitCode = 0;
    return;
  }

  let parsed;
  try {
    parsed = JSON.parse(rawText);
  } catch {
    writeJsonLine(errorResult('invalid_request', 'Invalid JSON on stdin.', false));
    process.exitCode = 0;
    return;
  }

  const validation = validateRequest(parsed);
  if (!validation.ok) {
    writeJsonLine(validation);
    process.exitCode = 0;
    return;
  }

  const { video_id: videoId, playlist_id: playlistId, strategy, language } = validation.request;
  let result;
  if (strategy === 'youtubei') {
    result = await extractWithYoutubei(videoId, language);
  } else if (strategy === 'youtube_transcript') {
    result = await extractWithYtTranscript(videoId, language);
  } else if (strategy === 'youtubei_playlist') {
    result = await extractPlaylistWithYoutubei(playlistId);
  } else {
    result = errorResult('invalid_strategy', `Unsupported strategy: ${strategy}`, false);
  }

  writeJsonLine(result);
  process.exitCode = 0;
}

main().catch((err) => {
  // Never dump transcript text or full internal state to stderr.
  const msg = String(err?.message || 'Unexpected extractor crash').slice(0, 300);
  writeJsonLine(errorResult('provider_crash', msg, false));
  process.exitCode = 1;
});
