import { describe, expect, it } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createFakeApi, installFakeApi } from './fakeApi';
import { renderApp } from './renderApp';
import { ORG_ID, PROJECT_IDS, TEST_PASSWORD } from './fixtures';

describe('Settings — profile, security, organization', () => {
  it('updates the display name via PATCH /auth/me and refreshes the session user', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/settings');

    expect(await screen.findByRole('heading', { level: 1, name: 'Settings' })).toBeInTheDocument();
    expect(await screen.findByTestId('profile-form')).toBeInTheDocument();
    expect(screen.getByTestId('profile-name-input')).toHaveValue('Ada Lovelace');
    expect(screen.getByLabelText('Email address (read-only)')).toHaveValue('ada@acme.test');
    expect(screen.getByTestId('profile-save')).toBeDisabled();

    await user.clear(screen.getByTestId('profile-name-input'));
    await user.type(screen.getByTestId('profile-name-input'), 'Ada Byron');
    expect(screen.getByTestId('profile-save')).toBeEnabled();
    await user.click(screen.getByTestId('profile-save'));

    await waitFor(() => expect(api.requestsTo('PATCH', '/auth/me')).toHaveLength(1));
    const patch = api.requestsTo('PATCH', '/auth/me')[0];
    expect(patch.body).toEqual({ name: 'Ada Byron' });
    expect(patch.headers['x-csrf-token']).toBe('test-csrf-token');
    await waitFor(() => expect(api.user?.name).toBe('Ada Byron'));
    expect(await screen.findByText('Profile updated')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('profile-name-input')).toHaveValue('Ada Byron'));
    // Session refreshed from /auth/me, so the sidebar / user menu reflects the new name.
    expect(screen.getByTestId('user-menu')).toHaveAttribute('aria-label', 'Account menu for Ada Byron');
    expect(screen.getByTestId('settings-account-details')).toHaveTextContent('Instance administrator');
    expect(screen.getByTestId('settings-account-details')).toHaveTextContent('Owner');
  });

  it('validates and changes the password, keeping the user signed in on a wrong current password', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/settings');
    await screen.findByTestId('profile-form');
    await user.click(screen.getByTestId('settings-nav-security'));
    expect(await screen.findByTestId('change-password-form')).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent('/settings?section=security');

    // Client validation: mismatch blocks the request.
    await user.type(screen.getByTestId('current-password-input'), TEST_PASSWORD);
    await user.type(screen.getByTestId('new-password-input'), 'new-correct-horse');
    await user.type(screen.getByTestId('confirm-password-input'), 'does-not-match');
    await user.click(screen.getByTestId('change-password-submit'));
    expect(await screen.findByText('Passwords do not match.')).toBeInTheDocument();
    expect(api.requestsTo('POST', '/auth/change-password')).toHaveLength(0);

    // Wrong current password: server error is shown inline and the session is NOT dropped.
    await user.clear(screen.getByTestId('confirm-password-input'));
    await user.type(screen.getByTestId('confirm-password-input'), 'new-correct-horse');
    await user.clear(screen.getByTestId('current-password-input'));
    await user.type(screen.getByTestId('current-password-input'), 'wrong-current-password');
    await user.click(screen.getByTestId('change-password-submit'));
    expect(await screen.findByTestId('password-error')).toHaveTextContent('Current password is incorrect.');
    expect(screen.getByTestId('current-password-input')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByRole('heading', { level: 1, name: 'Settings' })).toBeInTheDocument();
    expect(api.credentials.password).toBe(TEST_PASSWORD);
    expect(api.requestsTo('POST', '/auth/change-password')).toHaveLength(1);

    // Correct current password → 204, success banner, inputs cleared, credentials rotated.
    await user.clear(screen.getByTestId('current-password-input'));
    await user.type(screen.getByTestId('current-password-input'), TEST_PASSWORD);
    await user.click(screen.getByTestId('change-password-submit'));
    expect(await screen.findByTestId('password-changed')).toHaveTextContent('Other sessions were signed out');
    await waitFor(() => expect(api.credentials.password).toBe('new-correct-horse'));
    const calls = api.requestsTo('POST', '/auth/change-password');
    expect(calls).toHaveLength(2);
    expect(calls[1].body).toEqual({ current_password: TEST_PASSWORD, new_password: 'new-correct-horse' });
    expect(calls[1].headers['x-csrf-token']).toBe('test-csrf-token');
    expect((screen.getByTestId('current-password-input') as HTMLInputElement).value).toBe('');
    expect((screen.getByTestId('new-password-input') as HTMLInputElement).value).toBe('');
  });

  it('renames the organization and lists members from the organization endpoints', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/settings?section=organization');

    const table = await screen.findByTestId('org-members-table');
    await waitFor(() => expect(screen.getAllByTestId('member-row')).toHaveLength(3));
    expect(table).toHaveTextContent('Ada Lovelace');
    expect(table).toHaveTextContent('ada@acme.test');
    expect(table).toHaveTextContent('Grace Hopper');
    expect(table).toHaveTextContent('Linus Torvalds');
    expect(table).toHaveTextContent('Owner');
    expect(table).toHaveTextContent('Admin');
    expect(table).toHaveTextContent('Member');
    expect(api.requestsTo('GET', `/organizations/${ORG_ID}/members`)).toHaveLength(1);
    const youRow = screen.getAllByTestId('member-row').find((row) => row.textContent?.includes('Ada Lovelace'))!;
    expect(youRow).toHaveTextContent('you');

    expect(screen.getByTestId('org-name-input')).toHaveValue('Acme Labs');
    expect(screen.getByTestId('org-save')).toBeDisabled();
    await user.clear(screen.getByTestId('org-name-input'));
    await user.type(screen.getByTestId('org-name-input'), 'Acme Labs Inc');
    await user.click(screen.getByTestId('org-save'));

    await waitFor(() => expect(api.requestsTo('PATCH', `/organizations/${ORG_ID}`)).toHaveLength(1));
    const patch = api.requestsTo('PATCH', `/organizations/${ORG_ID}`)[0];
    expect(patch.body).toEqual({ name: 'Acme Labs Inc' });
    expect(patch.headers['x-csrf-token']).toBe('test-csrf-token');
    await waitFor(() => expect(api.organization.name).toBe('Acme Labs Inc'));
    expect(api.memberships[0].organization_name).toBe('Acme Labs Inc');
    expect(await screen.findByText('Organization renamed')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId('org-name-input')).toHaveValue('Acme Labs Inc'));
    // Members list is untouched by a rename.
    expect(screen.getAllByTestId('member-row')).toHaveLength(3);
  });

  it('keeps organization rename disabled for members while still showing the member roster', async () => {
    const api = installFakeApi(createFakeApi({ role: 'member' }));
    renderApp('/settings?section=organization');

    await waitFor(() => expect(screen.getAllByTestId('member-row')).toHaveLength(3));
    expect(screen.getByTestId('org-readonly-note')).toHaveTextContent('Only an owner or admin can rename the organization');
    expect(screen.getByTestId('org-name-input')).toBeDisabled();
    // The save affordance is removed entirely for members (not merely disabled).
    expect(screen.queryByTestId('org-save')).not.toBeInTheDocument();
    expect(screen.getByTestId('org-members-table')).toHaveTextContent('Grace Hopper');
    expect(api.requestsTo('PATCH', `/organizations/${ORG_ID}`)).toHaveLength(0);
  });
});

describe('Settings — appearance', () => {
  it('toggles the theme from the top bar and persists the choice in localStorage', async () => {
    installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/');
    await screen.findByTestId('metric-traces');

    expect(document.documentElement).toHaveClass('dark');
    expect(screen.getByTestId('theme-toggle')).toHaveAttribute('aria-label', 'Switch to light theme');
    await user.click(screen.getByTestId('theme-toggle'));
    expect(document.documentElement).toHaveClass('light');
    expect(document.documentElement).not.toHaveClass('dark');
    expect(window.localStorage.getItem('opensmith.theme')).toBe('light');
    expect(screen.getByTestId('theme-toggle')).toHaveAttribute('aria-label', 'Switch to dark theme');
    await user.click(screen.getByTestId('theme-toggle'));
    expect(document.documentElement).toHaveClass('dark');
    expect(window.localStorage.getItem('opensmith.theme')).toBe('dark');
  });

  it('offers dark/light radio cards in Settings and applies the selection immediately', async () => {
    installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/settings?section=appearance');

    expect(await screen.findByTestId('settings-appearance')).toBeInTheDocument();
    expect(screen.getByTestId('theme-option-dark')).toBeChecked();
    expect(document.documentElement).toHaveClass('dark');

    await user.click(screen.getByTestId('theme-card-light'));
    await waitFor(() => expect(screen.getByTestId('theme-option-light')).toBeChecked());
    expect(document.documentElement).toHaveClass('light');
    expect(window.localStorage.getItem('opensmith.theme')).toBe('light');
    expect(screen.getByTestId('theme-card-light')).toHaveTextContent('Currently active');

    await user.click(screen.getByTestId('theme-card-dark'));
    await waitFor(() => expect(screen.getByTestId('theme-option-dark')).toBeChecked());
    expect(document.documentElement).toHaveClass('dark');
    expect(window.localStorage.getItem('opensmith.theme')).toBe('dark');
  });
});

describe('Settings — platform, limits, export and deletion', () => {
  it('renders version, OTLP details and limits from /meta', async () => {
    installFakeApi(createFakeApi());
    renderApp('/settings?section=platform');

    expect(await screen.findByTestId('settings-platform')).toBeInTheDocument();
    await screen.findByTestId('platform-info');
    const platform = screen.getByTestId('settings-platform');
    expect(screen.getByTestId('platform-version')).toHaveTextContent('0.1.1');
    expect(screen.getByTestId('platform-data-format')).toHaveTextContent('1');
    expect(platform).toHaveTextContent('http/protobuf');
    expect(platform).toHaveTextContent('http/json');
    expect(platform).toHaveTextContent('Content-Encoding: gzip');
    expect(screen.getByTestId('otlp-endpoint')).toHaveTextContent('/api/v1/otlp/v1/traces');
    expect(screen.getByTestId('otlp-endpoint')).toHaveTextContent('http://localhost:3000/api/v1/otlp');
    expect(screen.getByTestId('limit-max_payload_bytes')).toHaveTextContent('256 KiB');
    expect(screen.getByTestId('limit-max_batch_bytes')).toHaveTextContent('1 MiB');
    expect(screen.getByTestId('limit-max_batch_events')).toHaveTextContent('500');
    expect(screen.getByTestId('limit-max_string_chars')).toHaveTextContent('65,536');
    expect(screen.getByTestId('limit-otlp_max_body_bytes')).toHaveTextContent('4 MiB');
    const setup = screen.getByTestId('settings-otlp-setup');
    expect(setup).toHaveTextContent('OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:3000/api/v1/otlp');
    expect(setup).toHaveTextContent('OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf');
    expect(screen.getByTestId('settings-limits')).toHaveTextContent('additive within v1');
  });

  it('exports project data as an authenticated blob download and deletes data only after the exact typed slug', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/settings?section=danger');

    const zone = await screen.findByTestId('danger-zone');
    await waitFor(() => expect(screen.getByTestId('danger-project-select')).toHaveValue(PROJECT_IDS.support));
    expect(zone).toHaveTextContent('Permanently deletes all traces, runs, threads, feedback, ingestion jobs and ingestion batches');
    expect(screen.getByTestId('settings-danger')).toHaveTextContent('Retention window: 30 days');
    expect(screen.getByTestId('danger-project-select')).toBeEnabled();

    // Export via authenticated GET → blob → anchor download with server-provided filename.
    await user.click(screen.getByTestId('export-button'));
    const exportResult = await screen.findByTestId('export-result');
    expect(exportResult).toHaveTextContent('opensmith-support-copilot-20261224T000000Z.ndjson');
    expect(api.exportCount).toBe(1);
    expect(api.lastExportProjectId).toBe(PROJECT_IDS.support);
    expect(api.requestsTo('GET', `/projects/${PROJECT_IDS.support}/export`)).toHaveLength(1);
    expect(HTMLAnchorElement.prototype.click).toHaveBeenCalled();
    expect(await screen.findByText('Export downloaded')).toBeInTheDocument();

    // Typed-slug confirmation gates deletion.
    const deleteButton = screen.getByTestId('delete-data-button');
    const confirmInput = screen.getByTestId('delete-confirm-input');
    expect(deleteButton).toBeDisabled();
    await user.type(confirmInput, 'wrong-slug');
    expect(deleteButton).toBeDisabled();
    await user.clear(confirmInput);
    await user.type(confirmInput, 'support-copilot');
    expect(deleteButton).toBeEnabled();
    expect(api.requestsTo('DELETE', `/projects/${PROJECT_IDS.support}/data`)).toHaveLength(0);

    await user.click(deleteButton);
    const result = await screen.findByTestId('delete-data-result');
    expect(result).toHaveTextContent('Project data deleted');
    expect(screen.getByTestId('deleted-traces')).toHaveTextContent('28');
    expect(screen.getByTestId('deleted-runs')).toHaveTextContent('33');
    expect(screen.getByTestId('deleted-threads')).toHaveTextContent('1');
    expect(screen.getByTestId('deleted-feedback')).toHaveTextContent('2');
    expect(screen.getByTestId('deleted-jobs')).toHaveTextContent('28');
    expect(screen.getByTestId('deleted-batches')).toHaveTextContent('28');
    const deletes = api.requestsTo('DELETE', `/projects/${PROJECT_IDS.support}/data`);
    expect(deletes).toHaveLength(1);
    expect(deletes[0].query).toMatchObject({ confirm: 'support-copilot' });
    expect(deletes[0].headers['x-csrf-token']).toBe('test-csrf-token');
    expect(api.traces.filter((t) => t.project_id === PROJECT_IDS.support)).toHaveLength(0);
    // API keys and project settings survive data deletion.
    expect(api.keys.filter((k) => k.project_id === PROJECT_IDS.support)).toHaveLength(2);
    expect(api.projects.some((p) => p.id === PROJECT_IDS.support)).toBe(true);
    await waitFor(() => expect((confirmInput as HTMLInputElement).value).toBe(''));
  });

  it('keeps deletion disabled for members but still lets them export', async () => {
    const api = installFakeApi(createFakeApi({ role: 'member' }));
    const user = userEvent.setup();
    renderApp('/settings?section=danger');

    await screen.findByTestId('danger-zone');
    expect(screen.getByTestId('danger-readonly-note')).toHaveTextContent('Deleting project data requires an organization owner or admin');
    expect(screen.getByTestId('delete-confirm-input')).toBeDisabled();
    expect(screen.getByTestId('delete-data-button')).toBeDisabled();
    expect(screen.getByTestId('export-button')).toBeEnabled();

    await user.click(screen.getByTestId('export-button'));
    expect(await screen.findByTestId('export-result')).toBeInTheDocument();
    expect(api.exportCount).toBe(1);
    expect(api.requestsTo('DELETE', `/projects/${PROJECT_IDS.support}/data`)).toHaveLength(0);
  });
});
