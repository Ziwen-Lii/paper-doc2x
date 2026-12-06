import { memo, useEffect, useRef, useState } from 'react';
import { Copy, Pencil, RotateCw } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import rehypeKatex from 'rehype-katex';
import remarkMath from 'remark-math';
import 'katex/dist/katex.min.css';
import { asError, docPath, json, request, type Block, type PageData } from '../api/client';

export type ViewMode = 'stacked' | 'parallel' | 'translated' | 'raw';
const NON_PROSE = new Set(['display_math', 'figure', 'table', 'header_footer']);
const PLUGINS = [remarkMath];
const MATH_RENDERER = [rehypeKatex];
const MARKDOWN_COMPONENTS = { img: () => null };
const TOKEN = /\[\[(?:MATH|CITE)_\d+\]\]/g;

function restore(text: string, placeholders: Block['placeholders']) {
  return text.replace(TOKEN, (token) => placeholders[token] ?? token);
}

export const Markdown = memo(function Markdown({ text }: { text: string }) {
  return <ReactMarkdown remarkPlugins={PLUGINS} rehypePlugins={MATH_RENDERER} components={MARKDOWN_COMPONENTS}>{text}</ReactMarkdown>;
});

function BlockSource({ block, docId }: { block: Block; docId: string }) {
  const source = restore(block.source_md || block.source_text, block.placeholders);
  const assetName = block.asset_path?.split('/').at(-1);
  if (block.block_type === 'table' && block.table?.length && !assetName) {
    return <div className="wb-table-scroll"><table><tbody>
      {block.table.map((row, rowIndex) => <tr key={rowIndex}>
        {row.map((cell, index) => rowIndex === 0 ? <th key={index}>{cell}</th> : <td key={index}>{cell}</td>)}
      </tr>)}
    </tbody></table></div>;
  }
  const equation = block.block_type === 'display_math' ? source.match(/^\$\$([\s\S]+)\$\$$/)?.[1]?.trim() : undefined;
  if (equation) {
    const ending = block.source_text.match(/\((\d+(?:\.\d+)*[a-z]?)\)\s*$/i)?.[1];
    const tagged = ending && !equation.includes('\\tag{') ? `${equation}\\tag{${ending}}` : equation;
    return <Markdown text={`$$\n${tagged}\n$$`} />;
  }
  if (assetName) {
    const description = block.block_type === 'display_math' ? '原文公式' : block.block_type === 'table' ? '原文表格' : '原文插图';
    const width = Math.max(1, Math.round((block.bbox[2] - block.bbox[0]) * 1.2));
    return <img className="wb-block-image" loading="lazy" width={width} src={`${docPath(docId)}/assets/${encodeURIComponent(assetName)}`} alt={description} />;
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

const ReadingCard = memo(function ReadingCard({ block, docId, mode, selected, onSelect, onSave, onRetranslate }: CardProps) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState(false);
  const translated = restore(block.translated_md, block.placeholders);
  const prose = !NON_PROSE.has(block.block_type);
  const showSource = mode !== 'translated' || !prose;
  const latex = block.block_type === 'display_math' && block.source_md.startsWith('$$') ? block.source_md.trim().slice(2, -2).trim() : '';
  const select = () => onSelect(block);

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

  async function copy() {
    try {
      await navigator.clipboard.writeText(latex);
      setCopied(true);
    } catch (failure) {
      setError(asError(failure));
    }
  }

  return <article
    className={`wb-reading-card wb-mode-${mode} wb-kind-${block.block_type}`}
    data-testid="bilingual-block" data-block-id={block.id} data-selected={selected}
    aria-current={selected ? 'true' : undefined} tabIndex={0}
    onClick={(event) => { if (!(event.target as HTMLElement).closest('button, textarea, a, label')) select(); }}
    onKeyDown={(event) => { if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); select(); } }}
  >
    <div className="wb-reading-copy">
      {showSource && <div className="wb-original" lang="en">
        {mode === 'raw' ? <pre>{block.source_md || block.source_text}</pre> : <BlockSource block={block} docId={docId} />}
      </div>}
      {prose && (editing ? <div className="wb-translation wb-edit-box">
        <label className="wb-edit-label" htmlFor={`translation-${block.id}`}>编辑译文</label>
        <textarea
          id={`translation-${block.id}`} data-testid="block-edit-input" value={draft}
          rows={Math.min(9, Math.max(3, Math.ceil(draft.length / 62)))} autoFocus
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => { if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') { event.preventDefault(); void save(); } }}
        />
        {Object.keys(block.placeholders).length > 0 && <small>保留公式和引用占位符</small>}
        <div className="wb-edit-actions">
          <button type="button" className="wb-secondary" onClick={() => { setEditing(false); setError(''); }}>取消</button>
          <button type="button" className="wb-primary" data-testid="save-block" aria-label="Save translation" disabled={busy} onClick={() => void save()}>{busy ? '保存中…' : '保存'}</button>
        </div>
      </div> : block.translated_md ? <div className="wb-translation" lang="zh-CN">
        {mode === 'raw' ? <pre>{block.translated_md}</pre> : <Markdown text={translated} />}
      </div> : block.status === 'failed' ? <div className="wb-block-feedback">翻译失败 · {block.error_msg || '可重试此段'}</div> : mode === 'translated' ? <p className="wb-note">此段未翻译。</p> : null)}
    </div>
    {!editing && <div className="wb-card-actions">
      {prose && <>
        <button type="button" className="wb-icon" data-testid="block-edit" aria-label="Edit translation" title="编辑译文" onClick={() => { setDraft(block.translated_md); setEditing(true); }}><Pencil size={14} /></button>
        <button type="button" className="wb-icon" data-testid="block-retranslate" aria-label="Retranslate block" title="重译此段" onClick={() => onRetranslate(block)}><RotateCw size={14} /></button>
      </>}
      {latex && <button type="button" className="wb-copy" aria-label="Copy LaTeX" onClick={() => void copy()}><Copy size={13} />{copied ? '已复制' : 'LaTeX'}</button>}
    </div>}
    {error && <div className="wb-error" role="alert">{error}</div>}
  </article>;
});

interface PaneProps {
  docId: string;
  pageNo: number;
  data?: PageData;
  selectedId: string | null;
  mode: ViewMode;
  onSelect: CardProps['onSelect'];
  onSave: CardProps['onSave'];
  onRetranslate: CardProps['onRetranslate'];
}

export default function BilingualPane({ docId, pageNo, data, selectedId, mode, onSelect, onSave, onRetranslate }: PaneProps) {
  const viewport = useRef<HTMLDivElement>(null);
  const previousPage = useRef(pageNo);
  useEffect(() => {
    const panel = viewport.current;
    if (!panel) return;
    if (previousPage.current !== pageNo) panel.scrollTop = 0;
    previousPage.current = pageNo;
    if (!selectedId || !data) return;
    const card = panel.querySelector<HTMLElement>(`[data-block-id="${CSS.escape(selectedId)}"]`);
    if (!card) return;
    const cardPosition = card.getBoundingClientRect();
    const panelPosition = panel.getBoundingClientRect();
    if (cardPosition.top < panelPosition.top || cardPosition.bottom > panelPosition.bottom) {
      panel.scrollTop += cardPosition.top - panelPosition.top - 12;
    }
  }, [data, pageNo, selectedId]);

  const blocks = data?.blocks.filter((block) => block.block_type !== 'header_footer') ?? [];
  return <section aria-label="Bilingual reading" className="wb-reader" data-testid="reading-pane" ref={viewport}>
    {!data ? <p className="wb-blank">正在读取第 {pageNo} 页…</p> :
      blocks.length ? <div className="wb-reading-stack">
        {blocks.map((block) => <ReadingCard key={block.id} block={block} docId={docId} mode={mode}
          selected={block.id === selectedId} onSelect={onSelect} onSave={onSave} onRetranslate={onRetranslate} />)}
      </div> : <p className="wb-blank">此页没有可读取的文本块。</p>}
  </section>;
}
