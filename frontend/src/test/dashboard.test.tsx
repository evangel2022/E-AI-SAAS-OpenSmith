import { describe, expect, it } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createFakeApi, installFakeApi } from './fakeApi';
import { renderApp } from './renderApp';
import { PROJECT_IDS } from './fixtures';

describe('Dashboard', () => {
  it('renders metrics, model distribution, latency histogram, recent runs and data-quality notes from the API payload', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/');

    expect(await screen.findByTestId('metric-traces')).toBeInTheDocument();
    expect(screen.getByTestId('metric-traces-value')).toHaveTextContent('30');
    expect(screen.getByTestId('metric-runs-value')).toHaveTextContent('40');
    expect(screen.getByTestId('metric-success-rate-value')).toHaveTextContent('75.0%');
    expect(screen.getByTestId('metric-error-rate-value')).toHaveTextContent('25.0%');
    expect(screen.getByTestId('metric-avg-latency-value')).toHaveTextContent('1.23 s');
    expect(screen.getByTestId('metric-avg-latency')).toHaveTextContent('P50 900 ms');
    expect(screen.getByTestId('metric-avg-latency')).toHaveTextContent('P95 3.10 s');
    expect(screen.getByTestId('metric-tokens-value')).toHaveTextContent('15.4K');
    expect(screen.getByTestId('metric-tokens')).toHaveTextContent('12K in · 3.4K out');
    expect(screen.getByTestId('metric-cost-value')).toHaveTextContent('$0.4821');
    expect(screen.getByTestId('metric-cost')).toHaveTextContent('33 priced runs');
    expect(screen.getByTestId('metric-cost')).toHaveTextContent('7 unpriced');
    expect(screen.getByTestId('metric-cost')).toHaveTextContent('estimate only');

    // Model distribution
    const models = screen.getByTestId('models-panel');
    expect(within(models).getByText('gpt-4o-mini')).toBeInTheDocument();
    expect(within(models).getByText('claude-3-5-sonnet')).toBeInTheDocument();
    expect(within(models).getByText('unknown-model')).toBeInTheDocument();
    expect(models).toHaveTextContent('$0.4821');
    expect(models).toHaveTextContent('5 unpriced');
    expect(within(models).getByText('Run mix')).toBeInTheDocument();

    // Latency histogram
    const latency = screen.getByTestId('latency-panel');
    expect(latency).toHaveTextContent('36 samples');
    expect(within(latency).getByRole('img', { name: /latency histogram/i })).toBeInTheDocument();

    // Recent runs
    const recentRows = screen.getAllByTestId('recent-run-row');
    expect(recentRows).toHaveLength(4);
    expect(recentRows[0]).toHaveTextContent('refund-check');
    expect(recentRows[0]).toHaveTextContent('failed');
    expect(recentRows[0]).toHaveTextContent('unpriced');
    expect(recentRows[2]).toHaveTextContent('draft_reply');
    expect(within(recentRows[2]).getByText('$0.000240')).toBeInTheDocument();

    // Data quality definitions and notes
    const quality = screen.getByTestId('data-quality');
    expect(quality).toHaveTextContent('succeeded and failed / terminal runs in range');
    expect(quality).toHaveTextContent('terminal runs in range with start_time/end_time');
    expect(quality).toHaveTextContent('sum of estimated_cost for priced runs; unpriced runs excluded and counted');
    expect(quality).toHaveTextContent('Cost is an estimate from bundled reference prices, not a vendor bill.');

    // Trend metric switching
    expect(screen.getByTestId('trend-metric-traces')).toHaveAttribute('aria-pressed', 'true');
    await user.click(screen.getByTestId('trend-metric-tokens'));
    expect(screen.getByTestId('trend-metric-tokens')).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() =>
      expect(screen.getByRole('img', { name: 'Tokens trend over the selected range' })).toBeInTheDocument(),
    );
    expect(screen.getByTestId('trend-panel')).toHaveTextContent('15.4K reported tokens');

    // Range + project filters drive the API query and URL.
    await user.click(screen.getByTestId('range-7d'));
    await waitFor(() =>
      expect(api.requestsTo('GET', '/dashboard').some((r) => r.query.range === '7d' && !r.query.project_id)).toBe(true),
    );
    expect(screen.getByTestId('location')).toHaveTextContent('/?range=7d');
    await user.selectOptions(screen.getByLabelText('Project filter'), PROJECT_IDS.evals);
    await waitFor(() =>
      expect(api.requestsTo('GET', '/dashboard').some((r) => r.query.range === '7d' && r.query.project_id === PROJECT_IDS.evals)).toBe(true),
    );
    expect(screen.getByTestId('dashboard-project-filter')).toHaveValue(PROJECT_IDS.evals);
    expect(screen.getByTestId('location')).toHaveTextContent('/?range=7d');
  });

  it('shows honest empty/null states when nothing was recorded in the window', async () => {
    const api = createFakeApi();
    api.dashboardEmpty = true;
    installFakeApi(api);
    renderApp('/');

    expect(await screen.findByTestId('dashboard-empty-hint')).toHaveTextContent('Nothing recorded in this window yet');
    expect(screen.getByTestId('metric-traces-value')).toHaveTextContent('0');
    expect(screen.getByTestId('metric-runs-value')).toHaveTextContent('0');
    expect(screen.getByTestId('metric-success-rate-value')).toHaveTextContent('—');
    expect(screen.getByTestId('metric-error-rate-value')).toHaveTextContent('—');
    expect(screen.getByTestId('metric-avg-latency-value')).toHaveTextContent('—');
    expect(screen.getByTestId('metric-cost-value')).toHaveTextContent('$0.00');
    expect(screen.getByTestId('metric-success-rate')).toHaveTextContent('No terminal runs in range');
    expect(screen.getByTestId('trend-empty')).toBeInTheDocument();
    expect(screen.getByTestId('models-empty')).toBeInTheDocument();
    expect(screen.getByTestId('latency-empty')).toBeInTheDocument();
    expect(screen.getByTestId('recent-runs-empty')).toBeInTheDocument();
    // No fabricated trend chart and no fake recent rows.
    expect(screen.queryByRole('img', { name: /trend over/i })).not.toBeInTheDocument();
    expect(screen.queryAllByTestId('recent-run-row')).toHaveLength(0);
  });

  it('shows an error state and recovers on retry', async () => {
    const api = createFakeApi();
    api.failNextRequest('GET', '/dashboard', 500, 'internal_error', 'Database unavailable — try again shortly.');
    installFakeApi(api);
    const user = userEvent.setup();
    renderApp('/');

    const errorState = await screen.findByTestId('dashboard-error');
    expect(errorState).toHaveTextContent('Could not load the dashboard');
    expect(errorState).toHaveTextContent('Database unavailable — try again shortly.');
    expect(screen.queryByTestId('metric-traces')).not.toBeInTheDocument();

    await user.click(within(errorState).getByRole('button', { name: 'Try again' }));
    expect(await screen.findByTestId('metric-traces')).toBeInTheDocument();
    expect(screen.getByTestId('metric-traces-value')).toHaveTextContent('30');
    expect(screen.queryByTestId('dashboard-error')).not.toBeInTheDocument();
  });

  it('shows a refresh error inline while keeping the last good data', async () => {
    const api = createFakeApi();
    installFakeApi(api);
    const user = userEvent.setup();
    renderApp('/');
    await screen.findByTestId('metric-traces');

    api.failNextRequest('GET', '/dashboard', 503, 'unavailable', 'Worker heartbeat unavailable.');
    await user.click(screen.getByRole('button', { name: 'Refresh dashboard' }));
    expect(await screen.findByText(/Refresh failed: Worker heartbeat unavailable\./)).toBeInTheDocument();
    expect(screen.getByTestId('metric-traces-value')).toHaveTextContent('30');
  });
});
