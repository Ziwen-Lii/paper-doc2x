import { ArrowDown, ArrowUp, Download, FileStack, Plus, Scissors, Trash2 } from 'lucide-react';
import { useEffect, useState, type FormEvent } from 'react';
import { asError, download, json, request, type DocRecord } from '../api/client';

const tools = [
  { id: 'extract', title: '提取页面', icon: FileStack },
  { id: 'split', title: '拆分 PDF', icon: Scissors },
  { id: 'merge', title: '合并 PDF', icon: Plus },
] as const;
type Tool = (typeof tools)[number]['id'];

function ranges(text: string, pageCount: number): [number, number][] {
  if (!text.trim()) return [];
  return text.trim().split(/[,，]/).map((entry) => {
    const match = entry.trim().match(/^(\d+)(?:\s*[-–—]\s*(\d+))?$/);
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
  const [papers, setPapers] = useState<DocRecord[]>([]);
  const [paperId, setPaperId] = useState('');
  const [list, setList] = useState<string[]>([]);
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

  function move(index: number, offset: number) {
    setList((previous) => {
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
      setMessage('下载已就绪。');
    } catch (cause) {
      setError(asError(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="toolbox screen">
      <header className="screen-heading">
        <div><h1>PDF 工具箱</h1><p>使用论文库中的原始 PDF</p></div>
        <a className="button" href="#/library">打开论文库</a>
      </header>
      <div className="toolbox-tabs" role="group" aria-label="PDF 工具">
        {tools.map(({ id, title, icon: Icon }) => (
          <button className={`button${tool === id ? ' primary' : ''}`} key={id} onClick={() => {
            setTool(id); setError(''); setMessage('');
          }} aria-pressed={tool === id}>
            <Icon size={17} />{title}
          </button>
        ))}
      </div>
      {error && <p className="notice error" role="alert">{error}</p>}
      {message && <p className="notice success" role="status">{message}</p>}
      <form className="toolbox-form" onSubmit={(event) => void run(event)}>
        <label>选择原稿
          <select value={paperId} onChange={(event) => setPaperId(event.target.value)}
            disabled={!papers.length}>
            {!papers.length && <option value="">论文库为空</option>}
            {papers.map((item) => <option value={item.id} key={item.id}>{item.title} · {item.page_count} 页</option>)}
          </select>
        </label>
        {tool === 'merge' ? <>
          <button className="button" type="button" disabled={!paper} onClick={() => setList((previous) => [...previous, paperId])}>
            <Plus size={16} />加入合并顺序
          </button>
          <ol className="merge-list">
            {list.map((id, index) => (
              <li key={`${id}-${index}`}>
                <span>{papers.find((item) => item.id === id)?.title}</span>
                <button className="icon-button" type="button" aria-label="上移" disabled={index === 0} onClick={() => move(index, -1)}><ArrowUp size={14} /></button>
                <button className="icon-button" type="button" aria-label="下移" disabled={index === list.length - 1} onClick={() => move(index, 1)}><ArrowDown size={14} /></button>
                <button className="icon-button" type="button" aria-label="从合并列表移除"
                  onClick={() => setList((previous) => previous.filter((_, item) => item !== index))}><Trash2 size={14} /></button>
              </li>
            ))}
          </ol>
        </> : (
          <label>{tool === 'split' ? '拆分为以下页段' : '提取页码'}
            <input value={text} onChange={(event) => setText(event.target.value)}
              placeholder={tool === 'split' ? '1–3, 4–6；留空则逐页拆分' : '例如 1–3, 5'} />
          </label>
        )}
        <button className="button primary" type="submit" disabled={busy || (tool === 'merge' ? list.length < 2 : !paper)}>
          <Download size={16} />{busy ? '处理中…' : tool === 'split' ? '下载 ZIP' : '下载 PDF'}
        </button>
      </form>
    </section>
  );
}
