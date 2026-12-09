import { Cable, Check, FlaskConical, Pencil, Plus, RefreshCw, Save, Trash2 } from 'lucide-react';
import { type FormEvent, useCallback, useEffect, useState } from 'react';
import { asError, json, request, type ModelDiscoveryResult, type ModelOption, type ProviderProfile } from '../api/client';

type Preset = {
  id: string;
  group: 'agent' | 'api';
  title: string;
  kind: string;
  config: Record<string, unknown>;
  defaultConcurrency?: number;
  hint?: string;
};

const presets: Preset[] = [
  {
    id: 'codex_luna',
    group: 'agent',
    title: 'Codex · Luna Fast',
    kind: 'codex_app_server',
    config: { model: 'gpt-6-luna', reasoning_effort: 'medium', service_tier: 'priority' },
    defaultConcurrency: 4,
    hint: '通过 Codex App Server 做视觉解析和翻译，预设为 Fast 档和中等推理强度。',
  },
  {
    id: 'codex_app_server',
    group: 'agent',
    title: 'Codex · App Server (Sol)',
    kind: 'codex_app_server',
    config: { model: 'gpt-6.2-sol' },
    defaultConcurrency: 4,
    hint: '使用 Codex App Server + gpt-6.2-sol，译文更偏深度推敲，支持视觉解析与最高 6 路并发。',
  },
  { id: 'codex_exec', group: 'agent', title: 'Codex · Exec', kind: 'codex_exec', config: { model: 'gpt-6-luna' }, defaultConcurrency: 2, hint: '无状态单次只读 sandbox 调用（最高 4 路并发）。' },
  { id: 'codex_mcp', group: 'agent', title: 'Codex · 旧版 MCP', kind: 'codex_mcp', config: {}, hint: '兼容旧版 codex mcp-server stdio 协议。' },
  { id: 'agy_print', group: 'agent', title: 'AGY · 命令行', kind: 'agy_print', config: { model: 'gemini-4-hydrogen-low' }, hint: '复用本机 agy CLI 登录，无需额外 API Key。' },
  { id: 'agy_acp', group: 'agent', title: 'AGY · ACP 会话', kind: 'agy_acp', config: { model: 'gemini-4-hydrogen-low' }, hint: '通过 AGY ACP 持久会话翻译长论文，自动轮转上下文。' },
  { id: 'agy_mcp_bridge', group: 'agent', title: 'AGY · MCP 桥接', kind: 'agy_mcp_bridge', config: { model: 'gemini-4-hydrogen-low' }, hint: '通过本地 FastMCP stdio 桥接调用 AGY。' },
  { id: 'claude_cli', group: 'agent', title: 'Claude CLI', kind: 'claude_cli', config: {}, hint: '调用本机 claude -p 只读结构化输出。' },
  { id: 'generic_mcp', group: 'agent', title: '自定义 MCP', kind: 'generic_mcp', config: { transport: 'stdio', args: [], field_map: { prompt: '{{prompt}}' } }, hint: '连接任意 stdio / Streamable HTTP / SSE MCP 服务。' },
  { id: 'openai', group: 'api', title: 'OpenAI 兼容 API', kind: 'openai_compat', config: { base_url: 'https://api.openai.com/v1' }, defaultConcurrency: 4, hint: '兼容 OpenAI、SiliconFlow、OpenRouter、vLLM 等。' },
  { id: 'deepseek', group: 'api', title: 'DeepSeek', kind: 'openai_compat', config: { base_url: 'https://api.deepseek.com', api_prefix: '', model: 'deepseek-chat' }, defaultConcurrency: 4, hint: '默认模型 deepseek-chat，支持高并发学术批译。' },
  { id: 'ollama', group: 'api', title: 'Ollama 本地模型', kind: 'openai_compat', config: { base_url: 'http://127.0.0.1:11434/v1' }, defaultConcurrency: 2, hint: '完全离线调用本机 Ollama 服务（自动绕过本机代理）。' },
  { id: 'anthropic', group: 'api', title: 'Anthropic API', kind: 'anthropic', config: {}, defaultConcurrency: 2, hint: '原生 Claude Messages API。' },
  { id: 'gemini', group: 'api', title: 'Gemini API', kind: 'gemini', config: {}, defaultConcurrency: 2, hint: '原生 Google Gemini generateContent 接口。' },
];

type McpTool = { name: string; description?: string; inputSchema?: Record<string, unknown> };
type Health = { ok: boolean; message: string; latency_ms: number; translation?: string; tools?: McpTool[] };
const apiKinds = new Set(['openai_compat', 'anthropic', 'gemini']);
const apiBase = '/api/providers';

function maxConcurrencyFor(kind: string): number {
  if (apiKinds.has(kind)) return 16;
  if (kind === 'codex_app_server') return 6;
  if (kind === 'codex_exec') return 4;
  return 2;
}

function defaultConcurrencyFor(preset: Preset): number {
  if (preset.defaultConcurrency) return preset.defaultConcurrency;
  if (preset.kind === 'openai_compat') return 4;
  if (apiKinds.has(preset.kind)) return 2;
  if (preset.kind === 'codex_app_server') return 4;
  if (preset.kind === 'codex_exec') return 2;
  return 1;
}

function kindLabel(kind: string) {
  if (kind === 'codex_app_server') return 'Codex App Server';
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
  delete result.reasoning_effort;
  delete result.service_tier;
  return result;
}

export default function SettingsPage() {
  const [profiles, setProfiles] = useState<ProviderProfile[]>([]);
  const [editing, setEditing] = useState<ProviderProfile | null>(null);
  const [presetId, setPresetId] = useState(presets[0].id);
  const [name, setName] = useState(presets[0].title);
  const [config, setConfig] = useState<Record<string, unknown>>(presets[0].config);
  const [advanced, setAdvanced] = useState('{}');
  const [key, setKey] = useState('');
  const [concurrencyInput, setConcurrencyInput] = useState(String(defaultConcurrencyFor(presets[0])));
  const [primary, setPrimary] = useState(true);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [health, setHealth] = useState<Record<string, Health>>({});
  const [discoveredModels, setDiscoveredModels] = useState<ModelOption[]>([]);
  const [modelHint, setModelHint] = useState('');
  const [loadingModels, setLoadingModels] = useState(false);
  const preset = presets.find((item) => item.id === presetId) ?? presets[0];
  const isApi = apiKinds.has(preset.kind);
  const generic = preset.kind === 'generic_mcp';
  const maxConcurrency = maxConcurrencyFor(preset.kind);
  const formConfig = (field: string) => typeof config[field] === 'string' ? String(config[field]) : '';
  const changeField = (field: string, value: string) => setConfig((previous) => ({ ...previous, [field]: value }));

  const loadModels = useCallback(async (
    kind: string,
    cfg: Record<string, unknown>,
    opts?: { providerId?: string | null; refresh?: boolean; apiKey?: string },
  ) => {
    if (kind === 'generic_mcp') {
      setDiscoveredModels([]);
      setModelHint('');
      return;
    }
    setLoadingModels(true);
    try {
      const payload = {
        kind,
        config: { ...cfg, ...(opts?.apiKey?.trim() ? { api_key: opts.apiKey.trim() } : {}) },
        provider_id: opts?.providerId ?? null,
        refresh: Boolean(opts?.refresh),
      };
      const res = await request<ModelDiscoveryResult>(`${apiBase}/discover-models`, json('POST', payload));
      setDiscoveredModels(res.models);
      setModelHint(res.message);
    } catch {
      setDiscoveredModels([]);
      setModelHint('');
    } finally {
      setLoadingModels(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    request<ProviderProfile[]>(apiBase, { signal: controller.signal })
      .then((items) => {
        setProfiles(items);
        if (!items.length) setPrimary(true);
      })
      .catch((cause) => { if (!controller.signal.aborted) setError(asError(cause)); });
    void loadModels(presets[0].kind, presets[0].config);
    return () => controller.abort();
  }, [loadModels]);

  function choosePreset(id: string) {
    const selected = presets.find((item) => item.id === id) ?? presets[0];
    setPresetId(selected.id);
    setName(selected.title);
    setConfig(selected.config);
    setAdvanced(JSON.stringify(changedConfig(selected.config), null, 2));
    setConcurrencyInput(String(defaultConcurrencyFor(selected)));
    setKey('');
    setError('');
    void loadModels(selected.kind, selected.config);
  }

  function edit(profile: ProviderProfile) {
    const modelStr = String(profile.config.model ?? '').toLowerCase();
    const selected = presets.find((item) => item.kind === profile.kind && item.title === profile.name)
      ?? (profile.kind === 'codex_app_server' && modelStr.includes('luna') ? presets.find((p) => p.id === 'codex_luna') : undefined)
      ?? presets.find((item) => item.kind === profile.kind)
      ?? presets[0];
    setEditing(profile);
    setPresetId(selected.id);
    setName(profile.name);
    setConfig(profile.config);
    setAdvanced(JSON.stringify(changedConfig(profile.config), null, 2));
    setKey('');
    setConcurrencyInput(String(profile.concurrency_limit));
    setPrimary(profile.is_default);
    setError('');
    void loadModels(profile.kind, profile.config, { providerId: profile.id });
  }

  function clearForm(remainingCount?: number) {
    setEditing(null);
    setPrimary((remainingCount ?? profiles.length) === 0);
    choosePreset(presets[0].id);
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy('save');
    setError('');
    try {
      const extra: unknown = JSON.parse(advanced);
      if (!extra || typeof extra !== 'object' || Array.isArray(extra)) throw new Error('高级配置需为 JSON 对象。');
      const extraRecord = extra as Record<string, unknown>;
      const parsedConc = Math.max(1, Math.min(maxConcurrency, Number(concurrencyInput) || defaultConcurrencyFor(preset)));

      // Mark keys removed from the Advanced JSON editor as null so backend merged_profile_config deletes them.
      const deletions: Record<string, null> = {};
      if (editing && editing.kind === preset.kind) {
        const previousExtra = changedConfig(editing.config);
        for (const oldKey of Object.keys(previousExtra)) {
          if (!(oldKey in extraRecord)) deletions[oldKey] = null;
        }
      }

      const mergedConfig: Record<string, unknown> = {
        ...config,
        ...deletions,
        ...extraRecord,
        ...(key.trim() ? { api_key: key.trim() } : {}),
      };
      const form = {
        name: name.trim(),
        kind: preset.kind,
        config: mergedConfig,
        concurrency_limit: parsedConc,
        is_default: primary,
      };
      const profile = await request<ProviderProfile>(
        editing ? `${apiBase}/${editing.id}` : apiBase,
        json(editing ? 'PUT' : 'POST', form),
      );
      setProfiles(await request<ProviderProfile[]>(apiBase));
      edit(profile);
    } catch (cause) {
      setError(asError(cause));
    } finally {
      setBusy('');
    }
  }

  async function test(profile: ProviderProfile, translate: boolean) {
    setBusy(`${translate ? 'trans' : 'conn'}:${profile.id}`);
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
    setBusy(`del:${profile.id}`);
    try {
      await request<void>(`${apiBase}/${profile.id}`, { method: 'DELETE' });
      const remaining = profiles.filter((item) => item.id !== profile.id);
      setProfiles(remaining);
      if (editing?.id === profile.id) clearForm(remaining.length);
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

  const agentPresets = presets.filter((item) => item.group === 'agent');
  const apiPresets = presets.filter((item) => item.group === 'api');

  return (
    <section className="settings screen">
      <div className="screen-heading">
        <div>
          <h1>翻译服务配置</h1>
          <p>支持原生模型 API、本地 Agent（Codex Luna / Sol / AGY / Claude）及自定义 MCP 服务</p>
        </div>
        <button className="button" onClick={() => clearForm()}><Plus size={16} />新建服务</button>
      </div>
      {error && <p className="notice error" role="alert">{error}</p>}
      <div className="settings-grid">
        <section className="provider-list" aria-label="已配置服务">
          {!profiles.length && (
            <div className="notice">还没有配置翻译服务，请在右侧选择一个预设（推荐 Codex · Luna）保存并「试译验证」。</div>
          )}
          {profiles.map((profile) => {
            const model = typeof profile.config.model === 'string' && profile.config.model ? ` · ${profile.config.model}` : '';
            return (
              <article className={`provider-item${profile.id === editing?.id ? ' selected' : ''}`} key={profile.id}>
                <div className="provider-title">
                  <span className="paper-icon"><Cable size={18} /></span>
                  <div>
                    <h2>{profile.name}</h2>
                    <p>{kindLabel(profile.kind)}{model} · 并发 {profile.concurrency_limit}{profile.is_default ? ' · 默认服务' : ''}</p>
                  </div>
                  <button className="icon-button" onClick={() => edit(profile)} aria-label={`编辑 ${profile.name}`} title="编辑"><Pencil size={15} /></button>
                  <button className="icon-button subtle" onClick={() => void remove(profile)} aria-label={`删除 ${profile.name}`} title="删除" disabled={!!busy}><Trash2 size={15} /></button>
                </div>
                <div className="provider-actions">
                  <button className="button small" onClick={() => void test(profile, false)} disabled={!!busy}>
                    <Cable size={14} />{busy === `conn:${profile.id}` ? '探测中…' : '探测连接'}
                  </button>
                  <button className="button small" onClick={() => void test(profile, true)} disabled={!!busy}>
                    <FlaskConical size={14} />{busy === `trans:${profile.id}` ? '试译中…' : '试译验证'}
                  </button>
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
                        {profile.kind === 'generic_mcp' && (
                          <button type="button" className="button small" onClick={() => selectTool(profile, tool)}>使用此工具</button>
                        )}
                      </details>
                    ))}
                  </div>
                )}
              </article>
            );
          })}
        </section>

        <form className="provider-form" onSubmit={(event) => void save(event)}>
          <h2>{editing ? '编辑服务配置' : '添加翻译服务'}</h2>

          <div style={{ width: '100%' }}>
            <div className="preset-group-label">本地 Agent & MCP</div>
            <div className="preset-pills" role="group" aria-label="本地 Agent 与 MCP 预设">
              {agentPresets.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className="preset-pill"
                  aria-pressed={presetId === item.id}
                  onClick={() => choosePreset(item.id)}
                >
                  {item.title}
                </button>
              ))}
            </div>
            <div className="preset-group-label" style={{ marginTop: 10 }}>模型 API（云端 / Ollama）</div>
            <div className="preset-pills" role="group" aria-label="模型 API 预设">
              {apiPresets.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className="preset-pill"
                  aria-pressed={presetId === item.id}
                  onClick={() => choosePreset(item.id)}
                >
                  {item.title}
                </button>
              ))}
            </div>
          </div>

          {preset.hint && <p className="field-note">{preset.hint}</p>}

          <label>
            服务类型
            <select value={presetId} onChange={(event) => choosePreset(event.target.value)}>
              {presets.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
            </select>
          </label>
          <label>
            显示名称
            <input required maxLength={100} value={name} onChange={(event) => setName(event.target.value)} />
          </label>
          {!generic && (
            <div className="model-picker-field">
              <div className="model-picker-head">
                <span>模型（可直接选择或手动输入）</span>
                <button
                  type="button"
                  className="button small"
                  disabled={loadingModels}
                  onClick={() => void loadModels(preset.kind, config, { providerId: editing?.id, refresh: true, apiKey: key })}
                >
                  <RefreshCw size={13} className={loadingModels ? 'spin' : undefined} />
                  {loadingModels ? '拉取中…' : '刷新可用模型'}
                </button>
              </div>
              {discoveredModels.length > 0 && (
                <select
                  aria-label="从可用模型列表中选择"
                  value={discoveredModels.some((m) => m.id === formConfig('model')) ? formConfig('model') : ''}
                  onChange={(event) => {
                    if (event.target.value) changeField('model', event.target.value);
                  }}
                >
                  <option value="">-- 从可用模型列表快捷选择 --</option>
                  {discoveredModels.map((item) => (
                    <option key={item.id} value={item.id}>{item.label}</option>
                  ))}
                </select>
              )}
              <input
                aria-label="模型名称"
                value={formConfig('model')}
                onChange={(event) => changeField('model', event.target.value)}
                placeholder="输入任意模型 ID，或从上方下拉列表选择"
              />
              {modelHint && <small className="field-note">{modelHint}</small>}
            </div>
          )}
          {preset.kind === 'codex_app_server' && (
            <>
              <label>
                推理强度
                <select value={formConfig('reasoning_effort')} onChange={(event) => changeField('reasoning_effort', event.target.value)}>
                  <option value="">使用模型默认设置</option>
                  <option value="low">低（Low）</option>
                  <option value="medium">中等（Medium）</option>
                  <option value="high">高（High）</option>
                  <option value="xhigh">很高（Extra high）</option>
                  <option value="max">最高（Max）</option>
                </select>
              </label>
              <label>
                服务档位
                <select value={formConfig('service_tier')} onChange={(event) => changeField('service_tier', event.target.value)}>
                  <option value="">使用服务默认档位</option>
                  <option value="priority">Fast</option>
                </select>
              </label>
            </>
          )}
          {isApi && (
            <>
              <label>
                Base URL
                <input type="url" value={formConfig('base_url')} onChange={(event) => changeField('base_url', event.target.value)} placeholder="使用默认服务地址" />
              </label>
              <label>
                API 密钥
                <input type="password" autoComplete="off" value={key} onChange={(event) => setKey(event.target.value)} placeholder={editing ? '留空保留已保存密钥' : '本地模型（如 Ollama）可留空'} />
              </label>
            </>
          )}
          {!isApi && !generic && (
            <label>
              可执行文件路径
              <input value={formConfig('binary')} onChange={(event) => changeField('binary', event.target.value)} placeholder="留空自动探测本机路径" />
            </label>
          )}
          {generic && (
            <>
              <label>
                传输方式
                <select value={formConfig('transport') || 'stdio'} onChange={(event) => changeField('transport', event.target.value)}>
                  <option value="stdio">stdio</option>
                  <option value="streamable_http">Streamable HTTP</option>
                  <option value="sse">SSE</option>
                </select>
              </label>
              {(formConfig('transport') || 'stdio') === 'stdio' ? (
                <label>
                  启动命令
                  <input value={formConfig('command')} onChange={(event) => changeField('command', event.target.value)} placeholder="可执行文件路径" />
                </label>
              ) : (
                <label>
                  MCP URL
                  <input type="url" value={formConfig('url')} onChange={(event) => changeField('url', event.target.value)} />
                </label>
              )}
              <label>
                工具名称
                <input value={formConfig('tool')} onChange={(event) => changeField('tool', event.target.value)} placeholder="保存后点「探测连接」自动选择" />
              </label>
            </>
          )}
          <label>
            并发批次数（1–{maxConcurrency}）
            <input
              type="number"
              min={1}
              max={maxConcurrency}
              required
              value={concurrencyInput}
              onChange={(event) => setConcurrencyInput(event.target.value)}
            />
          </label>
          <details>
            <summary>高级 JSON 配置</summary>
            <textarea aria-label="高级 JSON 配置" spellCheck={false} rows={5} value={advanced} onChange={(event) => setAdvanced(event.target.value)} />
          </details>
          <label className="check-label">
            <input type="checkbox" checked={primary} onChange={(event) => setPrimary(event.target.checked)} />
            设为默认翻译服务
          </label>
          <button className="button primary" type="submit" disabled={!!busy}>
            <Save size={15} />{busy === 'save' ? '正在保存…' : '保存配置'}
          </button>
        </form>
      </div>
    </section>
  );
}
