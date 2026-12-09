import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { Languages, Pause, Play, RefreshCw, RotateCw, X } from 'lucide-react';
import {
  asError, docPath, json, request,
  type Block, type Job, type ModelDiscoveryResult, type ModelOption, type OutlineItem, type ProviderProfile,
} from '../api/client';
import WorkbenchDialog from './WorkbenchDialog';

export function JobProgressBar({ job, onUpdate, onDismiss }: { job: Job; onUpdate: (job: Job) => void; onDismiss?: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const statuses = {
    queued: '排队中',
    running: '正在翻译',
    paused: '已暂停',
    completed: '翻译完成',
    failed: '翻译中断',
    cancelled: '已取消',
  };
  const active = job.status === 'queued' || job.status === 'running';
  const paused = job.status === 'paused';
  async function control(action: 'pause' | 'resume' | 'cancel' | 'retry-failed') {
    setBusy(true);
    setError('');
    try {
      onUpdate(await request<Job>(`/api/jobs/${encodeURIComponent(job.id)}/${action}`, { method: 'POST' }));
    } catch (failure) {
      setError(asError(failure));
    } finally {
      setBusy(false);
    }
  }
  const max = Math.max(1, job.total_blocks);
  const pct = Math.round(((job.completed_blocks + job.failed_blocks) / max) * 100);

  return (
    <div className="wb-job" aria-label="Translation progress">
      <span className={`wb-job-state wb-job-${job.status}`}>{statuses[job.status]}</span>
      {active && <span className="wb-job-page">第 {job.current_page} 页</span>}
      <progress max={max} value={Math.min(max, job.completed_blocks + job.failed_blocks)} aria-label="Translation progress" />
      <span className="wb-job-count">
        {job.completed_blocks}/{job.total_blocks} ({pct}%)
        {job.failed_blocks ? ` · ${job.failed_blocks} 个失败` : ''}
      </span>
      <div className="wb-job-actions">
        {active && (
          <button type="button" className="wb-icon" aria-label="Pause translation" title="暂停" disabled={busy} onClick={() => void control('pause')}>
            <Pause size={14} />
          </button>
        )}
        {paused && (
          <button type="button" className="wb-icon" aria-label="Resume translation" title="继续" disabled={busy} onClick={() => void control('resume')}>
            <Play size={14} />
          </button>
        )}
        {(active || paused) && (
          <button type="button" className="wb-icon" aria-label="Cancel translation" title="取消任务" disabled={busy} onClick={() => void control('cancel')}>
            <X size={15} />
          </button>
        )}
        {!active && !paused && job.failed_blocks > 0 && (
          <button type="button" className="wb-icon" aria-label="Retry failed blocks" title="仅重译失败段落" disabled={busy} onClick={() => void control('retry-failed')}>
            <RotateCw size={14} />
          </button>
        )}
        {!active && !paused && onDismiss && (
          <button type="button" className="wb-icon" aria-label="Dismiss progress" title="收起进度条" onClick={onDismiss}>
            <X size={14} />
          </button>
        )}
      </div>
      {(error || job.error_msg) && <span className="wb-error" role="status">{error || job.error_msg}</span>}
    </div>
  );
}

interface DialogProps {
  docId: string;
  pages: number;
  currentPage?: number;
  initialRange?: [number, number];
  outline?: OutlineItem[];
  providers: ProviderProfile[];
  providerId: string;
  onProviderChange: (id: string) => void;
  modelOverride?: string;
  onModelChange?: (model: string) => void;
  onJob: (job: Job) => void;
  onClose: () => void;
  block?: Block;
}

export function TranslationModal({
  docId, pages, currentPage = 1, initialRange, outline = [],
  providers, providerId, onProviderChange, modelOverride = '', onModelChange, onJob, onClose, block,
}: DialogProps) {
  const [first, setFirst] = useState(String(initialRange?.[0] ?? 1));
  const [last, setLast] = useState(String(initialRange?.[1] ?? pages));
  const [sectionId, setSectionId] = useState('');
  const [style, setStyle] = useState('academic_fluent');
  const [references, setReferences] = useState(true);
  const [preAnalyze, setPreAnalyze] = useState(true);
  const [instruction, setInstruction] = useState('');
  const [localModel, setLocalModel] = useState(modelOverride);
  const [customModelMode, setCustomModelMode] = useState(false);
  const [models, setModels] = useState<ModelOption[]>([]);
  const [loadingModels, setLoadingModels] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const effectiveProvider = useMemo(
    () => providers.find((p) => p.id === providerId) ?? providers.find((p) => p.is_default) ?? providers[0],
    [providerId, providers],
  );
  const defaultModelName = typeof effectiveProvider?.config?.model === 'string' ? effectiveProvider.config.model : '';

  useEffect(() => {
    if (!effectiveProvider || effectiveProvider.kind === 'generic_mcp') {
      setModels([]);
      return;
    }
    const controller = new AbortController();
    setLoadingModels(true);
    void request<ModelDiscoveryResult>(`/api/providers/${encodeURIComponent(effectiveProvider.id)}/models`, { signal: controller.signal })
      .then((res) => { if (!controller.signal.aborted) setModels(res.models); })
      .catch(() => { if (!controller.signal.aborted) setModels([]); })
      .finally(() => { if (!controller.signal.aborted) setLoadingModels(false); });
    return () => controller.abort();
  }, [effectiveProvider]);

  async function refreshModels() {
    if (!effectiveProvider) return;
    setLoadingModels(true);
    try {
      const res = await request<ModelDiscoveryResult>(`/api/providers/${encodeURIComponent(effectiveProvider.id)}/models?refresh=true`);
      setModels(res.models);
    } catch {
      // Ignore refresh failure.
    } finally {
      setLoadingModels(false);
    }
  }

  const sections = useMemo(() => {
    const headings = outline.filter((item) => item.block_type === 'heading' || item.block_type === 'title');
    return headings.slice(0, 14).map((heading, idx) => {
      const next = headings[idx + 1];
      const endPage = next ? Math.max(heading.page_no, next.page_no) : pages;
      return {
        id: heading.id,
        label: heading.source_text.slice(0, 24),
        start: heading.page_no,
        end: Math.min(pages, endPage),
      };
    });
  }, [outline, pages]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || !providers.length) return;
    setBusy(true);
    setError('');
    try {
      const startNum = Math.max(1, Math.min(pages, Number(first) || 1));
      const endNum = Math.max(startNum, Math.min(pages, Number(last) || pages));
      const trimmedModel = localModel.trim();
      onModelChange?.(trimmedModel);
      const common = {
        provider_id: providerId || null,
        model: trimmedModel || null,
        style_preset: style,
      };
      const payload = block
        ? { ...common, instruction }
        : { ...common, page_start: startNum, page_end: endNum, skip_references: references, pre_analyze: preAnalyze };
      const path = block ? `/api/blocks/${encodeURIComponent(block.id)}/retranslate` : `${docPath(docId)}/jobs`;
      onJob(await request<Job>(path, json('POST', payload)));
      onClose();
    } catch (failure) {
      setError(asError(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <WorkbenchDialog title={block ? '重译段落' : '翻译论文'} onClose={onClose}>
      <form className="wb-dialog-body" onSubmit={submit}>
        <label className="wb-field">
          <span>翻译服务</span>
          <select
            value={providerId}
            onChange={(event) => {
              onProviderChange(event.target.value);
              setLocalModel('');
              setCustomModelMode(false);
            }}
          >
            <option value="">默认服务</option>
            {providers.map((profile) => (
              <option key={profile.id} value={profile.id}>{profile.name}</option>
            ))}
          </select>
        </label>
        {effectiveProvider && effectiveProvider.kind !== 'generic_mcp' && (
          <div className="wb-field">
            <div className="wb-field-head">
              <span>指定模型（可选覆盖）</span>
              <button
                type="button"
                className="wb-page-mini-btn"
                disabled={loadingModels}
                onClick={() => void refreshModels()}
              >
                <RefreshCw size={11} className={loadingModels ? 'spin' : undefined} />
                {loadingModels ? '刷新中…' : '刷新列表'}
              </button>
            </div>
            <select
              aria-label="选择翻译模型"
              value={customModelMode ? '__custom__' : (models.some((m) => m.id === localModel) ? localModel : localModel ? '__custom__' : '')}
              onChange={(event) => {
                const value = event.target.value;
                if (value === '__custom__') {
                  setCustomModelMode(true);
                } else {
                  setCustomModelMode(false);
                  setLocalModel(value);
                }
              }}
            >
              <option value="">跟随服务默认{defaultModelName ? `（${defaultModelName}）` : ''}</option>
              {models.map((item) => (
                <option key={item.id} value={item.id}>{item.label}</option>
              ))}
              <option value="__custom__">手动输入其他模型名…</option>
            </select>
            {(customModelMode || (localModel && !models.some((m) => m.id === localModel))) && (
              <input
                aria-label="自定义模型名称"
                value={localModel}
                onChange={(event) => setLocalModel(event.target.value)}
                placeholder="例如 gpt-6-luna / gpt-6.2-sol / deepseek-chat"
              />
            )}
          </div>
        )}
        {!providers.length && <p className="wb-note">请先在「服务配置」中添加 API、Codex 或 AGY 服务。</p>}
        <label className="wb-field">
          <span>翻译风格</span>
          <select value={style} onChange={(event) => setStyle(event.target.value)}>
            <option value="academic_fluent">学术流畅（兼顾术语准确与中文表达）</option>
            <option value="literal">术语直译（贴近原文结构）</option>
            <option value="plain">清晰易读（通俗化长难句）</option>
          </select>
        </label>
        {block ? (
          <label className="wb-field">
            <span>补充说明（可选）</span>
            <textarea
              rows={3}
              maxLength={4000}
              value={instruction}
              placeholder="例如：保留 Transformer 英文原词，句式更紧凑"
              onChange={(event) => setInstruction(event.target.value)}
            />
          </label>
        ) : (
          <>
            <div className="wb-field-pair">
              <label className="wb-field">
                <span>起始页</span>
                <input type="number" required min={1} max={Number(last) || pages} value={first} onChange={(event) => { setFirst(event.target.value); setSectionId(''); }} />
              </label>
              <label className="wb-field">
                <span>结束页</span>
                <input type="number" required min={Number(first) || 1} max={pages} value={last} onChange={(event) => { setLast(event.target.value); setSectionId(''); }} />
              </label>
            </div>
            <div className="wb-quick-range">
              <button type="button" className="wb-secondary" onClick={() => { setFirst('1'); setLast(String(Math.min(3, pages))); setSectionId(''); }}>
                试译前 {Math.min(3, pages)} 页
              </button>
              <button type="button" className="wb-secondary" onClick={() => { setFirst(String(currentPage)); setLast(String(currentPage)); setSectionId(''); }}>
                仅第 {currentPage} 页
              </button>
              <button type="button" className="wb-secondary" onClick={() => { setFirst('1'); setLast(String(pages)); setSectionId(''); }}>
                全篇 1–{pages} 页
              </button>
            </div>
            {sections.length > 1 && (
              <label className="wb-field">
                <span>按章节快捷选页</span>
                <select
                  value={sectionId}
                  onChange={(event) => {
                    const id = event.target.value;
                    setSectionId(id);
                    const sec = sections.find((s) => s.id === id);
                    if (sec) { setFirst(String(sec.start)); setLast(String(sec.end)); }
                  }}
                >
                  <option value="" disabled>选择章节自动填充页码…</option>
                  {sections.map((sec) => (
                    <option key={sec.id} value={sec.id}>
                      {sec.label}（p.{sec.start}–{sec.end}）
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label className="wb-check">
              <input type="checkbox" checked={references} onChange={(event) => setReferences(event.target.checked)} />
              跳过参考文献（References）节省额度
            </label>
            <label className="wb-check">
              <input type="checkbox" checked={preAnalyze} onChange={(event) => setPreAnalyze(event.target.checked)} />
              先提取全文脉络摘要与术语表
            </label>
          </>
        )}
        {error && <p role="alert" className="wb-error">{error}</p>}
        <div className="wb-form-footer">
          <button type="button" className="wb-secondary" onClick={onClose}>取消</button>
          <button type="submit" className="wb-primary" aria-label="Start translation" disabled={busy || !providers.length}>
            <Languages size={16} />{busy ? '提交中…' : '开始翻译'}
          </button>
        </div>
      </form>
    </WorkbenchDialog>
  );
}
