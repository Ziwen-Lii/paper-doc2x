export interface DocRecord {
  id: string;
  title: string;
  filename: string;
  page_count: number;
  parsed_pages?: number;
  translatable_blocks?: number;
  translated_blocks?: number;
  failed_blocks?: number;
  source_lang: string;
  target_lang: string;
  parse_mode: string;
  status: 'uploaded' | 'parsing' | 'parsed' | 'parse_failed';
  meta: {
    authors?: string;
    parse_error?: string;
    paper_brief?: string;
    vision_warnings?: { page_no: number; error: string }[];
    toc?: { level: number; title: string; page_no: number }[];
  };
  created_at: string;
  updated_at: string;
}

export interface Block {
  id: string;
  doc_id: string;
  page_no: number;
  order_idx: number;
  col_idx: number;
  bbox: [number, number, number, number];
  block_type: string;
  section_path: string;
  source_text: string;
  source_md: string;
  translated_md: string;
  placeholders: Record<string, string>;
  status: string;
  asset_path: string | null;
  table?: (string | null)[][] | null;
  caption_of?: string | null;
  error_msg?: string | null;
}

export interface PageData {
  page_no: number;
  width: number;
  height: number;
  rotation: number;
  blocks: Block[];
}

export interface OutlineItem {
  id: string;
  page_no: number;
  section_path: string;
  block_type: string;
  source_text: string;
  translated_md?: string;
  status: string;
}

export interface ProviderProfile {
  id: string;
  name: string;
  kind: string;
  config: Record<string, unknown>;
  concurrency_limit: number;
  is_default: boolean;
  created_at?: string;
}

export interface ModelOption {
  id: string;
  label: string;
  vision: boolean;
  source: 'live' | 'preset' | 'current';
}

export interface ModelDiscoveryResult {
  models: ModelOption[];
  live: boolean;
  message: string;
}

export interface Job {
  id: string;
  doc_id: string;
  provider_id: string;
  status: 'queued' | 'running' | 'paused' | 'completed' | 'failed' | 'cancelled';
  total_blocks: number;
  completed_blocks: number;
  failed_blocks: number;
  current_page: number;
  page_start: number;
  page_end: number;
  style_preset: string;
  skip_references: number | boolean;
  error_msg?: string | null;
  created_at?: string;
}

export interface GlossaryTerm {
  id: string;
  doc_id: string | null;
  source_term: string;
  target_term: string;
  category: string;
  locked: boolean;
}

export const docPath = (id: string) => `/api/docs/${encodeURIComponent(id)}`;

export function asError(error: unknown) {
  return error instanceof Error ? error.message : String(error);
}

async function responseError(response: Response) {
  const fallback = `请求失败 (${response.status})`;
  try {
    const payload = await response.json();
    if (typeof payload.detail === 'string') return new Error(payload.detail);
    if (Array.isArray(payload.detail)) return new Error(payload.detail.map((item: { msg?: string }) => item?.msg ?? fallback).join(' · '));
  } catch {
    return new Error(fallback);
  }
  return new Error(fallback);
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) throw await responseError(response);
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function json(method: string, body: unknown): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

export async function download(response: Response) {
  if (!response.ok) throw await responseError(response);
  const disposition = response.headers.get('Content-Disposition') ?? '';
  const encoded = disposition.match(/filename\*=utf-8''([^;]+)/i)?.[1];
  const ordinary = disposition.match(/filename="?([^";]+)"?/i)?.[1];
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement('a');
  link.href = url;
  let filename = ordinary ?? 'paper-doc2x';
  if (encoded) {
    try {
      filename = decodeURIComponent(encoded);
    } catch {
      filename = ordinary ?? 'paper-doc2x';
    }
  }
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30_000);
}
