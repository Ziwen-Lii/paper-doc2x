import { ArrowUp, BookOpen, X } from 'lucide-react';
import { Fragment, useEffect, useRef, useState, type FormEvent } from 'react';
import { asError, json, type ProviderProfile } from '../api/client';

type Citation = { page: number; block_id: string };
type ChatEntry = { id: number; role: 'user' | 'assistant'; content: string; citations?: Citation[] };
type ReplyEvent = { text?: string; citations?: Citation[]; message?: string };

async function readEvents(response: Response, receive: (event: string, payload: ReplyEvent) => void) {
  if (!response.ok) {
    let message = `请求失败 (${response.status})`;
    try {
      const body = await response.json();
      if (typeof body.detail === 'string') message = body.detail;
    } catch {
      // Keep the HTTP status when there is no JSON detail.
    }
    throw new Error(message);
  }
  const reader = response.body?.getReader();
  if (!reader) throw new Error('无法读取回答数据流。');
  const decoder = new TextDecoder();
  let buffer = '';
  let finished = false;
  try {
    while (true) {
      const next = await reader.read();
      if (next.done) break;
      buffer += decoder.decode(next.value, { stream: true });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() ?? '';
      for (const frame of frames) {
        const rows = frame.split(/\r?\n/);
        const event = rows.find((row) => row.startsWith('event:'))?.slice(6).trim();
        const body = rows.filter((row) => row.startsWith('data:')).map((row) => row.slice(5).trimStart()).join('\n');
        if (event && body) {
          const payload = JSON.parse(body) as ReplyEvent;
          if (event === 'error') throw new Error(payload.message || '回答失败。');
          if (event === 'done') finished = true;
          receive(event, payload);
        }
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
  if (!finished) throw new Error('回答数据流已中断。');
}

function Answer({ entry, onJump }: { entry: ChatEntry; onJump: (page: number, blockId?: string) => void }) {
  const pages = new Map(entry.citations?.map((citation) => [citation.page, citation.block_id]));
  return <div className="wb-chat-answer">
    {entry.content.split(/(\[p\.\d{1,3}\])/g).map((piece, index) => {
      const marker = piece.match(/^\[p\.(\d+)\]$/);
      const number = marker ? Number(marker[1]) : 0;
      return number && pages.has(number)
        ? <button type="button" className="wb-chat-citation" data-testid="chat-citation" data-page={number}
            key={index} onClick={() => onJump(number, pages.get(number))}>{piece}</button>
        : <Fragment key={index}>{piece}</Fragment>;
    })}
  </div>;
}

export default function PaperChatPane({ active, docId, providerId, providers, onClose, onJump }: {
  active: boolean; docId: string; providerId: string; providers: ProviderProfile[];
  onClose: () => void; onJump: (page: number, blockId?: string) => void;
}) {
  const [question, setQuestion] = useState('');
  const [messages, setMessages] = useState<ChatEntry[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const sequence = useRef(0);
  const inflight = useRef<AbortController | undefined>(undefined);
  const history = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (active) input.current?.focus();
    return () => inflight.current?.abort();
  }, [active]);
  useEffect(() => {
    if (history.current) history.current.scrollTop = history.current.scrollHeight;
  }, [messages]);

  async function send(event: FormEvent) {
    event.preventDefault();
    const submitted = question.trim();
    if (!submitted || busy || !providers.length) return;
    const prior = messages.filter((entry) => entry.content.trim()).slice(-6).map(({ role, content }) => ({ role, content: content.slice(0, 6000) }));
    const own = ++sequence.current;
    const reply = ++sequence.current;
    const controller = new AbortController();
    inflight.current = controller;
    setBusy(true);
    setError('');
    setQuestion('');
    setMessages((current) => [...current, { id: own, role: 'user', content: submitted }, { id: reply, role: 'assistant', content: '' }]);
    try {
      const response = await fetch('/api/tools/chat', {
        ...json('POST', { doc_id: docId, question: submitted, provider_id: providerId || null, messages: prior }),
        signal: controller.signal,
      });
      await readEvents(response, (kind, payload) => {
        setMessages((current) => current.map((entry) => entry.id === reply ? {
          ...entry,
          content: kind === 'chunk' ? entry.content + (payload.text ?? '') : entry.content,
          citations: kind === 'done' ? payload.citations : entry.citations,
        } : entry));
      });
    } catch (failure) {
      if (!controller.signal.aborted) setError(asError(failure));
      setMessages((current) => current.filter((entry) => entry.id !== reply || entry.content.trim()));
    } finally {
      if (inflight.current === controller) inflight.current = undefined;
      setBusy(false);
    }
  }

  return <aside className="wb-tool-dock" data-testid="chat-panel" hidden={!active} aria-label="Paper companion">
    <header className="wb-tool-head">
      <h2><BookOpen size={17} />论文伴读</h2>
      <button type="button" className="wb-icon" aria-label="Close paper chat" onClick={onClose}><X size={17} /></button>
    </header>
    <div ref={history} className="wb-chat-history" role="log" aria-label="Paper conversation" aria-live="polite">
      {messages.length ? messages.map((entry) => <article className={`wb-chat-entry wb-chat-${entry.role}`} key={entry.id}>
        <span className="wb-chat-speaker">{entry.role === 'user' ? '你' : '论文伴读'}</span>
        {entry.role === 'assistant' && entry.content ? <Answer entry={entry} onJump={onJump} /> :
          <div className="wb-chat-answer">{entry.content || '正在查阅论文…'}</div>}
      </article>) : <p className="wb-blank">输入问题，按引用页码回看原文。</p>}
    </div>
    <form className="wb-chat-form" onSubmit={send}>
      {!providers.length && <p className="wb-note">请先在设置中添加翻译服务。</p>}
      {error && <p className="wb-error" role="alert">{error}</p>}
      <label className="wb-sr-only" htmlFor="wb-chat-question">向论文提问</label>
      <textarea id="wb-chat-question" ref={input} data-testid="chat-question" value={question} rows={3} maxLength={3500}
        onChange={(event) => setQuestion(event.target.value)} placeholder="向论文提问" />
      <button type="submit" className="wb-primary" aria-label="Send question" data-testid="chat-send" disabled={busy || !question.trim() || !providers.length}>
        <ArrowUp size={16} />{busy ? '回答中…' : '发送'}
      </button>
    </form>
  </aside>;
}
