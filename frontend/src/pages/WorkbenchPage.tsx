import {
  BookOpen, ChevronLeft, ChevronRight, Columns2, Download, FileStack, FileText, Info,
  Languages, ListTree, Maximize2, MessageSquareText, Minimize2, Minus, Moon, Plus, Rows3,
  ScanLine, Settings2, Sparkles, Sun,
} from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type PointerEvent } from 'react';
import {
  asError, docPath, json, request,
  type Block, type DocRecord, type Job, type ModelDiscoveryResult, type ModelOption, type OutlineItem, type PageData, type ProviderProfile,
} from '../api/client';
import type { ThemeMode } from '../App';
import BilingualPane, { type ViewMode } from '../components/BilingualPane';
import ExportModal from '../components/ExportModal';
import GlossaryModal from '../components/GlossaryModal';
import OutlineSidebar from '../components/OutlineSidebar';
import PaperChatPane from '../components/PaperChatPane';
import PdfPane, { type NormalizedBBox, type PdfPaneJump } from '../components/PdfPane';
import SnipPanel, { type SnipSelection } from '../components/SnipPanel';
import { JobProgressBar, TranslationModal } from '../components/TranslationControls';
import WorkbenchDialog from '../components/WorkbenchDialog';
import './workbench.css';

type Modal = 'translate' | 'export' | 'glossary' | 'brief' | null;
type Selection = { page: number; id: string };
type BlockUpdate = Pick<Block, 'translated_md' | 'status' | 'error_msg'>;
type ReadingLayout = 'dual' | 'reader' | 'pdf';

const VIEW_MODES = [
  ['stacked', '原文 / 译文'],
  ['parallel', '左右并排'],
  ['translated', '仅译文'],
  ['raw', '原始 Markdown'],
] as const;
const ACTIVE = new Set<Job['status']>(['queued', 'running', 'paused']);
const VISION_KINDS = new Set(['codex_app_server', 'codex_exec', 'openai_compat', 'anthropic', 'gemini']);
const SPLIT_STORAGE_KEY = 'paper-doc2x-wb-split';
const SCALE_STORAGE_KEY = 'paper-doc2x-reader-scale';
const FS_LAYOUT_STORAGE_KEY = 'paper-doc2x-fs-layout';

function readSplit(): number {
  try {
    const raw = Number(localStorage.getItem(SPLIT_STORAGE_KEY));
    if (raw >= 32 && raw <= 68) return raw;
  } catch {
    // Ignore storage errors.
  }
  return 52;
}

function readScale(): number {
  try {
    const raw = Number(localStorage.getItem(SCALE_STORAGE_KEY));
    if (raw >= 0.85 && raw <= 1.4) return raw;
  } catch {
    // Ignore storage errors.
  }
  return 1;
}

function readFsLayout(): ReadingLayout {
  try {
    const raw = localStorage.getItem(FS_LAYOUT_STORAGE_KEY);
    if (raw === 'dual' || raw === 'reader' || raw === 'pdf') return raw;
  } catch {
    // Ignore storage errors.
  }
  return 'dual';
}

export default function WorkbenchPage({
  docId, theme = 'light', onToggleTheme,
}: {
  docId: string; theme?: ThemeMode; onToggleTheme?: () => void;
}) {
  const address = docPath(docId);
  const [doc, setDoc] = useState<DocRecord>();
  const [error, setError] = useState('');
  const [page, setPage] = useState(1);
  const [pageInput, setPageInput] = useState('1');
  const [pages, setPages] = useState<Record<number, PageData>>({});
  const [job, setJob] = useState<Job>();
  const [dismissedJobId, setDismissedJobId] = useState<string | null>(null);
  const [profiles, setProfiles] = useState<ProviderProfile[]>([]);
  const [providerId, setProviderId] = useState('');
  const [modelOverride, setModelOverride] = useState('');
  const [availableModels, setAvailableModels] = useState<ModelOption[]>([]);
  const [mode, setMode] = useState<ViewMode>('stacked');
  const [continuous, setContinuous] = useState(true);
  const [selection, setSelection] = useState<Selection | null>(null);
  const [jump, setJump] = useState<PdfPaneJump | null>(null);
  const [readingSyncNonce, setReadingSyncNonce] = useState(0);
  const [outline, setOutline] = useState<OutlineItem[]>([]);
  const [results, setResults] = useState<OutlineItem[]>([]);
  const [query, setQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState('all');
  const [focusSearchNonce, setFocusSearchNonce] = useState(0);
  const [outlineOpen, setOutlineOpen] = useState(() => window.innerWidth >= 1120);
  const [mobilePane, setMobilePane] = useState<'pdf' | 'translation'>('translation');
  const [modal, setModal] = useState<Modal>(null);
  const [translateRange, setTranslateRange] = useState<[number, number] | undefined>(undefined);
  const [retranslate, setRetranslate] = useState<Block>();
  const [tool, setTool] = useState<'chat' | 'snip' | null>(null);
  const [chatVisited, setChatVisited] = useState(false);
  const [snip, setSnip] = useState<SnipSelection | null>(null);
  const [reparsingPage, setReparsingPage] = useState<number | null>(null);
  const [splitPct, setSplitPct] = useState<number>(readSplit);
  const [readerScale, setReaderScale] = useState<number>(readScale);
  const [fullscreen, setFullscreen] = useState(false);
  const [fsLayout, setFsLayout] = useState<ReadingLayout>(readFsLayout);
  const [fsHudVisible, setFsHudVisible] = useState(true);

  const shellRef = useRef<HTMLElement>(null);
  const workspaceRef = useRef<HTMLDivElement>(null);
  const pageRef = useRef(1);
  const cache = useRef<Record<number, PageData>>({});
  const pending = useRef(new Map<number, AbortController>());
  const nonce = useRef(0);
  const resizeCleanup = useRef<(() => void) | null>(null);
  const fsIdleTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const savedOutlineBeforeFs = useRef<boolean | null>(null);
  const parsed = doc?.status === 'parsed';

  const effectiveProvider = useMemo(
    () => profiles.find((p) => p.id === providerId) ?? profiles.find((p) => p.is_default) ?? profiles[0],
    [providerId, profiles],
  );

  const refreshDoc = useCallback(() => {
    void request<DocRecord>(address).then(setDoc).catch(() => undefined);
  }, [address]);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let retries = 0;
    async function refresh() {
      try {
        const result = await request<DocRecord>(address, { signal: controller.signal });
        if (controller.signal.aborted) return;
        retries = 0;
        setDoc(result);
        setError('');
        if (result.status === 'uploaded' || result.status === 'parsing') {
          timer = setTimeout(() => void refresh(), 700);
        }
      } catch (failure) {
        if (controller.signal.aborted) return;
        if (retries < 5) {
          retries += 1;
          timer = setTimeout(() => void refresh(), 1500);
        } else {
          setError(asError(failure));
        }
      }
    }
    void refresh();
    void request<Job[]>(`${address}/jobs`, { signal: controller.signal }).then((jobs) => {
      if (controller.signal.aborted || !jobs.length) return;
      const preferred = jobs.find((item) => ACTIVE.has(item.status)) ?? jobs[0];
      setJob((current) => (current && ACTIVE.has(current.status) ? current : preferred));
    }).catch(() => undefined);
    void request<ProviderProfile[]>('/api/providers', { signal: controller.signal }).then(setProfiles).catch(() => undefined);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [address]);

  // Discover live models for the active provider so the user can switch models right inside Workbench.
  useEffect(() => {
    if (!effectiveProvider || effectiveProvider.kind === 'generic_mcp') {
      setAvailableModels([]);
      return;
    }
    const controller = new AbortController();
    void request<ModelDiscoveryResult>(
      `/api/providers/${encodeURIComponent(effectiveProvider.id)}/models`,
      { signal: controller.signal },
    )
      .then((res) => { if (!controller.signal.aborted) setAvailableModels(res.models); })
      .catch(() => { if (!controller.signal.aborted) setAvailableModels([]); });
    return () => controller.abort();
  }, [effectiveProvider]);

  // Native browser Fullscreen API synchronization + idle auto-fade for the floating fullscreen bar.
  const enterFullscreen = useCallback((preferredLayout?: ReadingLayout) => {
    if (preferredLayout) {
      setFsLayout(preferredLayout);
      try { localStorage.setItem(FS_LAYOUT_STORAGE_KEY, preferredLayout); } catch {}
    }
    savedOutlineBeforeFs.current = outlineOpen;
    setOutlineOpen(false);
    setFullscreen(true);
    setFsHudVisible(true);
    const el = shellRef.current ?? document.documentElement;
    if (el.requestFullscreen && !document.fullscreenElement) {
      void el.requestFullscreen().catch(() => undefined);
    }
  }, [outlineOpen]);

  const exitFullscreen = useCallback(() => {
    setFullscreen(false);
    if (savedOutlineBeforeFs.current !== null) {
      setOutlineOpen(savedOutlineBeforeFs.current);
      savedOutlineBeforeFs.current = null;
    }
    if (document.fullscreenElement && document.exitFullscreen) {
      void document.exitFullscreen().catch(() => undefined);
    }
  }, []);

  useEffect(() => {
    const onFsChange = () => {
      if (!document.fullscreenElement && fullscreen) {
        setFullscreen(false);
        if (savedOutlineBeforeFs.current !== null) {
          setOutlineOpen(savedOutlineBeforeFs.current);
          savedOutlineBeforeFs.current = null;
        }
      }
    };
    document.addEventListener('fullscreenchange', onFsChange);
    return () => document.removeEventListener('fullscreenchange', onFsChange);
  }, [fullscreen]);

  const pokeFsHud = useCallback(() => {
    if (!fullscreen) return;
    setFsHudVisible(true);
    clearTimeout(fsIdleTimer.current);
    fsIdleTimer.current = setTimeout(() => setFsHudVisible(false), 2600);
  }, [fullscreen]);

  useEffect(() => {
    if (!fullscreen) {
      clearTimeout(fsIdleTimer.current);
      setFsHudVisible(true);
      return;
    }
    pokeFsHud();
    return () => clearTimeout(fsIdleTimer.current);
  }, [fullscreen, pokeFsHud]);

  const adjustScale = useCallback((delta: number) => {
    setReaderScale((prev) => {
      const next = Math.max(0.85, Math.min(1.4, Math.round((prev + delta) * 20) / 20));
      try { localStorage.setItem(SCALE_STORAGE_KEY, String(next)); } catch {}
      return next;
    });
  }, []);

  const chooseFsLayout = useCallback((layout: ReadingLayout) => {
    setFsLayout(layout);
    try { localStorage.setItem(FS_LAYOUT_STORAGE_KEY, layout); } catch {}
  }, []);

  const loadPage = useCallback((number: number, refresh = false) => {
    if (!refresh && (cache.current[number] || pending.current.has(number))) return;
    pending.current.get(number)?.abort();
    const controller = new AbortController();
    pending.current.set(number, controller);
    void request<PageData>(`${address}/pages/${number}`, { signal: controller.signal }).then((payload) => {
      if (controller.signal.aborted) return;
      cache.current = { ...cache.current, [number]: payload };
      setPages(cache.current);
    }).catch((failure) => {
      if (!controller.signal.aborted && number === pageRef.current) setError(asError(failure));
    }).finally(() => {
      if (pending.current.get(number) === controller) pending.current.delete(number);
    });
  }, [address]);

  const refreshVisiblePages = useCallback((totalPages: number) => {
    const center = pageRef.current;
    const minVisible = Math.max(1, center - 2);
    const maxVisible = Math.min(totalPages, center + 2);
    const nextCache: Record<number, PageData> = {};
    for (const [key, value] of Object.entries(cache.current)) {
      const p = Number(key);
      if (p >= minVisible && p <= maxVisible) nextCache[p] = value;
    }
    cache.current = nextCache;
    setPages(nextCache);
    for (let p = minVisible; p <= maxVisible; p += 1) {
      loadPage(p, true);
    }
  }, [loadPage]);

  useEffect(() => {
    const requests = pending.current;
    return () => {
      requests.forEach((controller) => controller.abort());
      requests.clear();
      resizeCleanup.current?.();
    };
  }, [address]);

  const maxPage = doc?.page_count ?? 1;
  const readyPages = parsed ? maxPage : (doc?.parsed_pages ?? 0);
  useEffect(() => {
    if (!readyPages) return;
    for (let number = Math.max(1, page - 2); number <= Math.min(readyPages, page + 2); number += 1) loadPage(number);
  }, [loadPage, page, readyPages]);

  useEffect(() => {
    if (!parsed) return;
    const controller = new AbortController();
    void request<OutlineItem[]>(`${address}/outline`, { signal: controller.signal }).then(setOutline).catch((failure) => {
      if (!controller.signal.aborted) setError(asError(failure));
    });
    return () => controller.abort();
  }, [address, parsed]);

  useEffect(() => {
    const trimmed = query.trim();
    if (!parsed || (!trimmed && statusFilter === 'all')) {
      setResults([]);
      return;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      const params = new URLSearchParams();
      if (trimmed) params.set('q', trimmed);
      if (statusFilter !== 'all') params.set('status', statusFilter);
      void request<OutlineItem[]>(`${address}/outline?${params.toString()}`, { signal: controller.signal })
        .then(setResults)
        .catch((failure) => { if (!controller.signal.aborted) setError(asError(failure)); });
    }, 180);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [address, parsed, query, statusFilter]);

  const applyBlock = useCallback((pageNo: number, id: string, update: BlockUpdate) => {
    const existing = cache.current[pageNo];
    if (existing) {
      pending.current.get(pageNo)?.abort();
      cache.current = {
        ...cache.current,
        [pageNo]: { ...existing, blocks: existing.blocks.map((item) => item.id === id ? { ...item, ...update } : item) },
      };
      setPages(cache.current);
    }
    const updateOutline = (entries: OutlineItem[]) => entries.map((item) => item.id === id ? { ...item, ...update } : item);
    setOutline(updateOutline);
    setResults(updateOutline);
  }, []);

  const handleJobStarted = useCallback((started: Job) => {
    setDismissedJobId(null);
    setJob(started);
    if (!ACTIVE.has(started.status)) {
      refreshVisiblePages(maxPage);
      refreshDoc();
    }
  }, [maxPage, refreshDoc, refreshVisiblePages]);

  const handleJobUpdate = useCallback((updated: Job) => {
    setJob(updated);
    if (!ACTIVE.has(updated.status)) {
      refreshVisiblePages(maxPage);
      refreshDoc();
    }
  }, [maxPage, refreshDoc, refreshVisiblePages]);

  const subscribedId = job && ACTIVE.has(job.status) ? job.id : null;
  useEffect(() => {
    if (!subscribedId) return;
    let disposed = false;
    let pollTimer: ReturnType<typeof setTimeout> | undefined;
    const stream = new EventSource(`/api/jobs/${encodeURIComponent(subscribedId)}/events`);

    const parsePayload = <T,>(event: MessageEvent<string>): T | null => {
      try {
        return JSON.parse(event.data) as T;
      } catch {
        return null;
      }
    };

    const update = (event: MessageEvent<string>) => {
      const data = parsePayload<Job>(event);
      if (data) setJob(data);
    };
    const block = (event: MessageEvent<string>) => {
      const data = parsePayload<BlockUpdate & { block_id: string; page_no: number }>(event);
      if (data && cache.current[data.page_no]) applyBlock(data.page_no, data.block_id, data);
    };
    const finish = (event: MessageEvent<string>) => {
      const data = parsePayload<Job>(event);
      if (data) setJob(data);
      refreshVisiblePages(maxPage);
      refreshDoc();
      stream.close();
    };

    stream.addEventListener('progress', update);
    stream.addEventListener('block_done', block);
    stream.addEventListener('block_failed', block);
    stream.addEventListener('job_done', finish);
    stream.onerror = () => {
      if (disposed) return;
      clearTimeout(pollTimer);
      pollTimer = setTimeout(() => {
        if (disposed) return;
        void request<Job>(`/api/jobs/${encodeURIComponent(subscribedId)}`).then((latest) => {
          if (disposed) return;
          setJob(latest);
          if (!ACTIVE.has(latest.status)) {
            refreshVisiblePages(maxPage);
            refreshDoc();
            stream.close();
          }
        }).catch(() => undefined);
      }, 1500);
    };
    return () => {
      disposed = true;
      clearTimeout(pollTimer);
      stream.close();
    };
  }, [applyBlock, maxPage, refreshDoc, refreshVisiblePages, subscribedId]);

  const changePage = useCallback((number: number) => {
    if (pageRef.current === number) return;
    pageRef.current = number;
    setPage(number);
    setPageInput(String(number));
    setSelection((previous) => previous?.page === number ? previous : null);
  }, []);

  const onPdfPageChange = useCallback((number: number) => {
    if (pageRef.current === number) return;
    changePage(number);
    setReadingSyncNonce((n) => n + 1);
  }, [changePage]);

  const onReadingPageChange = useCallback((number: number) => {
    if (pageRef.current === number) return;
    changePage(number);
    setJump({ page: number, nonce: ++nonce.current });
  }, [changePage]);

  const goTo = useCallback((number: number, id?: string) => {
    const next = Math.min(maxPage, Math.max(1, number));
    changePage(next);
    setSelection(id ? { page: next, id } : null);
    setJump({ page: next, blockId: id, nonce: ++nonce.current });
    setReadingSyncNonce((n) => n + 1);
  }, [changePage, maxPage]);

  const onPdfSelect = useCallback((block: Block) => {
    changePage(block.page_no);
    setSelection({ page: block.page_no, id: block.id });
    setMobilePane('translation');
  }, [changePage]);

  const onReadingSelect = useCallback((block: Block) => {
    goTo(block.page_no, block.id);
  }, [goTo]);

  const jumpToCitation = useCallback((number: number, blockId?: string) => {
    goTo(number, blockId);
    setMobilePane('pdf');
  }, [goTo]);

  const onSnip = useCallback((snipPage: number, bbox: NormalizedBBox) => {
    setSnip({ page: snipPage, bbox });
  }, []);

  const onSave = useCallback((block: Block) => {
    applyBlock(block.page_no, block.id, block);
    refreshDoc();
  }, [applyBlock, refreshDoc]);

  const onRetranslate = useCallback((block: Block) => {
    setRetranslate(block);
    setTranslateRange(undefined);
    setModal('translate');
  }, []);

  const onTranslateSinglePage = useCallback((targetPage: number) => {
    setRetranslate(undefined);
    setTranslateRange([targetPage, targetPage]);
    setModal('translate');
  }, []);

  const onVisionReparsePage = useCallback(async (targetPage: number) => {
    if (reparsingPage !== null) return;
    setReparsingPage(targetPage);
    setError('');
    const selectedProfile = profiles.find((p) => p.id === providerId);
    const visionId = selectedProfile && VISION_KINDS.has(selectedProfile.kind) ? selectedProfile.id : null;
    try {
      pending.current.get(targetPage)?.abort();
      const updated = await request<PageData>(
        `${address}/pages/${targetPage}/vision-reparse`,
        json('POST', { provider_id: visionId, model: modelOverride.trim() || null }),
      );
      cache.current = { ...cache.current, [targetPage]: updated };
      setPages(cache.current);
      setSelection(null);
      void request<OutlineItem[]>(`${address}/outline`).then(setOutline).catch(() => undefined);
      refreshDoc();
    } catch (failure) {
      setError(asError(failure));
    } finally {
      setReparsingPage(null);
    }
  }, [address, modelOverride, profiles, providerId, refreshDoc, reparsingPage]);

  const handleVisionReparse = useCallback((targetPage: number) => {
    void onVisionReparsePage(targetPage);
  }, [onVisionReparsePage]);

  // Keyboard shortcuts for smooth paper navigation & fullscreen reading
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const inInput = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable);
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        if (modal) return;
        event.preventDefault();
        setOutlineOpen(true);
        setFocusSearchNonce((n) => n + 1);
        return;
      }
      if (inInput || modal) return;
      if (event.key === '[' && pageRef.current > 1) {
        event.preventDefault();
        goTo(pageRef.current - 1);
      } else if (event.key === ']' && pageRef.current < maxPage) {
        event.preventDefault();
        goTo(pageRef.current + 1);
      } else if (event.key.toLowerCase() === 'f' && !event.metaKey && !event.ctrlKey && !event.altKey) {
        event.preventDefault();
        if (fullscreen) exitFullscreen();
        else enterFullscreen();
      } else if (event.key === 'Escape') {
        if (tool) setTool(null);
        else if (fullscreen) exitFullscreen();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [enterFullscreen, exitFullscreen, fullscreen, goTo, maxPage, modal, tool]);

  // Draggable split divider between PDF & Bilingual reader
  function startResize(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0 || !workspaceRef.current) return;
    event.preventDefault();
    resizeCleanup.current?.();
    const container = workspaceRef.current;
    const outlineWidth = !fullscreen && outlineOpen && window.innerWidth >= 1120 ? (tool ? 188 : 210) : 0;
    const toolWidth = !fullscreen && tool && window.innerWidth >= 1120 ? (outlineOpen ? 288 : 300) : 0;
    const handle = event.currentTarget;
    handle.setPointerCapture(event.pointerId);
    let latestPct = splitPct;
    const onMove = (moveEvent: globalThis.PointerEvent) => {
      const rect = container.getBoundingClientRect();
      const usable = Math.max(400, rect.width - outlineWidth - toolWidth - 5);
      const offset = moveEvent.clientX - rect.left - outlineWidth;
      latestPct = Math.max(32, Math.min(68, Math.round((offset / usable) * 1000) / 10));
      setSplitPct(latestPct);
    };
    const cleanup = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      if (resizeCleanup.current === cleanup) resizeCleanup.current = null;
    };
    const onUp = () => {
      cleanup();
      try {
        localStorage.setItem(SPLIT_STORAGE_KEY, String(latestPct));
      } catch {
        // Ignore storage errors.
      }
    };
    resizeCleanup.current = cleanup;
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  }

  function submitPage(event: FormEvent) {
    event.preventDefault();
    const number = Number(pageInput);
    if (Number.isInteger(number)) goTo(number);
  }

  function closeModal() {
    setModal(null);
    setRetranslate(undefined);
    setTranslateRange(undefined);
  }

  if (!doc) return <p className={error ? 'notice error' : 'empty-line'} role={error ? 'alert' : 'status'}>{error || '正在打开论文…'}</p>;
  const activeId = selection?.page === page ? selection.id : null;
  const failed = doc.status === 'parse_failed';
  const translatedPct = doc.translatable_blocks
    ? Math.min(100, Math.round(((doc.translated_blocks ?? 0) / doc.translatable_blocks) * 100))
    : null;
  const visionWarnings = doc.meta.vision_warnings ?? [];
  const defaultModelName = typeof effectiveProvider?.config?.model === 'string' ? effectiveProvider.config.model : '';

  return (
    <section
      ref={shellRef}
      data-testid="workbench"
      className={`wb-shell${fullscreen ? ` is-fullscreen wb-fs-${fsLayout}` : ''}`}
      onPointerMove={fullscreen ? pokeFsHud : undefined}
    >
      {!fullscreen && (
        <header className="wb-topbar">
          <div className="wb-topbar-left">
            <a className="wb-back" href="#/library" title="返回论文库">
              <ChevronLeft size={16} /><span>论文库</span>
            </a>
            <span className="wb-top-sep" aria-hidden="true" />
            <div className="wb-paper-id">
              <div className="wb-paper-glyph"><FileText size={16} /></div>
              <div className="wb-paper-title">
                <h1 title={doc.title || doc.filename}>{doc.title || doc.filename}</h1>
              </div>
              <span className="wb-meta-pill">{doc.page_count} 页</span>
              {translatedPct !== null && (
                <span className="wb-meta-pill accent">{translatedPct}% 已译</span>
              )}
              <button
                type="button"
                className="wb-icon"
                title="论文详情与摘要"
                aria-label="Paper details"
                onClick={() => setModal('brief')}
              >
                <Info size={15} />
              </button>
            </div>
          </div>
          <div className="wb-paper-actions">
            <button
              type="button"
              className="wb-secondary"
              data-testid="fullscreen-open"
              aria-label="Fullscreen reading"
              title="全屏沉浸式阅读 (快捷键 F)"
              onClick={() => enterFullscreen()}
            >
              <Maximize2 size={15} /><span>全屏阅读</span>
            </button>
            <button type="button" className="wb-secondary" onClick={() => setModal('glossary')} disabled={!parsed} aria-label="Glossary">
              <BookOpen size={15} /><span>术语表</span>
            </button>
            <button
              type="button"
              className="wb-secondary"
              data-testid="chat-open"
              aria-label="Open paper chat"
              aria-pressed={tool === 'chat'}
              disabled={!parsed}
              onClick={() => { setChatVisited(true); setTool(tool === 'chat' ? null : 'chat'); }}
            >
              <MessageSquareText size={15} /><span>伴读</span>
            </button>
            <button
              type="button"
              className="wb-secondary"
              data-testid="snip-open"
              aria-label="Open snip tool"
              aria-pressed={tool === 'snip'}
              onClick={() => { setSnip(null); setTool(tool === 'snip' ? null : 'snip'); setMobilePane('pdf'); }}
            >
              <ScanLine size={15} /><span>框选</span>
            </button>
            <button type="button" className="wb-secondary" data-testid="export-open" aria-label="Export" onClick={() => setModal('export')} disabled={!parsed}>
              <Download size={15} /><span>导出</span>
            </button>
            <button
              type="button"
              className="wb-primary"
              aria-label="Translate"
              onClick={() => { setRetranslate(undefined); setTranslateRange(undefined); setModal('translate'); }}
              disabled={!parsed}
            >
              <Languages size={15} /><span>翻译</span>
            </button>
            <span className="wb-top-sep hide-sm" aria-hidden="true" />
            <a className="wb-icon hide-sm" href="#/toolbox" title="PDF 工具箱" aria-label="PDF 工具箱"><FileStack size={15} /></a>
            <a className="wb-icon hide-sm" href="#/settings" title="服务配置" aria-label="服务配置"><Settings2 size={15} /></a>
            {onToggleTheme && (
              <button
                type="button"
                className="wb-icon hide-sm"
                onClick={onToggleTheme}
                title={theme === 'light' ? '深色模式' : '浅色模式'}
                aria-label="切换明暗主题"
              >
                {theme === 'light' ? <Moon size={15} /> : <Sun size={15} />}
              </button>
            )}
          </div>
        </header>
      )}

      {!fullscreen && !parsed && (
        <div className={`wb-doc-notice ${failed ? 'wb-error' : ''}`} role={failed ? 'alert' : 'status'}>
          {failed ? doc.meta.parse_error || '论文解析失败。' : `正在流式解析文档结构 · 第 ${doc.parsed_pages ?? 0}/${maxPage} 页`}
        </div>
      )}
      {!fullscreen && parsed && visionWarnings.length > 0 && (
        <div className="wb-doc-notice" role="status">
          视觉解析提示：第 {visionWarnings.map((w) => w.page_no).join(', ')} 页已自动回退为原生解析，可在对应页右上角点击「视觉重解」重试。
        </div>
      )}
      {error && <div className="wb-doc-notice wb-error" role="alert">{error}</div>}
      {!fullscreen && job && job.id !== dismissedJobId && (
        <JobProgressBar key={job.id} job={job} onUpdate={handleJobUpdate} onDismiss={() => setDismissedJobId(job.id)} />
      )}

      {!fullscreen && (
        <div className="wb-workbar">
          <div className="wb-workbar-left">
            <button
              type="button"
              className="wb-icon"
              aria-label="Toggle outline"
              title="目录与检索 (Ctrl/Cmd + K)"
              aria-expanded={outlineOpen}
              onClick={() => setOutlineOpen(!outlineOpen)}
            >
              <ListTree size={16} />
            </button>
            <form className="wb-page-nav" onSubmit={submitPage}>
              <button type="button" className="wb-icon" aria-label="Previous page" title="上一页 ([)" disabled={page <= 1} onClick={() => goTo(page - 1)}>
                <ChevronLeft size={16} />
              </button>
              <input
                type="number"
                min={1}
                max={maxPage}
                required
                aria-label="Page number"
                data-testid="page-jump-input"
                value={pageInput}
                onChange={(event) => setPageInput(event.target.value)}
              />
              <span aria-hidden="true">/ {maxPage}</span>
              <button type="submit" className="wb-page-submit" aria-label="Go to page" data-testid="page-jump-submit">跳转</button>
              <button type="button" className="wb-icon" aria-label="Next page" title="下一页 (])" disabled={page >= maxPage} onClick={() => goTo(page + 1)}>
                <ChevronRight size={16} />
              </button>
            </form>
          </div>

          <div className="wb-mobile-toggle" role="group" aria-label="Reading view">
            <button type="button" aria-pressed={mobilePane === 'pdf'} onClick={() => setMobilePane('pdf')}>PDF</button>
            <button type="button" aria-pressed={mobilePane === 'translation'} onClick={() => setMobilePane('translation')}>双语</button>
          </div>

          <div className="wb-workbar-right">
            {availableModels.length > 0 && (
              <label className="wb-model-chip" title="快捷切换当前工作台模型（用于翻译、单页视觉重解与论文伴读）">
                <Sparkles size={13} />
                <select
                  aria-label="快捷选择模型"
                  value={modelOverride}
                  onChange={(event) => setModelOverride(event.target.value)}
                >
                  <option value="">默认 ({defaultModelName || effectiveProvider?.name})</option>
                  {availableModels.map((item) => (
                    <option key={item.id} value={item.id}>{item.id}{item.vision ? ' [视觉]' : ''}</option>
                  ))}
                </select>
              </label>
            )}
            <div className="wb-scale-group" role="group" aria-label="阅读字号">
              <button type="button" className="wb-icon" title="缩小译文字号" disabled={readerScale <= 0.86} onClick={() => adjustScale(-0.05)}>
                <Minus size={13} />
              </button>
              <button type="button" className="wb-scale-label" title="恢复默认字号" onClick={() => { setReaderScale(1); try { localStorage.setItem(SCALE_STORAGE_KEY, '1'); } catch {} }}>
                {Math.round(readerScale * 100)}%
              </button>
              <button type="button" className="wb-icon" title="放大译文字号" disabled={readerScale >= 1.39} onClick={() => adjustScale(0.05)}>
                <Plus size={13} />
              </button>
            </div>
            <button
              type="button"
              className="wb-toggle-pill"
              aria-pressed={continuous}
              onClick={() => setContinuous((v) => !v)}
              title={continuous ? '当前为连续跨页滚动阅读，点击切换为单页模式' : '当前为单页翻页模式，点击切换为连续滚动'}
            >
              <Rows3 size={14} /><span>{continuous ? '连续阅读' : '单页翻页'}</span>
            </button>
            <select
              className="wb-view-mode"
              value={mode}
              aria-label="Bilingual view mode"
              data-testid="view-mode"
              onChange={(event) => setMode(event.target.value as ViewMode)}
            >
              {VIEW_MODES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </div>
        </div>
      )}

      {fullscreen && (
        <div
          className={`wb-fs-dock${fsHudVisible ? ' is-visible' : ''}`}
          role="toolbar"
          aria-label="全屏阅读控制条"
          data-testid="fullscreen-dock"
          onMouseEnter={() => { clearTimeout(fsIdleTimer.current); setFsHudVisible(true); }}
          onMouseLeave={pokeFsHud}
        >
          <button
            type="button"
            className="wb-fs-btn"
            aria-label="目录"
            aria-pressed={outlineOpen}
            title="目录与检索 (Cmd/Ctrl + K)"
            onClick={() => setOutlineOpen((v) => !v)}
          >
            <ListTree size={15} />
          </button>
          <span className="wb-fs-sep" aria-hidden="true" />
          <button type="button" className="wb-fs-btn" disabled={page <= 1} onClick={() => goTo(page - 1)} title="上一页 ([)">
            <ChevronLeft size={15} />
          </button>
          <span className="wb-fs-page">{page} / {maxPage}</span>
          <button type="button" className="wb-fs-btn" disabled={page >= maxPage} onClick={() => goTo(page + 1)} title="下一页 (])">
            <ChevronRight size={15} />
          </button>
          <span className="wb-fs-sep" aria-hidden="true" />
          <div className="wb-fs-seg" role="group" aria-label="全屏布局">
            <button type="button" aria-pressed={fsLayout === 'dual'} onClick={() => chooseFsLayout('dual')} title="左 PDF 原文 + 右双语译文">
              <Columns2 size={14} /><span>双栏</span>
            </button>
            <button type="button" aria-pressed={fsLayout === 'reader'} onClick={() => chooseFsLayout('reader')} title="专注双语沉浸阅读（居中宽屏）">
              <BookOpen size={14} /><span>专注双语</span>
            </button>
            <button type="button" aria-pressed={fsLayout === 'pdf'} onClick={() => chooseFsLayout('pdf')} title="仅全屏查看原始 PDF">
              <FileText size={14} /><span>仅原稿</span>
            </button>
          </div>
          {fsLayout !== 'pdf' && (
            <>
              <span className="wb-fs-sep" aria-hidden="true" />
              <select
                className="wb-fs-select"
                aria-label="全屏双语模式"
                value={mode}
                onChange={(event) => setMode(event.target.value as ViewMode)}
              >
                {VIEW_MODES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
              <button type="button" className="wb-fs-btn" disabled={readerScale <= 0.86} onClick={() => adjustScale(-0.05)} title="缩小字号">
                <Minus size={14} />
              </button>
              <span className="wb-fs-scale">{Math.round(readerScale * 100)}%</span>
              <button type="button" className="wb-fs-btn" disabled={readerScale >= 1.39} onClick={() => adjustScale(0.05)} title="放大字号">
                <Plus size={14} />
              </button>
            </>
          )}
          <span className="wb-fs-sep" aria-hidden="true" />
          <button
            type="button"
            className="wb-fs-btn"
            aria-pressed={tool === 'chat'}
            disabled={!parsed}
            title="论文伴读"
            onClick={() => { setChatVisited(true); setTool(tool === 'chat' ? null : 'chat'); }}
          >
            <MessageSquareText size={15} />
          </button>
          {onToggleTheme && (
            <button type="button" className="wb-fs-btn" onClick={onToggleTheme} title={theme === 'light' ? '深色护眼' : '浅色纸张'}>
              {theme === 'light' ? <Moon size={15} /> : <Sun size={15} />}
            </button>
          )}
          <button
            type="button"
            className="wb-fs-exit"
            data-testid="fullscreen-exit"
            onClick={exitFullscreen}
            title="退出全屏阅读 (Esc / F)"
          >
            <Minimize2 size={14} /><span>退出全屏</span>
          </button>
        </div>
      )}

      <div
        ref={workspaceRef}
        className={`wb-workspace ${outlineOpen ? 'wb-has-outline' : ''} ${tool ? 'wb-with-tool' : ''} wb-mobile-${mobilePane}`}
        style={{
          '--wb-left-fr': `${splitPct}fr`,
          '--wb-right-fr': `${100 - splitPct}fr`,
          '--wb-reader-scale': String(readerScale),
        } as React.CSSProperties}
      >
        {outlineOpen && (
          <OutlineSidebar
            entries={outline}
            results={results}
            query={query}
            onQuery={setQuery}
            status={statusFilter}
            onStatus={setStatusFilter}
            focusSearchNonce={focusSearchNonce}
            activePage={page}
            selectedId={activeId}
            onSelect={(entry) => {
              goTo(entry.page_no, entry.id);
              setMobilePane('translation');
              if (fullscreen || window.innerWidth < 1120) setOutlineOpen(false);
            }}
          />
        )}
        <section className="wb-source" data-testid="source-pane" aria-label="Original PDF">
          <PdfPane
            docId={docId}
            pageCount={maxPage}
            pages={pages}
            activePage={page}
            selectedBlockId={activeId}
            jump={jump}
            onPageChange={onPdfPageChange}
            onSelectBlock={onPdfSelect}
            snipMode={tool === 'snip'}
            onSnip={onSnip}
          />
        </section>
        <div
          className="wb-resizer"
          role="separator"
          aria-orientation="vertical"
          aria-label="调整左右分栏宽度"
          title="左右拖动调整分栏比例，双击恢复默认"
          onPointerDown={startResize}
          onDoubleClick={() => {
            setSplitPct(52);
            try { localStorage.setItem(SPLIT_STORAGE_KEY, '52'); } catch {}
          }}
        />
        <BilingualPane
          docId={docId}
          pageNo={page}
          pageCount={maxPage}
          pages={pages}
          selectedId={activeId}
          mode={mode}
          continuous={continuous}
          syncNonce={readingSyncNonce}
          reparsingPage={reparsingPage}
          onPageChange={onReadingPageChange}
          onTranslatePage={parsed ? onTranslateSinglePage : undefined}
          onVisionReparsePage={parsed ? handleVisionReparse : undefined}
          onSelect={onReadingSelect}
          onSave={onSave}
          onRetranslate={onRetranslate}
        />
        {chatVisited && (
          <PaperChatPane
            active={tool === 'chat'}
            docId={docId}
            providerId={providerId}
            modelOverride={modelOverride}
            providers={profiles}
            onClose={() => setTool(null)}
            onJump={jumpToCitation}
          />
        )}
        {tool === 'snip' && (
          <SnipPanel docId={docId} selection={snip} providers={profiles} onClose={() => setTool(null)} />
        )}
      </div>

      {modal === 'export' && <ExportModal docId={docId} onClose={closeModal} />}
      {modal === 'glossary' && (
        <GlossaryModal
          docId={docId}
          providerId={providerId}
          canExtract={!!profiles.length}
          onExtracted={refreshDoc}
          onClose={closeModal}
        />
      )}
      {modal === 'translate' && (
        <TranslationModal
          docId={docId}
          pages={maxPage}
          currentPage={page}
          initialRange={translateRange}
          outline={outline}
          providers={profiles}
          providerId={providerId}
          onProviderChange={(next) => { setProviderId(next); setModelOverride(''); }}
          modelOverride={modelOverride}
          onModelChange={setModelOverride}
          onJob={handleJobStarted}
          onClose={closeModal}
          block={retranslate}
        />
      )}
      {modal === 'brief' && (
        <WorkbenchDialog title="论文详情与脉络概览" onClose={closeModal}>
          <div className="wb-dialog-body">
            <div className="wb-brief-meta">
              <p><strong>标题：</strong>{doc.title || doc.filename}</p>
              <p><strong>文件：</strong>{doc.filename}（{doc.page_count} 页 · 解析模式：{doc.parse_mode}）</p>
              {doc.meta.authors && <p><strong>作者：</strong>{doc.meta.authors}</p>}
              {doc.translatable_blocks !== undefined && (
                <p><strong>翻译进度：</strong>{doc.translated_blocks ?? 0} / {doc.translatable_blocks} 个正文段落</p>
              )}
            </div>
            <div className="wb-brief-box">
              <h3>全文核心脉络（Pass 1 自动提取）</h3>
              <p>{doc.meta.paper_brief || '尚未生成全文摘要。可在开始翻译时勾选「先提取全文脉络摘要与术语表」自动生成。'}</p>
            </div>
          </div>
        </WorkbenchDialog>
      )}
    </section>
  );
}
