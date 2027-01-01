import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter } from 'react-router-dom';
import { ToastViewport } from '@/components/ui';
import { queryClient } from '@/lib/queryClient';
import { applyThemeToDocument, useUiStore } from '@/stores/uiStore';
import { App } from './App';
import '@/styles/index.css';

// Sync persisted theme preference immediately and react to OS changes in system mode.
applyThemeToDocument(useUiStore.getState().theme);
if (typeof window !== 'undefined' && window.matchMedia) {
  const media = window.matchMedia('(prefers-color-scheme: dark)');
  media.addEventListener('change', () => {
    if (useUiStore.getState().theme === 'system') {
      applyThemeToDocument('system');
    }
  });
}

const rootEl = document.getElementById('root');
if (!rootEl) {
  throw new Error('Root element #root not found');
}

createRoot(rootEl).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
        <ToastViewport />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
