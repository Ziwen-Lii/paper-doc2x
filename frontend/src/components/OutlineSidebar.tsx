import { useEffect, useRef, useState } from 'react';
import { Image, List, Search, Table2 } from 'lucide-react';
import type { OutlineItem } from '../api/client';

type OutlineFilter = 'sections' | 'figures' | 'tables' | 'search';
const FILTERS = [
  { key: 'sections', label: '目录', Icon: List },
  { key: 'figures', label: '插图', Icon: Image },
  { key: 'tables', label: '表格', Icon: Table2 },
  { key: 'search', label: '搜索', Icon: Search },
] as const;
const kinds: Partial<Record<OutlineFilter, Set<string>>> = {
  sections: new Set(['title', 'heading', 'reference']),
  figures: new Set(['figure']),
  tables: new Set(['table']),
};

interface Props {
  entries: OutlineItem[];
  results: OutlineItem[];
  query: string;
  onQuery: (value: string) => void;
  status: string;
  onStatus: (value: string) => void;
  focusSearchNonce?: number;
  selectedId: string | null;
  activePage: number;
  onSelect: (item: OutlineItem) => void;
}

export default function OutlineSidebar({
  entries, results, query, onQuery, status, onStatus, focusSearchNonce = 0, selectedId, activePage, onSelect,
}: Props) {
  const [filter, setFilter] = useState<OutlineFilter>('sections');
  const searchRef = useRef<HTMLInputElement>(null);
  const lastFocusNonce = useRef(focusSearchNonce);

  useEffect(() => {
    if (focusSearchNonce !== lastFocusNonce.current) {
      lastFocusNonce.current = focusSearchNonce;
      setFilter('search');
      requestAnimationFrame(() => searchRef.current?.focus());
    }
  }, [focusSearchNonce]);

  const useServerSearch = filter === 'search' && (Boolean(query.trim()) || status !== 'all');
  const shown = filter === 'search'
    ? (useServerSearch ? results : entries)
    : entries.filter((entry) => kinds[filter]?.has(entry.block_type));

  return (
    <aside className="wb-outline" aria-label="Paper outline">
      <div className="wb-outline-controls">
        <div className="wb-outline-tabs" role="group" aria-label="Outline categories">
          {FILTERS.map(({ key, label, Icon }) => (
            <button
              type="button"
              key={key}
              aria-pressed={filter === key}
              aria-label={label}
              title={label}
              onClick={() => setFilter(key)}
            >
              <Icon size={16} />
            </button>
          ))}
        </div>
        {filter === 'search' && (
          <div className="wb-outline-search">
            <input
              ref={searchRef}
              type="search"
              aria-label="Search paper text"
              value={query}
              onChange={(event) => onQuery(event.target.value)}
              placeholder="搜索中英文"
            />
            <select aria-label="Translation status" value={status} onChange={(event) => onStatus(event.target.value)}>
              <option value="all">所有状态</option>
              <option value="translated">已翻译</option>
              <option value="pending">待翻译</option>
              <option value="edited">已编辑</option>
              <option value="failed">失败</option>
              <option value="skipped">已跳过</option>
            </select>
          </div>
        )}
      </div>
      <nav className="wb-outline-list" aria-label="Paper locations">
        {shown.length ? shown.map((entry) => {
          const label = entry.source_text || (entry.block_type === 'figure' ? `插图 (p.${entry.page_no})` : entry.block_type === 'table' ? `表格 (p.${entry.page_no})` : '段落');
          const level = filter === 'sections' ? Math.min(3, (entry.section_path.match(/ \/ /g) ?? []).length) : 0;
          return (
            <button
              key={entry.id}
              type="button"
              data-testid="outline-select"
              data-page={entry.page_no}
              aria-current={entry.id === selectedId ? 'location' : undefined}
              className={entry.page_no === activePage ? 'wb-outline-current' : undefined}
              onClick={() => onSelect(entry)}
              style={{ paddingInlineStart: 10 + 9 * level }}
              title={label}
            >
              <span>{label}</span><small>{entry.page_no}</small>
            </button>
          );
        }) : <p className="wb-blank">{filter === 'search' ? '没有匹配的段落。' : '未检测到此类条目。'}</p>}
      </nav>
    </aside>
  );
}
