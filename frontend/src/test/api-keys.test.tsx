import { describe, expect, it, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createFakeApi, installFakeApi } from './fakeApi';
import { renderApp } from './renderApp';
import { PROJECT_IDS } from './fixtures';

describe('API Keys', () => {
  it('creates a key, reveals the full key exactly once, supports copy, and never shows it again after dismissal', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    const writeTextSpy = vi.spyOn(navigator.clipboard, 'writeText');
    renderApp('/api-keys');

    expect(await screen.findByRole('heading', { level: 1, name: 'API Keys' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByTestId('api-key-row')).toHaveLength(2));
    expect(screen.getByTestId('keys-count')).toHaveTextContent('1 active / 2 total');
    // Only prefix + last4 are shown for existing keys.
    expect(screen.getAllByTestId('api-key-masked')[0]).toHaveTextContent('osm_live_ab12cd34…9f2a');
    expect(document.body.textContent).not.toContain('osm_live_secret');

    // Create modal: validation, then submit.
    await user.click(screen.getByTestId('new-api-key-button'));
    expect(await screen.findByTestId('create-key-dialog')).toBeInTheDocument();
    expect(screen.getByTestId('scope-checkbox-ingest')).toBeChecked();
    await user.click(screen.getByTestId('create-key-submit'));
    expect(await screen.findByText('Enter a name so your team can recognize this key.')).toBeInTheDocument();
    expect(api.requestsTo('POST', `/projects/${PROJECT_IDS.support}/api-keys`)).toHaveLength(0);

    await user.type(screen.getByTestId('api-key-name-input'), 'Staging agent');
    await user.click(screen.getByTestId('create-key-submit'));

    const reveal = await screen.findByTestId('reveal-key-dialog');
    expect(reveal).toBeInTheDocument();
    expect(screen.getByTestId('reveal-title')).toHaveTextContent('API key created — copy it now');
    expect(reveal).toHaveTextContent('You will not see this key again.');
    const fullKey = api.issuedKeys[0];
    expect(fullKey).toMatch(/^osm_live_[0-9a-f]+$/);
    expect(screen.getByTestId('revealed-key')).toHaveTextContent(fullKey);

    const createCalls = api.requestsTo('POST', `/projects/${PROJECT_IDS.support}/api-keys`);
    expect(createCalls).toHaveLength(1);
    expect(createCalls[0].headers['x-csrf-token']).toBe('test-csrf-token');
    expect(createCalls[0].body).toEqual({ name: 'Staging agent', scopes: ['ingest'] });

    // Copy the key from the reveal dialog.
    await user.click(screen.getByTestId('reveal-copy-button'));
    await waitFor(() => expect(writeTextSpy).toHaveBeenCalledWith(fullKey));

    // Dismiss → the key is gone from the DOM and the list only shows the mask.
    await user.click(screen.getByTestId('reveal-done'));
    await waitFor(() => expect(screen.queryByTestId('reveal-key-dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getAllByTestId('api-key-row')).toHaveLength(3));
    expect(document.body.textContent).not.toContain(fullKey);
    expect(screen.getByText('Staging agent')).toBeInTheDocument();
    const newKey = api.keys.find((k) => k.name === 'Staging agent')!;
    expect(document.body.textContent).toContain(`${newKey.prefix}…${newKey.last4}`);
    expect(screen.getByTestId('keys-count')).toHaveTextContent('2 active / 3 total');
    expect(await screen.findByText('Full key hidden')).toBeInTheDocument();
    // The key is never kept in browser storage.
    expect(JSON.stringify(window.localStorage)).not.toContain(fullKey);
  });

  it('rotates a key (new key shown once) and revokes it with confirmation', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/api-keys');
    await waitFor(() => expect(screen.getAllByTestId('api-key-row')).toHaveLength(2));

    // Rotate "Production agent".
    await user.click(screen.getByRole('button', { name: 'Rotate API key Production agent' }));
    expect(await screen.findByTestId('confirm-dialog')).toHaveTextContent('Rotate “Production agent”?');
    await user.click(screen.getByTestId('rotate-key-confirm'));

    expect(await screen.findByTestId('reveal-key-dialog')).toBeInTheDocument();
    expect(screen.getByTestId('reveal-title')).toHaveTextContent('API key rotated');
    const rotatedKey = api.issuedKeys[0];
    expect(screen.getByTestId('revealed-key')).toHaveTextContent(rotatedKey);
    const rotateCalls = api.requestsTo('POST', `/projects/${PROJECT_IDS.support}/api-keys/key-1/rotate`);
    expect(rotateCalls).toHaveLength(1);
    expect(rotateCalls[0].headers['x-csrf-token']).toBe('test-csrf-token');

    await user.click(screen.getByTestId('reveal-done'));
    await waitFor(() => expect(screen.queryByTestId('reveal-key-dialog')).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getAllByTestId('api-key-row')).toHaveLength(3));
    expect(document.body.textContent).not.toContain(rotatedKey);
    const rows = screen.getAllByTestId('api-key-row');
    const oldRow = rows.find((r) => r.dataset.keyId === 'key-1')!;
    expect(oldRow).toHaveAttribute('data-key-status', 'revoked');
    expect(oldRow).toHaveTextContent('Revoked');
    // Exactly one active key remains → one rotate + one revoke button.
    expect(screen.getAllByTestId('api-key-rotate')).toHaveLength(1);
    expect(screen.getAllByTestId('api-key-revoke')).toHaveLength(1);
    const newKey = api.keys.find((k) => k.id !== 'key-1' && k.id !== 'key-2' && k.project_id === PROJECT_IDS.support)!;
    expect(newKey.rotated_from_id).toBe('key-1');
    expect(screen.getAllByTestId('api-key-masked').map((el) => el.textContent)).toContain(`${newKey.prefix}…${newKey.last4}`);

    // Revoke the rotated key after confirmation.
    await user.click(screen.getByTestId('api-key-revoke'));
    expect(await screen.findByTestId('confirm-dialog')).toHaveTextContent('Revoke “Production agent”?');
    await user.click(screen.getByTestId('revoke-key-confirm'));
    await waitFor(() => expect(screen.getByTestId('keys-count')).toHaveTextContent('0 active / 3 total'));
    const revokeCalls = api.requestsTo('DELETE', `/projects/${PROJECT_IDS.support}/api-keys/${newKey.id}`);
    expect(revokeCalls).toHaveLength(1);
    expect(revokeCalls[0].headers['x-csrf-token']).toBe('test-csrf-token');
    expect(await screen.findByText('API key revoked')).toBeInTheDocument();
    expect(api.keys.find((k) => k.id === newKey.id)?.status).toBe('revoked');
    expect(screen.queryByTestId('api-key-revoke')).not.toBeInTheDocument();

    // Switching project loads that project's keys.
    await user.selectOptions(screen.getByTestId('keys-project-select'), PROJECT_IDS.evals);
    await waitFor(() => expect(screen.getByText('Eval runner')).toBeInTheDocument());
    expect(screen.getAllByTestId('api-key-row')).toHaveLength(1);
    expect(screen.getByTestId('api-key-masked')).toHaveTextContent('osm_live_eval0001…beef');
    expect(screen.getByTestId('location')).toHaveTextContent(`project=${PROJECT_IDS.evals}`);
    expect(api.requestsTo('GET', `/projects/${PROJECT_IDS.evals}/api-keys`)).toHaveLength(1);
    expect(screen.getByTestId('keys-count')).toHaveTextContent('1 active / 1 total');
  });

  it('explains role restrictions to members and does not expose key management', async () => {
    const api = installFakeApi(createFakeApi({ role: 'member' }));
    renderApp('/api-keys');

    const denied = await screen.findByTestId('keys-role-denied');
    expect(denied).toHaveTextContent('API keys are restricted to owners and admins');
    expect(denied).toHaveTextContent('Member');
    expect(screen.getByTestId('new-api-key-button')).toBeDisabled();
    expect(screen.queryByTestId('keys-panel')).not.toBeInTheDocument();
    expect(api.requestsTo('GET', `/projects/${PROJECT_IDS.support}/api-keys`)).toHaveLength(0);
  });

  it('shows an empty state and an error state with retry', async () => {
    const api = createFakeApi();
    api.keys.splice(0, api.keys.length);
    api.failNextRequest('GET', `/projects/${PROJECT_IDS.support}/api-keys`, 500, 'internal_error', 'Key store unavailable.');
    installFakeApi(api);
    const user = userEvent.setup();
    renderApp('/api-keys');

    const error = await screen.findByTestId('keys-error');
    expect(error).toHaveTextContent('Key store unavailable.');
    await user.click(within(error).getByRole('button', { name: 'Try again' }));
    const empty = await screen.findByTestId('keys-empty');
    expect(empty).toHaveTextContent('No API keys yet');
    expect(within(empty).getByRole('button', { name: 'Create API key' })).toBeInTheDocument();
    expect(screen.getByTestId('keys-usage-info')).toBeInTheDocument();
  });
});
