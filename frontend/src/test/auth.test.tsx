import { describe, expect, it } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createFakeApi, installFakeApi } from './fakeApi';
import { renderApp } from './renderApp';
import { TEST_EMAIL, TEST_PASSWORD } from './fixtures';

describe('authentication & session flow', () => {
  it('redirects unauthenticated visitors to login and signs in via the real API', async () => {
    const api = installFakeApi(createFakeApi({ authenticated: false }));
    const user = userEvent.setup();
    renderApp('/traces');

    expect(await screen.findByRole('heading', { level: 1, name: 'Welcome back' })).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent('/login');

    await user.type(screen.getByLabelText('Email address'), TEST_EMAIL);
    await user.type(screen.getByLabelText('Password'), TEST_PASSWORD);
    await user.click(screen.getByTestId('login-submit'));

    // Login resolves, session cookie is set by the fake server, and the original destination is restored.
    expect(await screen.findByRole('heading', { level: 1, name: 'Trace explorer' })).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent('/traces');
    expect(api.authenticated).toBe(true);

    const loginCalls = api.requestsTo('POST', '/auth/login');
    expect(loginCalls).toHaveLength(1);
    expect(loginCalls[0].body).toEqual({ email: TEST_EMAIL, password: TEST_PASSWORD });
    // No CSRF token exists before login; unsafe unauthenticated endpoints must not be blocked.
    expect(loginCalls[0].headers['x-csrf-token']).toBeUndefined();
    // The authenticated follow-up calls succeeded.
    expect(api.requestsTo('GET', '/projects')).toHaveLength(1);
    expect(api.requestsTo('GET', '/traces').length).toBeGreaterThanOrEqual(1);
  });

  it('shows a clear error for invalid credentials and stays on the login page', async () => {
    const api = installFakeApi(createFakeApi({ authenticated: false }));
    const user = userEvent.setup();
    renderApp('/login');
    await screen.findByRole('heading', { level: 1, name: 'Welcome back' });

    await user.type(screen.getByLabelText('Email address'), TEST_EMAIL);
    await user.type(screen.getByLabelText('Password'), 'not-the-right-password');
    await user.click(screen.getByTestId('login-submit'));

    const alert = await screen.findByTestId('login-error');
    expect(alert).toHaveTextContent('Incorrect email or password');
    expect(screen.getByRole('heading', { level: 1, name: 'Welcome back' })).toBeInTheDocument();
    expect(api.authenticated).toBe(false);
    expect(api.requestsTo('POST', '/auth/login')).toHaveLength(1);
  });

  it('validates required fields before sending a login request', async () => {
    const api = installFakeApi(createFakeApi({ authenticated: false }));
    const user = userEvent.setup();
    renderApp('/login');
    await screen.findByRole('heading', { level: 1, name: 'Welcome back' });

    await user.click(screen.getByTestId('login-submit'));
    expect(await screen.findByText('Enter your email address.')).toBeInTheDocument();
    expect(screen.getByText('Enter your password.')).toBeInTheDocument();
    expect(api.requestsTo('POST', '/auth/login')).toHaveLength(0);
  });

  it('redirects to login and explains when a session expires (401 handling)', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/');
    expect(await screen.findByRole('heading', { level: 1, name: 'Dashboard' })).toBeInTheDocument();
    await screen.findByTestId('metric-traces');

    api.expireSession();
    await user.click(screen.getByRole('button', { name: 'Refresh dashboard' }));

    expect(await screen.findByRole('heading', { level: 1, name: 'Welcome back' })).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent('/login');
    expect(await screen.findByText(/session has expired/i)).toBeInTheDocument();
  });

  it('signs out from the user menu with CSRF and returns to login', async () => {
    const api = installFakeApi(createFakeApi());
    const user = userEvent.setup();
    renderApp('/');
    await screen.findByTestId('metric-traces');

    await user.click(screen.getByTestId('user-menu'));
    const logout = await screen.findByTestId('user-menu-logout');
    await user.click(logout);

    expect(await screen.findByRole('heading', { level: 1, name: 'Welcome back' })).toBeInTheDocument();
    await waitFor(() => expect(api.authenticated).toBe(false));
    const logoutCalls = api.requestsTo('POST', '/auth/logout');
    expect(logoutCalls).toHaveLength(1);
    expect(logoutCalls[0].headers['x-csrf-token']).toBe('test-csrf-token');
    expect(screen.getByTestId('location')).toHaveTextContent('/login');
  });
});

describe('first-run bootstrap', () => {
  it('validates the form, bootstraps the instance, then signs the new admin in', async () => {
    const api = installFakeApi(createFakeApi({ bootstrap: true }));
    const user = userEvent.setup();
    renderApp('/');

    expect(await screen.findByRole('heading', { level: 1, name: 'Initialize your OpenSmith instance' })).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent('/bootstrap');

    await user.type(screen.getByLabelText('Your name'), 'Grace Hopper');
    await user.type(screen.getByLabelText('Organization name'), 'Navy Computing');
    await user.type(screen.getByLabelText('Work email'), 'grace@navy.test');
    await user.type(screen.getByLabelText('Password'), 'supersecret-passphrase');
    await user.type(screen.getByLabelText('Confirm password'), 'different-passphrase');
    await user.click(screen.getByTestId('bootstrap-submit'));

    expect(await screen.findByText('Passwords do not match.')).toBeInTheDocument();
    expect(api.requestsTo('POST', '/auth/bootstrap')).toHaveLength(0);

    await user.clear(screen.getByTestId('bootstrap-confirm-password'));
    await user.type(screen.getByTestId('bootstrap-confirm-password'), 'supersecret-passphrase');
    await user.click(screen.getByTestId('bootstrap-submit'));

    expect(await screen.findByRole('heading', { level: 1, name: 'Dashboard' })).toBeInTheDocument();
    const bootCalls = api.requestsTo('POST', '/auth/bootstrap');
    expect(bootCalls).toHaveLength(1);
    expect(bootCalls[0].body).toEqual({
      name: 'Grace Hopper',
      email: 'grace@navy.test',
      organization_name: 'Navy Computing',
      password: 'supersecret-passphrase',
    });
    // Bootstrap does not log in by itself: the UI follows up with /auth/login.
    const loginCalls = api.requestsTo('POST', '/auth/login');
    expect(loginCalls).toHaveLength(1);
    expect(loginCalls[0].body).toEqual({ email: 'grace@navy.test', password: 'supersecret-passphrase' });
    expect(api.authenticated).toBe(true);
    expect(api.user?.name).toBe('Grace Hopper');
    expect(screen.getByTestId('location')).toHaveTextContent(/^\/$/);
  });

  it('requires a password of at least 10 characters', async () => {
    const api = installFakeApi(createFakeApi({ bootstrap: true }));
    const user = userEvent.setup();
    renderApp('/bootstrap');
    await screen.findByRole('heading', { level: 1, name: 'Initialize your OpenSmith instance' });

    await user.type(screen.getByLabelText('Your name'), 'Grace Hopper');
    await user.type(screen.getByLabelText('Organization name'), 'Navy Computing');
    await user.type(screen.getByLabelText('Work email'), 'grace@navy.test');
    await user.type(screen.getByTestId('bootstrap-password'), 'short');
    await user.type(screen.getByLabelText('Confirm password'), 'short');
    await user.click(screen.getByTestId('bootstrap-submit'));

    expect(await screen.findByText('Use at least 10 characters.')).toBeInTheDocument();
    expect(api.requestsTo('POST', '/auth/bootstrap')).toHaveLength(0);
  });
});
