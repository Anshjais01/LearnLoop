import type { ReactNode } from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import { Skeleton } from '@/components/ui';
import { useCurrentUser } from '@/hooks';

export function ProtectedRoute({ children }: { children: ReactNode }) {
  const { data: user, isLoading } = useCurrentUser();
  const location = useLocation();

  if (isLoading) {
    return (
      <div
        role="status"
        aria-live="polite"
        className="min-h-screen min-h-dvh bg-bg flex items-center justify-center p-4 sm:p-6"
      >
        <span className="sr-only">Loading your workspace...</span>
        <div className="w-full max-w-md space-y-4">
          <Skeleton className="h-8 w-2/5 max-w-[10rem]" />
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-28 w-full" />
        </div>
      </div>
    );
  }

  if (!user) {
    const next = `${location.pathname}${location.search}`;
    return <Navigate to={`/login?next=${encodeURIComponent(next)}`} replace />;
  }

  return <>{children}</>;
}
