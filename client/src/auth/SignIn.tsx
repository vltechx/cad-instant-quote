// Sign-in UI for cognito mode: the "Sign in with Google" card, and the signed-in account bar.

import { useEffect } from 'react';

interface SignInCardProps {
  loading: boolean;
  /** e.g. Cognito's "PreTokenGeneration failed with error This account is not allowed to use this app." */
  error?: string;
  onSignIn: () => void;
  /** Ends the Cognito session. Cognito remembers the last Google account and would reuse it on the
   *  next sign-in without asking Google, so a refused account would be stuck without this. */
  onTryAnotherAccount: () => void;
}

// The allowlist trigger's message (api/app/workers/pre_token_generation.py), wrapped by Cognito.
const NOT_ALLOWED = 'not allowed to use this app';

export function signInErrorText(error: string): string {
  return error.includes(NOT_ALLOWED) ? "This Google account isn't allowed to use this app." : `Sign-in failed: ${error}`;
}

export function SignInCard({ loading, error, onSignIn, onTryAnotherAccount }: SignInCardProps) {
  // After a refused sign-in, Cognito sends the browser back with ?error=...&state=...; tidy the address bar.
  useEffect(() => {
    if (error && window.location.search) window.history.replaceState({}, document.title, window.location.pathname);
  }, [error]);

  return (
    <section className="card signin" aria-label="Sign in">
      <p className="card-title">Sign in to run DFM checks and get an instant quote</p>
      <p className="muted small">Your parts and quotes stay private to your account. Quotes are a demo: the prices are fake.</p>
      <button type="button" className="primary" onClick={onSignIn} disabled={loading}>
        {loading ? 'Signing in…' : 'Sign in with Google'}
      </button>
      {error && (
        <div className="signin-error small" role="alert">
          <p>{signInErrorText(error)}</p>
          <p>
            <button type="button" className="link" onClick={onTryAnotherAccount}>
              Try another account
            </button>{' '}
            (forgets this account here, so Google lets you choose)
          </p>
        </div>
      )}
    </section>
  );
}

/** The name to show for the signed-in user: Google's name (Cognito maps it into the ID token), never
 *  the email address, which stays off the screen. */
export function displayName(profile: { name?: unknown; given_name?: unknown } | undefined): string {
  for (const value of [profile?.name, profile?.given_name]) {
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return 'your Google account';
}

interface AccountBarProps {
  name: string;
  onSignOut: () => void;
}

export function AccountBar({ name, onSignOut }: AccountBarProps) {
  return (
    <div className="account">
      <span className="small">
        Signed in as <strong>{name}</strong>
      </span>
      <button type="button" className="link small" onClick={onSignOut}>
        Sign out
      </button>
    </div>
  );
}
