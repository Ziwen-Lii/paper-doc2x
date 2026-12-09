import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Check, Copy, Languages, Pencil, RotateCw, Sparkles } from 'lucide-react';
import katex from 'katex';
import ReactMarkdown from 'react-markdown';
import rehypeKatex from 'rehype-katex';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import type { PluggableList } from 'unified';
import 'katex/dist/katex.min.css';
import { asError, docPath, json, request, type Block, type PageData } from '../api/client';

export type ViewMode = 'stacked' | 'parallel' | 'translated' | 'raw';
const NON_PROSE = new Set(['display_math', 'figure', 'header_footer']);
const PLUGINS: PluggableList = [remarkGfm, remarkMath];
const MATH_RENDERER: PluggableList = [[rehypeKatex, { strict: false, throwOnError: false }]];
const MARKDOWN_COMPONENTS = {
  img: () => null,
  table: ({ children }: { children?: React.ReactNode }) => (
    <div className="wb-table-scroll"><table>{children}</table></div>
  ),
};
const TOKEN = /\[\[(?:MATH|CITE)_\d+\]\]/g;
const DEFAULT_PAGE_HEIGHT = 920;

export function restore(text: string, placeholders: Block['placeholders']) {
  return text.replace(TOKEN, (token) => placeholders[token] ?? token);
}

/** Normalize LaTeX delimiters and guard currency dollar signs before remark-math parses. */
export function prepareMarkdown(raw: string): string {
  if (!raw) return '';
  // Convert \[...\] to $$...$$ and \(...\) to $...$
  let text = raw
    .replace(/\\\[([\s\S]+?)\\\]/g, (_m, inner: string) => `$$\n${inner.trim()}\n$$`)
    .replace(/\\\((.+?)\\\)/g, (_m, inner: string) => `$${inner.trim()}$`);
  // Escape currency amounts like "$10 million" or "$4.5k" that aren't paired math delimiters.
  text = text.replace(/(^|[\s(（])\$(\d[\d,.]*(?:\s?(?:million|billion|thousand|trillion|k|M|B|K|USD|EUR)\b))/g, '$1\\$$$2');
  return text;
}

function isValidDisplayLatex(expr: string): boolean {
  try {
    katex.renderToString(expr, { displayMode: true, throwOnError: true, strict: false });
    return true;
  } catch {
    return false;
  }
}

function extractDisplayLatex(block: Block): string {
  const source = restore((block.source_md || '').trim(), block.placeholders).trim();
  const dollar = source.match(/^\$\$([\s\S]+)\$\$$/);
  if (dollar) return dollar[1].trim();
  const bracket = source.match(/^\\\[([\s\S]+)\\\]$/);
  if (bracket) return bracket[1].trim();
  return '';
}

export const Markdown = memo(function Markdown({ text }: { text: string }) {
  const prepared = useMemo(() => prepareMarkdown(text), [text]);
  return (
    <ReactMarkdown remarkPlugins={PLUGINS} rehypePlugins={MATH_RENDERER} components={MARKDOWN_COMPONENTS}>
      {prepared}
    </ReactMarkdown>
  );
});

function BlockSource({ block, docId }: { block: Block; docId: string }) {
  const source = restore(block.source_md || block.source_text, block.placeholders);
  const assetName = block.asset_path?.split('/').at(-1);
  if (block.block_type === 'table' && block.table?.length && !assetName) {
    return (
      <div className="wb-table-scroll">
        <table>
          <tbody>
            {block.table.map((row, rowIndex) => (
              <tr key={rowIndex}>
                {row.map((cell, index) => (
                  rowIndex === 0
                    ? <th key={index}><Markdown text={cell ?? ''} /></th>
                    : <td key={index}><Markdown text={cell ?? ''} /></td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }
  const equation = block.block_type === 'display_math' ? extractDisplayLatex(block) : '';
  if (equation) {
    const ending = block.source_text.match(/\(([A-Z]?\d+(?:\.\d+)*[a-z]?)\)\s*$/i)?.[1];
    const tagged = ending && !equation.includes('\\tag{') ? `${equation}\\tag{${ending}}` : equation;
    if (!assetName || isValidDisplayLatex(tagged)) {
      return <Markdown text={`$$\n${tagged}\n$$`} />;
    }
  }
  if (assetName) {
    const description = block.block_type === 'display_math' ? '原文公式' : block.block_type === 'table' ? '原文表格' : '原文插图';
    const width = Math.max(1, Math.round((block.bbox[2] - block.bbox[0]) * 1.2));
    return (
      <img
        className="wb-block-image"
        loading="lazy"
        width={width}
        src={`${docPath(docId)}/assets/${encodeURIComponent(assetName)}`}
        alt={description}
      />
    );
  }
  if (block.block_type === 'title') return <div role="heading" aria-level={2}><Markdown text={source} /></div>;
  if (block.block_type === 'heading') return <div role="heading" aria-level={3} className="wb-reading-heading"><Markdown text={source} /></div>;
  return <Markdown text={source} />;
}

interface CardProps {
  block: Block;
  docId: string;
  mode: ViewMode;
  selected: boolean;
  onSelect: (block: Block) => void;
  onSave: (block: Block) => void;
  onRetranslate: (block: Block) => void;
}

const ReadingCard = memo(function ReadingCard({
  block, docId, mode, selected, onSelect, onSave, onRetranslate,
}: CardProps) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState(false);
  const copyTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const translated = restore(block.translated_md, block.placeholders);
  const prose = !NON_PROSE.has(block.block_type);
  const isSkipped = block.status === 'skipped';
  const showSource = mode !== 'translated' || !prose || (isSkipped && !block.translated_md);
  const latex = block.block_type === 'display_math' ? extractDisplayLatex(block) : '';
  const select = () => onSelect(block);

  useEffect(() => () => clearTimeout(copyTimer.current), []);

  async function save() {
    setBusy(true);
    setError('');
    try {
      const updated = await request<Block>(`/api/blocks/${encodeURIComponent(block.id)}`, json('PATCH', { translated_md: draft }));
      onSave(updated);
      setEditing(false);
    } catch (failure) {
      setError(asError(failure));
    } finally {
      setBusy(false);
    }
  }

  async function copyLatex() {
    try {
      await navigator.clipboard.writeText(latex);
      setCopied(true);
      clearTimeout(copyTimer.current);
      copyTimer.current = setTimeout(() => setCopied(false), 1800);
    } catch (failure) {
      setError(asError(failure));
    }
  }

  const hasActions = !editing && (prose || Boolean(latex));

  return (
    <article
      className={`wb-reading-card wb-mode-${mode} wb-kind-${block.block_type}${block.status === 'edited' ? ' is-edited' : ''}`}
      data-testid="bilingual-block"
      data-block-id={block.id}
      data-selected={selected}
      aria-current={selected ? 'true' : undefined}
      tabIndex={0}
      onClick={(event) => { if (!(event.target as HTMLElement).closest('button, textarea, a, label')) select(); }}
      onKeyDown={(event) => {
        if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) {
          event.preventDefault();
          select();
        }
      }}
    >
      {hasActions && (
        <div className="wb-card-actions">
          {prose && (
            <>
              <button
                type="button"
                className="wb-icon"
                data-testid="block-edit"
                aria-label="Edit translation"
                title="编辑译文"
                onClick={() => { setDraft(block.translated_md); setEditing(true); }}
              >
                <Pencil size={13} />
              </button>
              <button
                type="button"
                className="wb-icon"
                data-testid="block-retranslate"
                aria-label="Retranslate block"
                title="重译此段"
                onClick={() => onRetranslate(block)}
              >
                <RotateCw size={13} />
              </button>
            </>
          )}
          {latex && (
            <button type="button" className="wb-copy" aria-label="Copy LaTeX" onClick={() => void copyLatex()}>
              {copied ? <Check size={12} /> : <Copy size={12} />}
              {copied ? '已复制' : 'LaTeX'}
            </button>
          )}
        </div>
      )}
      <div className="wb-reading-copy">
        {showSource && (
          <div className={`wb-original${mode === 'translated' && isSkipped ? ' is-skipped-ref' : ''}`} lang="en">
            {mode === 'raw' ? <pre>{block.source_md || block.source_text}</pre> : <BlockSource block={block} docId={docId} />}
          </div>
        )}
        {prose && (editing ? (
          <div className="wb-translation wb-edit-box">
            <label className="wb-edit-label" htmlFor={`translation-${block.id}`}>编辑译文（Cmd/Ctrl + Enter 保存）</label>
            <textarea
              id={`translation-${block.id}`}
              data-testid="block-edit-input"
              value={draft}
              rows={Math.min(10, Math.max(3, Math.ceil(draft.length / 58)))}
              autoFocus
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
                  event.preventDefault();
                  void save();
                } else if (event.key === 'Escape') {
                  setEditing(false);
                  setError('');
                }
              }}
            />
            {Object.keys(block.placeholders).length > 0 && <small>请保留 [[MATH_k]] / [[CITE_k]] 占位符</small>}
            <div className="wb-edit-actions">
              <button type="button" className="wb-secondary" onClick={() => { setEditing(false); setError(''); }}>取消</button>
              <button type="button" className="wb-primary" data-testid="save-block" aria-label="Save translation" disabled={busy} onClick={() => void save()}>
                {busy ? '保存中…' : '保存'}
              </button>
            </div>
          </div>
        ) : block.translated_md ? (
          <div className="wb-translation" lang="zh-CN">
            {mode === 'raw' ? <pre>{block.translated_md}</pre> : <Markdown text={translated} />}
          </div>
        ) : block.status === 'failed' ? (
          <div className="wb-block-feedback">翻译失败 · {block.error_msg || '点击右上角重试此段'}</div>
        ) : mode === 'translated' && !isSkipped ? (
          <p className="wb-note">此段尚待翻译。</p>
        ) : null)}
      </div>
      {block.status === 'failed' && block.translated_md && (
        <div className="wb-block-feedback">重译失败（已保留旧译文）· {block.error_msg || '点击右上角重试'}</div>
      )}
      {error && <div className="wb-error" role="alert">{error}</div>}
    </article>
  );
});

interface PaneProps {
  docId: string;
  pageNo: number;
  pageCount: number;
  pages: Record<number, PageData>;
  selectedId: string | null;
  mode: ViewMode;
  continuous: boolean;
  syncNonce?: number;
  reparsingPage?: number | null;
  onPageChange?: (page: number) => void;
  onTranslatePage?: (page: number) => void;
  onVisionReparsePage?: (page: number) => void;
  onSelect: CardProps['onSelect'];
  onSave: CardProps['onSave'];
  onRetranslate: CardProps['onRetranslate'];
}

export default function BilingualPane({
  docId, pageNo, pageCount, pages, selectedId, mode, continuous, syncNonce = 0, reparsingPage = null,
  onPageChange, onTranslatePage, onVisionReparsePage, onSelect, onSave, onRetranslate,
}: PaneProps) {
  const viewport = useRef<HTMLDivElement>(null);
  const sections = useRef<Record<number, HTMLElement | null>>({});
  const heights = useRef<Record<number, number>>({});
  const scrollFrame = useRef(0);
  const programmaticScrollUntil = useRef(0);
  const lastSyncNonce = useRef(syncNonce);
  const lastMode = useRef(continuous);
  const lastSinglePage = useRef(pageNo);
  const lastSelected = useRef<{ id: string | null; done: boolean }>({ id: null, done: true });
  const prevDocId = useRef(docId);

  const allPages = useMemo(() => {
    if (!continuous) return [pageNo];
    return Array.from({ length: pageCount }, (_, idx) => idx + 1);
  }, [continuous, pageCount, pageNo]);

  // Reset cached section heights when switching documents.
  useLayoutEffect(() => {
    if (prevDocId.current === docId) return;
    prevDocId.current = docId;
    heights.current = {};
    lastSelected.current = { id: null, done: true };
    if (viewport.current) viewport.current.scrollTop = 0;
  }, [docId]);

  const setSectionRef = useCallback((p: number, node: HTMLElement | null) => {
    sections.current[p] = node;
  }, []);

  // Measure mounted page heights so unmounting far-away pages never shifts scrollTop.
  useEffect(() => {
    if (!continuous) return;
    const observer = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const el = entry.target as HTMLElement;
        const p = Number(el.dataset.readingPage);
        if (p && el.dataset.mounted === 'true' && el.offsetHeight > 40) {
          heights.current[p] = el.offsetHeight;
        }
      }
    });
    for (let p = Math.max(1, pageNo - 2); p <= Math.min(pageCount, pageNo + 2); p += 1) {
      const node = sections.current[p];
      if (node) {
        if (node.offsetHeight > 40) heights.current[p] = node.offsetHeight;
        observer.observe(node);
      }
    }
    return () => observer.disconnect();
  }, [continuous, pageCount, pageNo, pages]);

  // Scroll only on explicit sync jumps, mode switches, single-page navigation, or selection changes.
  // Never reset scrollTop on SSE block_done updates or neighbor prefetches!
  useLayoutEffect(() => {
    const panel = viewport.current;
    if (!panel) return;

    const isSyncJump = syncNonce !== lastSyncNonce.current;
    if (isSyncJump) lastSyncNonce.current = syncNonce;

    if (lastMode.current !== continuous) {
      lastMode.current = continuous;
      programmaticScrollUntil.current = performance.now() + 260;
      if (!continuous) {
        panel.scrollTop = 0;
      } else {
        const sec = sections.current[pageNo];
        if (sec) {
          panel.scrollTop += sec.getBoundingClientRect().top - panel.getBoundingClientRect().top - 8;
        }
      }
      return;
    }

    const selectionChanged = selectedId !== lastSelected.current.id;
    const selectionPending = Boolean(selectedId) && !lastSelected.current.done;
    if (selectionChanged || selectionPending) {
      if (selectedId) {
        const card = panel.querySelector<HTMLElement>(`[data-block-id="${CSS.escape(selectedId)}"]`);
        if (card) {
          const cardRect = card.getBoundingClientRect();
          const panelRect = panel.getBoundingClientRect();
          if (cardRect.top < panelRect.top + 18 || cardRect.bottom > panelRect.bottom - 12) {
            programmaticScrollUntil.current = performance.now() + 280;
            panel.scrollTop += cardRect.top - panelRect.top - 24;
          }
          lastSelected.current = { id: selectedId, done: true };
          return;
        }
        // Target page might still be loading; keep pending until its cards mount.
        lastSelected.current = { id: selectedId, done: false };
      } else {
        lastSelected.current = { id: null, done: true };
      }
    }

    if (!continuous) {
      if (lastSinglePage.current !== pageNo || isSyncJump) {
        lastSinglePage.current = pageNo;
        programmaticScrollUntil.current = performance.now() + 220;
        panel.scrollTop = 0;
      }
      return;
    }

    if (isSyncJump) {
      const section = sections.current[pageNo];
      if (section) {
        const secRect = section.getBoundingClientRect();
        const panelRect = panel.getBoundingClientRect();
        programmaticScrollUntil.current = performance.now() + 300;
        panel.scrollTop += secRect.top - panelRect.top - 8;
      }
    }
  }, [continuous, syncNonce, pageNo, pages, selectedId]);

  const handleScroll = useCallback(() => {
    if (!continuous || !onPageChange) return;
    if (performance.now() < programmaticScrollUntil.current) return;
    if (scrollFrame.current) return;
    scrollFrame.current = requestAnimationFrame(() => {
      scrollFrame.current = 0;
      const panel = viewport.current;
      if (!panel || performance.now() < programmaticScrollUntil.current) return;
      const panelTop = panel.getBoundingClientRect().top;
      const threshold = panelTop + 100;
      // Binary search across all page shells for O(log N) scroll tracking even on 100-page PDFs.
      let left = 1;
      let right = pageCount;
      if (panel.scrollTop > 0 && panel.scrollHeight - panel.scrollTop - panel.clientHeight < 4) {
        left = pageCount;
      } else {
        while (left < right) {
          const mid = Math.ceil((left + right) / 2);
          const node = sections.current[mid];
          if (node && node.getBoundingClientRect().top <= threshold) {
            left = mid;
          } else {
            right = mid - 1;
          }
        }
      }
      if (left !== pageNo) onPageChange(left);
    });
  }, [continuous, onPageChange, pageCount, pageNo]);

  useEffect(() => () => cancelAnimationFrame(scrollFrame.current), []);

  return (
    <section
      aria-label="Bilingual reading"
      className="wb-reader"
      data-testid="reading-pane"
      ref={viewport}
      onScroll={handleScroll}
    >
      <div className={`wb-reading-stack${!continuous ? ' wb-page-fade' : ''}`} key={continuous ? 'continuous' : `single-${pageNo}`}>
        {allPages.map((p) => {
          const mounted = !continuous || Math.abs(p - pageNo) <= 2;
          const cachedHeight = heights.current[p] ?? DEFAULT_PAGE_HEIGHT;
          if (!mounted) {
            return (
              <div
                key={p}
                ref={(node) => setSectionRef(p, node)}
                className="wb-page-section wb-page-placeholder"
                data-reading-page={p}
                data-mounted="false"
                style={{ minHeight: cachedHeight }}
              >
                <div className="wb-page-divider">
                  <span className="wb-page-pill">第 {p} 页{pageCount > 1 ? ` / ${pageCount}` : ''}</span>
                </div>
              </div>
            );
          }

          const data = pages[p];
          const blocks = data?.blocks.filter((block) => block.block_type !== 'header_footer') ?? [];
          const translatable = blocks.filter((b) => !NON_PROSE.has(b.block_type) && b.block_type !== 'reference' && b.status !== 'skipped');
          const doneCount = translatable.filter((b) => b.status === 'translated' || b.status === 'edited').length;
          return (
            <div
              key={p}
              ref={(node) => setSectionRef(p, node)}
              className={`wb-page-section${p === pageNo ? ' is-current-page' : ''}`}
              data-reading-page={p}
              data-mounted="true"
            >
              <div className="wb-page-divider">
                <span className="wb-page-pill">第 {p} 页{pageCount > 1 ? ` / ${pageCount}` : ''}</span>
                {data && translatable.length > 0 && (
                  <span className="wb-page-stat">已译 {doneCount}/{translatable.length}</span>
                )}
                <div className="wb-page-actions">
                  {onVisionReparsePage && (
                    <button
                      type="button"
                      className="wb-page-mini-btn"
                      disabled={reparsingPage !== null}
                      onClick={() => onVisionReparsePage(p)}
                      title={`用 Codex / Vision 模型看图重解第 ${p} 页公式与表格`}
                    >
                      <Sparkles size={12} />{reparsingPage === p ? '重解中…' : '视觉重解'}
                    </button>
                  )}
                  {onTranslatePage && (
                    <button
                      type="button"
                      className="wb-page-mini-btn"
                      onClick={() => onTranslatePage(p)}
                      title={`翻译或重译第 ${p} 页`}
                    >
                      <Languages size={12} />仅译此页
                    </button>
                  )}
                </div>
              </div>
              {!data ? (
                <p className="wb-blank">正在加载第 {p} 页…</p>
              ) : blocks.length ? (
                blocks.map((block) => (
                  <ReadingCard
                    key={block.id}
                    block={block}
                    docId={docId}
                    mode={mode}
                    selected={block.id === selectedId}
                    onSelect={onSelect}
                    onSave={onSave}
                    onRetranslate={onRetranslate}
                  />
                ))
              ) : (
                <p className="wb-blank">此页没有可读取的文本块。</p>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}
