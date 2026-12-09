import { Clipboard, ScanLine, Upload, X } from 'lucide-react';
import { useEffect, useRef, useState, type ChangeEvent } from 'react';
import { asError, json, request, type ProviderProfile } from '../api/client';
import { Markdown } from './BilingualPane';
import type { NormalizedBBox } from './PdfPane';

export type SnipSelection = { page: number; bbox: NormalizedBBox };
type Mode = 'text' | 'formula' | 'table';
type SnipResult = { latex: string; markdown: string; translated_md: string };

export default function SnipPanel({ docId, selection, providers, onClose }: {
  docId: string; selection: SnipSelection | null; providers: ProviderProfile[]; onClose: () => void;
}) {
  const [mode, setMode] = useState<Mode>('text');
  const [profile, setProfile] = useState('');
  const [file, setFile] = useState<File>();
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<SnipResult>();
  const [error, setError] = useState('');
  const [copied, setCopied] = useState(false);
  const upload = useRef<HTMLInputElement>(null);
  const inflight = useRef<AbortController | undefined>(undefined);
  const copyTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const vision = providers.filter((provider) =>
    ['codex_app_server', 'codex_exec', 'openai_compat', 'anthropic', 'gemini'].includes(provider.kind),
  );

  useEffect(() => {
    inflight.current?.abort();
    inflight.current = undefined;
    setBusy(false);
    setFile(undefined);
    setResult(undefined);
    setCopied(false);
    setError('');
  }, [selection]);

  useEffect(() => {
    const paste = (event: ClipboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)) return;
      const image = [...(event.clipboardData?.files ?? [])].find((item) => item.type.startsWith('image/'));
      if (!image) return;
      event.preventDefault();
      inflight.current?.abort();
      inflight.current = undefined;
      setBusy(false);
      setFile(image);
      setResult(undefined);
      setCopied(false);
      setError('');
    };
    window.addEventListener('paste', paste);
    return () => {
      window.removeEventListener('paste', paste);
      inflight.current?.abort();
      clearTimeout(copyTimer.current);
    };
  }, []);

  function selectFile(event: ChangeEvent<HTMLInputElement>) {
    const selected = event.target.files?.[0];
    event.currentTarget.value = '';
    if (selected) {
      setFile(selected);
      setResult(undefined);
      setCopied(false);
      setError('');
    }
  }

  async function recognize() {
    if (busy || (!selection && !file)) return;
    const controller = new AbortController();
    inflight.current = controller;
    setBusy(true);
    setError('');
    setResult(undefined);
    setCopied(false);
    try {
      let payload: RequestInit;
      if (file) {
        const body = new FormData();
        body.set('file', file);
        body.set('mode', mode);
        if (profile) body.set('provider_id', profile);
        payload = { method: 'POST', body };
      } else {
        payload = json('POST', {
          doc_id: docId, page_no: selection!.page, normalized_bbox: selection!.bbox, mode,
          ...(profile ? { provider_id: profile } : {}),
        });
      }
      const output = await request<SnipResult>('/api/tools/snip-ocr', { ...payload, signal: controller.signal });
      if (!controller.signal.aborted) setResult(output);
    } catch (failure) {
      if (!controller.signal.aborted) setError(asError(failure));
    } finally {
      if (inflight.current === controller) {
        inflight.current = undefined;
        setBusy(false);
      }
    }
  }

  const output = mode === 'formula' && result?.latex ? result.latex : result?.markdown || result?.latex || result?.translated_md || '';
  async function copy() {
    try {
      await navigator.clipboard.writeText(output);
      setCopied(true);
      clearTimeout(copyTimer.current);
      copyTimer.current = setTimeout(() => setCopied(false), 1800);
    } catch (failure) {
      setError(asError(failure));
    }
  }

  return <aside className="wb-tool-dock" data-testid="snip-panel" aria-label="Region OCR">
    <header className="wb-tool-head">
      <h2><ScanLine size={17} />框选识别</h2>
      <button type="button" className="wb-icon" aria-label="Close snip tool" onClick={onClose}><X size={17} /></button>
    </header>
    <div className="wb-snip-fields">
      <p className="wb-note" role="status">{file ? file.name : selection ? `已框选第 ${selection.page} 页` : '从 PDF 框选区域，或粘贴截图。'}</p>
      <div className="wb-field-pair">
        <label className="wb-field"><span>识别类型</span>
          <select data-testid="snip-mode" value={mode} disabled={busy} onChange={(event) => { setMode(event.target.value as Mode); setResult(undefined); }}>
            <option value="text">文本</option><option value="formula">公式</option><option value="table">表格</option>
          </select>
        </label>
        <label className="wb-field"><span>识别服务</span><select value={profile} disabled={busy} onChange={(event) => { setProfile(event.target.value); setResult(undefined); }}>
          <option value="">本地 OCR</option>{vision.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}
        </select></label>
      </div>
      <div className="wb-form-footer">
        <button type="button" className="wb-secondary" disabled={busy} onClick={() => upload.current?.click()}><Upload size={15} />上传截图</button>
        <input ref={upload} type="file" accept="image/*" hidden aria-label="Upload screenshot" onChange={selectFile} />
        <button type="button" className="wb-primary" aria-label="Recognize selection" data-testid="snip-recognize" disabled={busy || (!selection && !file)}
          onClick={() => void recognize()}><ScanLine size={15} />{busy ? '识别中…' : '识别'}</button>
      </div>
      {error && <p className="wb-error" role="alert">{error}</p>}
    </div>
    {result && <div className="wb-snip-result" data-testid="snip-result">
      {mode === 'formula' && result.latex && <div className="wb-snip-math"><Markdown text={`$$\n${result.latex.replace(/^\$+|\$+$/g, '')}\n$$`} /></div>}
      {output ? <pre>{output}</pre> : <p className="wb-note">未识别到内容。</p>}
      {result.translated_md && result.translated_md !== output && <div className="wb-translation"><Markdown text={result.translated_md} /></div>}
      {output && <button type="button" className="wb-secondary" aria-label="Copy OCR result" onClick={() => void copy()}><Clipboard size={15} />{copied ? '已复制' : '复制'}</button>}
    </div>}
  </aside>;
}
