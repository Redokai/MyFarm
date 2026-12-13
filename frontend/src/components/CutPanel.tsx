import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { api, CutPreview, CutSpec, Job, Variant } from "../api";
import ModelViewer from "./ModelViewer";

const AXES: { key: CutSpec["axis"]; label: string }[] = [
  { key: "z", label: "Horizontal (altura)" },
  { key: "x", label: "Vertical: esquerda/direita" },
  { key: "y", label: "Vertical: frente/trás" },
];
const KINDS: { key: CutSpec["connector"]; label: string; hint: string }[] = [
  { key: "cube", label: "■ Cubo", hint: "Pino reto quadrado: não deixa a peça girar e segura bem mesmo sem cola." },
  { key: "trapezoid", label: "⏢ Trapézio", hint: "Pino quadrado que afina na ponta: não gira e se centraliza sozinho ao encaixar." },
  { key: "cone", label: "▲ Cone", hint: "Pino redondo que afina na ponta: o mais fácil de encaixar e o que melhor cabe em seções finas." },
  { key: "none", label: "Sem encaixe", hint: "Faces lisas, para colar." },
];
const NEW: CutSpec = {
  axis: "z", pos: 0.5, tilt_a: 0, tilt_b: 0, keep: [], connector: "cube",
  size_mm: 0, depth_mm: 0, count: 1, clearance_mm: 0.15, swap: false,
};
const MAX_CUTS = 6;
const COLORS = ["#4aa3ff", "#ff7ab8", "#ffd24a", "#9d8bff", "#5fe0c8", "#ff9a5f"];

const geomKey = (c: CutSpec) => [c.axis, c.pos, c.tilt_a, c.tilt_b].join();
const centroid = (i: CutPreview["islands"][number]) => {
  const p = i.outer[0] ?? [[0, 0]];
  return [p.reduce((s, q) => s + q[0], 0) / p.length, p.reduce((s, q) => s + q[1], 0) / p.length];
};
/** Ao mover o plano, a seção mantida (ex.: a trança) continua sendo a mesma: acha a mais próxima. */
function followKeep(keep: number[], before: CutPreview | undefined, after: CutPreview): number[] {
  if (!before) return keep.filter((k) => after.islands.some((i) => i.index === k));
  const out = new Set<number>();
  for (const k of keep) {
    const old = before.islands.find((i) => i.index === k);
    if (!old || !after.islands.length) continue;
    const [x, y] = centroid(old);
    const near = after.islands
      .map((i) => ({ i, d: Math.hypot(centroid(i)[0] - x, centroid(i)[1] - y) }))
      .sort((a, b) => a.d - b.d)[0];
    if (near.d < 1.5 * Math.sqrt(old.area_mm2)) out.add(near.i.index);
  }
  return [...out].sort((a, b) => a - b);
}

function PlaneOverlay({ p, spec, size, color, active, onToggle }: {
  p: CutPreview; spec: CutSpec; size: number; color: string; active: boolean; onToggle: (i: number) => void;
}) {
  const matrix = useMemo(() => {
    const v = (a: number[]) => new THREE.Vector3(...(a as [number, number, number]));
    return new THREE.Matrix4().makeBasis(v(p.u), v(p.v), v(p.normal)).setPosition(v(p.origin));
  }, [p]);
  const shapes = useMemo(() => p.islands.map((i) => ({
    index: i.index,
    geom: new THREE.ShapeGeometry(i.outer.map((o) => {
      const s = new THREE.Shape(o.map(([x, y]) => new THREE.Vector2(x, y)));
      s.holes = i.holes.map((h) => new THREE.Path(h.map(([x, y]) => new THREE.Vector2(x, y))));
      return s;
    })),
  })), [p]);
  useEffect(() => () => shapes.forEach((s) => s.geom.dispose()), [shapes]);
  return (
    <group matrix={matrix} matrixAutoUpdate={false}>
      <mesh raycast={() => null} renderOrder={1}>
        <planeGeometry args={[size, size]} />
        <meshBasicMaterial color={color} transparent opacity={active ? 0.22 : 0.08} side={THREE.DoubleSide} depthWrite={false} />
      </mesh>
      {active && shapes.map((s) => {
        const keep = spec.keep.includes(s.index);
        return (
          <mesh key={s.index} geometry={s.geom} renderOrder={5}
            onClick={(e) => { e.stopPropagation(); if (e.delta <= 4) onToggle(s.index); }}>
            <meshBasicMaterial color={keep ? "#8b949e" : "#3ddc84"} transparent opacity={0.85} side={THREE.DoubleSide} depthTest={false} depthWrite={false} />
          </mesh>
        );
      })}
    </group>
  );
}

export default function CutPanel({ job, v, onUpdated }: { job: Job; v: Variant; onUpdated: () => Promise<unknown> }) {
  const [cuts, setCuts] = useState<CutSpec[]>(v.cut?.specs ?? [NEW]);
  const [active, setActive] = useState(0);
  const [prev, setPrev] = useState<CutPreview[]>([]);
  const [view, setView] = useState<"plan" | "parts">(v.cut?.parts ? "parts" : "plan");
  const [explode, setExplode] = useState(0.5);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const last = useRef<{ keys: string[]; prev: CutPreview[] }>({ keys: [], prev: [] });

  const size = v.stats.size_mm;
  const c = cuts[active];
  const set = (patch: Partial<CutSpec>) => setCuts((cs) => cs.map((x, i) => (i === active ? { ...x, ...patch } : x)));
  const geo = cuts.map(geomKey).join("|");

  useEffect(() => {
    let alive = true;
    const t = window.setTimeout(async () => {
      try {
        const r = await api.previewCuts(job.id, v.index, cuts);
        if (!alive) return;
        const keys = cuts.map(geomKey);
        const before = last.current;
        setCuts((cs) => cs.map((x, i) => {
          if (!x.keep.length || !r.cuts[i] || before.keys[i] === keys[i]) return x;
          return { ...x, keep: followKeep(x.keep, before.prev[i], r.cuts[i]) };
        }));
        last.current = { keys, prev: r.cuts };
        setPrev(r.cuts);
        setErr("");
      } catch (e: any) { if (alive) setErr(e.message); }
    }, 120);
    return () => { alive = false; window.clearTimeout(t); };
  }, [job.id, v.index, size.join(), geo]);

  const toggle = (i: number) => set({ keep: c.keep.includes(i) ? c.keep.filter((k) => k !== i) : [...c.keep, i].sort((a, b) => a - b) });
  const run = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(label); setErr("");
    try { await fn(); await onUpdated(); } catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  };
  const add = () => {
    setCuts([...cuts, { ...c, pos: c.pos < 0.6 ? Math.min(0.9, c.pos + 0.2) : c.pos - 0.2, keep: [] }]);
    setActive(cuts.length);
    setView("plan");
  };
  const remove = (i: number) => {
    const drop = <T,>(a: T[]) => a.filter((_, j) => j !== i);
    last.current = { keys: drop(last.current.keys), prev: drop(last.current.prev) };
    setPrev(drop(prev));
    setCuts(drop(cuts));
    setActive(Math.max(0, Math.min(active, cuts.length - 2)));
  };

  const parts = v.cut?.parts;
  const showParts = view === "parts" && !!parts;
  const partsView = useMemo(
    () => (showParts ? parts!.map((p) => ({ url: `${api.fileUrl(job.id, p.stl)}?t=${v.cut!.stamp}`, hex: p.hex })) : null),
    [showParts, parts, job.id, v.cut?.stamp],
  );
  const ax = "xyz".indexOf(c.axis);
  const letter = (k: number) => "XYZ"[(ax + k) % 3];
  const p = prev[active];
  const nCut = p ? p.islands.filter((i) => !c.keep.includes(i.index)).length : 0;
  const blank = cuts.some((x) => Object.values(x).some((n) => typeof n === "number" && Number.isNaN(n)));
  const changed = !!parts && JSON.stringify(cuts.map((x) => Object.entries(x).sort())) !== JSON.stringify((v.cut!.specs as CutSpec[]).map((x) => Object.entries(x).sort()));
  const span = Math.hypot(...size) * 0.8;

  const num = (k: "size_mm" | "depth_mm" | "clearance_mm", label: string, hint: string, step: number, max: number) => (
    <label>{label}
      <input type="number" min={0} max={max} step={step} value={Number.isNaN(c[k]) ? "" : c[k]} onChange={(e) => set({ [k]: e.target.valueAsNumber })} />
      <small className="muted">{hint}</small>
    </label>
  );

  return (
    <div className="cuts">
      <div className="tabs">
        <button className={view === "plan" ? "on" : ""} onClick={() => setView("plan")}>1 · Planejar cortes</button>
        <button className={view === "parts" ? "on" : ""} disabled={!parts} onClick={() => setView("parts")}>2 · Peças{parts ? ` (${parts.length})` : ""}</button>
      </div>

      <ModelViewer
        url={`${api.fileUrl(job.id, v.stl)}?s=${size.join("x")}`}
        paint={null}
        parts={partsView}
        explode={explode}
        overlay={!showParts && cuts.map((x, i) => prev[i] && (
          <PlaneOverlay key={i} p={prev[i]} spec={x} size={span} color={COLORS[i % COLORS.length]} active={i === active} onToggle={toggle} />
        ))}
      />

      {!showParts && (
        <>
          <div className="tabs">
            {cuts.map((_, i) => (
              <button key={i} className={i === active ? "on" : ""} onClick={() => setActive(i)}>
                <i className="dot" style={{ background: COLORS[i % COLORS.length] }} /> Corte {i + 1}
              </button>
            ))}
            {cuts.length < MAX_CUTS && <button onClick={add}>＋ Corte</button>}
            {cuts.length > 1 && <button onClick={() => remove(active)}>Remover corte {active + 1}</button>}
          </div>

          <div className="cut-grid">
            <fieldset>
              <legend>Plano do corte</legend>
              <label>Direção
                <select value={c.axis} onChange={(e) => set({ axis: e.target.value as CutSpec["axis"], keep: [], tilt_a: 0, tilt_b: 0 })}>
                  {AXES.map((a) => <option key={a.key} value={a.key}>{a.label}</option>)}
                </select>
              </label>
              <label>Posição: {(c.pos * size[ax]).toFixed(1)} de {size[ax].toFixed(1)} mm
                <input type="range" min={0.005} max={0.995} step={0.0025} value={c.pos} onChange={(e) => set({ pos: Number(e.target.value) })} />
              </label>
              {(["tilt_a", "tilt_b"] as const).map((k, n) => (
                <label key={k}>Inclinar para {letter(n + 1)}: {c[k]}°
                  <input type="range" min={-60} max={60} step={1} value={c[k]} onChange={(e) => set({ [k]: Number(e.target.value) })} />
                </label>
              ))}
              {(c.tilt_a !== 0 || c.tilt_b !== 0) && <button className="small" onClick={() => set({ tilt_a: 0, tilt_b: 0 })}>Zerar inclinação</button>}
            </fieldset>

            <fieldset>
              <legend>Encaixe</legend>
              <div className="tabs">
                {KINDS.map((k) => <button key={k.key} className={`small ${c.connector === k.key ? "on" : ""}`} onClick={() => set({ connector: k.key })}>{k.label}</button>)}
              </div>
              <small className="muted">{KINDS.find((k) => k.key === c.connector)!.hint}</small>
              {c.connector !== "none" && (
                <>
                  <div className="grid2">
                    <label>Encaixes por seção
                      <select value={c.count} onChange={(e) => set({ count: Number(e.target.value) })}>
                        {[1, 2, 3, 4].map((n) => <option key={n} value={n}>{n}</option>)}
                      </select>
                    </label>
                    {num("clearance_mm", "Folga (mm)", "De cada lado; 0,1 justo, 0,2 solto", 0.05, 1)}
                    {num("size_mm", "Largura (mm)", "0 = automática", 0.5, 100)}
                    {num("depth_mm", "Profundidade (mm)", "0 = automática", 0.5, 100)}
                  </div>
                  <label className="row check">
                    <input type="checkbox" checked={c.swap} onChange={(e) => set({ swap: e.target.checked })} />
                    <span>Inverter: pino na peça {c.axis === "z" ? "de cima" : "do outro lado"}</span>
                  </label>
                  {c.connector === "cone" && c.count === 1 && <small className="warn">Com um cone só, a peça pode girar. Use 2 para travar.</small>}
                </>
              )}
            </fieldset>
          </div>

          {p && (
            <div className="sections">
              <strong>Seções atravessadas pelo plano</strong>
              <small className="muted">
                Verde é cortada; cinza fica inteira. Clique na seção, aqui ou no modelo, para trocar. Ex.: cortar o pescoço sem cortar a trança.
              </small>
              <div className="tabs">
                {p.islands.map((i) => {
                  const keep = c.keep.includes(i.index);
                  return (
                    <button key={i.index} className="small" onClick={() => toggle(i.index)}>
                      <i className="dot" style={{ background: keep ? "#8b949e" : "#3ddc84" }} /> Seção {i.index + 1} · {i.area_mm2.toFixed(0)} mm² · {keep ? "manter" : "cortar"}
                    </button>
                  );
                })}
                {!p.islands.length && <span className="warn">O plano não atravessa o modelo.</span>}
              </div>
            </div>
          )}

          <div className="row">
            <button className="primary" disabled={!!busy || blank || (cuts.length === 1 && !nCut)}
              onClick={() => run("Cortando", async () => { await api.applyCuts(job.id, v.index, cuts); setView("parts"); })}>
              {parts ? "Cortar de novo" : "Cortar modelo"}
            </button>
            {blank && <span className="warn">Há um campo em branco.</span>}
            {changed && <span className="warn">Você mudou os cortes: as peças salvas ainda são as anteriores.</span>}
            {v.cut && !parts && <span className="warn">O modelo foi redimensionado: corte de novo para gerar as peças.</span>}
          </div>
        </>
      )}

      {showParts && (
        <>
          {v.cut!.warnings?.map((w, i) => <p key={i} className="warn">{w}</p>)}
          <label>Vista explodida
            <input type="range" min={0} max={1} step={0.05} value={explode} onChange={(e) => setExplode(Number(e.target.value))} />
          </label>
          <table className="parts">
            <thead><tr><th></th><th>Peça</th><th>Volume</th><th>Tamanho (mm)</th><th>Sólido</th><th></th></tr></thead>
            <tbody>
              {parts!.map((x) => (
                <tr key={x.slot}>
                  <td><i className="dot" style={{ background: x.hex }} /></td>
                  <td>Peça {x.slot + 1}{x.reoriented && <small className="muted"> · deitada na face do corte</small>}</td>
                  <td>{x.stats.volume_cm3.toFixed(1)} cm³</td>
                  <td>{x.stats.size_mm.map((n) => n.toFixed(0)).join(" × ")}</td>
                  <td className={x.stats.watertight ? "ok" : "warn"}>{x.stats.watertight ? "fechado" : "aberto"}</td>
                  <td><a href={api.fileUrl(job.id, x.print_stl)} download>STL</a></td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="muted">
            {v.cut!.info!.map((i, k) => `Corte ${k + 1}: ${i.connectors.length
              ? i.connectors.map((q) => `${q.count}× encaixe de ${q.size_mm} mm, ${q.depth_mm} mm de profundidade`).join("; ")
              : "sem encaixe"}`).join(" · ")}. Os STL já saem apoiados na mesa.
          </p>
          <div className="row">
            <a className="button primary" href={api.fileUrl(job.id, v.cut!.zip!)} download>Baixar todas as peças (ZIP)</a>
            <button onClick={() => setView("plan")}>Ajustar cortes</button>
            <button disabled={!!busy} onClick={() => run("Desfazendo cortes", async () => { await api.clearCuts(job.id, v.index); setView("plan"); })}>Desfazer cortes</button>
          </div>
        </>
      )}
      {busy && <p className="muted">{busy}…</p>}
      {err && <pre className="error">{err}</pre>}
    </div>
  );
}
