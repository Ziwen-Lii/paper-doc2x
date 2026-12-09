import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Download } from 'lucide-react';
import { asError, docPath, download, json } from '../api/client';
import WorkbenchDialog from './WorkbenchDialog';

const FORMATS = [
  ['pdf_xelatex', '双语对照 PDF · 段落上下排列', 'XeLaTeX 排版 A4 阅读版，英文原文后紧跟中文译文'],
  ['pdf_layout', '保留原排版 PDF', '保留原论文多栏版面、矢量插图与公式，直接替换文本'],
  ['pdf_interleaved', '逐页交替 PDF', '一页原文、一页同排版译文交替排列，适合平板对比'],
  ['pdf_sidebyside', '左右对照 PDF', '横向双拼页面，左原文右译文同屏预览'],
  ['docx', 'Word · DOCX', '生成可编辑 Word 文档，公式自动转为原生 OMML'],
  ['xlsx', 'Excel · XLSX 表格', '提取全文所有表格，每张表对应独立工作表（支持双语或纯译文）'],
  ['markdown_zip', 'Markdown 与图片 ZIP', '导出整洁 Markdown（含 $...$ 公式与 images/ 资源）'],
  ['latex_zip', 'LaTeX 与图片 ZIP', '导出可直接用 XeLaTeX / Overleaf 编译的源码包'],
] as const;

type Format = (typeof FORMATS)[number][0];
const OPTIONAL_BILINGUAL = new Set<Format>(['docx', 'xlsx', 'markdown_zip', 'latex_zip']);

export default function ExportModal({ docId, onClose }: { docId: string; onClose: () => void }) {
  const [format, setFormat] = useState<Format>('pdf_xelatex');
  const [bilingual, setBilingual] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(() => () => { controllerRef.current?.abort(); }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const controller = new AbortController();
    controllerRef.current = controller;
    setBusy(true);
    setError('');
    try {
      await download(await fetch(`${docPath(docId)}/export`, {
        ...json('POST', {
          format,
          bilingual: OPTIONAL_BILINGUAL.has(format) ? bilingual : true,
        }),
        signal: controller.signal,
      }));
      if (!controller.signal.aborted) onClose();
    } catch (failure) {
      if (!controller.signal.aborted) setError(asError(failure));
    } finally {
      if (controllerRef.current === controller) controllerRef.current = null;
      setBusy(false);
    }
  }

  const activeInfo = FORMATS.find(([value]) => value === format) ?? FORMATS[0];

  return (
    <WorkbenchDialog title="导出论文" onClose={onClose}>
      <form className="wb-dialog-body" onSubmit={submit}>
        <label className="wb-field">
          <span>导出格式</span>
          <select value={format} data-testid="export-format" aria-label="Export format" disabled={busy} onChange={(event) => setFormat(event.target.value as Format)}>
            {FORMATS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <div className="wb-export-grid" role="group" aria-label="快捷选择格式">
          {FORMATS.map(([value, label, desc]) => (
            <button
              key={value}
              type="button"
              className="wb-export-option"
              aria-pressed={format === value}
              disabled={busy}
              onClick={() => setFormat(value)}
            >
              <div>
                <strong>{label}</strong>
                <small>{desc}</small>
              </div>
              <span className="wb-export-badge">{value.includes('pdf') ? 'PDF' : value.split('_')[0].toUpperCase()}</span>
            </button>
          ))}
        </div>
        {OPTIONAL_BILINGUAL.has(format) && (
          <label className="wb-check">
            <input type="checkbox" checked={bilingual} onChange={(event) => setBilingual(event.target.checked)} />
            同时保留英文原文与中文译文
          </label>
        )}
        <p className="wb-note">{activeInfo[2]}（未翻译段落自动保留原文）。</p>
        {error && <p role="alert" className="wb-error">{error}</p>}
        <div className="wb-form-footer">
          <button type="button" className="wb-secondary" onClick={onClose}>取消</button>
          <button type="submit" className="wb-primary" data-testid="export-download" aria-label="Download export" disabled={busy}>
            <Download size={15} />{busy ? '正在生成…' : '下载文件'}
          </button>
        </div>
      </form>
    </WorkbenchDialog>
  );
}
