import { describe, expect, it } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createFakeApi, installFakeApi } from './fakeApi';
import { renderApp } from './renderApp';
import { PROJECT_IDS } from './fixtures';

function cardFor(projectId: string): HTMLElement {
  const card = screen.getAllByTestId('project-card').find((el) => el.dataset.projectId === projectId);
  if (!card) throw new Error(`Project card ${projectId} not found`);
  return card;
}

describe('Projects', () => {
  it('validates and creates a project through the modal, then shows it in the list', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/projects');

    expect(await screen.findByRole('heading', { level: 1, name: 'Projects' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByTestId('project-card')).toHaveLength(3));
    expect(screen.getByTestId('projects-count')).toHaveTextContent('3 projects visible · 2 active · 1 archived');

    await user.click(screen.getByTestId('new-project-button'));
    expect(await screen.findByTestId('project-form-dialog')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Create a project' })).toBeInTheDocument();

    // Client-side validation: empty name blocks the request.
    await user.click(screen.getByTestId('project-form-submit'));
    expect(await screen.findByText('Enter a project name.')).toBeInTheDocument();
    expect(api.requestsTo('POST', '/projects')).toHaveLength(0);

    await user.type(screen.getByTestId('project-name-input'), 'Support Copilot Two');
    await user.type(screen.getByTestId('project-description-input'), 'Second support workspace');
    await user.type(screen.getByTestId('project-retention-input'), '14');
    await user.click(screen.getByTestId('project-form-submit'));

    await waitFor(() => expect(api.requestsTo('POST', '/projects')).toHaveLength(1));
    const post = api.requestsTo('POST', '/projects')[0];
    expect(post.headers['x-csrf-token']).toBe('test-csrf-token');
    expect(post.body).toEqual({ name: 'Support Copilot Two', description: 'Second support workspace', retention_days: 14 });

    await waitFor(() => expect(screen.getAllByTestId('project-card')).toHaveLength(4));
    const created = screen.getAllByTestId('project-card').find((c) => c.textContent?.includes('Support Copilot Two'))!;
    expect(created).toHaveTextContent('support-copilot-two');
    expect(created).toHaveTextContent('14 days');
    expect(created).toHaveTextContent('active');
    expect(await screen.findByText('Project created')).toBeInTheDocument();
    expect(screen.queryByTestId('project-form-dialog')).not.toBeInTheDocument();
    expect(api.projects).toHaveLength(4);
  });

  it('edits a project and archives / reactivates it with confirmation', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/projects');
    await waitFor(() => expect(screen.getAllByTestId('project-card')).toHaveLength(3));

    // Edit: fields are prefilled from the existing project.
    await user.click(screen.getByRole('button', { name: 'Edit project Support Copilot' }));
    expect(await screen.findByTestId('project-form-dialog')).toBeInTheDocument();
    expect(screen.getByTestId('project-name-input')).toHaveValue('Support Copilot');
    expect(screen.getByTestId('project-description-input')).toHaveValue('Production support agent tracing customer order conversations.');
    expect(screen.getByTestId('project-retention-input')).toHaveValue(30);
    expect(screen.getByTestId('project-status-input')).toHaveValue('active');

    await user.clear(screen.getByTestId('project-name-input'));
    await user.type(screen.getByTestId('project-name-input'), 'Support Copilot Pro');
    await user.clear(screen.getByTestId('project-description-input'));
    await user.type(screen.getByTestId('project-description-input'), 'Updated production support tracing.');
    await user.clear(screen.getByTestId('project-retention-input'));
    await user.type(screen.getByTestId('project-retention-input'), '60');
    await user.click(screen.getByTestId('project-form-submit'));

    await waitFor(() => expect(api.requestsTo('PATCH', `/projects/${PROJECT_IDS.support}`)).toHaveLength(1));
    expect(api.requestsTo('PATCH', `/projects/${PROJECT_IDS.support}`)[0].body).toEqual({
      name: 'Support Copilot Pro',
      description: 'Updated production support tracing.',
      status: 'active',
      retention_days: 60,
    });
    await waitFor(() => expect(cardFor(PROJECT_IDS.support)).toHaveTextContent('Support Copilot Pro'));
    expect(cardFor(PROJECT_IDS.support)).toHaveTextContent('60 days');
    expect(cardFor(PROJECT_IDS.support)).toHaveTextContent('support-copilot-pro');
    expect(await screen.findByText('Project updated')).toBeInTheDocument();

    // Archive: confirmation required, then PATCH {status: archived} and card reflects archived state.
    await user.click(screen.getByRole('button', { name: 'Archive project Eval Lab' }));
    expect(await screen.findByTestId('confirm-dialog')).toHaveTextContent('Archive “Eval Lab”?');
    await user.click(screen.getByTestId('project-status-confirm'));
    await waitFor(() => expect(api.requestsTo('PATCH', `/projects/${PROJECT_IDS.evals}`)).toHaveLength(1));
    expect(api.requestsTo('PATCH', `/projects/${PROJECT_IDS.evals}`)[0].body).toEqual({ status: 'archived' });
    await waitFor(() => expect(cardFor(PROJECT_IDS.evals)).toHaveAttribute('data-project-status', 'archived'));
    expect(cardFor(PROJECT_IDS.evals)).toHaveTextContent('Archived — traces remain readable');
    expect(await screen.findByRole('button', { name: 'Reactivate project Eval Lab' })).toBeInTheDocument();

    // Reactivate: confirmation again, PATCH {status: active}.
    await user.click(screen.getByRole('button', { name: 'Reactivate project Eval Lab' }));
    await user.click(await screen.findByTestId('project-status-confirm'));
    await waitFor(() => expect(api.requestsTo('PATCH', `/projects/${PROJECT_IDS.evals}`)).toHaveLength(2));
    expect(api.requestsTo('PATCH', `/projects/${PROJECT_IDS.evals}`)[1].body).toEqual({ status: 'active' });
    await waitFor(() => expect(cardFor(PROJECT_IDS.evals)).toHaveAttribute('data-project-status', 'active'));
    expect(api.projects.find((p) => p.id === PROJECT_IDS.evals)?.status).toBe('active');
  });

  it('disables and explains owner/admin actions for members while keeping projects readable', async () => {
    installFakeApi(createFakeApi({ role: 'member' }));
    renderApp('/projects');

    await waitFor(() => expect(screen.getAllByTestId('project-card')).toHaveLength(3));
    expect(screen.getByTestId('projects-readonly-banner')).toHaveTextContent('Member');
    expect(screen.getByTestId('projects-readonly-banner')).toHaveTextContent('requires an organization owner or admin');
    expect(screen.getByTestId('new-project-button')).toBeDisabled();
    expect(screen.queryByTestId('project-edit-button')).not.toBeInTheDocument();
    expect(screen.queryByTestId('project-status-button')).not.toBeInTheDocument();
    expect(screen.getAllByTestId('project-readonly-note')).toHaveLength(3);
    // Read-only navigation is still available.
    expect(screen.getAllByTestId('project-open-traces')).toHaveLength(3);
    expect(screen.getByText('Role: Member')).toBeInTheDocument();
  });

  it('shows an error state and recovers when the project list fails to load', async () => {
    const api = createFakeApi();
    api.failNextRequest('GET', '/projects', 500, 'internal_error', 'Project store unavailable.');
    installFakeApi(api);
    const user = userEvent.setup();
    renderApp('/projects');

    const error = await screen.findByTestId('projects-error');
    expect(error).toHaveTextContent('Project store unavailable.');
    await user.click(within(error).getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.getAllByTestId('project-card')).toHaveLength(3));
  });
});
