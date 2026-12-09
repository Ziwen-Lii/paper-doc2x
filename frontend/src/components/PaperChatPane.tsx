import { ArrowUp, BookOpen, X } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import ReactMarkdown from 'react-markdown';
import rehypeKatex from 'rehype-katex';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import type { PluggableList } from 'unified';
import { asError, json, type ProviderProfile } from '../api/client';
import { prepareMarkdown } from './BilingualPane';

type Citation = { page: number; block_id: string };
type ChatEntry = { id: number; role: 'user' | 'assistant'; content: string; citations?: Citation[] };
type ReplyEvent = { text?: string; citations?: Citation[]; message?: string };

const CHAT_REMARK: PluggableList = [remarkGfm, remarkMath];
const CHAT_REHYPE: PluggableList = [[rehypeKatex, { strict: false, throwOnError: false }]];

const QUICK_PROMPTS = [
  '总结本文的核心贡献、研究问题与主要创新点。',
  '梳理文中关键数学符号与核心公式含义。',
  '概括本文实验设置、对比基线与主要结论。',
  '本文作者指出了哪些局限性或未来工作？',
];

function processFrames(frames: string[], receive: (event: string, payload: ReplyEvent) => void): boolean {
  let finished = false;
  for (const frame of frames) {
    if (!frame.trim()) continue;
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
  return finished;
}

async function readEvents(response: Response, receive: (event: string, payload: ReplyEvent) => void) {
  if (!response.ok) {
    let message = `请求失败 (${response.status})`;
    try {
      const body = await response.json();
      if (typeof body.detail === 'string') message = body.detail;
    } catch {
      // Keep HTTP status when no JSON detail exists.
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
      finished = processFrames(frames, receive) || finished;
    }
    buffer += decoder.decode();
    if (buffer.trim()) {
      finished = processFrames(buffer.split(/\r?\n\r?\n/), receive) || finished;
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
  if (!finished) throw new Error('回答数据流已中断。');
}

function Answer({ entry, onJump }: { entry: ChatEntry; onJump: (page: number, blockId?: string) => void }) {
  const pages = useMemo(
    () => new Map(entry.citations?.map((citation) => [citation.page, citation.block_id])),
    [entry.citations],
  );

  // Rewrite valid [p.X] citations to internal markdown links so Markdown & KaTeX stay intact.
  const markdown = useMemo(() => {
    const base = prepareMarkdown(entry.content);
    if (!pages.size) return base;
    return base.replace(/\[p\.(\d{1,4})\]/g, (whole, num: string) => {
      const n = Number(num);
      return pages.has(n) ? `[${whole}](#cite-p-${n})` : whole;
    });
  }, [entry.content, pages]);

  const components = useMemo(() => ({
    img: () => null,
    table: ({ children }: { children?: React.ReactNode }) => (
      <div className="wb-table-scroll"><table>{children}</table></div>
    ),
    a: ({ href, children }: { href?: string; children?: React.ReactNode }) => {
      const match = href?.match(/^#cite-p-(\d+)$/);
      if (match) {
        const number = Number(match[1]);
        return (
          <button
            type="button"
            className="wb-chat-citation"
            data-testid="chat-citation"
            data-page={number}
            onClick={() => onJump(number, pages.get(number))}
          >
            {children}
          </button>
        );
      }
      return <a href={href} target="_blank" rel="noreferrer">{children}</a>;
    },
  }), [onJump, pages]);

  return (
    <div className="wb-chat-answer">
      <ReactMarkdown remarkPlugins={CHAT_REMARK} rehypePlugins={CHAT_REHYPE} components={components}>
        {markdown}
      </ReactMarkdown>
    </div>
  );
}

export default function PaperChatPane({ active, docId, providerId, modelOverride = '', providers, onClose, onJump }: {
  active: boolean; docId: string; providerId: string; modelOverride?: string; providers: ProviderProfile[];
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
  const stickToBottom = useRef(true);

  useEffect(() => {
    if (active) input.current?.focus();
  }, [active]);

  useEffect(() => () => { inflight.current?.abort(); }, []);

  useEffect(() => {
    const el = history.current;
    if (el && stickToBottom.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages]);

  function onHistoryScroll() {
    const el = history.current;
    if (!el) return;
    stickToBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  }

  async function submitQuestion(submitted: string) {
    if (!submitted || busy || !providers.length) return;
    const prior = messages
      .filter((entry) => entry.content.trim())
      .slice(-6)
      .map(({ role, content }) => ({ role, content: content.slice(0, 6000) }));
    const own = ++sequence.current;
    const reply = ++sequence.current;
    const controller = new AbortController();
    inflight.current = controller;
    stickToBottom.current = true;
    setBusy(true);
    setError('');
    setQuestion('');
    setMessages((current) => [
      ...current,
      { id: own, role: 'user', content: submitted },
      { id: reply, role: 'assistant', content: '' },
    ]);
    let receivedAny = false;
    try {
      const response = await fetch('/api/tools/chat', {
        ...json('POST', {
          doc_id: docId,
          question: submitted,
          provider_id: providerId || null,
          model: modelOverride || null,
          messages: prior,
        }),
        signal: controller.signal,
      });
      await readEvents(response, (kind, payload) => {
        if (kind === 'chunk' && payload.text) receivedAny = true;
        setMessages((current) => current.map((entry) => entry.id === reply ? {
          ...entry,
          content: kind === 'chunk' ? entry.content + (payload.text ?? '') : entry.content,
          citations: kind === 'done' ? payload.citations : entry.citations,
        } : entry));
      });
    } catch (failure) {
      if (!controller.signal.aborted) {
        setError(asError(failure));
        if (!receivedAny) setQuestion(submitted);
      }
      setMessages((current) => current.filter((entry) => {
        if (entry.id === reply) return Boolean(entry.content.trim());
        if (entry.id === own && !receivedAny) return false;
        return true;
      }));
    } finally {
      if (inflight.current === controller) inflight.current = undefined;
      setBusy(false);
    }
  }

  function send(event: FormEvent) {
    event.preventDefault();
    void submitQuestion(question.trim());
  }

  return (
    <aside className="wb-tool-dock" data-testid="chat-panel" hidden={!active} aria-label="Paper companion">
      <header className="wb-tool-head">
        <h2><BookOpen size={16} />论文伴读</h2>
        <button type="button" className="wb-icon" aria-label="Close paper chat" onClick={onClose}><X size={16} /></button>
      </header>
      <div
        ref={history}
        className="wb-chat-history"
        role="log"
        aria-label="Paper conversation"
        aria-live="polite"
        onScroll={onHistoryScroll}
      >
        {messages.length ? messages.map((entry) => (
          <article className={`wb-chat-entry wb-chat-${entry.role}`} key={entry.id}>
            <span className="wb-chat-speaker">{entry.role === 'user' ? '你' : '论文伴读'}</span>
            {entry.role === 'assistant' && entry.content ? (
              <Answer entry={entry} onJump={onJump} />
            ) : (
              <div className="wb-chat-answer">{entry.content || '正在查阅相关段落…'}</div>
            )}
          </article>
        )) : (
          <div className="wb-chat-prompts">
            <p>基于已解析全文检索回答，点击 [p.X] 可直接跳回 PDF 对应页码与段落：</p>
            {QUICK_PROMPTS.map((prompt) => (
              <button
                key={prompt}
                type="button"
                className="wb-chat-chip"
                disabled={busy || !providers.length}
                onClick={() => void submitQuestion(prompt)}
              >
                {prompt}
              </button>
            ))}
          </div>
        )}
      </div>
      <form className="wb-chat-form" onSubmit={send}>
        {!providers.length && <p className="wb-note">请先在「服务配置」中添加服务。</p>}
        {error && <p className="wb-error" role="alert">{error}</p>}
        <label className="wb-sr-only" htmlFor="wb-chat-question">向论文提问</label>
        <textarea
          id="wb-chat-question"
          ref={input}
          data-testid="chat-question"
          value={question}
          rows={3}
          maxLength={3500}
          onChange={(event) => setQuestion(event.target.value)}
          onKeyDown={(event) => {
            if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
              event.preventDefault();
              void submitQuestion(question.trim());
            }
          }}
          placeholder="向论文提问（Cmd/Ctrl + Enter 发送）"
        />
        <button type="submit" className="wb-primary" aria-label="Send question" data-testid="chat-send" disabled={busy || !question.trim() || !providers.length}>
          <ArrowUp size={15} />{busy ? '回答中…' : '发送'}
        </button>
      </form>
    </aside>
  );
}
