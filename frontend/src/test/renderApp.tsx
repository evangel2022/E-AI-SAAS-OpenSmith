import * as React from 'react';
import { render, type RenderResult } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import App from '@/App';
import { AuthProvider } from '@/context/auth';
import { ThemeProvider } from '@/context/theme';
import { ToastProvider } from '@/components/ui/toast';
import { TooltipProvider } from '@/components/ui/tooltip';

function LocationProbe() {
  const location = useLocation();
  return (
    <div data-testid="location" hidden>
      {location.pathname}
      {location.search}
    </div>
  );
}

/** Render the full application (real providers + router) at a memory route. */
export function renderApp(initialPath = '/'): RenderResult {
  return render(
    <ThemeProvider>
      <ToastProvider>
        <AuthProvider>
          <TooltipProvider delayDuration={0} skipDelayDuration={0}>
            <MemoryRouter initialEntries={[initialPath]}>
              <App />
              <LocationProbe />
            </MemoryRouter>
          </TooltipProvider>
        </AuthProvider>
      </ToastProvider>
    </ThemeProvider>,
  );
}

/** Render an arbitrary component inside the same provider stack (no router). */
export function renderWithProviders(ui: React.ReactElement): RenderResult {
  return render(
    <ThemeProvider>
      <ToastProvider>
        <TooltipProvider delayDuration={0} skipDelayDuration={0}>
          {ui}
        </TooltipProvider>
      </ToastProvider>
    </ThemeProvider>,
  );
}
