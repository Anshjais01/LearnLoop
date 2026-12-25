import { Link } from 'react-router-dom';
import { ArrowRight, KeyRound, ShieldCheck } from 'lucide-react';
import { Button, Card } from '@/components/ui';
import type { BYOKSetupStatusDTO } from '@/hooks';

export interface BYOKOnboardingBannerProps {
  status: BYOKSetupStatusDTO;
  compact?: boolean;
  /** Called when the user chooses to skip the optional backup AI key for now. */
  onSkipBackup?: () => void;
}

export function BYOKOnboardingBanner({
  status,
  compact = false,
  onSkipBackup,
}: BYOKOnboardingBannerProps) {
  // When required keys (YouTube + Primary AI) are ready, optionally offer backup key setup.
  if (status.setup_complete) {
    if (compact || status.backup_validated || !onSkipBackup) return null;

    return (
      <Card
        variant="surface"
        className="border-border bg-surface-1 p-4 sm:p-5 min-w-0"
        role="status"
      >
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 min-w-0">
          <div className="flex items-start gap-3 min-w-0">
            <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-sm border border-border bg-surface-2 text-text-secondary">
              <ShieldCheck className="h-[18px] w-[18px]" strokeWidth={1.75} />
            </div>
            <div className="space-y-1 min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="font-sans text-[15px] font-semibold text-text leading-snug">
                  {status.backup_configured
                    ? 'Validate your backup AI key (optional)'
                    : 'Add a backup AI key (optional)'}
                </h2>
                <span className="rounded-full border border-border bg-surface-2 px-2 py-0.5 text-[11px] font-medium text-text-muted">
                  Optional
                </span>
              </div>
              <p className="text-[13px] text-text-secondary leading-relaxed">
                {status.backup_configured
                  ? 'Your YouTube and primary AI keys are ready. Validate your backup AI key for automatic fallback on transient errors, or skip for now and keep learning.'
                  : 'Your YouTube and primary AI keys are ready. You can add a backup AI key for automatic fallback if your primary provider is busy, or skip for now.'}
              </p>
            </div>
          </div>

          <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 shrink-0 w-full sm:w-auto">
            <Button
              type="button"
              variant="secondary"
              size="md"
              className="w-full sm:w-auto h-10"
              onClick={onSkipBackup}
            >
              Skip for now
            </Button>
            <Link to="/settings/api-providers" className="shrink-0 w-full sm:w-auto">
              <Button
                variant="primary"
                size="md"
                className="w-full sm:w-auto h-10"
                rightIcon={<ArrowRight className="h-4 w-4" strokeWidth={1.75} />}
              >
                {status.backup_configured ? 'Validate backup key' : 'Add backup key'}
              </Button>
            </Link>
          </div>
        </div>
      </Card>
    );
  }

  return (
    <Card
      variant="surface"
      className="border-accent/35 bg-accent-soft/60 p-4 sm:p-5 min-w-0"
      role="status"
    >
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 min-w-0">
        <div className="flex items-start gap-3 min-w-0">
          <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-sm border border-accent/30 bg-surface-1 text-accent-text">
            <KeyRound className="h-[18px] w-[18px]" strokeWidth={1.75} />
          </div>
          <div className="space-y-1 min-w-0">
            <h2 className="font-sans text-[15px] font-semibold text-text leading-snug">
              Connect your API keys to generate courses
            </h2>
            <p className="text-[13px] text-text-secondary leading-relaxed">
              Kramet AI uses a Bring Your Own Key (BYOK) model. Configure and validate your
              YouTube Data API v3 and primary AI keys before creating new YouTube courses. A
              backup AI key is optional. Existing courses remain accessible.
            </p>
            {!compact && status.missing_steps.length > 0 && (
              <ul className="mt-2 space-y-1 text-[12px] text-text">
                {status.missing_steps.map((step) => (
                  <li key={step} className="flex items-center gap-2 min-w-0">
                    <span className="h-1.5 w-1.5 rounded-full bg-accent shrink-0" />
                    <span className="break-words">{step}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
        <Link to="/settings/api-providers" className="shrink-0 w-full sm:w-auto">
          <Button
            variant="primary"
            size="md"
            className="w-full sm:w-auto h-10"
            rightIcon={<ArrowRight className="h-4 w-4" strokeWidth={1.75} />}
          >
            Configure API keys
          </Button>
        </Link>
      </div>
    </Card>
  );
}
