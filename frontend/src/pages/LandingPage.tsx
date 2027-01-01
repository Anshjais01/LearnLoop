import { startTransition, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { BrandLogo, Button, ThemeToggle } from '@/components/ui';
import { useScrolled } from '@/hooks/useScrolled';
import { cn } from '@/lib/cn';
import { BoundaryExplainer } from '@/features/landing/BoundaryExplainer';
import { FeaturesList } from '@/features/landing/FeaturesList';
import { HeroSection } from '@/features/landing/HeroSection';
import { HowItWorks } from '@/features/landing/HowItWorks';
import { LandingFooter } from '@/features/landing/LandingFooter';
import { PreviewStrip } from '@/features/landing/PreviewStrip';

export function LandingPage() {
  const scrolled = useScrolled(8);
  const [showBelowFold, setShowBelowFold] = useState(false);

  useEffect(() => {
    startTransition(() => {
      setShowBelowFold(true);
    });
  }, []);

  return (
    <div className="min-h-[100dvh] bg-bg text-text flex flex-col overflow-x-clip">
      <header
        className={cn(
          'sticky top-0 z-30 h-[72px] border-b transition-[background-color,border-color,backdrop-filter] duration-base ease-paper',
          scrolled ? 'kl-nav-scrolled' : 'border-border bg-bg',
        )}
      >
        <div className="mx-auto w-full max-w-[1440px] px-3 sm:px-6 lg:px-8 xl:px-12 h-full flex items-center justify-between gap-2 sm:gap-3">
          <div className="flex items-center gap-4 lg:gap-10 min-w-0">
            <Link
              to="/"
              className="inline-flex items-center shrink-0 rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus"
            >
              <BrandLogo
                markSize={22}
                className="gap-1.5 sm:gap-2 [&_.font-serif]:text-[15px] sm:[&_.font-serif]:text-[20px] [&_.font-normal]:hidden min-[380px]:[&_.font-normal]:inline whitespace-nowrap"
              />
            </Link>
            <nav aria-label="Primary" className="hidden md:flex items-center gap-6 lg:gap-7 shrink-0">
              <a
                href="#preview"
                className="text-[14px] font-medium text-text-muted hover:text-text transition-colors duration-fast"
              >
                Product
              </a>
              <a
                href="#features"
                className="text-[14px] font-medium text-text-muted hover:text-text transition-colors duration-fast"
              >
                Features
              </a>
              <a
                href="#how-it-works"
                className="text-[14px] font-medium text-text-muted hover:text-text transition-colors duration-fast"
              >
                How it works
              </a>
            </nav>
          </div>

          <div className="flex items-center gap-1.5 sm:gap-2.5 shrink-0">
            <ThemeToggle compact className="h-10 w-10 sm:h-11 sm:w-11" />
            <Link to="/login">
              <Button variant="ghost" size="md" className="h-10 sm:h-11 px-2.5 sm:px-3.5 text-[13px] sm:text-[14px]">
                Log in
              </Button>
            </Link>
            <Link to="/signup">
              <Button variant="primary" size="md" className="h-10 sm:h-11 px-3 sm:px-4 text-[13px] sm:text-[14px]">
                Start learning
              </Button>
            </Link>
          </div>
        </div>
      </header>

      <main className="flex-1">
        <HeroSection />
                {showBelowFold && (
          <>
            <PreviewStrip />
            <FeaturesList />
            <HowItWorks />
            <BoundaryExplainer />
          </>
        )}
      </main>

      {showBelowFold && <LandingFooter />}
    </div>
  );
}

export default LandingPage;
