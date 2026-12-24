import { describe, expect, it, vi } from 'vitest';
import type { ReactElement } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { createFakeApi, installFakeApi } from './fakeApi';
import { renderApp } from './renderApp';

describe('404 and error boundaries', () => {
  it('renders a friendly 404 inside the app shell for unknown authenticated routes', async () => {
    installFakeApi(createFakeApi());
    renderApp('/nope/not-a-page');

    expect(await screen.findByTestId('not-found-page')).toBeInTheDocument();
    expect(screen.getByTestId('page-title')).toHaveTextContent('This trail went cold');
    expect(screen.getByTestId('not-found-page')).toHaveTextContent('404');
    expect(screen.getByTestId('not-found-page')).toHaveTextContent('This trail went cold');
    expect(screen.getByRole('link', { name: /Back to dashboard/i })).toHaveAttribute('href', '/');
    expect(screen.getByRole('link', { name: /Explore traces/i })).toHaveAttribute('href', '/traces');
    // The authenticated shell (sidebar navigation) remains available.
    expect(screen.getByTestId('nav-dashboard')).toBeInTheDocument();
    expect(screen.getByTestId('nav-traces')).toBeInTheDocument();
  });

  it('catches render errors and shows a recovery screen instead of a blank page', async () => {
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
    function ExplodingView(): ReactElement {
      throw new Error('boom during render');
    }
    render(
      <ErrorBoundary>
        <ExplodingView />
      </ErrorBoundary>,
    );
    const fallback = await screen.findByTestId('error-boundary');
    expect(fallback).toHaveTextContent('Something went wrong in the console');
    expect(fallback).toHaveTextContent('boom during render');
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reload console' })).toBeInTheDocument();
    errorSpy.mockRestore();
  });

  it('shows a connection error screen when /meta is unreachable and recovers on retry', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('Failed to fetch');
      }),
    );
    const user = userEvent.setup();
    renderApp('/');

    const bootError = await screen.findByTestId('boot-error');
    expect(bootError).toHaveTextContent('Cannot reach the OpenSmith API');
    expect(screen.queryByTestId('login-form')).not.toBeInTheDocument();

    // Bring the API up and retry from the error screen.
    installFakeApi(createFakeApi());
    await user.click(screen.getByRole('button', { name: 'Retry connection' }));
    expect(await screen.findByTestId('metric-traces')).toBeInTheDocument();
    expect(screen.getByTestId('metric-traces-value')).toHaveTextContent('30');
  });
});
