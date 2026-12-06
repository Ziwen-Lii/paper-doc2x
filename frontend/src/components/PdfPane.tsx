import {
  memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState,
  type CSSProperties, type PointerEvent,
} from 'react';
import type {
  PDFDocumentLoadingTask, PDFDocumentProxy, PDFPageProxy, RenderTask,
} from 'pdfjs-dist';
import pdfWorker from 'pdfjs-dist/build/pdf.worker.min.mjs?url';
import { docPath, type Block, type PageData } from '../api/client';
import './PdfPane.css';

export type NormalizedBBox = [number, number, number, number];
export interface PdfPaneJump { page: number; blockId?: string; nonce: number }

interface PdfPaneProps {
  docId: string;
  pageCount: number;
  pages: Record<number, PageData>;
  activePage: number;
  selectedBlockId: string | null;
  jump: PdfPaneJump | null;
  onPageChange: (page: number) => void;
  onSelectBlock: (block: Block) => void;
  snipMode?: boolean;
  onSnip?: (pageNo: number, bbox: NormalizedBBox) => void;
}

interface PageGeometry { width: number; height: number; rotation: number }
type Point = [number, number];

const DEFAULT_PAGE: PageGeometry = { width: 612, height: 792, rotation: 0 };
const MAX_PAGE_WIDTH = 800;
const MAX_CANVAS_PIXELS = 1_800_000;
const PAGE_BUFFER = 2;

const assetPaths = import.meta.glob<string>(
  [
    '../../node_modules/pdfjs-dist/cmaps/*.bcmap',
    '../../node_modules/pdfjs-dist/standard_fonts/*.{pfb,ttf}',
  ],
  { eager: true, import: 'default', query: '?url&no-inline' },
);
const pdfAssets = new Map(
  Object.entries(assetPaths).map(([path, url]) => [path.slice(path.lastIndexOf('/') + 1), url]),
);

async function loadPdfAsset(name: string) {
  const url = pdfAssets.get(name);
  if (!url) throw new Error('Unrecognized PDF.js resource');
  const response = await fetch(url);
  if (!response.ok) throw new Error('Could not read the bundled PDF.js resource');
  return new Uint8Array(await response.arrayBuffer());
}

class PackedCMaps {
  async fetch({ name }: { name: string }) {
    return { cMapData: await loadPdfAsset(`${name}.bcmap`), isCompressed: true };
  }
}

class StandardFonts {
  fetch({ filename }: { filename: string }) {
    return loadPdfAsset(filename);
  }
}

function turn([x, y]: Point, rotation: number): Point {
  switch (((rotation % 360) + 360) % 360) {
    case 90: return [1 - y, x];
    case 180: return [1 - x, 1 - y];
    case 270: return [y, 1 - x];
    default: return [x, y];
  }
}

function clampUnit(value: number) { return Math.max(0, Math.min(1, value)); }

function orderedBox([x0, y0]: Point, [x1, y1]: Point): NormalizedBBox {
  return [
    clampUnit(Math.min(x0, x1)), clampUnit(Math.min(y0, y1)),
    clampUnit(Math.max(x0, x1)), clampUnit(Math.max(y0, y1)),
  ];
}

function displayedBox(box: Block['bbox'], geometry: PageGeometry) {
  const { width, height, rotation } = geometry;
  return orderedBox(
    turn([box[0] / width, box[1] / height], rotation),
    turn([box[2] / width, box[3] / height], rotation),
  );
}

function boxPosition(box: NormalizedBBox): CSSProperties {
  return {
    left: `${box[0] * 100}%`, top: `${box[1] * 100}%`,
    width: `${(box[2] - box[0]) * 100}%`, height: `${(box[3] - box[1]) * 100}%`,
  };
}

function displayAspect({ width, height, rotation }: PageGeometry) {
  return rotation % 180 === 0 ? width / height : height / width;
}

function readingOffset(scroller: HTMLDivElement) {
  return Math.min(190, scroller.clientHeight * 0.22);
}

interface CanvasProps {
  document: PDFDocumentProxy;
  pageNo: number;
  cssWidth: number;
  onGeometry: (pageNo: number, geometry: PageGeometry) => void;
}

const PdfCanvas = memo(function PdfCanvas({ document, pageNo, cssWidth, onGeometry }: CanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [phase, setPhase] = useState<'loading' | 'ready' | 'error'>('loading');

  useEffect(() => {
    let disposed = false;
    let pdfPage: PDFPageProxy | undefined;
    let renderTask: RenderTask | undefined;
    const canvas = canvasRef.current;
    if (!canvas || !cssWidth) return;

    async function render() {
      try {
        setPhase('loading');
        pdfPage = await document.getPage(pageNo);
        if (disposed || !canvas) return;
        const base = pdfPage.getViewport({ scale: 1, rotation: 0 });
        onGeometry(pageNo, { width: base.width, height: base.height, rotation: pdfPage.rotate });
        const original = pdfPage.getViewport({ scale: 1 });
        const viewport = pdfPage.getViewport({ scale: cssWidth / original.width });
        const ratio = Math.min(
          window.devicePixelRatio || 1, 1.6,
          Math.sqrt(MAX_CANVAS_PIXELS / (viewport.width * viewport.height)),
          4096 / Math.max(viewport.width, viewport.height),
        );
        canvas.width = Math.max(1, Math.floor(viewport.width * ratio));
        canvas.height = Math.max(1, Math.floor(viewport.height * ratio));
        const context = canvas.getContext('2d', { alpha: false });
        if (!context) throw new Error('Canvas context unavailable');
        renderTask = pdfPage.render({
          canvasContext: context, viewport, transform: [
            canvas.width / viewport.width, 0, 0, canvas.height / viewport.height, 0, 0,
          ],
          background: '#fff',
        });
        await renderTask.promise;
        if (!disposed) setPhase('ready');
      } catch {
        if (!disposed) setPhase('error');
      } finally {
        if (disposed) pdfPage?.cleanup();
      }
    }

    void render();
    return () => {
      disposed = true;
      renderTask?.cancel();
      pdfPage?.cleanup();
      canvas.width = 0;
      canvas.height = 0;
    };
  }, [document, pageNo, cssWidth, onGeometry]);

  return (
    <>
      <canvas
        ref={canvasRef}
        className="pdf-pane-canvas"
        data-visible-canvas={pageNo}
        data-render-state={phase}
        aria-label={`PDF 第 ${pageNo} 页`}
      />
      {phase === 'error' && <p className="pdf-pane-page-error" role="status">此页无法渲染</p>}
    </>
  );
});

interface SnipLayerProps {
  geometry: PageGeometry;
  onComplete: (bbox: NormalizedBBox) => void;
}

function SnipLayer({ geometry, onComplete }: SnipLayerProps) {
  const start = useRef<{ pointerId: number; point: Point } | null>(null);
  const [box, setBox] = useState<NormalizedBBox | null>(null);

  function localPoint(event: PointerEvent<HTMLDivElement>): Point {
    const target = event.currentTarget.getBoundingClientRect();
    return [
      clampUnit((event.clientX - target.left) / target.width),
      clampUnit((event.clientY - target.top) / target.height),
    ];
  }

  function begin(event: PointerEvent<HTMLDivElement>) {
    if (!event.isPrimary || event.button !== 0) return;
    const point = localPoint(event);
    start.current = { pointerId: event.pointerId, point };
    event.currentTarget.setPointerCapture(event.pointerId);
    setBox(orderedBox(point, point));
  }

  function move(event: PointerEvent<HTMLDivElement>) {
    if (start.current?.pointerId !== event.pointerId) return;
    setBox(orderedBox(start.current.point, localPoint(event)));
  }

  function end(event: PointerEvent<HTMLDivElement>) {
    if (start.current?.pointerId !== event.pointerId) return;
    const first = start.current.point;
    const last = localPoint(event);
    const region = event.currentTarget.getBoundingClientRect();
    start.current = null;
    setBox(null);
    if (Math.abs(last[0] - first[0]) * region.width < 9 ||
        Math.abs(last[1] - first[1]) * region.height < 9) return;
    onComplete(orderedBox(turn(first, -geometry.rotation), turn(last, -geometry.rotation)));
  }

  return (
    <div
      className="pdf-pane-snip"
      data-pdf-snip
      aria-label="拖动矩形以识别选中的区域"
      onPointerDown={begin}
      onPointerMove={move}
      onPointerUp={end}
      onPointerCancel={() => { start.current = null; setBox(null); }}
    >
      {box && <span className="pdf-pane-snip-box" style={boxPosition(box)} />}
    </div>
  );
}

interface FrameProps {
  pageNo: number;
  width: number;
  geometry: PageGeometry;
  visibleDocument: PDFDocumentProxy | null;
  blocks?: Block[];
  selectedBlockId: string | null;
  focused: boolean;
  snipMode: boolean;
  onSnip?: PdfPaneProps['onSnip'];
  onSelect: PdfPaneProps['onSelectBlock'];
  onGeometry: CanvasProps['onGeometry'];
  bind: (page: number, node: HTMLDivElement | null) => void;
}

const PdfFrame = memo(function PdfFrame({
  pageNo, width, geometry, visibleDocument, blocks, selectedBlockId, focused,
  snipMode, onSnip, onSelect, onGeometry, bind,
}: FrameProps) {
  const mount = useCallback((node: HTMLDivElement | null) => bind(pageNo, node), [bind, pageNo]);
  return (
    <div
      ref={mount}
      className="pdf-pane-page"
      style={{ width, aspectRatio: displayAspect(geometry) }}
      data-pdf-page={pageNo}
      data-page={pageNo}
      data-page-active={focused ? 'true' : undefined}
    >
      {visibleDocument && (
        <>
          <PdfCanvas document={visibleDocument} pageNo={pageNo} cssWidth={width} onGeometry={onGeometry} />
          {!snipMode && blocks?.map((block) => {
            if (block.block_type === 'header_footer') return null;
            const box = displayedBox(block.bbox, geometry);
            if (box[0] === box[2] || box[1] === box[3]) return null;
            const selected = selectedBlockId === block.id;
            return (
              <button
                key={block.id}
                type="button"
                className="pdf-pane-overlay"
                style={boxPosition(box)}
                aria-label={block.source_text.trim().slice(0, 100) || `第 ${pageNo} 页 ${block.block_type}`}
                aria-pressed={selected}
                data-pdf-overlay={block.id}
                data-block-id={block.id}
                onClick={() => onSelect(block)}
              />
            );
          })}
          {snipMode && onSnip && <SnipLayer geometry={geometry} onComplete={(bbox) => onSnip(pageNo, bbox)} />}
        </>
      )}
    </div>
  );
});

export default function PdfPane({
  docId, pageCount, pages, activePage, selectedBlockId, jump, onPageChange, onSelectBlock,
  snipMode = false, onSnip,
}: PdfPaneProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const frames = useRef<(HTMLDivElement | null)[]>([]);
  const nextFrame = useRef(0);
  const [width, setWidth] = useState(270);
  const [focus, setFocus] = useState(activePage);
  const [load, setLoad] = useState<{ docId: string; pdf: PDFDocumentProxy | null } | null>(null);
  const [geometry, setGeometry] = useState<Record<number, PageGeometry>>({});
  const activeCallback = useRef(onPageChange);
  const lastPage = useRef(activePage);
  const previousDoc = useRef(docId);
  const jumpTop = useRef<number | null>(null);
  const resizeAnchor = useRef<{ page: number; position: number } | null>(null);
  const handledJump = useRef<{ nonce: number; done: boolean } | null>(null);
  const pageNumbers = useMemo(() => Array.from({ length: pageCount }, (_, index) => index + 1), [pageCount]);

  const bind = useCallback((page: number, node: HTMLDivElement | null) => { frames.current[page] = node; }, []);
  const remember = useCallback((page: number, dimensions: PageGeometry) => {
    setGeometry((previous) => {
      const known = previous[page];
      return known?.width === dimensions.width && known.height === dimensions.height &&
        known.rotation === dimensions.rotation ? previous : { ...previous, [page]: dimensions };
    });
  }, []);

  useLayoutEffect(() => { activeCallback.current = onPageChange; }, [onPageChange]);
  useLayoutEffect(() => { lastPage.current = activePage; }, [activePage]);
  useLayoutEffect(() => {
    if (previousDoc.current === docId) return;
    previousDoc.current = docId;
    handledJump.current = null;
    jumpTop.current = null;
    resizeAnchor.current = null;
    cancelAnimationFrame(nextFrame.current);
    nextFrame.current = 0;
    if (scrollRef.current) scrollRef.current.scrollTop = 0;
    setFocus(activePage);
  }, [docId, activePage]);

  useEffect(() => {
    let disposed = false;
    let task: PDFDocumentLoadingTask | undefined;
    setGeometry({});

    async function open() {
      try {
        const pdfjs = await import('pdfjs-dist');
        if (disposed) return;
        pdfjs.GlobalWorkerOptions.workerSrc = pdfWorker;
        task = pdfjs.getDocument({
          url: `${docPath(docId)}/pdf`,
          disableAutoFetch: true,
          disableStream: true,
          rangeChunkSize: 128 * 1024,
          isEvalSupported: false,
          useWorkerFetch: false,
          CMapReaderFactory: PackedCMaps,
          StandardFontDataFactory: StandardFonts,
        });
        const pdf = await task.promise;
        if (!disposed) setLoad({ docId, pdf });
      } catch {
        if (!disposed) setLoad({ docId, pdf: null });
      }
    }

    void open();
    return () => {
      disposed = true;
      if (task) void task.destroy().catch(() => {});
    };
  }, [docId]);

  useEffect(() => {
    const scroller = scrollRef.current;
    if (!scroller) return;
    let measuredWidth = 270;
    const measure = () => {
      const nextWidth = Math.max(100, Math.min(MAX_PAGE_WIDTH, scroller.clientWidth - 32));
      if (nextWidth === measuredWidth) return;
      const page = lastPage.current;
      const frame = frames.current[page];
      if (frame?.offsetHeight && scroller.scrollTop > 0) {
        resizeAnchor.current = {
          page,
          position: clampUnit(
            (scroller.scrollTop + readingOffset(scroller) - frame.offsetTop) / frame.offsetHeight,
          ),
        };
      }
      measuredWidth = nextWidth;
      setWidth(nextWidth);
    };
    const observer = new ResizeObserver(measure);
    measure();
    observer.observe(scroller);
    return () => observer.disconnect();
  }, []);

  useLayoutEffect(() => {
    const anchor = resizeAnchor.current;
    const node = scrollRef.current;
    if (!anchor || !node) return;
    resizeAnchor.current = null;
    const frame = frames.current[anchor.page];
    if (!frame) return;
    node.scrollTop = frame.offsetTop + frame.offsetHeight * anchor.position - readingOffset(node);
    jumpTop.current = node.scrollTop;
  }, [width]);

  const scroll = useCallback(() => {
    if (nextFrame.current) return;
    nextFrame.current = requestAnimationFrame(() => {
      nextFrame.current = 0;
      const node = scrollRef.current;
      if (!node) return;
      if (jumpTop.current !== null) {
        const fromJump = Math.abs(node.scrollTop - jumpTop.current) <= 1;
        jumpTop.current = null;
        if (fromJump) return;
      }
      const anchor = node.scrollTop + readingOffset(node);
      let left = 1;
      let right = pageCount;
      if (node.scrollTop > 0 && node.scrollHeight - node.scrollTop - node.clientHeight < 2) {
        left = pageCount;
      } else {
        while (left < right) {
          const index = Math.ceil((left + right) / 2);
          if ((frames.current[index]?.offsetTop ?? Infinity) <= anchor) left = index;
          else right = index - 1;
        }
      }
      setFocus(left);
      if (left !== lastPage.current) {
        lastPage.current = left;
        activeCallback.current(left);
      }
    });
  }, [pageCount]);

  useEffect(() => () => cancelAnimationFrame(nextFrame.current), []);

  const jumpPageData = jump ? pages[jump.page] : undefined;
  useLayoutEffect(() => {
    if (!jump || handledJump.current?.nonce === jump.nonce && handledJump.current.done) return;
    const node = scrollRef.current;
    const page = Math.max(1, Math.min(pageCount, jump.page));
    const frame = frames.current[page];
    if (!frame || !node) return;
    const block = jump.blockId && jumpPageData?.blocks.find((item) => item.id === jump.blockId);
    const offset = block && jumpPageData
      ? displayedBox(block.bbox, jumpPageData)[1] * frame.offsetHeight
      : 0;

    const anchor = readingOffset(node);
    node.scrollTop = Math.max(frame.offsetTop - 16, frame.offsetTop + offset - anchor);
    jumpTop.current = node.scrollTop;
    handledJump.current = { nonce: jump.nonce, done: !jump.blockId || Boolean(jumpPageData) };
    lastPage.current = page;
    setFocus(page);
  }, [jump, jumpPageData, pageCount]);

  const document = load?.docId === docId ? load.pdf : null;
  const defaultPage = geometry[1] ?? pages[1] ?? DEFAULT_PAGE;

  return (
    <div ref={scrollRef} className="pdf-pane-scroll" data-testid="pdf-scroll"
         tabIndex={0} aria-label="原始 PDF 阅读区" onScroll={scroll}>
      {!document && (
        <p className="pdf-pane-load" role="status">
          {load?.docId === docId ? '原始 PDF 无法打开' : '正在打开原始 PDF…'}
        </p>
      )}
      <div className="pdf-pane-pages">
        {pageNumbers.map((pageNo) => (
          <PdfFrame
            key={`${docId}:${pageNo}`}
            pageNo={pageNo}
            width={width}
            geometry={geometry[pageNo] ?? pages[pageNo] ?? defaultPage}
            visibleDocument={Math.abs(pageNo - focus) <= PAGE_BUFFER ? document : null}
            blocks={pages[pageNo]?.blocks}
            selectedBlockId={pageNo === activePage ? selectedBlockId : null}
            focused={pageNo === focus}
            snipMode={snipMode}
            onSnip={onSnip}
            onSelect={onSelectBlock}
            onGeometry={remember}
            bind={bind}
          />
        ))}
      </div>
    </div>
  );
}
