import { AlertTriangle, Upload } from 'lucide-react';
import { useState, type ChangeEvent } from 'react';
import { Button, Card, Textarea } from '@/components/ui';

export function TranscriptPanel({
  onPaste,
  onUploadFile,
  isBusy,
  error,
  heading = 'Upload or paste a transcript',
  description = 'Upload an SRT, VTT, or TXT transcript file, or paste transcript text below to build your course and unlock timestamped lessons.',
}: {
  onPaste: (content: string, format: 'auto' | 'srt' | 'vtt' | 'plain_text') => Promise<void>;
  onUploadFile: (file: File) => Promise<void>;
  isBusy: boolean;
  error: string | null;
  heading?: string;
  description?: string;
}) {
  const [text, setText] = useState('');
  const [format, setFormat] = useState<'auto' | 'srt' | 'vtt' | 'plain_text'>('auto');

  const handleFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const input = e.target;
    const file = input.files?.[0];
    input.value = '';
    if (file) await onUploadFile(file);
  };

  return (
    <Card variant="index" className="p-4 sm:p-5 space-y-4 min-w-0">
      <div className="space-y-1 min-w-0">
        <p className="font-mono text-[11px] uppercase tracking-[0.08em] text-ink-muted">
          Transcript
        </p>
        <h2 className="font-serif text-[clamp(1.25rem,1.1rem+0.5vw,1.375rem)] font-medium text-ink">
          {heading}
        </h2>
        <p className="text-[14px] text-ink-muted">{description}</p>
      </div>

      <label className="flex cursor-pointer flex-wrap items-center justify-center gap-2 rounded-sm border border-dashed border-ink/35 bg-surface-2/60 px-3 sm:px-4 py-4 sm:py-5 text-center text-[13px] sm:text-[14px] font-medium text-ink hover:bg-surface-2 transition-colors">
        <Upload className="h-4 w-4 shrink-0" strokeWidth={1.5} />
        <span>Upload .srt, .vtt, or .txt transcript</span>
        <input
          type="file"
          accept=".srt,.vtt,.txt"
          className="sr-only"
          onChange={handleFile}
          disabled={isBusy}
        />
      </label>

      <div className="flex items-center gap-3 text-[12px] font-mono uppercase tracking-[0.06em] text-ink-muted">
        <span className="h-px flex-1 bg-border" />
        <span>Or paste text</span>
        <span className="h-px flex-1 bg-border" />
      </div>

      <div className="flex flex-wrap gap-2">
        {(['auto', 'srt', 'vtt', 'plain_text'] as const).map((fmt) => (
          <button
            key={fmt}
            type="button"
            onClick={() => setFormat(fmt)}
            className={
              format === fmt
                ? 'rounded-sm border border-ink bg-surface-2 px-2.5 py-1 font-mono text-[12px] text-ink font-medium'
                : 'rounded-sm border border-border bg-surface px-2.5 py-1 font-mono text-[12px] text-ink-muted hover:text-ink'
            }
          >
            {fmt === 'plain_text' ? 'plain text' : fmt}
          </button>
        ))}
      </div>

      {format === 'plain_text' && (
        <div className="flex items-start gap-2 rounded-sm border border-border bg-surface-2 px-3 py-2 text-[13px] text-ink-muted min-w-0">
          <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-accent-text" strokeWidth={1.5} />
          <span className="min-w-0 break-words">
            Plain text has no timestamps. Topics and notes will be generated, but video jump chips
            will be unavailable until you provide SRT or VTT cues.
          </span>
        </div>
      )}

      <Textarea
        label="Transcript content"
        rows={6}
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="Paste SRT, WebVTT, or plain transcript text here..."
      />

      {error && (
        <p role="alert" className="rounded-sm border border-danger/40 bg-danger/10 px-3 py-2 text-[13px] text-danger break-words">
          {error}
        </p>
      )}

      <Button
        variant="primary"
        className="w-full sm:w-auto"
        loading={isBusy}
        disabled={!text.trim()}
        onClick={() => onPaste(text.trim(), format)}
      >
        Generate curriculum
      </Button>
    </Card>
  );
}
