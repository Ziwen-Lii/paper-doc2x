import { Cable, Check, FlaskConical, Pencil, Plus, Save, Trash2 } from 'lucide-react';
import { type FormEvent, useEffect, useState } from 'react';
import { asError, json, request, type ProviderProfile } from '../api/client';

const presets = [
  { id: 'agy_print', title: 'AGY · 命令行', kind: 'agy_print', config: { model: 'gemini-4-hydrogen-low' } },
  { id: 'agy_acp', title: 'AGY · ACP', kind: 'agy_acp', config: { model: 'gemini-4-hydrogen-low' } },
  { id: 'agy_mcp_bridge', title: 'AGY · MCP 桥接', kind: 'agy_mcp_bridge', config: { model: 'gemini-4-hydrogen-low' } },
  { id: 'codex_app_server', title: 'Codex · App Server', kind: 'codex_app_server', config: { model: 'gpt-6.2-sol' } },
  { id: 'codex_exec', title: 'Codex · Exec', kind: 'codex_exec', config: { model: 'gpt-6.2-sol' } },
  { id: 'codex_mcp', title: 'Codex · 旧版 MCP', kind: 'codex_mcp', config: {} },
  { id: 'claude_cli', title: 'Claude CLI', kind: 'claude_cli', config: {} },
  { id: 'openai', title: 'OpenAI 兼容 API', kind: 'openai_compat', config: { base_url: 'https://api.openai.com/v1' } },
  { id: 'deepseek', title: 'DeepSeek', kind: 'openai_compat', config: { base_url: 'https://api.deepseek.com', api_prefix: '', model: 'deepseek-flash' } },
  { id: 'ollama', title: 'Ollama', kind: 'openai_compat', config: { base_url: 'http://127.0.0.1:11434/v1' } },
  { id: 'anthropic', title: 'Anthropic API', kind: 'anthropic', config: {} },
  { id: 'gemini', title: 'Gemini API', kind: 'gemini', config: {} },
  { id: 'generic_mcp', title: '自定义 MCP', kind: 'generic_mcp', config: { transport: 'stdio', args: [], field_map: { prompt: '{{prompt}}' } } },
] satisfies { id: string; title: string; kind: string; config: Record<string, unknown> }[];

type McpTool = { name: string; description?: string; inputSchema?: Record<string, unknown> };
type Health = { ok: boolean; message: string; latency_ms: number; translation?: string; tools?: McpTool[] };
const apiKinds = new Set(['openai_compat', 'anthropic', 'gemini']);
const apiBase = '/api/providers';

function kindLabel(kind: string) {
  return presets.find((preset) => preset.kind === kind)?.title ?? kind;
}

function changedConfig(config: Record<string, unknown>): Record<string, unknown> {
  const result = { ...config };
  delete result.model;
  delete result.base_url;
  delete result.transport;
  delete result.binary;
  delete result.command;
  delete result.url;
  delete result.tool;
  return result;
}

export default function SettingsPage() {
  const [profiles, setProfiles] = useState<ProviderProfile[]>([]);
  const [editing, setEditing] = useState<ProviderProfile | null>(null);
  const [presetId, setPresetId] = useState('agy_print');
  const [name, setName] = useState(presets[0].title);
  const [config, setConfig] = useState<Record<string, unknown>>(presets[0].config);
  const [advanced, setAdvanced] = useState('{}');
  const [key, setKey] = useState('');
  const [concurrency, setConcurrency] = useState(1);
  const [primary, setPrimary] = useState(true);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [health, setHealth] = useState<Record<string, Health>>({});
  const preset = presets.find((item) => item.id === presetId) ?? presets[0];
  const isApi = apiKinds.has(preset.kind);
  const generic = preset.kind === 'generic_mcp';
  const formConfig = (field: string) => typeof config[field] === 'string' ? String(config[field]) : '';
  const changeField = (field: string, value: string) => setConfig((previous) => ({ ...previous, [field]: value }));

  useEffect(() => {
    const controller = new AbortController();
    request<ProviderProfile[]>(apiBase, { signal: controller.signal })
      .then(setProfiles)
      .catch((cause) => { if (!controller.signal.aborted) setError(asError(cause)); });
    return () => controller.abort();
  }, []);

  function choosePreset(id: string) {
    const selected = presets.find((item) => item.id === id) ?? presets[0];
    setPresetId(selected.id);
    setName(selected.title);
    setConfig(selected.config);
    setAdvanced(JSON.stringify(changedConfig(selected.config), null, 2));
    setConcurrency(selected.kind === 'openai_compat' ? 4 : apiKinds.has(selected.kind) ? 2 : 1);
    setKey('');
    setError('');
  }

  function edit(profile: ProviderProfile) {
    const selected = presets.find((item) => item.kind === profile.kind && item.title === profile.name)
      ?? presets.find((item) => item.kind === profile.kind) ?? presets[0];
    setEditing(profile);
    setPresetId(selected.id);
    setName(profile.name);
    setConfig(profile.config);
    setAdvanced(JSON.stringify(changedConfig(profile.config), null, 2));
    setKey('');
    setConcurrency(profile.concurrency_limit);
    setPrimary(profile.is_default);
    setError('');
  }

  function clearForm() {
    setEditing(null);
    setPrimary(!profiles.length);
    choosePreset('agy_print');
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy('save');
    setError('');
    try {
      const extra: unknown = JSON.parse(advanced);
      if (!extra || typeof extra !== 'object' || Array.isArray(extra)) throw new Error('高级配置需为 JSON 对象。');
      const form = {
        name: name.trim(), kind: preset.kind, config: { ...config, ...extra, ...(key.trim() ? { api_key: key.trim() } : {}) },
        concurrency_limit: concurrency, is_default: primary,
      };
      const profile = await request<ProviderProfile>(editing ? `${apiBase}/${editing.id}` : apiBase,
        json(editing ? 'PUT' : 'POST', form));
      setProfiles(await request<ProviderProfile[]>(apiBase));
      edit(profile);
    } catch (cause) {
      setError(asError(cause));
    } finally {
      setBusy('');
    }
  }

  async function test(profile: ProviderProfile, translate: boolean) {
    setBusy(profile.id);
    setError('');
    try {
      const result = await request<Health>(`${apiBase}/${profile.id}/test?translate=${translate}`, { method: 'POST' });
      setHealth((previous) => ({ ...previous, [profile.id]: result }));
    } catch (cause) {
      setError(asError(cause));
    } finally {
      setBusy('');
    }
  }

  async function remove(profile: ProviderProfile) {
    if (!window.confirm(`删除服务配置「${profile.name}」？`)) return;
    setBusy(profile.id);
    try {
      await request<void>(`${apiBase}/${profile.id}`, { method: 'DELETE' });
      setProfiles((items) => items.filter((item) => item.id !== profile.id));
      if (editing?.id === profile.id) clearForm();
    } catch (cause) {
      setError(asError(cause));
    } finally {
      setBusy('');
    }
  }

  function selectTool(profile: ProviderProfile, tool: McpTool) {
    edit(profile);
    setConfig((previous) => ({ ...previous, tool: tool.name }));
  }

  return (
    <section className="settings screen">
      <div className="screen-heading">
        <div><h1>翻译服务</h1><p>配置和试译本地代理、MCP 或模型 API</p></div>
        <button className="button" onClick={clearForm}><Plus size={17} />新建配置</button>
      </div>
      {error && <p className="notice error" role="alert">{error}</p>}
      <div className="settings-grid">
        <section className="provider-list" aria-label="已配置服务">
          {!profiles.length && <p className="empty-line">还没有配置翻译服务。</p>}
          {profiles.map((profile) => (
            <article className={`provider-item${profile.id === editing?.id ? ' selected' : ''}`} key={profile.id}>
              <div className="provider-title">
                <span className="paper-icon"><Cable size={18} /></span>
                <div><h2>{profile.name}</h2><p>{kindLabel(profile.kind)}{profile.is_default ? ' · 默认' : ''}</p></div>
                <button className="icon-button" onClick={() => edit(profile)} aria-label={`编辑 ${profile.name}`}><Pencil size={15} /></button>
                <button className="icon-button subtle" onClick={() => void remove(profile)} aria-label={`删除 ${profile.name}`} disabled={!!busy}><Trash2 size={15} /></button>
              </div>
              <div className="provider-actions">
                <button className="button small" onClick={() => void test(profile, false)} disabled={!!busy}><Cable size={14} />探测连接</button>
                <button className="button small" onClick={() => void test(profile, true)} disabled={!!busy}><FlaskConical size={14} />{busy === profile.id ? '正在测试…' : '测试翻译'}</button>
              </div>
              {health[profile.id] && (
                <div className={`notice ${health[profile.id].ok ? 'success' : 'error'}`} aria-live="polite">
                  {health[profile.id].ok && <Check size={15} />} <span>{health[profile.id].message} · {Math.round(health[profile.id].latency_ms)} ms</span>
                  {health[profile.id].translation && <p>{health[profile.id].translation}</p>}
                  {health[profile.id].tools?.map((tool) => (
                    <details className="tool-schema" key={tool.name}>
                      <summary>{tool.name}</summary>
                      {tool.description && <p>{tool.description}</p>}
                      <pre>{JSON.stringify(tool.inputSchema, null, 2)}</pre>
                      {profile.kind === 'generic_mcp' && <button className="button small" onClick={() => selectTool(profile, tool)}>使用此工具</button>}
                    </details>
                  ))}
                </div>
              )}
            </article>
          ))}
        </section>
        <form className="provider-form" onSubmit={(event) => void save(event)}>
          <h2>{editing ? '编辑配置' : '添加服务'}</h2>
          <label>服务类型<select value={presetId} onChange={(event) => choosePreset(event.target.value)}>
            {presets.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
          </select></label>
          <label>显示名称<input required maxLength={100} value={name} onChange={(event) => setName(event.target.value)} /></label>
          {!generic && <label>模型<input value={formConfig('model')} onChange={(event) => changeField('model', event.target.value)} placeholder="使用服务默认模型" /></label>}
          {isApi && <>
            <label>Base URL<input type="url" value={formConfig('base_url')} onChange={(event) => changeField('base_url', event.target.value)} placeholder="使用默认服务地址" /></label>
            <label>API 密钥<input type="password" autoComplete="off" value={key} onChange={(event) => setKey(event.target.value)} placeholder={editing ? '留空保留已保存密钥' : '本地模型可留空'} /></label>
          </>}
          {!isApi && !generic && <label>可执行文件<input value={formConfig('binary')} onChange={(event) => changeField('binary', event.target.value)} placeholder="自动查找本机路径" /></label>}
          {generic && <>
            <label>传输方式<select value={formConfig('transport') || 'stdio'} onChange={(event) => changeField('transport', event.target.value)}>
              <option value="stdio">stdio</option><option value="streamable_http">Streamable HTTP</option><option value="sse">SSE</option>
            </select></label>
            {(formConfig('transport') || 'stdio') === 'stdio'
              ? <label>启动命令<input value={formConfig('command')} onChange={(event) => changeField('command', event.target.value)} placeholder="可执行文件路径" /></label>
              : <label>MCP URL<input type="url" value={formConfig('url')} onChange={(event) => changeField('url', event.target.value)} /></label>}
            <label>工具名称<input value={formConfig('tool')} onChange={(event) => changeField('tool', event.target.value)} placeholder="保存后可探测选择" /></label>
          </>}
          <label>并发数<input type="number" min={1} max={isApi ? 16 : 2} value={concurrency} onChange={(event) => setConcurrency(Number(event.target.value))} /></label>
          <details><summary>高级 JSON 配置</summary><textarea aria-label="高级 JSON 配置" spellCheck={false} rows={5}
            value={advanced} onChange={(event) => setAdvanced(event.target.value)} /></details>
          <label className="check-label"><input type="checkbox" checked={primary} onChange={(event) => setPrimary(event.target.checked)} />设为默认翻译服务</label>
          <button className="button primary" type="submit" disabled={!!busy}><Save size={16} />{busy === 'save' ? '正在保存…' : '保存配置'}</button>
        </form>
      </div>
    </section>
  );
}
