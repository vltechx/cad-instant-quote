// Keep a reloaded tab signed in when the saved access token has already expired.
//
// The tokens are in sessionStorage (see config.ts), so a reload finds them. But if the tab was away
// for more than an hour, the access token has expired: react-oidc-context then reports "not signed in",
// and oidc-client-ts only renews tokens that are still valid. The refresh token lasts 1 day, so swap it
// for fresh tokens once, here. If that fails (refresh token expired, or revoked by sign-out elsewhere),
// forget the saved user: the sign-in card shows, as before.

import { useEffect, useRef } from 'react';
import { useAuth } from 'react-oidc-context';

export function useResumeSession(): void {
  const auth = useAuth();
  const tried = useRef(false); // once per page load; refs survive React StrictMode's double effect
  const canResume = !auth.isLoading && auth.user?.expired === true && Boolean(auth.user.refresh_token);

  useEffect(() => {
    if (!canResume || tried.current) return;
    tried.current = true;
    void auth.signinSilent().then((user) => (user ? undefined : auth.removeUser()));
  }, [canResume, auth]);
}
