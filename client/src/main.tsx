import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { AuthProvider } from 'react-oidc-context';
import { CognitoApp, DevApp } from './App';
import { AUTH_MODE, cognitoSettings, oidcConfig } from './auth/config';
import './styles.css';

// One cache for all server state. Angular analogy: a root-provided service.
const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: false } },
});

function Root() {
  if (AUTH_MODE === 'dev') return <DevApp />;
  const settings = cognitoSettings();
  return (
    // Angular analogy: AuthProvider is a root-provided auth service; useAuth() injects it.
    <AuthProvider {...oidcConfig(settings, window.location.origin)}>
      <CognitoApp settings={settings} />
    </AuthProvider>
  );
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <Root />
    </QueryClientProvider>
  </StrictMode>,
);
