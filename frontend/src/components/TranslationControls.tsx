import { useState, type FormEvent } from 'react';
import { Languages, Pause, Play, RotateCw, X } from 'lucide-react';
import { asError, docPath, json, request, type Block, type Job, type ProviderProfile } from '../api/client';
import WorkbenchDialog from './WorkbenchDialog';

export function JobProgressBar({ job, onUpdate }: { job: Job; onUpdate: (job: Job) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const statuses = { queued: '已排队', running: '翻译中', paused: '已暂停', completed: '翻译完成', failed: '翻译失败', cancelled: '已取消' };
  const active = job.status === 'queued' || job.status === 'running';
  const paused = job.status === 'paused';
  async function control(action: 'pause' | 'resume' | 'cancel' | 'retry-failed') {
    setBusy(true); setError('');
    try {
      onUpdate(await request<Job>(`/api/jobs/${encodeURIComponent(job.id)}/${action}`, { method: 'POST' }));
    } catch (failure) {
      setError(asError(failure));
    } finally {
      setBusy(false);
    }
  }
  const max = Math.max(1, job.total_blocks);
  return <div className="wb-job" aria-label="Translation progress">
    <span className={`wb-job-state wb-job-${job.status}`}>{statuses[job.status]}</span>
    <progress max={max} value={Math.min(max, job.completed_blocks + job.failed_blocks)} aria-label="Translation progress" />
    <span className="wb-job-count">{job.completed_blocks}/{job.total_blocks}{job.failed_blocks ? ` · ${job.failed_blocks} 个失败` : ''}</span>
    <div className="wb-job-actions">
      {active && <button type="button" className="wb-icon" aria-label="Pause translation" title="暂停" disabled={busy} onClick={() => void control('pause')}><Pause size={14} /></button>}
      {paused && <button type="button" className="wb-icon" aria-label="Resume translation" title="继续" disabled={busy} onClick={() => void control('resume')}><Play size={14} /></button>}
      {(active || paused) && <button type="button" className="wb-icon" aria-label="Cancel translation" title="取消任务" disabled={busy} onClick={() => void control('cancel')}><X size={16} /></button>}
      {!active && !paused && job.failed_blocks > 0 && <button type="button" className="wb-icon" aria-label="Retry failed blocks" title="重译失败段落" disabled={busy} onClick={() => void control('retry-failed')}><RotateCw size={14} /></button>}
    </div>
    {(error || job.error_msg) && <span className="wb-error" role="status">{error || job.error_msg}</span>}
  </div>;
}

interface DialogProps {
  docId: string;
  pages: number;
  providers: ProviderProfile[];
  providerId: string;
  onProviderChange: (id: string) => void;
  onJob: (job: Job) => void;
  onClose: () => void;
  block?: Block;
}

export function TranslationModal({ docId, pages, providers, providerId, onProviderChange, onJob, onClose, block }: DialogProps) {
  const [first, setFirst] = useState(1);
  const [last, setLast] = useState(pages);
  const [style, setStyle] = useState('academic_fluent');
  const [references, setReferences] = useState(true);
  const [preAnalyze, setPreAnalyze] = useState(true);
  const [instruction, setInstruction] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy || !providers.length) return;
    setBusy(true);
    setError('');
    try {
      const common = { provider_id: providerId || null, style_preset: style };
      const payload = block ? { ...common, instruction } : {
        ...common, page_start: first, page_end: last, skip_references: references, pre_analyze: preAnalyze,
      };
      const path = block ? `/api/blocks/${encodeURIComponent(block.id)}/retranslate` : `${docPath(docId)}/jobs`;
      onJob(await request<Job>(path, json('POST', payload)));
      onClose();
    } catch (failure) {
      setError(asError(failure));
    } finally {
      setBusy(false);
    }
  }

  return <WorkbenchDialog title={block ? '重译段落' : '翻译论文'} onClose={onClose}>
    <form className="wb-dialog-body" onSubmit={submit}>
      <label className="wb-field"><span>翻译服务</span><select value={providerId} onChange={(event) => onProviderChange(event.target.value)}>
        <option value="">默认服务</option>{providers.map((profile) => <option key={profile.id} value={profile.id}>{profile.name}</option>)}
      </select></label>
      {!providers.length && <p className="wb-note">请先在设置中添加翻译服务。</p>}
      <label className="wb-field"><span>翻译风格</span><select value={style} onChange={(event) => setStyle(event.target.value)}>
        <option value="academic_fluent">学术流畅</option><option value="literal">术语直译</option><option value="plain">清晰易读</option>
      </select></label>
      {block ? <label className="wb-field"><span>补充说明（可选）</span><textarea rows={3} maxLength={4000} value={instruction} onChange={(event) => setInstruction(event.target.value)} /></label> : <>
        <div className="wb-field-pair">
          <label className="wb-field"><span>起始页</span><input type="number" required min={1} max={last} value={first || ''} onChange={(event) => setFirst(Number(event.target.value))} /></label>
          <label className="wb-field"><span>结束页</span><input type="number" required min={first || 1} max={pages} value={last || ''} onChange={(event) => setLast(Number(event.target.value))} /></label>
        </div>
        <div className="wb-quick-range">
          <button type="button" className="wb-secondary" onClick={() => { setFirst(1); setLast(Math.min(3, pages)); }}>试译前 {Math.min(3, pages)} 页</button>
          <button type="button" className="wb-secondary" onClick={() => { setFirst(1); setLast(pages); }}>整篇论文</button>
        </div>
        <label className="wb-check"><input type="checkbox" checked={references} onChange={(event) => setReferences(event.target.checked)} />跳过参考文献</label>
        <label className="wb-check"><input type="checkbox" checked={preAnalyze} onChange={(event) => setPreAnalyze(event.target.checked)} />先提取论文概述与术语</label>
      </>}
      {error && <p role="alert" className="wb-error">{error}</p>}
      <div className="wb-form-footer">
        <button type="button" className="wb-secondary" onClick={onClose}>取消</button>
        <button type="submit" className="wb-primary" aria-label="Start translation" disabled={busy || !providers.length}><Languages size={17} />{busy ? '提交中…' : '开始翻译'}</button>
      </div>
    </form>
  </WorkbenchDialog>;
}
