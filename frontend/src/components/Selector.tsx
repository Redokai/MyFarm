import { useEffect, useRef, useState } from "react";
import { api, Detection, Job, Selection } from "../api";
import { pendingViews } from "../api";

type Pt = [number, number, number];
type Tool = "add" | "remove" | "box";

export default function Selector({ job, onStarted, blocked = "", onSelection, startParams }: {
  job: Job; onStarted: () => void; blocked?: string; onSelection?: (has: boolean) => void;
  startParams?: object;
}) {
  const initial: Selection | null = job.params.selection ?? null;
  const [sel, setSel] = useState<Selection | null>(initial);
  useEffect(() => { onSelection?.(!!sel); }, [sel]);  // o painel de vistas precisa do recorte atual
  const [points, setPoints] = useState<Pt[]>(initial?.points ?? []);
  const [box, setBox] = useState<number[] | null>(initial?.box ?? null);
  const [history, setHistory] = useState<{ points: Pt[]; box: number[] | null }[]>([]);
  const [tool, setTool] = useState<Tool>("add");
  const [text, setText] = useState("");
  const [dets, setDets] = useState<Detection[]>([]);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [drag, setDrag] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  const imgRef = useRef<HTMLImageElement>(null);
  const natural = useRef<{ w: number; h: number }>({ w: 1, h: 1 });

  const src = sel ? `${api.fileUrl(job.id, "overlay.png")}?t=${sel.stamp}` : api.fileUrl(job.id, "input.png");

  // tamanho real da foto (a prévia pode estar reduzida, mas com a mesma proporção)
  if (natural.current.w === 1) {
    const probe = new Image();
    probe.onload = () => { natural.current = { w: probe.naturalWidth, h: probe.naturalHeight }; };
    probe.src = api.fileUrl(job.id, "input.png");
  }

  const toImage = (e: { clientX: number; clientY: number }) => {
    const r = imgRef.current!.getBoundingClientRect();
    return [
      Math.round(((e.clientX - r.left) / r.width) * natural.current.w),
      Math.round(((e.clientY - r.top) / r.height) * natural.current.h),
    ];
  };
  const toScreen = (x: number, y: number) => {
    const r = imgRef.current!.getBoundingClientRect();
    return [(x / natural.current.w) * r.width, (y / natural.current.h) * r.height];
  };

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label);
    setErr("");
    try { await fn(); } catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  };

  const apply = (p: Pt[], b: number[] | null) =>
    run("Recortando", async () => {
      setHistory((h) => [...h, { points, box }]);
      setPoints(p);
      setBox(b);
      const r = await api.segment(job.id, p, b);
      setSel(r.selection);
    });

  const onClick = (e: React.MouseEvent) => {
    if (tool === "box" || busy) return;
    const [x, y] = toImage(e);
    apply([...points, [x, y, tool === "add" ? 1 : 0]], box);
  };
  const onContext = (e: React.MouseEvent) => {
    e.preventDefault();
    if (busy) return;
    const [x, y] = toImage(e);
    apply([...points, [x, y, 0]], box);
  };
  const onDown = (e: React.MouseEvent) => {
    if (tool !== "box" || e.button !== 0) return;
    const [x, y] = toImage(e);
    setDrag({ x0: x, y0: y, x1: x, y1: y });
  };
  const onMove = (e: React.MouseEvent) => {
    if (!drag) return;
    const [x, y] = toImage(e);
    setDrag({ ...drag, x1: x, y1: y });
  };
  const onUp = () => {
    if (!drag) return;
    const b = [Math.min(drag.x0, drag.x1), Math.min(drag.y0, drag.y1), Math.max(drag.x0, drag.x1), Math.max(drag.y0, drag.y1)];
    setDrag(null);
    if (b[2] - b[0] > 8 && b[3] - b[1] > 8) apply(points, b);
  };

  const find = () =>
    run("Procurando objeto", async () => {
      const r = await api.detect(job.id, text);
      setDets(r.detections);
      setQuery(r.query);
      if (!r.detections.length) { setErr(`Nada encontrado para “${r.query}”. Tente descrever de outro jeito ou clique no objeto.`); return; }
      setHistory((h) => [...h, { points, box }]);
      setPoints([]);
      setBox(r.detections[0].box);
      setSel(r.selection ?? null);
    });

  const undo = () => {
    const prev = history[history.length - 1];
    if (!prev) return;
    setHistory((h) => h.slice(0, -1));
    run("Recortando", async () => {
      setPoints(prev.points);
      setBox(prev.box);
      const r = await api.segment(job.id, prev.points, prev.box);
      setSel(r.selection);
    });
  };
  const clear = () => apply([], null);

  const start = () => run("Iniciando", async () => { await api.start(job.id, startParams); onStarted(); });

  let dragRect = null;
  if (drag && imgRef.current) {
    const [ax, ay] = toScreen(Math.min(drag.x0, drag.x1), Math.min(drag.y0, drag.y1));
    const [bx, by] = toScreen(Math.max(drag.x0, drag.x1), Math.max(drag.y0, drag.y1));
    dragRect = <div className="dragbox" style={{ left: ax, top: ay, width: bx - ax, height: by - ay }} />;
  }

  return (
    <div className="selector">
      <p className="muted">
        Mostre qual objeto da foto deve virar 3D: descreva-o ou clique nele. Clique com o botão direito (ou use “Excluir”) em
        partes que <b>não</b> fazem parte da peça, como um celular apoiado no suporte.
      </p>
      <div className="row">
        <input className="grow" placeholder="Ex.: suporte de celular rosa em forma de coração" value={text}
          onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === "Enter" && text && find()} />
        <button disabled={!text || !!busy} onClick={find}>Encontrar</button>
      </div>
      {dets.length > 1 && (
        <div className="tabs">
          <small className="muted">“{query}” — candidatos:</small>
          {dets.slice(0, 5).map((d, i) => (
            <button key={i} className={box && d.box.join() === box.join() ? "on" : ""} onClick={() => apply([], d.box)}>
              {i + 1} · {Math.round(d.score * 100)}%
            </button>
          ))}
        </div>
      )}
      <div className="tabs">
        <button className={tool === "add" ? "on" : ""} onClick={() => setTool("add")}>＋ Incluir</button>
        <button className={tool === "remove" ? "on" : ""} onClick={() => setTool("remove")}>− Excluir</button>
        <button className={tool === "box" ? "on" : ""} onClick={() => setTool("box")}>▭ Caixa</button>
        <button disabled={!history.length || !!busy} onClick={undo}>Desfazer</button>
        <button disabled={(!points.length && !box) || !!busy} onClick={clear}>Limpar</button>
        {busy && <span className="muted">{busy}…</span>}
      </div>
      <div className="pick">
        <div className={`stage tool-${tool}`} onMouseDown={onDown} onMouseMove={onMove} onMouseUp={onUp} onMouseLeave={() => setDrag(null)}>
          <img ref={imgRef} src={src} alt="" draggable={false} onClick={onClick} onContextMenu={onContext} />
          {dragRect}
        </div>
        <div className="side">
          <h4>Recorte enviado à IA</h4>
          {sel ? (
            <>
              <img className="cut" src={`${api.fileUrl(job.id, "cutout.png")}?t=${sel.stamp}`} alt="" />
              <small className="muted">{sel.area_pct}% da foto</small>
            </>
          ) : (
            <p className="muted">Sem seleção: a foto inteira será usada com remoção de fundo automática.</p>
          )}
          {(() => {
            const nViews = Object.keys(job.views ?? {}).length;
            const wantsMv = !!job.params.multiview && nViews === 0;
            const toViews = () => document.getElementById("views")?.scrollIntoView({ behavior: "smooth", block: "start" });
            return wantsMv ? (
              <>
                <button className="primary" onClick={toViews}>Gerar vistas (multivista) ↓</button>
                <button disabled={!!busy || !!blocked} onClick={start}>Gerar 3D só com a frente</button>
              </>
            ) : (
              <>
                <button className="primary" disabled={!!busy || !!blocked || pendingViews(job).length > 0} onClick={start}>Gerar modelo 3D</button>
                <button className="linkish" onClick={() => {
                  const d = document.getElementById("gen-params") as HTMLDetailsElement | null;
                  if (d) { d.open = true; d.scrollIntoView({ behavior: "smooth", block: "start" }); }
                }}>Mudar parâmetros da geração ↓</button>
                {nViews === 0 && <button className="linkish" onClick={toViews}>＋ Vistas de lado/costas (multivista) ↓</button>}
              </>
            );
          })()}
          {blocked && <small className="warn">{blocked}</small>}
          {pendingViews(job).length > 0 && <small className="warn">Aceite ou rejeite as vistas geradas (abaixo) antes de gerar.</small>}
          {Object.keys(job.views ?? {}).length > 0 && (
            <small className="muted">+ {Object.keys(job.views ?? {}).length} vista(s) extra(s) abaixo → modelo multivista (2mv)</small>
          )}
        </div>
      </div>
      {err && <p className="error">{err}</p>}
    </div>
  );
}
