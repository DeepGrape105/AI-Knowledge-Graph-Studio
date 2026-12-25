import { Component, type ErrorInfo, type ReactNode } from 'react';

interface Props {
  children: ReactNode;
}

interface State {
  hasError: boolean;
  message: string;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false, message: '' };

  static getDerivedStateFromError(error: Error): State {
    return { hasError: true, message: error.message };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('[module2]', error, info.componentStack);
  }

  render() {
    if (this.state.hasError) {
      const home = import.meta.env.VITE_HOME_URL ?? '/';
      return (
        <div
          style={{
            minHeight: '100vh',
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            gap: 16,
            padding: 24,
            fontFamily: 'system-ui, sans-serif',
            background: '#f8fafc',
          }}
        >
          <h1 style={{ margin: 0, fontSize: 20 }}>模块二暂时出错</h1>
          <p style={{ margin: 0, color: '#64748b', maxWidth: 480, textAlign: 'center' }}>
            {this.state.message || '页面渲染异常，请刷新重试。'}
          </p>
          <button
            type="button"
            onClick={() => window.location.reload()}
            style={{
              padding: '8px 16px',
              background: '#0284c7',
              color: '#fff',
              border: 'none',
              borderRadius: 8,
              cursor: 'pointer',
            }}
          >
            刷新页面
          </button>
          <a href={home} style={{ color: '#0284c7' }}>
            返回 KnowFlow 首页
          </a>
        </div>
      );
    }
    return this.props.children;
  }
}
