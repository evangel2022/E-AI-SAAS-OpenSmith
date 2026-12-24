import { describe, expect, it, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createFakeApi, installFakeApi } from './fakeApi';
import { renderApp } from './renderApp';
import { PROJECT_IDS, RUN_IDS, THREAD_ID, TRACE_IDS } from './fixtures';

function nodeFor(runId: string): HTMLElement {
  const node = screen.getAllByTestId('run-tree-node').find((el) => el.dataset.runId === runId);
  if (!node) throw new Error(`Run node ${runId} not found`);
  return node;
}

describe('Trace detail — run tree, inspector, payloads', () => {
  it('renders the nested run tree, selects runs, and exposes every inspector tab', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    const writeTextSpy = vi.spyOn(navigator.clipboard, 'writeText');
    renderApp(`/traces/${TRACE_IDS.support}?project_id=${PROJECT_IDS.support}`);

    expect(await screen.findByTestId('trace-detail')).toBeInTheDocument();
    expect(await screen.findByRole('heading', { level: 1, name: /support-agent\.run/ })).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByTestId('run-tree-node')).toHaveLength(4));

    // Header + metadata strip
    expect(screen.getByTestId('trace-id')).toHaveTextContent(TRACE_IDS.support);
    expect(screen.getByTestId('trace-status')).toHaveTextContent('succeeded');
    const meta = screen.getByTestId('trace-meta');
    expect(meta).toHaveTextContent('gpt-4o-mini');
    expect(meta).toHaveTextContent('prod');
    expect(meta).toHaveTextContent('1,500');
    expect(meta).toHaveTextContent('$0.000420');
    expect(screen.getByTestId('trace-thread-link')).toHaveAttribute('href', `/threads/${THREAD_ID}?project_id=${PROJECT_IDS.support}`);

    // Tree structure: root at depth 0, three children nested at depth 1.
    const nodes = screen.getAllByTestId('run-tree-node');
    expect(nodes.map((n) => n.dataset.runId)).toEqual([RUN_IDS.root, RUN_IDS.plan, RUN_IDS.tool, RUN_IDS.draft]);
    expect(nodes[0]).toHaveAttribute('data-depth', '0');
    expect(nodes[0]).toHaveAttribute('aria-level', '1');
    expect(nodes[1]).toHaveAttribute('data-depth', '1');
    expect(nodes[1]).toHaveAttribute('aria-level', '2');
    expect(screen.queryByTestId('orphan-marker')).not.toBeInTheDocument();
    expect(screen.queryByTestId('orphan-notice')).not.toBeInTheDocument();

    // Root run is selected by default.
    expect(screen.getByTestId('run-inspector-title')).toHaveTextContent('support-agent.run');
    expect(screen.getByTestId('run-inspector')).toHaveTextContent('Root run (no parent)');
    expect(screen.getByTestId('location')).toHaveTextContent(`/traces/${TRACE_IDS.support}?project_id=${PROJECT_IDS.support}`);

    // Select a child run → inspector updates and URL carries the run for deep links.
    await user.click(within(nodeFor(RUN_IDS.tool)).getByText('lookup_order'));
    await waitFor(() => expect(screen.getByTestId('run-inspector-title')).toHaveTextContent('lookup_order'));
    expect(screen.getByTestId('location')).toHaveTextContent(`run=${RUN_IDS.tool}`);

    // Parent link in Overview jumps back to the parent run.
    await user.click(await screen.findByTestId('parent-run-link'));
    await waitFor(() => expect(screen.getByTestId('run-inspector-title')).toHaveTextContent('support-agent.run'));
    expect(screen.getByTestId('location')).toHaveTextContent(`run=${RUN_IDS.root}`);

    // Back to the tool run: inspect Inputs / Outputs / Events / Error / Metadata / Usage.
    await user.click(within(nodeFor(RUN_IDS.tool)).getByText('lookup_order'));
    await waitFor(() => expect(screen.getByTestId('run-inspector-title')).toHaveTextContent('lookup_order'));

    await user.click(screen.getByTestId('run-tab-inputs'));
    const inputs = await screen.findByTestId('run-inputs');
    expect(inputs).toHaveTextContent('"order_id": "4821"');
    await user.click(screen.getByTestId('run-inputs-copy'));
    await waitFor(() =>
      expect(writeTextSpy).toHaveBeenCalledWith(expect.stringContaining('"order_id": "4821"')),
    );

    await user.click(screen.getByTestId('run-tab-outputs'));
    expect(await screen.findByTestId('run-outputs')).toHaveTextContent('out_for_delivery');

    await user.click(screen.getByTestId('run-tab-events'));
    await waitFor(() => expect(screen.getAllByTestId('run-event')).toHaveLength(1));
    expect(screen.getByTestId('run-event-name')).toHaveTextContent('tool.end');
    expect(screen.getByTestId('run-event-attributes')).toHaveTextContent('"status": 200');

    await user.click(screen.getByTestId('run-tab-error'));
    expect(await screen.findByTestId('run-error-empty')).toHaveTextContent('No error recorded');

    await user.click(screen.getByTestId('run-tab-metadata'));
    expect(await screen.findByTestId('run-metadata')).toHaveTextContent('lookup_order');
    expect(screen.getByTestId('run-metadata')).toHaveTextContent('"attempt": 1');

    await user.click(screen.getByTestId('run-tab-usage'));
    expect(await screen.findByTestId('usage-missing')).toHaveTextContent('No token usage was reported');
    expect(await screen.findByTestId('cost-value')).toHaveTextContent('—');
    expect(screen.getByTestId('cost-panel')).toHaveTextContent('Not applicable');

    // Collapse all → only the root remains; expand all → four nodes again.
    await user.click(screen.getByTestId('run-tree-collapse-all'));
    await waitFor(() => expect(screen.getAllByTestId('run-tree-node')).toHaveLength(1));
    expect(screen.getByTestId('run-tree-node')).toHaveAttribute('aria-expanded', 'false');
    await user.click(screen.getByTestId('run-tree-expand-all'));
    await waitFor(() => expect(screen.getAllByTestId('run-tree-node')).toHaveLength(4));

    // A selected run inside a collapsed branch is auto-revealed when selected via URL.
    expect(api.requestsTo('GET', `/traces/${TRACE_IDS.support}`)).toHaveLength(1);
  });

  it('shows orphan markers, failed-run errors, event timelines and priced usage/cost details', async () => {
    installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp(`/traces/${TRACE_IDS.refund}?project_id=${PROJECT_IDS.support}`);

    await screen.findByTestId('trace-detail');
    await waitFor(() => expect(screen.getAllByTestId('run-tree-node')).toHaveLength(3));

    // Orphan notice + marker: retry_worker references a parent that is not in the set.
    expect(screen.getByTestId('orphan-notice')).toHaveTextContent("parent that hasn't been received yet");
    expect(screen.getAllByTestId('orphan-marker')).toHaveLength(1);
    expect(screen.queryAllByTestId('run-tree-node').map((n) => n.dataset.runId)).toEqual([
      RUN_IDS.refundRoot,
      RUN_IDS.refundChild,
      RUN_IDS.refundOrphan,
    ]);
    const orphan = nodeFor(RUN_IDS.refundOrphan);
    expect(orphan).toHaveAttribute('data-orphan', 'true');
    expect(orphan).toHaveAttribute('data-depth', '0');
    expect(within(orphan).getByTestId('orphan-marker')).toBeInTheDocument();

    // Root failed run: overview callout + Error tab content.
    expect(screen.getByTestId('run-inspector-title')).toHaveTextContent('refund-check');
    expect(screen.getByTestId('run-inspector-status')).toHaveTextContent('failed');
    const callout = await screen.findByTestId('overview-error-callout');
    expect(callout).toHaveTextContent('Upstream provider timed out after 2 retries');
    expect(callout).toHaveTextContent('ProviderTimeoutError');
    expect(callout).toHaveTextContent('ETIMEDOUT');
    await user.click(screen.getByTestId('run-tab-error'));
    expect(await screen.findByTestId('run-error-message')).toHaveTextContent('Upstream provider timed out after 2 retries');
    const errorBlock = screen.getByTestId('run-error');
    expect(errorBlock).toHaveTextContent('ProviderTimeoutError');
    expect(errorBlock).toHaveTextContent('ETIMEDOUT');
    expect(errorBlock).toHaveTextContent('OpenAIProvider.complete');

    await user.click(screen.getByTestId('run-tab-events'));
    await waitFor(() => expect(screen.getAllByTestId('run-event')).toHaveLength(2));
    expect(screen.getByTestId('run-events')).toHaveTextContent('provider.timeout');

    await user.click(screen.getByTestId('run-tab-usage'));
    expect(await screen.findByTestId('cost-unpriced-reason')).toHaveTextContent('No model usage reported for this run');
    expect(screen.getByTestId('cost-value')).toHaveTextContent('—');

    // Priced child LLM run: token grid + estimate details.
    await user.click(within(nodeFor(RUN_IDS.refundChild)).getByText('fallback_completion'));
    await waitFor(() => expect(screen.getByTestId('run-inspector-title')).toHaveTextContent('fallback_completion'));
    await user.click(screen.getByTestId('run-tab-usage'));
    expect(await screen.findByTestId('usage-input')).toHaveTextContent('450');
    expect(screen.getByTestId('usage-output')).toHaveTextContent('150');
    expect(screen.getByTestId('usage-total')).toHaveTextContent('600');
    expect(await screen.findByTestId('cost-value')).toHaveTextContent('$0.000060');
    const costPanel = screen.getByTestId('cost-panel');
    expect(costPanel).toHaveTextContent('Estimated');
    expect(costPanel).toHaveTextContent('opensmith-reference-2025-05-v1');
    expect(costPanel).toHaveTextContent('not an actual provider bill');
    expect(costPanel).toHaveTextContent('$0.15 / 1M');
    expect(costPanel).toHaveTextContent('Billable token basis');
    expect(costPanel).toHaveTextContent('Uncached input');

    // Orphan run overview: parent-not-received state with the missing parent id.
    await user.click(within(nodeFor(RUN_IDS.refundOrphan)).getByText('retry_worker'));
    await waitFor(() => expect(screen.getByTestId('run-inspector-title')).toHaveTextContent('retry_worker'));
    expect(await screen.findByTestId('parent-missing')).toHaveTextContent('Parent not received');
    expect(screen.getByTestId('parent-missing')).toHaveTextContent('run-missing-parent-0001');
  });

  it('submits feedback with CSRF, validates input, displays existing feedback, and deletes as an admin', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp(`/traces/${TRACE_IDS.support}?project_id=${PROJECT_IDS.support}`);
    await screen.findByTestId('trace-detail');
    await waitFor(() => expect(screen.getAllByTestId('run-tree-node')).toHaveLength(4));

    await user.click(within(nodeFor(RUN_IDS.plan)).getByText('plan_response'));
    await waitFor(() => expect(screen.getByTestId('run-inspector-title')).toHaveTextContent('plan_response'));
    // Overview surfaces tokens + cost before switching tabs (QA/UX expectation).
    expect(await screen.findByTestId('overview-tokens')).toHaveTextContent('920');
    expect(screen.getByTestId('cost-value')).toHaveTextContent('$0.000180');
    expect(screen.getByTestId('cost-panel')).toHaveTextContent('opensmith-reference-2025-05-v1');
    expect(screen.getByTestId('cost-panel')).toHaveTextContent('Estimate only');
    await user.click(screen.getByTestId('run-tab-feedback'));
    expect(await screen.findByTestId('feedback-panel')).toBeInTheDocument();

    // Existing feedback for this run from the API payload.
    await waitFor(() => expect(screen.getAllByTestId('feedback-item')).toHaveLength(1));
    const list = screen.getByTestId('feedback-list');
    expect(list).toHaveTextContent('Accurate and concise');
    expect(list).toHaveTextContent('Ada Lovelace');
    expect(list).toHaveTextContent('quality');
    expect(list).toHaveTextContent('score +1');

    // At least one of score / comment is required — no request is sent otherwise.
    await user.click(screen.getByTestId('feedback-submit'));
    expect(await screen.findByText('Add a score or a comment before submitting feedback.')).toBeInTheDocument();
    expect(api.requestsTo('POST', '/feedback')).toHaveLength(0);

    // Thumbs-up populates the numeric score; submit attaches the row to the selected run.
    await user.click(screen.getByTestId('feedback-thumb-up'));
    expect(screen.getByTestId('feedback-thumb-up')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('feedback-score-input')).toHaveValue(1);
    await user.type(screen.getByTestId('feedback-comment-input'), 'Helpful and grounded.');
    await user.click(screen.getByTestId('feedback-submit'));

    await waitFor(() => expect(screen.getAllByTestId('feedback-item')).toHaveLength(2));
    const posts = api.requestsTo('POST', '/feedback');
    expect(posts).toHaveLength(1);
    expect(posts[0].headers['x-csrf-token']).toBe('test-csrf-token');
    expect(posts[0].body).toMatchObject({
      project_id: PROJECT_IDS.support,
      run_id: RUN_IDS.plan,
      key: 'quality',
      score: 1,
      comment: 'Helpful and grounded.',
      source: 'user',
      created_by_label: 'Ada Lovelace',
    });
    expect(typeof (posts[0].body as { idempotency_key?: string }).idempotency_key).toBe('string');
    expect(screen.getByTestId('feedback-list')).toHaveTextContent('Helpful and grounded.');
    expect(await screen.findByText('Feedback recorded')).toBeInTheDocument();
    expect((screen.getByTestId('feedback-score-input') as HTMLInputElement).value).toBe('');

    // Delete the newly created row (owner can manage feedback) — CSRF + project_id query.
    const newItem = screen.getAllByTestId('feedback-item').find((el) => el.textContent?.includes('Helpful and grounded.'))!;
    await user.click(within(newItem).getByTestId('feedback-delete'));
    await user.click(await screen.findByTestId('feedback-delete-confirm'));
    await waitFor(() => expect(screen.getAllByTestId('feedback-item')).toHaveLength(1));
    const deletes = api.requestsTo('DELETE', '/feedback/fb-new-1');
    expect(deletes).toHaveLength(1);
    expect(deletes[0].headers['x-csrf-token']).toBe('test-csrf-token');
    expect(deletes[0].query).toMatchObject({ project_id: PROJECT_IDS.support });
    expect(screen.getByTestId('feedback-list')).not.toHaveTextContent('Helpful and grounded.');
  });

  it('asks for a project when a trace deep link has no project context', async () => {
    installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp(`/traces/${TRACE_IDS.support}`);

    expect(await screen.findByTestId('trace-project-required')).toBeInTheDocument();
    expect(screen.getByTestId('page-title')).toHaveTextContent('111111111111');
    await user.selectOptions(await screen.findByTestId('trace-project-select'), PROJECT_IDS.support);

    expect(await screen.findByTestId('trace-detail')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByTestId('location')).toHaveTextContent(`/traces/${TRACE_IDS.support}?project_id=${PROJECT_IDS.support}`),
    );
    expect(await screen.findByTestId('run-tree')).toBeInTheDocument();
  });

  it('shows a focused not-found state for a trace that is not in the selected project', async () => {
    installFakeApi(createFakeApi());
    renderApp(`/traces/${TRACE_IDS.support}?project_id=${PROJECT_IDS.evals}`);

    const error = await screen.findByTestId('trace-error');
    expect(error).toHaveTextContent('Trace not found in this project');
    expect(error).toHaveTextContent('Eval Lab');
    expect(within(error).getByRole('link', { name: /Back to trace explorer/i })).toBeInTheDocument();
  });
});
