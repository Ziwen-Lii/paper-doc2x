import { ArrowUpRight, FileText, Search, Trash2, Upload } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { asError, docPath, request, type DocRecord, type ModelDiscoveryResult, type ModelOption, type ProviderProfile } from '../api/client';

const labels: Record<DocRecord['status'], string> = {
  uploaded: '等待解析',
  parsing: '解析中',
  parsed: '可阅读',
  parse_failed: '解析失败',
};

const VISION_KINDS = new Set(['codex_app_server', 'codex_exec', 'openai_compat', 'anthropic', 'gemini']);
const dateFormat = new Intl.DateTimeFormat('zh-CN', { month: 'short', day: 'numeric' });

export default function LibraryPage() {
  const [papers, setPapers] = useState<DocRecord[]>([]);
  const [visionProviders, setVisionProviders] = useState<ProviderProfile[]>([]);
  const [pending, setPending] = useState(true);
  const [query, setQuery] = useState('');
  const [uploading, setUploading] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [chosenParseMode, setParseMode] = useState<string | null>(null);
  const [visionProviderId, setVisionProviderId] = useState('');
  const [visionModel, setVisionModel] = useState('');
  const [visionModels, setVisionModels] = useState<ModelOption[]>([]);
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const defaultLuna = visionProviders.find((profile) =>
    profile.is_default && profile.kind === 'codex_app_server' && (profile.config.model || 'gpt-6-luna') === 'gpt-6-luna');
  const parseMode = chosenParseMode ?? (defaultLuna ? 'vision_vlm' : 'fast_native');

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function load() {
      try {
        const items = await request<DocRecord[]>('/api/docs', { signal: controller.signal });
        if (controller.signal.aborted) return;
        setPapers(items);
        if (items.some((item) => item.status === 'uploaded' || item.status === 'parsing')) {
          timer = setTimeout(() => void load(), 2000);
        }
      } catch (cause) {
        if (!controller.signal.aborted) setError(asError(cause));
      } finally {
        if (!controller.signal.aborted) setPending(false);
      }
    }
    void load();
    void request<ProviderProfile[]>('/api/providers', { signal: controller.signal })
      .then((items) => setVisionProviders(items.filter((p) => VISION_KINDS.has(p.kind))))
      .catch(() => undefined);
    return () => { controller.abort(); clearTimeout(timer); };
  }, []);

  useEffect(() => {
    if (parseMode !== 'vision_vlm' || !visionProviders.length) {
      setVisionModels([]);
      return;
    }
    const target = visionProviders.find((p) => p.id === visionProviderId)
      ?? visionProviders.find((p) => p.kind === 'codex_app_server' && (p.config.model || 'gpt-6-luna') === 'gpt-6-luna')
      ?? visionProviders[0];
    if (!target) return;
    const controller = new AbortController();
    void request<ModelDiscoveryResult>(`/api/providers/${encodeURIComponent(target.id)}/models`, { signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) {
          const filtered = res.models.filter((m) => m.vision);
          setVisionModels(filtered.length ? filtered : res.models);
        }
      })
      .catch(() => { if (!controller.signal.aborted) setVisionModels([]); });
    return () => controller.abort();
  }, [parseMode, visionProviderId, visionProviders]);

  async function upload(file?: File) {
    if (!file || uploading) return;
    if (input.current) input.current.value = '';
    setDragging(false);
    setError('');
    setUploading(true);
    try {
      const body = new FormData();
      body.set('file', file);
      if (chosenParseMode) body.set('parse_mode', chosenParseMode);
      if (parseMode === 'vision_vlm' && visionProviderId) {
        body.set('vision_provider_id', visionProviderId);
      }
      if (parseMode === 'vision_vlm' && visionModel.trim()) {
        body.set('vision_model', visionModel.trim());
      }
      const paper = await request<DocRecord>('/api/docs/upload', { method: 'POST', body });
      window.location.hash = `/paper/${paper.id}`;
    } catch (cause) {
      setError(asError(cause));
    } finally {
      setUploading(false);
    }
  }

  async function remove(paper: DocRecord) {
    if (deletingId) return;
    if (!window.confirm(`删除《${paper.title}》及其本地译稿和导出文件？`)) return;
    setDeletingId(paper.id);
    try {
      await request<void>(docPath(paper.id), { method: 'DELETE' });
      setPapers((previous) => previous.filter((item) => item.id !== paper.id));
    } catch (cause) {
      setError(asError(cause));
    } finally {
      setDeletingId(null);
    }
  }

  const needle = query.trim().toLocaleLowerCase();
  const matches = papers.filter((paper) => [paper.title, paper.filename, paper.meta.authors]
    .some((text) => text?.toLocaleLowerCase().includes(needle)));

  return (
    <section className="library screen">
      <div className="screen-heading">
        <div>
          <h1>论文库</h1>
          <p>{pending ? '正在读取本地论文…' : `共 ${papers.length} 篇本地论文 · 最高支持 100 页双栏公式解析与双语翻译`}</p>
        </div>
        <div className="library-upload">
          <select aria-label="PDF 解析方式" value={parseMode} onChange={(event) => setParseMode(event.target.value)}>
            <option value="fast_native">原生文本（极速轻量）</option>
            <option value="hybrid_ocr">混合 OCR（适配扫描页）</option>
            <option value="vision_vlm">视觉高精解析（Codex Luna / Vision）</option>
          </select>
          {parseMode === 'vision_vlm' && visionProviders.length > 0 && (
            <>
              <select
                aria-label="视觉解析服务"
                value={visionProviderId}
                onChange={(event) => { setVisionProviderId(event.target.value); setVisionModel(''); }}
              >
                <option value="">{defaultLuna ? `默认（${defaultLuna.name}）` : '自动选择（优先 GPT‑6 Luna）'}</option>
                {visionProviders.map((provider) => (
                  <option key={provider.id} value={provider.id}>{provider.name}</option>
                ))}
              </select>
              {visionModels.length > 0 && (
                <select
                  aria-label="视觉解析模型"
                  value={visionModel}
                  onChange={(event) => setVisionModel(event.target.value)}
                >
                  <option value="">默认视觉模型</option>
                  {visionModels.map((item) => (
                    <option key={item.id} value={item.id}>{item.label}</option>
                  ))}
                </select>
              )}
            </>
          )}
          <button className="button primary" onClick={() => input.current?.click()} disabled={uploading}>
            <Upload size={16} />{uploading ? '上传中…' : '导入 PDF'}
          </button>
        </div>
        <input
          ref={input}
          className="sr-only"
          type="file"
          accept="application/pdf,.pdf"
          aria-label="上传 PDF"
          onChange={(event) => void upload(event.target.files?.[0])}
        />
      </div>

      {error && <p className="notice error" role="alert">{error}</p>}

      {!pending && (
        <div
          className={`paper-drop${papers.length ? ' compact' : ''}${dragging ? ' active' : ''}`}
          role="button"
          tabIndex={0}
          aria-label="拖拽或点击导入学术 PDF"
          onClick={() => input.current?.click()}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault();
              input.current?.click();
            }
          }}
          onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
          onDragLeave={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
              setDragging(false);
            }
          }}
          onDrop={(event) => { event.preventDefault(); void upload(event.dataTransfer.files[0]); }}
        >
          <div className="paper-drop-left">
            <div className="drop-icon"><FileText size={papers.length ? 22 : 28} strokeWidth={1.6} /></div>
            <div>
              <h2>{papers.length ? '拖拽新论文到此处快速导入' : '拖入一份学术 PDF 开始双语研读'}</h2>
              <p>支持双栏排版、公式占位保护、并发 Luna 视觉解析与 100 页断点续译，全程本地存储</p>
            </div>
          </div>
          {papers.length > 0 && (
            <span className="button small">选择文件</span>
          )}
        </div>
      )}

      {papers.length > 0 && (
        <div className="library-content">
          <div className="library-toolbar">
            <label className="search-field">
              <Search size={16} />
              <input
                aria-label="搜索论文"
                placeholder="按标题、文件名或作者筛选…"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </label>
          </div>
          <div className="paper-list">
            {matches.map((paper) => {
              const total = paper.translatable_blocks ?? 0;
              const done = paper.translated_blocks ?? 0;
              const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
              return (
                <article className="paper-row" key={paper.id}>
                  <a className="paper-entry" href={`#/paper/${paper.id}`}>
                    <span className="paper-icon"><FileText size={20} strokeWidth={1.6} /></span>
                    <span className="paper-identity">
                      <strong>{paper.title}</strong>
                      <small>{paper.meta.authors ? `${paper.meta.authors} · ` : ''}{paper.filename}</small>
                    </span>
                    {total > 0 ? (
                      <span className="paper-progress-wrap" title={`已翻译 ${done}/${total} 个正文块`}>
                        <span className="paper-progress-bar">
                          <span className="paper-progress-fill" style={{ width: `${pct}%` }} />
                        </span>
                        <span className="paper-progress-label">{pct}%</span>
                      </span>
                    ) : (
                      <span className="paper-progress-wrap" />
                    )}
                    <span className="paper-meta">
                      <span>{paper.page_count} 页</span>
                      <span>{dateFormat.format(new Date(paper.created_at))}</span>
                    </span>
                    <span className={`status-chip ${paper.status}`}>{labels[paper.status]}</span>
                    <ArrowUpRight className="open-paper" size={17} />
                  </a>
                  <button
                    className="icon-button subtle"
                    type="button"
                    aria-label={`删除 ${paper.title}`}
                    title="删除论文"
                    disabled={deletingId === paper.id}
                    onClick={() => void remove(paper)}
                  >
                    <Trash2 size={16} />
                  </button>
                </article>
              );
            })}
            {!pending && !matches.length && <p className="empty-line">没有匹配的论文。</p>}
          </div>
        </div>
      )}
    </section>
  );
}
