import { describe, expect, it } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createFakeApi, installFakeApi } from './fakeApi';
import { renderApp } from './renderApp';
import { PROJECT_IDS, RUN_IDS, THREAD_ID, TRACE_IDS } from './fixtures';

describe('Threads', () => {
  it('opens a thread from the list and shows its timeline, runs, aggregates, metadata and feedback', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/threads');

    expect(await screen.findByRole('heading', { level: 1, name: 'Threads' })).toBeInTheDocument();
    await screen.findByTestId('thread-card');
    expect(screen.getAllByTestId('thread-card')).toHaveLength(1);
    const card = screen.getByTestId('thread-card');
    expect(card).toHaveTextContent('Order status conversation');
    expect(card).toHaveTextContent(THREAD_ID);
    expect(card).toHaveTextContent('2 traces');
    expect(card).toHaveTextContent('7 runs');
    expect(api.requestsTo('GET', '/threads').at(-1)?.query).toMatchObject({ page: '1', page_size: '12' });

    await user.click(within(card).getByRole('link', { name: 'Order status conversation' }));
    expect(await screen.findByTestId('thread-detail')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByTestId('location')).toHaveTextContent(`/threads/${THREAD_ID}?project_id=${PROJECT_IDS.support}`),
    );
    expect(await screen.findByTestId('page-title')).toHaveTextContent('Order status conversation');
    expect(api.requestsTo('GET', `/threads/${THREAD_ID}`).at(-1)?.query).toMatchObject({ project_id: PROJECT_IDS.support });

    // Chronological trace timeline: support-agent.run (10:00) before refund-check (10:05).
    const items = screen.getAllByTestId('thread-trace-item');
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveAttribute('data-trace-id', TRACE_IDS.support);
    expect(items[1]).toHaveAttribute('data-trace-id', TRACE_IDS.refund);
    expect(items[0]).toHaveTextContent('support-agent.run');
    expect(items[1]).toHaveTextContent('refund-check');
    expect(items[1]).toHaveTextContent('failed');

    // All seven runs from both traces are linked into trace detail with run context.
    const runLinks = screen.getAllByTestId('thread-run-link');
    expect(runLinks).toHaveLength(7);
    expect(runLinks[0]).toHaveAttribute(
      'href',
      `/traces/${TRACE_IDS.support}?project_id=${PROJECT_IDS.support}&run=${RUN_IDS.root}`,
    );
    expect(runLinks.map((l) => l.textContent).join(' ')).toContain('lookup_order');
    expect(runLinks.map((l) => l.textContent).join(' ')).toContain('retry_worker');

    // Aggregates computed from real run/trace data: 2,100 tokens, $0.000480 (3 priced, 2 unpriced excluded).
    const meta = screen.getByTestId('thread-meta');
    expect(meta).toHaveTextContent('2 traces');
    expect(meta).toHaveTextContent('7 runs');
    expect(meta).toHaveTextContent('2,100');
    expect(meta).toHaveTextContent('1.7K in');
    expect(meta).toHaveTextContent('450 out');
    expect(meta).toHaveTextContent('200 cached');
    expect(screen.getByTestId('thread-cost')).toHaveTextContent('$0.000480');
    expect(meta).toHaveTextContent('3 priced');
    expect(meta).toHaveTextContent('2 unpriced excluded');

    // Feedback for every run in the thread.
    const feedbackItems = screen.getAllByTestId('thread-feedback-item');
    expect(feedbackItems).toHaveLength(2);
    const feedbackPanel = screen.getByTestId('thread-feedback-panel');
    expect(feedbackPanel).toHaveTextContent('Accurate and concise');
    expect(feedbackPanel).toHaveTextContent('Fallback answer missed the delivery ETA.');
    expect(feedbackPanel).toHaveTextContent('Ada Lovelace');
    expect(feedbackPanel).toHaveTextContent('Grace Hopper');

    // Thread metadata JSON block.
    expect(screen.getByTestId('thread-metadata')).toHaveTextContent('"channel": "web"');

    // Trace link carries project context and opens the trace detail.
    const traceLinks = screen.getAllByTestId('thread-trace-link');
    expect(traceLinks[0]).toHaveAttribute('href', `/traces/${TRACE_IDS.support}?project_id=${PROJECT_IDS.support}`);
    await user.click(traceLinks[0]);
    expect(await screen.findByTestId('trace-detail')).toBeInTheDocument();
    expect(await screen.findByRole('heading', { level: 1, name: /support-agent\.run/ })).toBeInTheDocument();
    expect(await screen.findByTestId('run-tree')).toBeInTheDocument();
  });

  it('searches threads with debounce and shows a search-specific empty state', async () => {
    installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/threads');
    await screen.findByTestId('thread-card');

    await user.type(screen.getByLabelText('Search threads'), 'no-such-thread');
    const empty = await screen.findByTestId('threads-empty-search');
    expect(empty).toHaveTextContent('No threads match your search');
    expect(screen.getByTestId('location')).toHaveTextContent('q=no-such-thread');

    await user.click(within(empty).getByRole('button', { name: 'Clear search' }));
    expect(await screen.findByTestId('thread-card')).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent(/^\/threads$/);

    // Matching by title still returns the thread.
    await user.type(screen.getByLabelText('Search threads'), 'Order status');
    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('q=Order+status'));
    expect(screen.getAllByTestId('thread-card')).toHaveLength(1);
    expect(screen.getByTestId('thread-card')).toHaveTextContent('Order status conversation');
  });

  it('shows a focused not-found state for an unknown thread in the selected project', async () => {
    installFakeApi(createFakeApi());
    renderApp(`/threads/thread-does-not-exist?project_id=${PROJECT_IDS.support}`);

    const error = await screen.findByTestId('thread-error');
    expect(error).toHaveTextContent('Thread not found in this project');
    expect(within(error).getByRole('link', { name: /Back to threads/i })).toBeInTheDocument();
    expect(within(error).getByRole('link', { name: 'Browse traces' })).toBeInTheDocument();
  });
});
