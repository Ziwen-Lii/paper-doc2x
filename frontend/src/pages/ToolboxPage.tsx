import { ArrowDown, ArrowUp, Download, FileStack, Plus, Scissors, Trash2, Upload } from 'lucide-react';
import { useEffect, useState, type FormEvent } from 'react';
import { asError, download, json, request, type DocRecord } from '../api/client';

const tools = [
  { id: 'extract', title: '提取页面', icon: FileStack },
  { id: 'split', title: '拆分 PDF', icon: Scissors },
  { id: 'merge', title: '合并 PDF', icon: Plus },
] as const;
type Tool = (typeof tools)[number]['id'];
type SourceMode = 'library' | 'direct';

function ranges(text: string, pageCount: number): [number, number][] {
  if (!text.trim()) return [];
  const entries = text.trim().split(/[,，]/).map((s) => s.trim()).filter(Boolean);
  return entries.map((entry) => {
    const match = entry.match(/^(\d+)(?:\s*[-–—]\s*(\d+))?$/);
    if (!match) throw new Error('请输入页码或页段，例如 1–3, 5。');
    const first = Number(match[1]);
    const last = Number(match[2] ?? match[1]);
    if (first < 1 || last < first || last > pageCount) {
      throw new Error(`页码须在 1 到 ${pageCount} 之间，范围按从小到大填写。`);
    }
    return [first, last];
  });
}

export default function ToolboxPage() {
  const [tool, setTool] = useState<Tool>('extract');
  const [sourceMode, setSourceMode] = useState<SourceMode>('library');
  const [papers, setPapers] = useState<DocRecord[]>([]);
  const [paperId, setPaperId] = useState('');
  const [list, setList] = useState<string[]>([]);
  const [localFile, setLocalFile] = useState<File | null>(null);
  const [localFiles, setLocalFiles] = useState<File[]>([]);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const paper = papers.find((item) => item.id === paperId);

  useEffect(() => {
    const controller = new AbortController();
    request<DocRecord[]>('/api/docs', { signal: controller.signal }).then((items) => {
      setPapers(items);
      if (items[0]) setPaperId(items[0].id);
    }).catch((cause) => { if (!controller.signal.aborted) setError(asError(cause)); });
    return () => controller.abort();
  }, []);

  function moveLibrary(index: number, offset: number) {
    setList((previous) => {
      const target = index + offset;
      if (target < 0 || target >= previous.length) return previous;
      const next = [...previous];
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  }

  function moveLocal(index: number, offset: number) {
    setLocalFiles((previous) => {
      const target = index + offset;
      if (target < 0 || target >= previous.length) return previous;
      const next = [...previous];
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  }

  async function run(event: FormEvent) {
    event.preventDefault();
    setError('');
    setMessage('');
    setBusy(true);
    try {
      if (sourceMode === 'direct') {
        if (tool === 'merge') {
          if (localFiles.length < 2) throw new Error('请选择至少两份本地 PDF 文件。');
          const form = new FormData();
          localFiles.forEach((file) => form.append('files', file));
          await download(await fetch('/api/tools/pdf/direct-merge', { method: 'POST', body: form }));
        } else {
          if (!localFile) throw new Error('请先选择一份本地 PDF 文件。');
          const form = new FormData();
          form.set('file', localFile);
          if (tool === 'extract') {
            if (!text.trim()) throw new Error('请输入要提取的页码，例如 1-3, 5。');
            form.set('pages', text.trim());
          } else {
            form.set('ranges', text.trim());
          }
          await download(await fetch(`/api/tools/pdf/direct-${tool}`, { method: 'POST', body: form }));
        }
      } else {
        let payload: object;
        if (tool === 'merge') {
          if (list.length < 2) throw new Error('请添加至少两份 PDF。');
          payload = { doc_ids: list };
        } else {
          if (!paper) throw new Error('请先从论文库上传 PDF。');
          const selected = ranges(text, paper.page_count);
          if (tool === 'extract') {
            if (!selected.length) throw new Error('请输入要提取的页码。');
            payload = {
              doc_id: paper.id,
              pages: selected.flatMap(([first, last]) => Array.from({ length: last - first + 1 }, (_, index) => first + index)),
            };
          } else {
            payload = { doc_id: paper.id, ranges: selected };
          }
        }
        await download(await fetch(`/api/tools/pdf/${tool}`, json('POST', payload)));
      }
      setMessage('处理完成，已开始下载结果文件。');
    } catch (cause) {
      setError(asError(cause));
    } finally {
      setBusy(false);
    }
  }

  const submitDisabled = busy || (sourceMode === 'library'
    ? (tool === 'merge' ? list.length < 2 : !paper)
    : (tool === 'merge' ? localFiles.length < 2 : !localFile));

  return (
    <section className="toolbox screen">
      <header className="screen-heading">
        <div>
          <h1>PDF 工具箱</h1>
          <p>支持免入库直接上传处理，或对论文库内已有原稿执行提取、拆分与合并</p>
        </div>
        <a className="button" href="#/library">打开论文库</a>
      </header>

      <div className="toolbox-tabs" role="group" aria-label="PDF 工具">
        {tools.map(({ id, title, icon: Icon }) => (
          <button
            className={`button${tool === id ? ' primary' : ''}`}
            key={id}
            onClick={() => { setTool(id); setError(''); setMessage(''); }}
            aria-pressed={tool === id}
          >
            <Icon size={16} />{title}
          </button>
        ))}
      </div>

      {error && <p className="notice error" role="alert">{error}</p>}
      {message && <p className="notice success" role="status">{message}</p>}

      <div className="toolbox-card">
        <div className="toolbox-source-switch" role="group" aria-label="文件来源">
          <button type="button" aria-pressed={sourceMode === 'library'} onClick={() => { setSourceMode('library'); setError(''); }}>
            论文库原稿
          </button>
          <button type="button" aria-pressed={sourceMode === 'direct'} onClick={() => { setSourceMode('direct'); setError(''); }}>
            本地直传（免入库）
          </button>
        </div>

        <form className="toolbox-form" onSubmit={(event) => void run(event)}>
          {sourceMode === 'library' ? (
            <>
              <label>
                选择论文原稿
                <select value={paperId} onChange={(event) => setPaperId(event.target.value)} disabled={!papers.length}>
                  {!papers.length && <option value="">论文库为空</option>}
                  {papers.map((item) => <option value={item.id} key={item.id}>{item.title} · {item.page_count} 页</option>)}
                </select>
              </label>
              {tool === 'merge' && (
                <>
                  <button className="button" type="button" disabled={!paper} onClick={() => setList((previous) => [...previous, paperId])}>
                    <Plus size={15} />加入合并序列
                  </button>
                  <ol className="merge-list">
                    {list.map((id, index) => (
                      <li key={`${id}-${index}`}>
                        <span>{papers.find((item) => item.id === id)?.title}</span>
                        <button className="icon-button" type="button" aria-label="上移" disabled={index === 0} onClick={() => moveLibrary(index, -1)}><ArrowUp size={14} /></button>
                        <button className="icon-button" type="button" aria-label="下移" disabled={index === list.length - 1} onClick={() => moveLibrary(index, 1)}><ArrowDown size={14} /></button>
                        <button className="icon-button subtle" type="button" aria-label="从合并列表移除" onClick={() => setList((previous) => previous.filter((_, item) => item !== index))}><Trash2 size={14} /></button>
                      </li>
                    ))}
                  </ol>
                </>
              )}
            </>
          ) : tool === 'merge' ? (
            <>
              <label>
                选择多个本地 PDF 文件
                <input
                  type="file"
                  accept="application/pdf,.pdf"
                  multiple
                  onChange={(event) => {
                    const selected = [...(event.target.files ?? [])];
                    if (selected.length) setLocalFiles((prev) => [...prev, ...selected]);
                    event.currentTarget.value = '';
                  }}
                />
              </label>
              {localFiles.length > 0 && (
                <ol className="merge-list">
                  {localFiles.map((file, index) => (
                    <li key={`${file.name}-${index}`}>
                      <span>{file.name}</span>
                      <button className="icon-button" type="button" aria-label="上移" disabled={index === 0} onClick={() => moveLocal(index, -1)}><ArrowUp size={14} /></button>
                      <button className="icon-button" type="button" aria-label="下移" disabled={index === localFiles.length - 1} onClick={() => moveLocal(index, 1)}><ArrowDown size={14} /></button>
                      <button className="icon-button subtle" type="button" aria-label="移除文件" onClick={() => setLocalFiles((prev) => prev.filter((_, idx) => idx !== index))}><Trash2 size={14} /></button>
                    </li>
                  ))}
                </ol>
              )}
            </>
          ) : (
            <label>
              选择本地 PDF 文件{localFile ? `（已选：${localFile.name}）` : ''}
              <input
                type="file"
                accept="application/pdf,.pdf"
                onChange={(event) => setLocalFile(event.target.files?.[0] ?? null)}
              />
            </label>
          )}

          {tool !== 'merge' && (
            <label>
              {tool === 'split' ? '拆分页段（留空则逐页拆出）' : '提取页码范围'}
              <input
                value={text}
                onChange={(event) => setText(event.target.value)}
                placeholder={tool === 'split' ? '例如：1-3, 4-10；留空按单页拆分' : '例如：1-3, 5, 8'}
              />
            </label>
          )}

          <button className="button primary" type="submit" disabled={submitDisabled}>
            {busy ? <Upload size={15} /> : <Download size={15} />}
            {busy ? '处理中…' : tool === 'split' ? '生成并下载 ZIP' : '生成并下载 PDF'}
          </button>
        </form>
      </div>
    </section>
  );
}
