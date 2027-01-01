import { Skeleton } from './Skeleton';

export function PageFallback() {
  return (
    <div
      role="status"
      aria-live="polite"
      className="min-h-screen min-h-dvh bg-bg flex items-center justify-center p-4 sm:p-6"
    >
      <span className="sr-only">Loading page...</span>
      <div className="w-full max-w-md space-y-4">
        <Skeleton className="h-8 w-2/5 max-w-[10rem]" />
        <Skeleton className="h-28 w-full" />
        <Skeleton className="h-28 w-full" />
      </div>
    </div>
  );
}

export function PanelFallback() {
  return (
    <div role="status" aria-live="polite" className="w-full space-y-3 py-2">
      <span className="sr-only">Loading panel...</span>
      <Skeleton className="h-5 w-1/3" />
      <Skeleton className="h-24 w-full" />
      <Skeleton className="h-16 w-full" />
    </div>
  );
}
