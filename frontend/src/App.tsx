import { BookOpen, FileStack, Library, Moon, Settings2, Sun } from 'lucide-react';
import { Component, lazy, Suspense, useEffect, useState, type ReactNode } from 'react';
import LibraryPage from './pages/LibraryPage';
import SettingsPage from './pages/SettingsPage';
import ToolboxPage from './pages/ToolboxPage';

const WorkbenchPage = lazy(() => import('./pages/WorkbenchPage'));

export type ThemeMode = 'light' | 'dark';

class RouteErrorBoundary extends Component<
  { resetKey: string; children: ReactNode },
  { error: Error | null }
> {
  state: { error: Error | null } = { error: null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidUpdate(prevProps: { resetKey: string }) {
    if (prevProps.resetKey !== this.props.resetKey && this.state.error) {
      this.setState({ error: null });
    }
  }

  render() {
    if (this.state.error) {
      return (
        <section className="screen">
          <div className="notice error" role="alert">
            <strong>页面渲染出现异常：</strong>
            <p>{this.state.error.message}</p>
            <button type="button" className="button small" onClick={() => this.setState({ error: null })}>
              重试加载
            </button>{' '}
            <a className="button small" href="#/library">返回论文库</a>
          </div>
        </section>
      );
    }
    return this.props.children;
  }
}

function currentPath() {
  return window.location.hash.slice(1) || '/library';
}

function readInitialTheme(): ThemeMode {
  const attr = document.documentElement.getAttribute('data-theme');
  if (attr === 'dark' || attr === 'light') return attr;
  return 'light';
}

export default function App() {
  const [path, setPath] = useState(currentPath);
  const [theme, setTheme] = useState<ThemeMode>(readInitialTheme);

  useEffect(() => {
    const onChange = () => setPath(currentPath());
    window.addEventListener('hashchange', onChange);
    return () => window.removeEventListener('hashchange', onChange);
  }, []);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    try {
      localStorage.setItem('paper-doc2x-theme', theme);
    } catch {
      // Ignore storage errors in private browsing.
    }
  }, [theme]);

  const toggleTheme = () => setTheme((prev) => (prev === 'light' ? 'dark' : 'light'));

  const slug = path.match(/^\/paper\/([a-f0-9-]+)$/i)?.[1];
  const settings = path === '/settings';
  const toolbox = path === '/toolbox';
  const routeKey = slug ? `paper:${slug}` : settings ? 'settings' : toolbox ? 'toolbox' : 'library';

  return (
    <div className={`app-shell${slug ? ' in-workbench' : ''}`}>
      {!slug && (
        <header className="app-header">
          <div className="nav-inner">
            <a className="brand" href="#/library" aria-label="Paper Doc2X 论文库">
              <span className="brand-mark"><BookOpen size={18} strokeWidth={1.9} /></span>
              <span className="brand-text">Paper<span className="brand-divider">/</span>Doc2X</span>
            </a>
            <nav aria-label="主导航">
              <a href="#/library" aria-current={!settings && !toolbox ? 'page' : undefined}>
                <Library size={15} /><span>论文库</span>
              </a>
              <a href="#/toolbox" aria-current={toolbox ? 'page' : undefined}>
                <FileStack size={15} /><span>PDF 工具</span>
              </a>
              <a href="#/settings" aria-current={settings ? 'page' : undefined}>
                <Settings2 size={15} /><span>服务配置</span>
              </a>
              <button
                type="button"
                className="theme-toggle"
                onClick={toggleTheme}
                aria-label={theme === 'light' ? '切换到深色模式' : '切换到浅色模式'}
                title={theme === 'light' ? '深色护眼模式' : '浅色纸张模式'}
              >
                {theme === 'light' ? <Moon size={15} /> : <Sun size={15} />}
              </button>
            </nav>
          </div>
        </header>
      )}
      <main className="app-main">
        <RouteErrorBoundary resetKey={routeKey}>
          <Suspense fallback={<div className="route-loading" role="status"><span className="spinner-dot" />正在打开工作区…</div>}>
            <div className="route-stage" key={routeKey}>
              {slug ? (
                <WorkbenchPage docId={slug} theme={theme} onToggleTheme={toggleTheme} />
              ) : settings ? (
                <SettingsPage />
              ) : toolbox ? (
                <ToolboxPage />
              ) : (
                <LibraryPage />
              )}
            </div>
          </Suspense>
        </RouteErrorBoundary>
      </main>
    </div>
  );
}
