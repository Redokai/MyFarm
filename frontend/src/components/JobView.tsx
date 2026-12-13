import { useEffect, useState } from "react";
import { api, brl, hms, Job, Material, QuoteRecord } from "../api";
import ColorPanel from "./ColorPanel";
import ModelViewer from "./ModelViewer";
import SizeEditor from "./SizeEditor";
import Selector from "./Selector";
import ViewsPanel from "./ViewsPanel";

export default function JobView({ id, onChanged }: { id: string; onChanged: () => void }) {
  const [job, setJob] = useState<Job | null>(null);
  const [sel, setSel] = useState(0);
  const [flat, setFlat] = useState(0);
  const [materials, setMaterials] = useState<Material[]>([]);
  const [q, setQ] = useState({ material_id: 0, quantity: 1, infill_pct: 15, supports: true, use_slicer: true, mode: "single" });
  const [tab, setTab] = useState<"model" | "colors">("model");
  const [viewsBusy, setViewsBusy] = useState(false);
  const [hasCut, setHasCut] = useState<boolean | null>(null);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  const [stamp, setStamp] = useState(0);
  const [pollKey, setPollKey] = useState(0);

  const load = async () => {
    const j = await api.job(id);
    setJob(j);
    return j;
  };

  useEffect(() => {
    let timer: number | undefined;
    setErr("");
    const tick = async () => {
      const j = await load().catch(() => null);
      if (j && (j.status === "queued" || j.status === "running")) timer = window.setTimeout(tick, 1500);
      else if (j) {
        setSel(j.selected);
        setFlat(Number(j.params.flat_base_mm ?? 0));
        onChanged();
      }
    };
    tick();
    Promise.all([api.materials(), api.settings()]).then(([ms, s]) => {
      setMaterials(ms);
      setQ((o) => ({ ...o, material_id: ms[0]?.id ?? 0, infill_pct: s.slicer.infill_pct ?? 15, supports: s.slicer.supports ?? true }));
    });
    return () => window.clearTimeout(timer);
  }, [id, pollKey]);

  if (!job) return <div className="panel">Carregando…</div>;

  const v = job.variants[sel];
  const mcOk = !!v?.color && v.color.used_slots.length > 1;
  const partsOk = !!v?.color?.parts?.length;
  const mode = q.mode === "multicolor" && !mcOk ? "single" : q.mode === "parts" && !partsOk ? "single" : q.mode;

  const run = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(label);
    setErr("");
    try { await fn(); await load(); } catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  };

  return (
    <div className="job">
      <div className="panel">
        <div className="head">
          <h2>{job.customer || "Sem cliente"} <small>#{job.id}</small></h2>
          <span className={`badge ${job.status}`}>{job.status}</span>
        </div>
        {job.notes && <p className="muted">{job.notes}</p>}

        {(job.status === "queued" || job.status === "running") && (
          <div className="progress">
            <div style={{ width: `${Math.round(job.progress * 100)}%` }} />
            <span>{job.message} — {Math.round(job.progress * 100)}%</span>
          </div>
        )}
        {(job.status === "queued" || job.status === "running") && (
          <div className="row cancel-row">
            <button className="danger" disabled={job.message === "Cancelando…"} onClick={async () => {
              try { await api.cancelJob(job.id); await load(); } catch (e: any) { setErr(e.message); }
            }}>{job.message === "Cancelando…" ? "Cancelando…" : "Cancelar geração"}</button>
          </div>
        )}
        {job.status === "error" && <pre className="error">{job.error}</pre>}
        {job.status === "draft" && <Selector job={job} onSelection={setHasCut} blocked={viewsBusy ? "Aguarde a geração das vistas terminar." : ""} onStarted={() => { setPollKey((k) => k + 1); onChanged(); }} />}
        {job.status === "draft" && <ViewsPanel job={job} hasCutout={hasCut ?? !!job.params.selection} onChange={load} onGenerating={setViewsBusy} />}

        {job.kind === "ai" && job.status !== "draft" && (
          <div className="thumbs">
            <figure><img src={api.fileUrl(job.id, "input.png")} alt="" /><figcaption>Original</figcaption></figure>
            {job.status === "done" && <figure><img src={api.fileUrl(job.id, "input_nobg.png")} alt="" /><figcaption>{job.params.selection ? "Objeto selecionado" : "Sem fundo"}</figcaption></figure>}
          </div>
        )}

        {job.status === "done" && v && (
          <>
            {job.variants.length > 1 && (
              <div className="tabs">
                {job.variants.map((x) => (
                  <button key={x.index} className={x.index === sel ? "on" : ""} onClick={() => setSel(x.index)}>
                    Variação {x.index + 1} {x.seed != null && <small>seed {x.seed}</small>}
                  </button>
                ))}
              </div>
            )}
            <div className="tabs">
              <button className={tab === "model" ? "on" : ""} onClick={() => setTab("model")}>Modelo e dimensões</button>
              <button className={tab === "colors" ? "on" : ""} onClick={() => setTab("colors")}>
                Cores {v.color ? `(${v.color.used_slots.length})` : ""}
              </button>
            </div>
            {tab === "colors" ? (
              <ColorPanel job={job} v={v} onUpdated={load} />
            ) : (
              <ModelViewer
                url={`${api.fileUrl(job.id, v.stl)}?t=${stamp}`}
                paint={null}
              />
            )}
            <div className="stats">
              <span>{v.stats.size_mm.map((n) => n.toFixed(1)).join(" × ")} mm</span>
              <span>{v.stats.volume_cm3.toFixed(1)} cm³</span>
              <span>{v.stats.faces.toLocaleString("pt-BR")} faces</span>
              <span className={v.stats.watertight ? "ok" : "warn"}>{v.stats.watertight ? "Fechada (watertight)" : "Não fechada"}</span>
              {v.stats.bodies > 1 && <span className="warn">{v.stats.bodies} corpos</span>}
              {job.kind === "ai" && <span>IA: {job.gen_seconds}s · {job.peak_vram_gb} GB VRAM</span>}
            </div>
            {tab === "model" && <div className="row">
              <SizeEditor
                key={`${sel}-${v.stats.size_mm.join("x")}`}
                current={v.stats.size_mm}
                busy={!!busy}
                onApply={(size_mm) => run("Redimensionando", async () => {
                  await api.reprocess(job.id, sel, { size_mm, flat_base_mm: flat });
                  setStamp(Date.now());
                })}
                onResetProportions={(height_mm) => run("Restaurando proporções", async () => {
                  await api.reprocess(job.id, sel, { height_mm, flat_base_mm: flat });
                  setStamp(Date.now());
                })}
              />
              <label>Base plana (mm)<input type="number" step={0.5} value={flat} onChange={(e) => setFlat(Number(e.target.value))} /></label>
              <a className="button" href={api.fileUrl(job.id, v.stl)} download>Baixar STL</a>
              {job.kind === "ai" && (
                <button disabled={!!busy} onClick={() => run("Regenerando", async () => {
                  const n = await api.regenerate(job.id, { seed: Math.floor(Math.random() * 1e6) });
                  window.location.hash = n.id;
                })}>Gerar novas variações</button>
              )}
            </div>}
            {tab === "model" && v.color && v.color.used_slots.length > 1 && (
              <p className="muted">A pintura em {v.color.used_slots.length} cores acompanha o redimensionamento.</p>
            )}
          </>
        )}
        {busy && <p className="muted">{busy}…</p>}
        {err && <pre className="error">{err}</pre>}
      </div>

      {job.status === "done" && v && (
        <div className="panel">
          <h2>Orçamento</h2>
          <div className="tabs">
            <button className={mode === "single" ? "on" : ""} onClick={() => setQ({ ...q, mode: "single" })}>Cor única</button>
            <button className={mode === "multicolor" ? "on" : ""} disabled={!mcOk} title={mcOk ? "" : "Pinte 2+ cores na aba Cores"} onClick={() => setQ({ ...q, mode: "multicolor" })}>
              Multicolor ({v.color?.used_slots.length ?? 0} cores, troca automática)
            </button>
            <button className={mode === "parts" ? "on" : ""} disabled={!partsOk} title={partsOk ? "" : "Separe as peças na aba Cores"} onClick={() => setQ({ ...q, mode: "parts" })}>
              Peças separadas ({v.color?.parts?.length ?? 0}) + colagem
            </button>
          </div>
          <div className="grid3">
            <label>{mode === "single" ? "Material" : "Material padrão (cores sem material)"}
              <select value={q.material_id} onChange={(e) => setQ({ ...q, material_id: Number(e.target.value) })}>
                {materials.map((m) => <option key={m.id} value={m.id}>{m.name} — {brl(m.cost_per_kg)}/kg{m.orca_filament ? "" : " (sem perfil Orca)"}</option>)}
              </select>
            </label>
            <label>Quantidade<input type="number" min={1} value={q.quantity} onChange={(e) => setQ({ ...q, quantity: Number(e.target.value) })} /></label>
            <label>Preenchimento (%)<input type="number" value={q.infill_pct} onChange={(e) => setQ({ ...q, infill_pct: Number(e.target.value) })} /></label>
          </div>
          <div className="row">
            <label className="row"><input type="checkbox" checked={q.supports} onChange={(e) => setQ({ ...q, supports: e.target.checked })} /> Suportes</label>
            <label className="row"><input type="checkbox" checked={q.use_slicer} onChange={(e) => setQ({ ...q, use_slicer: e.target.checked })} /> Fatiar com OrcaSlicer</label>
            <button className="primary" disabled={!!busy} onClick={() => run("Fatiando e calculando", () => api.quote(job.id, { ...q, mode, variant: sel }))}>Calcular orçamento</button>
          </div>
          {(job.quotes ?? []).map((r) => <QuoteCard key={r.id} r={r} job={job} />)}
        </div>
      )}
    </div>
  );
}

function QuoteCard({ r, job }: { r: QuoteRecord; job: Job }) {
  const x = r.result;
  const text = [
    `Orçamento — ${job.customer || "cliente"}`,
    `Peça: ${job.image_name} (variação ${r.variant + 1})`,
    `Material: ${r.inputs.material} · Quantidade: ${r.inputs.quantity}`,
    ...(r.inputs.mode === "multicolor" ? ["Impressão multicolorida (troca automática de filamento)"] : []),
    ...(r.inputs.mode === "parts" ? [`Peças impressas separadamente por cor e coladas (${r.slice.parts?.length ?? 0} peças)`] : []),
    `Tempo estimado de impressão: ${hms(r.slice.print_time_s * (r.inputs.quantity as number))}`,
    `Valor unitário: ${brl(x.unit_price)}`,
    `Total: ${brl(x.total)}`,
  ].join("\n");
  return (
    <div className="quote">
      <div className="head">
        <strong>{brl(x.total)}</strong>
        <small>{new Date(r.created_at).toLocaleString("pt-BR")} · var. {r.variant + 1} · {r.inputs.material} × {r.inputs.quantity} · {r.slice.source === "orca" ? "OrcaSlicer" : "estimativa"}{r.inputs.mode && r.inputs.mode !== "single" ? ` · ${r.inputs.mode === "parts" ? "peças separadas" : "multicolor"}` : ""}</small>
      </div>
      <table>
        <tbody>
          <tr><td>Filamento</td><td>{x.grams} g{r.slice.per_filament_g ? ` (${r.slice.per_filament_g.map((g) => g.toFixed(1)).join(" + ")})` : ""}</td><td>{brl(x.material)}</td></tr>
          {r.slice.tool_changes != null && r.slice.tool_changes > 0 && <tr><td>Trocas de cor</td><td>{r.slice.tool_changes}× (tempo e purga já incluídos)</td><td></td></tr>}
          <tr><td>Máquina</td><td>{hms(x.hours * 3600)}</td><td>{brl(x.machine)}</td></tr>
          <tr><td>Energia</td><td></td><td>{brl(x.energy)}</td></tr>
          <tr><td>Mão de obra</td><td></td><td>{brl(x.labor)}</td></tr>
          {x.ai_fee > 0 && <tr><td>Modelagem IA</td><td></td><td>{brl(x.ai_fee)}</td></tr>}
          <tr><td>Subtotal</td><td></td><td>{brl(x.subtotal)}</td></tr>
          <tr><td>Margem</td><td></td><td>{brl(x.margin)}</td></tr>
          <tr className="total"><td>Total{x.minimum_applied ? " (mínimo)" : ""}</td><td>{brl(x.unit_price)}/un</td><td>{brl(x.total)}</td></tr>
        </tbody>
      </table>
      {r.slice.parts && (
        <table className="parts">
          <tbody>
            {r.slice.parts.map((p, n) => (
              <tr key={n}>
                <td><i className="dot" style={{ background: p.hex }} /> Peça {p.slot + 1}</td>
                <td>{p.material}</td><td>{p.g.toFixed(1)} g</td><td>{hms(p.print_time_s)}</td>
                <td>{p.gcode && <a href={`/api/jobs/${job.id}/quotes/${r.id}/gcode/${n}`}>G-code</a>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {r.slice.slicer_error && <details><summary className="warn">OrcaSlicer falhou — usada estimativa</summary><pre>{r.slice.slicer_error}</pre></details>}
      <div className="row">
        <button onClick={() => navigator.clipboard.writeText(text)}>Copiar texto para o cliente</button>
        {r.slice.gcode && <a className="button" href={`/api/jobs/${job.id}/quotes/${r.id}/gcode`}>Baixar G-code</a>}
      </div>
    </div>
  );
}
