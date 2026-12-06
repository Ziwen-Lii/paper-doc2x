import { BookOpen, ChevronLeft, FileStack, Settings2 } from 'lucide-react';
import { lazy, Suspense, useEffect, useState } from 'react';
import LibraryPage from './pages/LibraryPage';

const SettingsPage = lazy(() => import('./pages/SettingsPage'));
const ToolboxPage = lazy(() => import('./pages/ToolboxPage'));
const WorkbenchPage = lazy(() => import('./pages/WorkbenchPage'));

function currentPath() {
  return window.location.hash.slice(1) || '/library';
}

export default function App() {
  const [path, setPath] = useState(currentPath);
  useEffect(() => {
    const onChange = () => setPath(currentPath());
    window.addEventListener('hashchange', onChange);
    return () => window.removeEventListener('hashchange', onChange);
  }, []);

  const slug = path.match(/^\/paper\/([a-f0-9-]+)$/i)?.[1];
  const settings = path === '/settings';
  const toolbox = path === '/toolbox';

  return (
    <div className={`app-shell${slug ? ' in-workbench' : ''}`}>
      <header className="app-header">
        <div className="nav-inner">
          <a className="brand" href="#/library" aria-label="Paper Doc2X 论文库">
            <span className="brand-mark"><BookOpen size={20} strokeWidth={1.75} /></span>
            <span>Paper<span className="brand-divider">/</span>Doc2X</span>
          </a>
          <nav aria-label="主导航">
            {slug && <a href="#/library"><ChevronLeft size={16} />论文库</a>}
            {!slug && <a href="#/library" aria-current={!settings && !toolbox ? 'page' : undefined}>论文库</a>}
            <a href="#/toolbox" aria-current={toolbox ? 'page' : undefined}><FileStack size={16} />工具箱</a>
            <a href="#/settings" aria-current={settings ? 'page' : undefined}><Settings2 size={16} />设置</a>
          </nav>
        </div>
      </header>
      <main className="app-main">
        <Suspense fallback={<p className="empty-line" role="status">正在打开…</p>}>
          {slug ? <WorkbenchPage docId={slug} key={slug} /> : settings ? <SettingsPage /> : toolbox ? <ToolboxPage /> : <LibraryPage />}
        </Suspense>
      </main>
    </div>
  );
}
