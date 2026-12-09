import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from 'react';
import { Download, Pencil, Plus, Sparkles, Trash2, Upload } from 'lucide-react';
import { asError, docPath, download, json, request, type GlossaryTerm } from '../api/client';
import WorkbenchDialog from './WorkbenchDialog';

const BLANK = { source_term: '', target_term: '', category: 'general', locked: true };

export default function GlossaryModal({ docId, providerId, canExtract, onExtracted, onClose }: {
  docId: string; providerId: string; canExtract: boolean; onExtracted?: () => void; onClose: () => void;
}) {
  const path = `${docPath(docId)}/glossary`;
  const [terms, setTerms] = useState<GlossaryTerm[]>([]);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draft, setDraft] = useState(BLANK);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const fileInput = useRef<HTMLInputElement>(null);
  const firstInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    void request<GlossaryTerm[]>(path, { signal: controller.signal }).then(setTerms).catch((failure) => {
      if (!controller.signal.aborted) setError(asError(failure));
    });
    return () => controller.abort();
  }, [path]);

  async function operate(name: string, action: () => Promise<string | void>) {
    if (busy) return;
    setBusy(name);
    setError('');
    setNotice('');
    try {
      const message = await action();
      if (message) setNotice(message);
    } catch (failure) {
      setError(asError(failure));
    } finally {
      setBusy('');
    }
  }

  const reload = async () => setTerms(await request<GlossaryTerm[]>(path));
  const reset = () => { setEditingId(null); setDraft(BLANK); };

  function save(event: FormEvent) {
    event.preventDefault();
    void operate('save', async () => {
      const exact = editingId ? `${path}/${encodeURIComponent(editingId)}` : path;
      await request<GlossaryTerm>(exact, json(editingId ? 'PUT' : 'POST', draft));
      reset();
      await reload();
      return '术语已保存';
    });
  }

  function remove(term: GlossaryTerm) {
    if (!window.confirm(`删除术语「${term.source_term}」？`)) return;
    void operate('remove', async () => {
      await request(`${path}/${encodeURIComponent(term.id)}`, { method: 'DELETE' });
      if (term.id === editingId) reset();
      await reload();
    });
  }

  function changeFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.currentTarget.value = '';
    if (!file) return;
    void operate('import', async () => {
      const data = new FormData();
      data.append('file', file);
      const result = await request<{ imported: number }>(`${path}/import`, { method: 'POST', body: data });
      await reload();
      return `已导入 ${result.imported} 个术语`;
    });
  }

  function extract() {
    void operate('extract', async () => {
      const query = providerId ? `?provider_id=${encodeURIComponent(providerId)}` : '';
      await request(`${path}/extract${query}`, { method: 'POST' });
      await reload();
      onExtracted?.();
      return '术语已提取';
    });
  }

  return <WorkbenchDialog title="术语表" onClose={onClose} wide>
    <div className="wb-dialog-body">
      <div className="wb-glossary-bar">
        <button type="button" className="wb-secondary" disabled={!!busy || !canExtract} onClick={extract}><Sparkles size={15} />{busy === 'extract' ? '提取中…' : '提取术语'}</button>
        <button type="button" className="wb-secondary" disabled={!!busy} onClick={() => fileInput.current?.click()}><Upload size={15} />导入</button>
        <input ref={fileInput} type="file" accept=".csv,.json" hidden onChange={changeFile} aria-label="Import glossary" />
        <button type="button" className="wb-secondary" disabled={!!busy} onClick={() => void operate('csv', async () => download(await fetch(`${path}/export?format=csv`)))}><Download size={15} />CSV</button>
        <button type="button" className="wb-secondary" disabled={!!busy} onClick={() => void operate('json', async () => download(await fetch(`${path}/export?format=json`)))}><Download size={15} />JSON</button>
      </div>
      <div className="wb-glossary-list">
        {terms.length ? <table><thead><tr><th>原文术语</th><th>译文</th><th>锁定</th><th><span className="wb-sr-only">操作</span></th></tr></thead><tbody>
          {terms.map((term) => <tr key={term.id}>
            <td>{term.source_term}</td><td>{term.target_term}</td><td>{term.locked ? '是' : '否'}</td>
            <td><div className="wb-glossary-actions">
              {term.doc_id === docId ? <>
                <button type="button" className="wb-icon" aria-label={`Edit ${term.source_term}`} title="编辑术语" disabled={!!busy} onClick={() => {
                  setEditingId(term.id);
                  setDraft({ source_term: term.source_term, target_term: term.target_term, category: term.category, locked: term.locked });
                  firstInput.current?.focus();
                }}><Pencil size={14} /></button>
                <button type="button" className="wb-icon" aria-label={`Remove ${term.source_term}`} title="删除术语" disabled={!!busy} onClick={() => remove(term)}><Trash2 size={14} /></button>
              </> : <small>全局</small>}
            </div></td>
          </tr>)}
        </tbody></table> : <p className="wb-blank">还没有术语。</p>}
      </div>
      <form className="wb-glossary-form" onSubmit={save}>
        <div className="wb-field-pair">
          <label className="wb-field"><span>原文术语</span><input ref={firstInput} required maxLength={400} value={draft.source_term} onChange={(event) => setDraft({ ...draft, source_term: event.target.value })} /></label>
          <label className="wb-field"><span>译文</span><input required maxLength={400} value={draft.target_term} onChange={(event) => setDraft({ ...draft, target_term: event.target.value })} /></label>
        </div>
        <div className="wb-form-footer">
          <label className="wb-check"><input type="checkbox" checked={draft.locked} onChange={(event) => setDraft({ ...draft, locked: event.target.checked })} />锁定术语</label>
          {editingId && <button type="button" className="wb-secondary" onClick={reset}>取消编辑</button>}
          <button type="submit" className="wb-primary" disabled={!!busy}><Plus size={15} />{editingId ? '保存修改' : '添加术语'}</button>
        </div>
      </form>
      {error && <p className="wb-error" role="alert">{error}</p>}
      {notice && <p className="wb-note" role="status">{notice}</p>}
    </div>
  </WorkbenchDialog>;
}
