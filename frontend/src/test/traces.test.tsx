import { describe, expect, it } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createFakeApi, installFakeApi } from './fakeApi';
import { renderApp } from './renderApp';
import { PROJECT_IDS, RUN_IDS, THREAD_ID, TRACE_IDS } from './fixtures';

describe('Trace Explorer', () => {
  it('renders a paginated trace table and paginates through the API', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/traces');

    expect(await screen.findByRole('heading', { level: 1, name: 'Trace explorer' })).toBeInTheDocument();
    await screen.findByTestId('trace-total');
    expect(screen.getByTestId('trace-total')).toHaveTextContent('30 traces');
    expect(screen.getAllByTestId('trace-row')).toHaveLength(25);
    expect(screen.getByTestId('pagination-summary')).toHaveTextContent('Showing 1–25 of 30 traces');

    // Newest first: refund-check (10:05) precedes support-agent.run (10:00).
    const rows = screen.getAllByTestId('trace-row');
    expect(rows[0]).toHaveTextContent('refund-check');
    expect(rows[0]).toHaveAttribute('data-status', 'failed');
    expect(rows[1]).toHaveTextContent('support-agent.run');
    expect(rows[1]).toHaveTextContent('gpt-4o-mini');

    await user.click(screen.getByTestId('pagination-next'));
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(5));
    expect(screen.getByTestId('location')).toHaveTextContent('page=2');
    expect(screen.getByTestId('pagination-summary')).toHaveTextContent('Showing 26–30 of 30 traces');
    const page2Request = api.requestsTo('GET', '/traces').at(-1);
    expect(page2Request?.query).toMatchObject({ page: '2', page_size: '25' });

    await user.click(screen.getByTestId('pagination-prev'));
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(25));

    // Changing page size resets to page 1 and refetches with page_size=50.
    await user.selectOptions(screen.getByTestId('page-size'), '50');
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(30));
    expect(screen.getByTestId('location')).toHaveTextContent('page_size=50');
    expect(screen.getByTestId('location')).not.toHaveTextContent('page=2');
    expect(api.requestsTo('GET', '/traces').at(-1)?.query).toMatchObject({ page_size: '50', page: '1' });
  });

  it('debounces search, syncs filters with the URL, and resets cleanly', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/traces');
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(25));
    const initialRequests = api.requestsTo('GET', '/traces').length;

    // Search is debounced: one extra request with `search=support-agent`.
    await user.type(screen.getByLabelText('Search traces'), 'support-agent');
    await waitFor(() => expect(screen.getByTestId('trace-total')).toHaveTextContent('1 trace'));
    expect(screen.getAllByTestId('trace-row')).toHaveLength(1);
    expect(screen.getByTestId('trace-row')).toHaveTextContent('support-agent.run');
    expect(screen.getByTestId('location')).toHaveTextContent('search=support-agent');
    const searchRequests = api.requestsTo('GET', '/traces').filter((r) => r.query.search === 'support-agent');
    expect(searchRequests).toHaveLength(1);
    expect(api.requestsTo('GET', '/traces').length).toBeLessThanOrEqual(initialRequests + 2);

    // Clear search via the inline X button.
    await user.click(screen.getByRole('button', { name: 'Clear search' }));
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(25));
    expect(screen.getByTestId('location')).not.toHaveTextContent('search=');

    // Status filter.
    await user.selectOptions(screen.getByLabelText('Status filter'), 'failed');
    await waitFor(() => expect(screen.getByTestId('trace-total')).toHaveTextContent('1 trace'));
    expect(screen.getByTestId('trace-row')).toHaveTextContent('refund-check');
    expect(screen.getByTestId('location')).toHaveTextContent('status=failed');
    expect(api.requestsTo('GET', '/traces').at(-1)?.query).toMatchObject({ status: 'failed', page: '1' });

    // Run type filter (agent: support-agent.run + refund-check).
    await user.selectOptions(screen.getByLabelText('Status filter'), '');
    await user.selectOptions(screen.getByLabelText('Run type filter'), 'agent');
    await waitFor(() => expect(screen.getByTestId('trace-total')).toHaveTextContent('2 traces'));
    expect(screen.getAllByTestId('trace-row')).toHaveLength(2);
    expect(api.requestsTo('GET', '/traces').at(-1)?.query).toMatchObject({ run_type: 'agent' });

    // Reset through the toolbar button.
    await user.click(screen.getByTestId('trace-reset'));
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(25));
    expect(screen.getByTestId('location')).toHaveTextContent(/^\/traces$/);
    expect(screen.getByLabelText('Run type filter')).toHaveValue('');

    // Model filter (exact, debounced).
    await user.type(screen.getByLabelText('Model filter'), 'claude-3-5-sonnet');
    await waitFor(() => expect(screen.getByTestId('trace-total')).toHaveTextContent('1 trace'));
    expect(screen.getByTestId('trace-row')).toHaveTextContent('nightly.eval');
    expect(api.requestsTo('GET', '/traces').at(-1)?.query).toMatchObject({ model: 'claude-3-5-sonnet' });
    await user.click(screen.getByTestId('trace-reset'));
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(25));

    // Thread filter (exact, debounced).
    await user.type(screen.getByLabelText('Thread ID filter'), THREAD_ID);
    await waitFor(() => expect(screen.getByTestId('trace-total')).toHaveTextContent('2 traces'));
    expect(api.requestsTo('GET', '/traces').at(-1)?.query).toMatchObject({ thread_id: THREAD_ID });
    await user.click(screen.getByTestId('trace-reset'));
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(25));

    // Empty filtered state.
    await user.type(screen.getByLabelText('Search traces'), 'no-such-trace-xyz');
    expect(await screen.findByTestId('traces-empty-filtered')).toHaveTextContent('No traces match these filters');
    await user.click(within(screen.getByTestId('traces-empty-filtered')).getByRole('button', { name: 'Reset filters' }));
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(25));
  });

  it('hydrates filters from the URL and opens trace detail on row click', async () => {
    installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/traces?search=refund&status=failed');

    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(1));
    expect(screen.getByLabelText('Search traces')).toHaveValue('refund');
    expect(screen.getByLabelText('Status filter')).toHaveValue('failed');
    expect(screen.getByTestId('trace-total')).toHaveTextContent('1 trace');

    // Clicking the row (not a nested link) navigates to the trace detail with project context.
    await user.click(screen.getByTestId('trace-row'));
    expect(await screen.findByTestId('trace-detail')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByTestId('location')).toHaveTextContent(`/traces/${TRACE_IDS.refund}?project_id=${PROJECT_IDS.support}`),
    );
    expect(await screen.findByRole('heading', { level: 1, name: /refund-check/ })).toBeInTheDocument();
    expect(await screen.findByTestId('run-tree')).toBeInTheDocument();
  });

  it('selects a project scope from `/traces?project=…` and then uses it for every query', async () => {
    const api = installFakeApi(createFakeApi());
    renderApp(`/traces?project=${PROJECT_IDS.evals}`);

    await waitFor(() => expect(screen.getByTestId('trace-total')).toHaveTextContent('2 traces'));
    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent(/^\/traces$/));
    expect(screen.getByTestId('project-switcher')).toHaveTextContent('Eval Lab');
    expect(api.requestsTo('GET', '/traces').at(-1)?.query).toMatchObject({ project_id: PROJECT_IDS.evals });
    const rows = screen.getAllByTestId('trace-row');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('nightly.eval');
  });

  it('shows an error with retry when the trace list fails', async () => {
    const api = createFakeApi();
    api.failNextRequest('GET', '/traces', 503, 'not_ready', 'Database is not ready yet.');
    installFakeApi(api);
    const user = userEvent.setup();
    renderApp('/traces');

    const errorState = await screen.findByTestId('traces-error');
    expect(errorState).toHaveTextContent('Database is not ready yet.');
    await user.click(within(errorState).getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(25));
    expect(screen.queryByTestId('traces-error')).not.toBeInTheDocument();
  });

  it('renders a useful link to the trace thread from the table', async () => {
    installFakeApi(createFakeApi());
    renderApp('/traces');
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(25));
    const supportRow = screen.getAllByTestId('trace-row').find((row) => row.dataset.traceId === TRACE_IDS.support)!;
    // Thread link only renders in the xl column; it is still in the DOM.
    const threadLink = within(supportRow).getByTitle(`Thread ${THREAD_ID}`);
    expect(threadLink).toHaveAttribute('href', `/threads/${THREAD_ID}?project_id=${PROJECT_IDS.support}`);
    expect(within(supportRow).getByText(`root ${RUN_IDS.root}`)).toBeInTheDocument();
  });

  it('does not refetch in a loop when a relative time range is selected', async () => {
    // Regression: preset ranges compute a fresh `from` timestamp on each render.
    // If that timestamp is part of the query key, every state update (including
    // the data arriving) changes the key and triggers another fetch — a loop
    // that made the pagination summary flicker and could hide it from QA.
    const api = installFakeApi(createFakeApi());
    renderApp('/traces?range=7d');
    await waitFor(() => expect(screen.getAllByTestId('trace-row')).toHaveLength(25));
    expect(screen.getByTestId('pagination-summary')).toHaveTextContent('Showing 1–25 of 30 traces');
    const requestsAtLoad = api.requestsTo('GET', '/traces').length;
    expect(requestsAtLoad).toBe(1);
    // Let any debounce/effect loop surface; the dataset and pagination must stay put.
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(api.requestsTo('GET', '/traces').length).toBe(requestsAtLoad);
    expect(screen.getAllByTestId('trace-row')).toHaveLength(25);
    expect(screen.getByTestId('pagination-summary')).toHaveTextContent('Showing 1–25 of 30 traces');
    const request = api.requestsTo('GET', '/traces')[0];
    expect(request.query.from).toBeTruthy();
    expect(request.query.range).toBeUndefined();
  });
});
