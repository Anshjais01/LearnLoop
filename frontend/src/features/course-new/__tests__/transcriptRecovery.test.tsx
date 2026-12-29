import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { classifyJobError } from '@/features/course-new/jobErrors';
import { TranscriptPanel } from '@/features/course-new/TranscriptPanel';

const INFRA_MSG =
  'Automatic transcript extraction is currently unavailable. YouTube may be restricting requests from our server. You can upload an SRT/VTT transcript or paste transcript text to continue.';
const NO_CAPTIONS_MSG =
  'This video does not have accessible YouTube captions. You can upload an SRT/VTT/TXT transcript or paste transcript text to continue.';
const VIDEO_UNAVAILABLE_MSG =
  'This YouTube video is unavailable or private. Verify the link or upload an SRT/VTT/TXT transcript or paste transcript text if you have one.';
const RESTRICTED_MSG =
  'This video cannot be automatically transcribed due to video or regional restrictions. You can upload an SRT/VTT/TXT transcript or paste transcript text to continue.';

describe('jobErrors transcript extraction classification', () => {
  it.each([
    'ip_blocked',
    'bot_check',
    'rate_limited',
    'provider_unavailable',
    'network_error',
    'llm_video_region_unsupported',
  ])('classifies %s with honest server-restriction copy and transcriptActionable=true', (code) => {
    const result = classifyJobError(code, 'upstream detail');
    expect(result.message).toBe(INFRA_MSG);
    expect(result.title).not.toMatch(/no captions|youtube transcript unavailable/i);
    expect(result.message).not.toMatch(/no captions|does not have accessible youtube captions/i);
    expect(result.transcriptActionable).toBe(true);
    expect(result.retryable).toBe(true);
  });

  it.each(['captions_disabled', 'captions_unavailable'])(
    'classifies %s with no-captions copy and transcriptActionable=true',
    (code) => {
      const result = classifyJobError(code, 'captions check completed');
      expect(result.message).toBe(NO_CAPTIONS_MSG);
      expect(result.transcriptActionable).toBe(true);
      expect(result.retryable).toBe(false);
    },
  );

  it('classifies video_unavailable with video-unavailable copy and transcriptActionable=true', () => {
    const result = classifyJobError('video_unavailable', 'Video not found');
    expect(result.message).toBe(VIDEO_UNAVAILABLE_MSG);
    expect(result.transcriptActionable).toBe(true);
    expect(result.retryable).toBe(false);
  });

  it.each(['geo_restricted', 'region_restricted', 'unsupported_video', 'age_restricted'])(
    'classifies %s with restriction copy and transcriptActionable=true',
    (code) => {
      const result = classifyJobError(code, 'restricted video');
      expect(result.message).toBe(RESTRICTED_MSG);
      expect(result.transcriptActionable).toBe(true);
      expect(result.retryable).toBe(false);
    },
  );

  it.each([
    'IP_BLOCKED',
    'BOT_CHECK',
    'RATE_LIMITED',
    'PROVIDER_UNAVAILABLE',
    'NETWORK_ERROR',
  ])(
    'overrides llm_video_unsupported when checkpoint.transcript_extraction reports %s',
    (status) => {
      const result = classifyJobError(
        'llm_video_unsupported',
        'No transcript returned',
        undefined,
        {
          checkpoint: {
            transcript_extraction: {
              abc123: {
                code: status.toLowerCase(),
                status,
                providers_tried: ['youtubei', 'yt_transcript'],
              },
            },
          },
        },
      );
      expect(result.message).toBe(INFRA_MSG);
      expect(result.title).not.toMatch(/no captions|youtube transcript unavailable/i);
      expect(result.message).not.toMatch(/no captions/i);
      expect(result.code).toBe('llm_video_unsupported');
      expect(result.transcriptActionable).toBe(true);
    },
  );

  it('gives infra/block errors precedence over CAPTIONS_UNAVAILABLE in checkpoint.transcript_extraction', () => {
    const result = classifyJobError('llm_video_unsupported', null, undefined, {
      checkpoint: {
        transcript_extraction: {
          vid1: { status: 'CAPTIONS_UNAVAILABLE', code: 'captions_unavailable' },
          vid2: { status: 'IP_BLOCKED', code: 'ip_blocked' },
        },
      },
    });
    expect(result.message).toBe(INFRA_MSG);
    expect(result.transcriptActionable).toBe(true);
  });

  it('does not mask generic transcript failure detail as llm_video_unsupported / no captions', () => {
    const result = classifyJobError(
      'unexpected_extraction_fault',
      'YouTube transcript extraction failed due to upstream block',
    );
    expect(result.title).not.toMatch(/youtube transcript unavailable|no captions/i);
    expect(result.message).not.toMatch(/does not have accessible youtube captions/i);
  });

  it('classifies llm_video_fallback_disabled honestly with transcriptActionable=true', () => {
    const result = classifyJobError(
      'llm_video_fallback_disabled',
      'Gemini direct-video fallback is disabled.',
    );
    expect(result.message).toBe(
      'Gemini direct-video fallback is disabled. Upload an SRT/VTT/TXT transcript or paste transcript text to continue.',
    );
    expect(result.title).not.toMatch(/no captions|youtube transcript unavailable/i);
    expect(result.transcriptActionable).toBe(true);
    expect(result.retryable).toBe(false);
  });

  it('classifies llm_video_provider_required with transcriptActionable=true and provider guidance', () => {
    const result = classifyJobError(
      'llm_video_provider_required',
      'Active provider does not support video.',
    );
    expect(result.transcriptActionable).toBe(true);
    expect(result.needsProviderConfig).toBe(true);
    expect(result.retryable).toBe(false);
  });

  it('honors llm_video_fallback_disabled in checkpoint.transcript_extraction without masking infra errors', () => {
    const fallbackOnly = classifyJobError('processing_failed', null, undefined, {
      checkpoint: {
        transcript_extraction: {
          vid1: { code: 'llm_video_fallback_disabled' },
        },
      },
    });
    expect(fallbackOnly.title).toBe('Direct video fallback disabled');
    expect(fallbackOnly.transcriptActionable).toBe(true);

    const infraWins = classifyJobError('processing_failed', null, undefined, {
      checkpoint: {
        transcript_extraction: {
          vid1: { code: 'llm_video_fallback_disabled' },
          vid2: { status: 'IP_BLOCKED', code: 'ip_blocked' },
        },
      },
    });
    expect(infraWins.message).toBe(INFRA_MSG);
  });

  it('defaults transcriptActionable to false for non-transcript errors', () => {
    expect(classifyJobError('llm_auth_failed', 'bad key').transcriptActionable).toBe(false);
    expect(classifyJobError('unknown_error', 'something broke').transcriptActionable).toBe(false);
  });
});

describe('TranscriptPanel recovery interactions', () => {
  it('resets file input value after selection so re-selecting the same file fires onChange', async () => {
    const onUploadFile = vi.fn().mockResolvedValue(undefined);
    const { container } = render(
      <TranscriptPanel
        onPaste={vi.fn()}
        onUploadFile={onUploadFile}
        isBusy={false}
        error={null}
      />,
    );

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(fileInput).toBeInTheDocument();

    const srtFile = new File(['1\n00:00:00,000 --> 00:00:02,000\nHello'], 'lecture.srt', {
      type: 'text/plain',
    });

    fireEvent.change(fileInput, { target: { files: [srtFile] } });
    await waitFor(() => {
      expect(onUploadFile).toHaveBeenCalledTimes(1);
    });
    expect(onUploadFile).toHaveBeenCalledWith(srtFile);
    expect(fileInput.value).toBe('');
  });

  it('supports paste workflow with format selector and custom heading/description copy', async () => {
    const onPaste = vi.fn().mockResolvedValue(undefined);
    render(
      <TranscriptPanel
        onPaste={onPaste}
        onUploadFile={vi.fn()}
        isBusy={false}
        error={null}
        heading="Recover with a transcript"
        description="Upload SRT/VTT/TXT or paste transcript text."
      />,
    );

    expect(screen.getByRole('heading', { name: 'Recover with a transcript' })).toBeInTheDocument();
    expect(screen.getByText('Upload SRT/VTT/TXT or paste transcript text.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'vtt' }));
    fireEvent.change(screen.getByLabelText(/transcript content/i), {
      target: { value: '  WEBVTT\n\n00:00.000 --> 00:03.000\nWelcome  ' },
    });
    fireEvent.click(screen.getByRole('button', { name: /generate curriculum/i }));

    await waitFor(() => {
      expect(onPaste).toHaveBeenCalledWith('WEBVTT\n\n00:00.000 --> 00:03.000\nWelcome', 'vtt');
    });
  });

  it('uses honest default copy without claiming Kramet refuses to extract captions', () => {
    render(
      <TranscriptPanel
        onPaste={vi.fn()}
        onUploadFile={vi.fn()}
        isBusy={false}
        error={null}
      />,
    );
    expect(screen.queryByText(/does not scrape captions/i)).not.toBeInTheDocument();
    expect(screen.getByText(/upload an srt, vtt, or txt transcript file/i)).toBeInTheDocument();
  });
});
