import {
  BookOpen, ChevronLeft, ChevronRight, Download, FileText, Languages, ListTree, MessageSquareText, ScanLine,
} from 'lucide-react';
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import {
  asError, docPath, request, type Block, type DocRecord, type Job, type OutlineItem, type PageData, type ProviderProfile,
} from '../api/client';
import BilingualPane, { type ViewMode } from '../components/BilingualPane';
import ExportModal from '../components/ExportModal';
import GlossaryModal from '../components/GlossaryModal';
import OutlineSidebar from '../components/OutlineSidebar';
import PaperChatPane from '../components/PaperChatPane';
import PdfPane, { type PdfPaneJump } from '../components/PdfPane';
import SnipPanel, { type SnipSelection } from '../components/SnipPanel';
import { JobProgressBar, TranslationModal } from '../components/TranslationControls';
import './workbench.css';

type Modal = 'translate' | 'export' | 'glossary' | null;
type Selection = { page: number; id: string };
type BlockUpdate = Pick<Block, 'translated_md' | 'status' | 'error_msg'>;
const VIEW_MODES = [
  ['stacked', '原文 / 译文'], ['parallel', '左右并排'], ['translated', '仅译文'], ['raw', '原始 Markdown'],
] as const;
const ACTIVE = new Set<Job['status']>(['queued', 'running', 'paused']);

export default function WorkbenchPage({ docId }: { docId: string }) {
  const address = docPath(docId);
  const [doc, setDoc] = useState<DocRecord>();
  const [error, setError] = useState('');
  const [page, setPage] = useState(1);
  const [pageInput, setPageInput] = useState('1');
  const [pages, setPages] = useState<Record<number, PageData>>({});
  const [job, setJob] = useState<Job>();
  const [profiles, setProfiles] = useState<ProviderProfile[]>([]);
  const [providerId, setProviderId] = useState('');
  const [mode, setMode] = useState<ViewMode>('stacked');
  const [selection, setSelection] = useState<Selection | null>(null);
  const [jump, setJump] = useState<PdfPaneJump | null>(null);
  const [outline, setOutline] = useState<OutlineItem[]>([]);
  const [results, setResults] = useState<OutlineItem[]>([]);
  const [query, setQuery] = useState('');
  const [outlineOpen, setOutlineOpen] = useState(() => window.innerWidth >= 1120);
  const [mobilePane, setMobilePane] = useState<'pdf' | 'translation'>('translation');
  const [modal, setModal] = useState<Modal>(null);
  const [retranslate, setRetranslate] = useState<Block>();
  const [tool, setTool] = useState<'chat' | 'snip' | null>(null);
  const [chatVisited, setChatVisited] = useState(false);
  const [snip, setSnip] = useState<SnipSelection | null>(null);
  const pageRef = useRef(1);
  const cache = useRef<Record<number, PageData>>({});
  const pending = useRef(new Map<number, AbortController>());
  const nonce = useRef(0);
  const parsed = doc?.status === 'parsed';

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function refresh() {
      try {
        const result = await request<DocRecord>(address, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setDoc(result);
        setError('');
        if (result.status === 'uploaded' || result.status === 'parsing') timer = setTimeout(() => void refresh(), 700);
      } catch (failure) {
        if (!controller.signal.aborted) setError(asError(failure));
      }
    }
    void refresh();
    void request<Job[]>(`${address}/jobs`, { signal: controller.signal }).then((jobs) => {
      if (!controller.signal.aborted && jobs[0]) setJob(jobs[0]);
    }).catch(() => undefined);
    void request<ProviderProfile[]>('/api/providers', { signal: controller.signal }).then(setProfiles).catch(() => undefined);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [address]);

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

  useEffect(() => {
    const requests = pending.current;
    return () => {
      requests.forEach((controller) => controller.abort());
      requests.clear();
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
    if (!parsed || !query.trim()) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void request<OutlineItem[]>(`${address}/outline?q=${encodeURIComponent(query.trim())}`, { signal: controller.signal })
        .then(setResults).catch((failure) => { if (!controller.signal.aborted) setError(asError(failure)); });
    }, 180);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [address, parsed, query]);

  const applyBlock = useCallback((pageNo: number, id: string, update: BlockUpdate) => {
    const existing = cache.current[pageNo];
    pending.current.get(pageNo)?.abort();
    if (existing) {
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

  const subscribedId = job && ACTIVE.has(job.status) ? job.id : null;
  useEffect(() => {
    if (!subscribedId) return;
    const stream = new EventSource(`/api/jobs/${encodeURIComponent(subscribedId)}/events`);
    const update = (event: MessageEvent<string>) => setJob(JSON.parse(event.data) as Job);
    const block = (event: MessageEvent<string>) => {
      const data = JSON.parse(event.data) as BlockUpdate & { block_id: string; page_no: number };
      if (cache.current[data.page_no]) applyBlock(data.page_no, data.block_id, data);
    };
    stream.addEventListener('progress', update);
    stream.addEventListener('block_done', block);
    stream.addEventListener('block_failed', block);
    stream.addEventListener('job_done', (event) => {
      update(event);
      loadPage(pageRef.current, true);
      stream.close();
    });
    return () => stream.close();
  }, [applyBlock, loadPage, subscribedId]);

  const changePage = useCallback((number: number) => {
    if (pageRef.current === number) return;
    pageRef.current = number;
    setPage(number);
    setPageInput(String(number));
    setSelection((previous) => previous?.page === number ? previous : null);
  }, []);

  const goTo = useCallback((number: number, id?: string) => {
    const next = Math.min(maxPage, Math.max(1, number));
    changePage(next);
    setSelection(id ? { page: next, id } : null);
    setJump({ page: next, blockId: id, nonce: ++nonce.current });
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

  const onSave = useCallback((block: Block) => applyBlock(block.page_no, block.id, block), [applyBlock]);
  const onRetranslate = useCallback((block: Block) => { setRetranslate(block); setModal('translate'); }, []);

  function submitPage(event: FormEvent) {
    event.preventDefault();
    const number = Number(pageInput);
    if (Number.isInteger(number)) goTo(number);
  }

  function closeModal() {
    setModal(null);
    setRetranslate(undefined);
  }

  if (!doc) return <p className={error ? 'notice error' : 'empty-line'} role={error ? 'alert' : 'status'}>{error || '正在打开论文…'}</p>;
  const activeId = selection?.page === page ? selection.id : null;
  const failed = doc.status === 'parse_failed';
  return <section data-testid="workbench" className="wb-shell">
    <header className="wb-paperbar">
      <div className="wb-paper-id">
        <div className="wb-paper-glyph"><FileText size={21} /></div>
        <div className="wb-paper-title"><h1 title={doc.title || doc.filename}>{doc.title || doc.filename}</h1>
          <p>{doc.filename} <span aria-hidden="true">·</span> {doc.page_count} 页</p>
        </div>
      </div>
      <div className="wb-paper-actions">
        <button type="button" className="wb-secondary" onClick={() => setModal('glossary')} disabled={!parsed} aria-label="Glossary"><BookOpen size={17} /><span>术语表</span></button>
        <button type="button" className="wb-secondary" data-testid="chat-open" aria-label="Open paper chat" aria-pressed={tool === 'chat'} disabled={!parsed}
          onClick={() => { setChatVisited(true); setTool(tool === 'chat' ? null : 'chat'); }}><MessageSquareText size={17} /><span>伴读</span></button>
        <button type="button" className="wb-secondary" data-testid="snip-open" aria-label="Open snip tool" aria-pressed={tool === 'snip'}
          onClick={() => { setSnip(null); setTool(tool === 'snip' ? null : 'snip'); setMobilePane('pdf'); }}><ScanLine size={17} /><span>框选</span></button>
        <button type="button" className="wb-secondary" data-testid="export-open" aria-label="Export" onClick={() => setModal('export')} disabled={!parsed}><Download size={17} /><span>导出</span></button>
        <button type="button" className="wb-primary" aria-label="Translate" onClick={() => { setRetranslate(undefined); setModal('translate'); }} disabled={!parsed}><Languages size={17} /><span>翻译</span></button>
      </div>
    </header>
    {!parsed && <div className={`wb-doc-notice ${failed ? 'wb-error' : ''}`} role={failed ? 'alert' : 'status'}>
      {failed ? doc.meta.parse_error || '论文解析失败。' : `正在解析 · ${doc.parsed_pages ?? 0}/${maxPage} 页`}
    </div>}
    {error && <div className="wb-doc-notice wb-error" role="alert">{error}</div>}
    {job && <JobProgressBar key={job.id} job={job} onUpdate={setJob} />}
    <div className="wb-workbar">
      <div className="wb-workbar-left">
        <button type="button" className="wb-icon" aria-label="Toggle outline" title="显示或收起目录" aria-expanded={outlineOpen} onClick={() => setOutlineOpen(!outlineOpen)}><ListTree size={18} /></button>
        <form className="wb-page-nav" onSubmit={submitPage}>
          <button type="button" className="wb-icon" aria-label="Previous page" disabled={page <= 1} onClick={() => goTo(page - 1)}><ChevronLeft size={17} /></button>
          <input type="number" min={1} max={maxPage} required aria-label="Page number" data-testid="page-jump-input" value={pageInput} onChange={(event) => setPageInput(event.target.value)} />
          <span aria-hidden="true">/ {maxPage}</span>
          <button type="submit" className="wb-page-submit" aria-label="Go to page" data-testid="page-jump-submit">跳转</button>
          <button type="button" className="wb-icon" aria-label="Next page" disabled={page >= maxPage} onClick={() => goTo(page + 1)}><ChevronRight size={17} /></button>
        </form>
      </div>
      <div className="wb-mobile-toggle" role="group" aria-label="Reading view">
        <button type="button" aria-pressed={mobilePane === 'pdf'} onClick={() => setMobilePane('pdf')}>PDF</button>
        <button type="button" aria-pressed={mobilePane === 'translation'} onClick={() => setMobilePane('translation')}>双语</button>
      </div>
      <select className="wb-view-mode" value={mode} aria-label="Bilingual view mode" data-testid="view-mode" onChange={(event) => setMode(event.target.value as ViewMode)}>
        {VIEW_MODES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
    </div>
    <div className={`wb-workspace ${outlineOpen ? 'wb-has-outline' : ''} ${tool ? 'wb-with-tool' : ''} wb-mobile-${mobilePane}`}>
      {outlineOpen && <OutlineSidebar entries={outline} results={results} query={query} onQuery={setQuery} activePage={page}
        selectedId={activeId} onSelect={(entry) => {
          goTo(entry.page_no, entry.id);
          setMobilePane('translation');
          if (window.innerWidth < 1120) setOutlineOpen(false);
        }} />}
      <section className="wb-source" data-testid="source-pane" aria-label="Original PDF">
        <PdfPane docId={docId} pageCount={maxPage} pages={pages} activePage={page} selectedBlockId={activeId} jump={jump}
          onPageChange={changePage} onSelectBlock={onPdfSelect} snipMode={tool === 'snip'}
          onSnip={(snipPage, bbox) => setSnip({ page: snipPage, bbox })} />
      </section>
      <BilingualPane docId={docId} pageNo={page} data={pages[page]} selectedId={activeId} mode={mode}
        onSelect={onReadingSelect} onSave={onSave} onRetranslate={onRetranslate} />
      {chatVisited && <PaperChatPane active={tool === 'chat'} docId={docId} providerId={providerId} providers={profiles}
        onClose={() => setTool(null)} onJump={jumpToCitation} />}
      {tool === 'snip' && <SnipPanel docId={docId} selection={snip} providers={profiles} onClose={() => setTool(null)} />}
    </div>
    {modal === 'export' && <ExportModal docId={docId} onClose={closeModal} />}
    {modal === 'glossary' && <GlossaryModal docId={docId} providerId={providerId} canExtract={!!profiles.length} onClose={closeModal} />}
    {modal === 'translate' && <TranslationModal docId={docId} pages={maxPage} providers={profiles} providerId={providerId}
      onProviderChange={setProviderId} onJob={setJob} onClose={closeModal} block={retranslate} />}
  </section>;
}
