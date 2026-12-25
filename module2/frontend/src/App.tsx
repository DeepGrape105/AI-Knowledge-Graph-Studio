import { ReactFlowProvider } from 'reactflow';
import 'reactflow/dist/style.css';
import { useState, useEffect } from 'react';

import { ErrorBoundary } from './components/ErrorBoundary';
import { GraphWorkspace } from './v1/GraphWorkspace';
import { getAuthToken, clearAuthToken, setAuthToken, type AuthUser } from './auth';
import { isRecoveryMode } from './recoveryMode';
import { getCurrentUser, login } from './services/recoveryAuth';
import { setVerifiedUserId } from './utils/privateStorage';
import { nodeDetailCache } from './services/nodeDetailCache';
import { RecoveryLogin } from './components/RecoveryLogin';

function App() {
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [verifiedUser, setVerifiedUser] = useState<AuthUser | null>(null);

  const endRecoverySession = () => {
    clearAuthToken();
    setVerifiedUserId(null);
    nodeDetailCache.clear();
    setVerifiedUser(null);
    setIsAuthenticated(false);
  };

  useEffect(() => {
    if (isRecoveryMode) {
      const url = new URL(window.location.href);
      if (url.searchParams.has('token')) {
        url.searchParams.delete('token');
        window.history.replaceState({}, '', url.pathname + url.search + url.hash);
      }
      let cancelled = false;
      const onExpired = () => {
        cancelled = true;
        clearAuthToken();
        setVerifiedUserId(null);
        nodeDetailCache.clear();
        setVerifiedUser(null);
        setIsAuthenticated(false);
        setIsLoading(false);
      };
      window.addEventListener('knote:auth-expired', onExpired);
      const token = getAuthToken();
      if (token) {
        getCurrentUser(token).then(user => {
          if (cancelled) return;
          setVerifiedUserId(user.id);
          setVerifiedUser(user);
          setIsAuthenticated(true);
        }).catch(() => {
          if (!cancelled) onExpired();
        }).finally(() => {
          if (!cancelled) setIsLoading(false);
        });
      } else {
        setIsLoading(false);
      }
      return () => {
        cancelled = true;
        window.removeEventListener('knote:auth-expired', onExpired);
      };
    }
    const token = getAuthToken();
    if (!token) {
      const currentUrl = encodeURIComponent(window.location.href);
      window.location.href = `http://localhost:3340/login?redirect=${currentUrl}`;
      setIsLoading(false);
      return;
    }
    let cancelled = false;
    getCurrentUser(token).then(user => {
      if (cancelled) return;
      setVerifiedUserId(user.id);
      setVerifiedUser(user);
      setIsAuthenticated(true);
    }).catch(() => {
      if (cancelled) return;
      clearAuthToken();
      setVerifiedUserId(null);
      const currentUrl = encodeURIComponent(window.location.href);
      window.location.href = `http://localhost:3340/login?redirect=${currentUrl}`;
    }).finally(() => {
      if (!cancelled) setIsLoading(false);
    });
    return () => { cancelled = true; };
  }, []);

  const loginToRecovery = async (usernameOrEmail: string, password: string) => {
    const response = await login(usernameOrEmail, password);
    const user = await getCurrentUser(response.token);
    nodeDetailCache.clear();
    setVerifiedUserId(user.id);
    setAuthToken(response.token);
    setVerifiedUser(user);
    setIsAuthenticated(true);
  };

  if (isLoading) {
    return (
      <div className="h-screen flex items-center justify-center bg-stone-50">
        <div className="text-center">
          <div className="w-8 h-8 border-4 border-emerald-600 border-t-transparent rounded-full animate-spin mx-auto mb-4"></div>
          <p className="text-stone-500">验证中...</p>
        </div>
      </div>
    );
  }

  if (!isAuthenticated) {
    return isRecoveryMode ? <RecoveryLogin onLogin={loginToRecovery} /> : null;
  }

  return (
    <ErrorBoundary>
      <ReactFlowProvider>
        {isRecoveryMode && verifiedUser && (
          <button type="button" onClick={endRecoverySession}
            className="fixed right-4 top-4 z-50 rounded bg-stone-800 px-3 py-2 text-white">
            退出登录
          </button>
        )}
        <GraphWorkspace />
      </ReactFlowProvider>
    </ErrorBoundary>
  );
}

export default App;
