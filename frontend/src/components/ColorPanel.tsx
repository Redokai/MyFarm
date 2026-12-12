import { useEffect, useMemo, useRef, useState } from "react";
import { api, Job, Material, PaletteEntry, Variant } from "../api";
import ModelViewer, { Paint } from "./ModelViewer";

const SUGGESTED = ["#F2F2F2", "#E0457B", "#1F1F1F", "#F5B700"];
const MAX = 4;

export default function ColorPanel({ job, v, onUpdated }: { job: Job; v: Variant; onUpdated: () => Promise<unknown> }) {
  const cs = v.color;
  const [labels, setLabels] = useState<Uint16Array | null>(null);
  const [palette, setPalette] = useState<PaletteEntry[]>(cs?.palette ?? [{ hex: SUGGESTED[0], material_id: null }]);
  const [slots, setSlots] = useState<number[]>(cs?.region_slots ?? []);
  const [active, setActive] = useState(Math.min(1, (cs?.palette.length ?? 1) - 1));
  const [maxRegions, setMaxRegions] = useState(cs?.params.max_regions ?? 6);
  const [materials, setMaterials] = useState<Material[]>([]);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [dirty, setDirty] = useState(false);
  const [view, setView] = useState<"paint" | "parts">("paint");
  const [explode, setExplode] = useState(0.5);
  const [resolution, setResolution] = useState(cs?.parts_resolution ?? 160);
  const saveTimer = useRef<number>();

  useEffect(() => { api.materials().then(setMaterials); }, []);
  // sincroniza com o servidor quando a variação/estado muda
  useEffect(() => {
    setPalette(cs?.palette ?? [{ hex: SUGGESTED[0], material_id: materials[0]?.id ?? null }]);
    setSlots(cs?.region_slots ?? []);
    setDirty(false);
    if (cs?.regions_bin) api.regionLabels(job.id, cs.regions_bin).then(setLabels);
    else setLabels(null);
  }, [job.id, v.index, v.stl, cs?.regions_bin, `${cs?.n_regions}|${cs?.region_area_pct?.join()}|${v.stats.size_mm.join()}`]);

  const run = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(label);
    setErr("");
    try { await fn(); await onUpdated(); } catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  };

  const detect = () => run("Detectando regiões", () => api.regions(job.id, v.index, { max_regions: maxRegions }));

  // salva a pintura automaticamente (gera o 3MF) pouco depois da última alteração
  const scheduleSave = (pal: PaletteEntry[], sl: number[]) => {
    setDirty(true);
    window.clearTimeout(saveTimer.current);
    saveTimer.current = window.setTimeout(async () => {
      try { await api.saveColors(job.id, v.index, pal, sl); setDirty(false); await onUpdated(); } catch (e: any) { setErr(e.message); }
    }, 700);
  };
  const paintRegion = (r: number, button: number) => {
    const slot = button === 2 ? 0 : active;
    if (slots[r] === slot) return;
    const ns = slots.map((s, i) => (i === r ? slot : s));
    setSlots(ns);
    scheduleSave(palette, ns);
  };
  const setColor = (i: number, patch: Partial<PaletteEntry>) => {
    const np = palette.map((c, j) => (j === i ? { ...c, ...patch } : c));
    setPalette(np);
    scheduleSave(np, slots);
  };
  const addColor = () => {
    if (palette.length >= MAX) return;
    const np = [...palette, { hex: SUGGESTED[palette.length], material_id: palette[0]?.material_id ?? materials[0]?.id ?? null }];
    setPalette(np);
    setActive(np.length - 1);
    scheduleSave(np, slots);
  };
  const removeColor = (i: number) => {
    if (palette.length <= 1) return;
    const np = palette.filter((_, j) => j !== i);
    const ns = slots.map((s) => (s === i ? 0 : s > i ? s - 1 : s));
    setPalette(np);
    setSlots(ns);
    setActive(Math.min(active, np.length - 1));
    scheduleSave(np, ns);
  };

  const paint: Paint | null = useMemo(
    () => (labels && slots.length ? { regions: labels, regionSlots: slots, palette: palette.map((p) => p.hex) } : null),
    [labels, slots, palette],
  );
  const usedSlots = new Set(slots);
  const parts = cs?.parts;
  const showParts = view === "parts" && parts && parts.length > 0;
  const partsView = useMemo(
    () => (showParts ? parts!.map((p) => ({ url: `${api.fileUrl(job.id, p.stl)}?t=${cs?.parts_zip}`, hex: p.hex })) : null),
    [showParts, parts, job.id, cs?.parts_zip],
  );

  return (
    <div className="colors">
      <div className="tabs">
        <button className={view === "paint" ? "on" : ""} onClick={() => setView("paint")}>1 · Pintar regiões (multicolor)</button>
        <button className={view === "parts" ? "on" : ""} onClick={() => setView("parts")} disabled={!cs}>2 · Peças para colar</button>
      </div>

      <ModelViewer
        url={`${api.fileUrl(job.id, v.stl)}?s=${v.stats.size_mm.join("x")}`}
        paint={paint}
        onPickRegion={view === "paint" && paint ? paintRegion : undefined}
        parts={partsView}
        explode={explode}
      />

      {view === "paint" && (
        <>
          <div className="row">
            <label>Regiões desejadas: {maxRegions}
              <input type="range" min={2} max={20} value={maxRegions} onChange={(e) => setMaxRegions(Number(e.target.value))} />
            </label>
            <button className={cs ? "" : "primary"} disabled={!!busy} onClick={detect}>{cs ? "Redetectar regiões" : "Detectar regiões"}</button>
            {cs && <span className="muted">{cs.n_regions} regiões · divisões nos vincos (onde uma parte encontra a outra)</span>}
          </div>

          {cs && (
            <>
              <div className="palette">
                {palette.map((c, i) => (
                  <div key={i} className={`swatch ${i === active ? "on" : ""}`} onClick={() => setActive(i)}>
                    <input type="color" value={c.hex} onChange={(e) => setColor(i, { hex: e.target.value.toUpperCase() })} onClick={(e) => e.stopPropagation()} />
                    <div>
                      <strong>Cor {i + 1}{i === 0 ? " (base)" : ""}</strong>
                      <select value={c.material_id ?? ""} onChange={(e) => setColor(i, { material_id: e.target.value ? Number(e.target.value) : null })} onClick={(e) => e.stopPropagation()}>
                        <option value="">— material —</option>
                        {materials.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
                      </select>
                      <small className="muted">{cs.slot_area_pct?.[i] ?? 0}% da superfície</small>
                    </div>
                    {i > 0 && <button title="Remover cor" onClick={(e) => { e.stopPropagation(); removeColor(i); }}>✕</button>}
                  </div>
                ))}
                {palette.length < MAX && <button onClick={addColor}>+ Cor ({palette.length}/{MAX})</button>}
              </div>
              <p className="muted">
                Selecione uma cor e <b>clique nas regiões</b> do modelo para pintar. Botão direito volta para a cor base.
                {dirty ? " Salvando…" : " Pintura salva."}
              </p>
              <div className="regions">
                {slots.map((s, r) => (
                  <button key={r} title={`Região ${r + 1}`} onClick={() => paintRegion(r, 0)}>
                    <i style={{ background: palette[s]?.hex }} /> R{r + 1} <small>{cs.region_area_pct[r]}%</small>
                  </button>
                ))}
              </div>
              <div className="row">
                <a className="button" href={`${api.fileUrl(job.id, cs.painted_3mf)}`} download>Baixar 3MF colorido (abre no Orca)</a>
                <span className="muted">{usedSlots.size} cor(es) em uso</span>
              </div>
            </>
          )}
        </>
      )}

      {view === "parts" && cs && (
        <>
          <p className="muted">
            Cada cor vira um sólido fechado, impresso separado e colado depois. A superfície externa é a do modelo original;
            as faces de colagem ficam no interior, na divisa entre as cores.
          </p>
          <div className="row">
            <label>Precisão do corte interno
              <select value={resolution} onChange={(e) => setResolution(Number(e.target.value))}>
                <option value={120}>Rápida</option>
                <option value={160}>Normal</option>
                <option value={240}>Fina (mais lenta)</option>
              </select>
            </label>
            <button className="primary" disabled={!!busy || usedSlots.size < 2 || dirty} onClick={() => run("Separando peças", () => api.split(job.id, v.index, resolution))}>
              {parts ? "Separar novamente" : "Separar em peças"}
            </button>
            {usedSlots.size < 2 && <span className="warn">Pinte ao menos 2 cores primeiro.</span>}
          </div>
          {parts && (
            <>
              <label>Vista explodida
                <input type="range" min={0} max={1} step={0.05} value={explode} onChange={(e) => setExplode(Number(e.target.value))} />
              </label>
              <table className="parts">
                <thead><tr><th></th><th>Peça</th><th>Material</th><th>Volume</th><th>Tamanho (mm)</th><th>Sólido</th><th></th></tr></thead>
                <tbody>
                  {parts.map((p) => (
                    <tr key={p.slot}>
                      <td><i className="dot" style={{ background: p.hex }} /></td>
                      <td>Peça {p.slot + 1}</td>
                      <td>{materials.find((m) => m.id === cs.palette[p.slot]?.material_id)?.name ?? "—"}</td>
                      <td>{p.stats.volume_cm3.toFixed(1)} cm³</td>
                      <td>{p.stats.size_mm.map((n) => n.toFixed(0)).join(" × ")}</td>
                      <td className={p.stats.watertight ? "ok" : "warn"}>{p.stats.watertight ? "fechado" : "aberto"}{p.stats.bodies > 1 ? ` · ${p.stats.bodies} corpos` : ""}</td>
                      <td><a href={api.fileUrl(job.id, p.stl)} download>STL</a></td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {cs.parts_zip && <a className="button" href={api.fileUrl(job.id, cs.parts_zip)} download>Baixar todas as peças (ZIP)</a>}
            </>
          )}
        </>
      )}
      {busy && <p className="muted">{busy}…</p>}
      {err && <pre className="error">{err}</pre>}
    </div>
  );
}
