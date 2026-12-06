import { ArrowUpRight, FileText, Search, Trash2, Upload } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { asError, docPath, request, type DocRecord } from '../api/client';

const labels: Record<DocRecord['status'], string> = {
  uploaded: '等待解析',
  parsing: '解析中',
  parsed: '可阅读',
  parse_failed: '解析失败',
};

const dateFormat = new Intl.DateTimeFormat('zh-CN', { month: 'short', day: 'numeric' });

export default function LibraryPage() {
  const [papers, setPapers] = useState<DocRecord[]>([]);
  const [pending, setPending] = useState(true);
  const [query, setQuery] = useState('');
  const [uploading, setUploading] = useState(false);
  const [parseMode, setParseMode] = useState('fast_native');
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState('');
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    request<DocRecord[]>('/api/docs', { signal: controller.signal })
      .then(setPapers)
      .catch((cause) => { if (!controller.signal.aborted) setError(asError(cause)); })
      .finally(() => { if (!controller.signal.aborted) setPending(false); });
    return () => controller.abort();
  }, []);

  async function upload(file?: File) {
    if (!file || uploading) return;
    if (input.current) input.current.value = '';
    setDragging(false);
    setError('');
    setUploading(true);
    try {
      const body = new FormData();
      body.set('file', file);
      body.set('parse_mode', parseMode);
      const paper = await request<DocRecord>('/api/docs/upload', { method: 'POST', body });
      window.location.hash = `/paper/${paper.id}`;
    } catch (cause) {
      setError(asError(cause));
    } finally {
      setUploading(false);
    }
  }

  async function remove(paper: DocRecord) {
    if (!window.confirm(`删除《${paper.title}》及其本地译稿和导出文件？`)) return;
    try {
      await request<void>(docPath(paper.id), { method: 'DELETE' });
      setPapers((previous) => previous.filter((item) => item.id !== paper.id));
    } catch (cause) {
      setError(asError(cause));
    }
  }

  const needle = query.trim().toLocaleLowerCase();
  const matches = papers.filter((paper) => [paper.title, paper.filename, paper.meta.authors]
    .some((text) => text?.toLocaleLowerCase().includes(needle)));

  return (
    <section className="library screen">
      <div className="screen-heading">
        <div><h1>论文库</h1><p>{pending ? '读取本地论文' : `${papers.length} 篇论文`}</p></div>
        <div className="library-upload">
          <select aria-label="PDF 解析方式" value={parseMode} onChange={(event) => setParseMode(event.target.value)}>
            <option value="fast_native">原生文本</option>
            <option value="hybrid_ocr">混合 OCR</option>
          </select>
          <button className="button primary" onClick={() => input.current?.click()} disabled={uploading}>
            <Upload size={17} />{uploading ? '上传中…' : '上传 PDF'}
          </button>
        </div>
        <input ref={input} className="sr-only" type="file" accept="application/pdf,.pdf"
          aria-label="上传 PDF" onChange={(event) => void upload(event.target.files?.[0])} />
      </div>
      {error && <p className="notice error" role="alert">{error}</p>}

      {!pending && !papers.length ? (
        <div className={`paper-drop${dragging ? ' active' : ''}`}
          onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => { event.preventDefault(); void upload(event.dataTransfer.files[0]); }}>
          <div className="drop-icon"><FileText size={34} strokeWidth={1.25} /></div>
          <h2>拖入一份学术 PDF</h2>
          <p>PDF 原稿，最多 100 页</p>
        </div>
      ) : (
        <div className="library-content">
          <label className="search-field"><Search size={17} /><input aria-label="搜索论文"
            placeholder="按标题、文件名或作者搜索" value={query} onChange={(event) => setQuery(event.target.value)} /></label>
          <div className="paper-list">
            {matches.map((paper) => (
              <article className="paper-row" key={paper.id}>
                <a className="paper-entry" href={`#/paper/${paper.id}`}>
                  <span className="paper-icon"><FileText size={21} strokeWidth={1.5} /></span>
                  <span className="paper-identity"><strong>{paper.title}</strong><small>{paper.filename}</small></span>
                  <span className="paper-meta">{paper.page_count} 页<span>{dateFormat.format(new Date(paper.created_at))}</span></span>
                  <span className={`status-chip ${paper.status}`}>{labels[paper.status]}</span>
                  <ArrowUpRight className="open-paper" size={17} />
                </a>
                <button className="icon-button subtle" type="button" aria-label={`删除 ${paper.title}`} onClick={() => void remove(paper)}>
                  <Trash2 size={16} />
                </button>
              </article>
            ))}
            {!pending && !matches.length && <p className="empty-line">没有匹配的论文。</p>}
          </div>
        </div>
      )}
    </section>
  );
}
