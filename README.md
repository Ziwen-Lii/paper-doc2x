![Paper Doc2X 紫白风格封面](docs/assets/paper-doc2x-banner.png)

# Paper Doc2X

本地学术 PDF 阅读、翻译与导出工作台。支持最多 100 页，保留原始 PDF、解析得到的页面结构和已经验证的译文。

## 启动

```bash
./start.sh
```

打开 [http://127.0.0.1:8765](http://127.0.0.1:8765)。首次启动会准备 Python 3.12 环境和前端构建。运行数据保存在项目的 `data/`，可用 `PAPER_DOC2X_DATA` 指定目录。

1. 在设置页选择 AGY、Codex、MCP 或 API 预设，保存配置并点击「测试翻译」。本地 CLI 使用该程序已有的登录。
2. 从论文库上传原始 PDF，在工作台选择页段试译或全篇翻译。
3. 在「导出」选择「双语对照 PDF」。默认按 A4 重排，每个英文段落后紧跟浅灰框中文。其他 PDF 选项包括保留版式、逐页对照和左右对照。

将「Codex · Luna Fast」设为默认后，新上传的 PDF 默认用 GPT-6 Luna 进行 Vision 解析，翻译也默认用同一模型。预设使用中等推理和 Fast 服务档位，上传时仍可手动选择原生解析或混合 OCR。

Codex 首选当前 App Server，也可直接使用 Exec。旧版 Codex MCP 仍可探测工具，本机旧版在模型生成时超时。相关命令和实测响应见 [协议指南](backend/app/providers/PROTOCOL_GUIDE.md)。

## OCR 和 PDF 工具

在原文窗格打开「框选识别」，拖选区域或上传截图。问答窗口中的 `[p.X]` 引用会跳转到对应 PDF 页和双语段落。「工具箱」提供页码提取、拆分及按序合并。

本机 OCR 使用单个按需加载的 RapidOCR 实例。安装可选依赖后，可从论文库选择「混合 OCR」解析扫描页。

```bash
uv sync --frozen --extra ocr
```

需要向其他本地 MCP 客户端提供只读论文库时，可以运行 `.venv/bin/python -m bridges.local_doc_mcp`。

## 核验

```bash
uv sync --frozen --extra ocr
.venv/bin/python -m pytest -q
npm --prefix frontend run build
npm --prefix frontend run test:e2e
```

`python -m scripts.smoke_translation` 使用两页合成论文验证占位符、Codex 与 AGY MCP 桥接。`python -m scripts.smoke_exports` 验证八种实际下载格式并调用本机 XeLaTeX 编译导出的源码。使用项目的 `.venv/bin/python` 执行这两个命令。
