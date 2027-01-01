import type { ImgHTMLAttributes, SVGProps } from 'react';
import { cn } from '@/lib/cn';

export type BrandVariant = 'light' | 'dark' | 'mono';

export interface LogoMarkProps
  extends Omit<ImgHTMLAttributes<HTMLImageElement>, 'width' | 'height' | 'src'> {
  size?: number;
  variant?: BrandVariant;
}

/**
 * Kramet Learn brand mark rendered from the cropped transparent PNG icon.
 */
export function LogoMark({
  size = 24,
  variant: _variant = 'light',
  className,
  alt = '',
  ...props
}: LogoMarkProps) {
  return (
    <picture className="inline-flex shrink-0">
      <source srcSet="/kramet-logo.webp" type="image/webp" />
      <img
        src="/kramet-logo.png"
        alt={alt}
        width={size}
        height={size}
        decoding="async"
        aria-hidden={alt === '' ? true : undefined}
        className={cn('shrink-0 object-contain select-none', className)}
        {...props}
      />
    </picture>
  );
}

export interface WordmarkProps {
  variant?: BrandVariant;
  className?: string;
}

/**
 * Newsreader wordmark for Kramet Learn.
 */
export function Wordmark({ variant = 'light', className }: WordmarkProps) {
  const colorClass =
    variant === 'mono'
      ? 'text-current'
      : 'text-text';

  return (
    <span
      className={cn(
        'font-serif text-[1.125rem] sm:text-[1.25rem] leading-none tracking-[-0.025em] whitespace-nowrap select-none',
        colorClass,
        className,
      )}
    >
      <span className="font-semibold">Kramet</span>{' '}
      <span className="font-normal">Learn</span>
    </span>
  );
}

export interface BrandLogoProps {
  variant?: BrandVariant;
  markSize?: number;
  showWordmark?: boolean;
  className?: string;
}

export function BrandLogo({
  variant = 'light',
  markSize = 24,
  showWordmark = true,
  className,
}: BrandLogoProps) {
  return (
    <span className={cn('inline-flex shrink-0 items-center gap-2', className)}>
      <LogoMark size={markSize} variant={variant} />
      {showWordmark && <Wordmark variant={variant} />}
    </span>
  );
}

export interface FlameIconProps extends SVGProps<SVGSVGElement> {
  size?: number;
  active?: boolean;
}

/**
 * Custom Kramet Learn flame icon in a rounded single-stroke language.
 * Active state fills lightly with the honey streak token; inactive stays muted.
 */
export function FlameIcon({ size = 20, active = true, className, ...props }: FlameIconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      aria-hidden="true"
      className={cn('shrink-0', className)}
      {...props}
    >
      <path
        d="M12.3 3.2C13.6 6.4 17.5 8.5 17.5 13.4C17.5 17.1 15 19.8 11.8 19.8C8.6 19.8 6.5 17.2 6.5 14.1C6.5 11.5 8.1 9.6 9.5 8.4C9.5 10.2 10.4 11.2 11.5 11.2C10.9 8.7 11.2 5.9 12.3 3.2Z"
        stroke={active ? 'var(--color-streak)' : 'var(--color-text-muted)'}
        strokeWidth={1.8}
        strokeLinecap="round"
        strokeLinejoin="round"
        fill={active ? 'var(--color-streak)' : 'none'}
        fillOpacity={active ? 0.22 : 0}
      />
      <path
        d="M12 19.2C10.6 19.2 9.7 18.1 9.7 16.8C9.7 15.6 10.8 14.6 12 13.6C13.2 14.6 14.3 15.6 14.3 16.8C14.3 18.1 13.4 19.2 12 19.2Z"
        stroke={active ? 'var(--color-streak-text)' : 'var(--color-text-muted)'}
        strokeWidth={1.4}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
