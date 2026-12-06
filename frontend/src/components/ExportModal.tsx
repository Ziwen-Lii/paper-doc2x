import { useState, type FormEvent } from 'react';
import { Download } from 'lucide-react';
import { asError, docPath, download, json } from '../api/client';
import WorkbenchDialog from './WorkbenchDialog';

const FORMATS = [
  ['pdf_xelatex', '双语对照 PDF · 段落上下排列'],
  ['pdf_layout', '保留原排版 PDF'],
  ['pdf_interleaved', '逐页交替 PDF'],
  ['pdf_sidebyside', '左右对照 PDF'],
  ['docx', 'Word · DOCX'],
  ['xlsx', 'Excel · XLSX 表格'],
  ['markdown_zip', 'Markdown 与图片 ZIP'],
  ['latex_zip', 'LaTeX 与图片 ZIP'],
] as const;
type Format = (typeof FORMATS)[number][0];
const OPTIONAL_BILINGUAL = new Set<Format>(['docx', 'markdown_zip', 'latex_zip']);

export default function ExportModal({ docId, onClose }: { docId: string; onClose: () => void }) {
  const [format, setFormat] = useState<Format>('pdf_xelatex');
  const [bilingual, setBilingual] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await download(await fetch(`${docPath(docId)}/export`, json('POST', {
        format, bilingual: OPTIONAL_BILINGUAL.has(format) ? bilingual : true,
      })));
      onClose();
    } catch (failure) {
      setError(asError(failure));
    } finally {
      setBusy(false);
    }
  }

  return <WorkbenchDialog title="导出论文" onClose={onClose}>
    <form className="wb-dialog-body" onSubmit={submit}>
      <label className="wb-field"><span>导出格式</span>
        <select value={format} data-testid="export-format" aria-label="Export format" disabled={busy} onChange={(event) => setFormat(event.target.value as Format)}>
          {FORMATS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      {OPTIONAL_BILINGUAL.has(format) && <label className="wb-check"><input type="checkbox" checked={bilingual} onChange={(event) => setBilingual(event.target.checked)} />包含原文和译文</label>}
      <p className="wb-note">{format === 'pdf_xelatex' ? 'A4 单栏，译文置于原文下方。' : '未翻译的段落会按原文导出。'}</p>
      {error && <p role="alert" className="wb-error">{error}</p>}
      <div className="wb-form-footer"><button type="button" className="wb-secondary" onClick={onClose}>取消</button>
        <button type="submit" className="wb-primary" data-testid="export-download" aria-label="Download export" disabled={busy}>
          <Download size={16} />{busy ? '生成中…' : '下载'}
        </button></div>
    </form>
  </WorkbenchDialog>;
}
