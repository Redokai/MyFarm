import { useEffect, useState } from "react";
import { api, Job, pendingViews, ViewMeta, ViewName, ViewsProgress } from "../api";

const VIEWS: { name: ViewName; label: string; hint: string }[] = [
  { name: "left", label: "Lateral esquerda", hint: "lado esquerdo do personagem: rosto virado para a esquerda da imagem" },
  { name: "back", label: "Costas", hint: "vista de trás, mesma altura da frente" },
  { name: "right", label: "Lateral direita", hint: "rosto virado para a direita da imagem" },
];
const DEFAULT_PROMPT = "high quality, 3d figurine, toy, clean studio render, consistent design";
const DEFAULT_NEG = "watermark, ugly, deformed, noisy, blurry, low contrast, extra limbs, text";

/** Vistas extras para o Hunyuan3D-2mv: geradas por IA (com prompt de correção) ou fotos reais. */
export default function ViewsPanel({ job, hasCutout, onChange, onGenerating }: {
  job: Job; hasCutout: boolean; onChange: () => Promise<unknown>; onGenerating?: (running: boolean) => void;
}) {
  const views = job.views ?? {};
  const [aiOk, setAiOk] = useState<boolean | null>(null);
  const meta = (job.params.views_meta ?? {}) as Partial<Record<ViewName, ViewMeta>>;
  // retoma o último prompt usado, para corrigir em vez de reescrever
  const last = Object.values(meta).find((m) => m?.source === "ai" && m.prompt);
  const [want, setWant] = useState<ViewName[]>(() => {
    const ai = (Object.keys(views) as ViewName[]).filter((k) => meta[k]?.source === "ai");
    return Object.keys(views).length ? ai : ["left", "back"];
  });
  const [prompt, setPrompt] = useState(last?.prompt ?? DEFAULT_PROMPT);
  const [neg, setNeg] = useState(last?.negative_prompt ?? DEFAULT_NEG);
  const [seed, setSeed] = useState(last?.seed ?? 42);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");

  const [prog, setProg] = useState<ViewsProgress>({ running: false });
  const [watch, setWatch] = useState(0);

  useEffect(() => { api.health().then((h) => setAiOk(!!h.views_ai)).catch(() => setAiOk(false)); }, []);

  // loader: acompanha a geração (também se a página foi recarregada no meio dela)
  useEffect(() => {
    let alive = true;
    let wasRunning = false;
    const tick = async () => {
      try {
        const p = await api.viewsProgress(job.id);
        if (!alive) return;
        setProg(p);
        if (p.running) wasRunning = true;
        else if (wasRunning) { wasRunning = false; await onChange(); }
      } catch { /* servidor ocupado: tenta de novo */ }
    };
    tick();
    const t = window.setInterval(tick, 1000);
    return () => { alive = false; window.clearInterval(t); };
  }, [job.id, watch]);

  const run = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(label); setErr("");
    try { await fn(); await onChange(); } catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  };
  const generate = (s = seed) => {
    setProg({ running: true, stage: "queue", step: 0, total: 40, elapsed: 0, views: want });
    setWatch((w) => w + 1);
    return run("", () => api.generateViews(job.id, { views: want, prompt, negative_prompt: neg, seed: s }));
  };
  const generating = prog.running;
  useEffect(() => { onGenerating?.(generating); }, [generating]);
  const n = Object.keys(views).length;
  const pending = pendingViews(job);
  const reject = (name: ViewName) => run("Rejeitando", async () => {
    await api.deleteView(job.id, name);
    if (!want.includes(name)) setWant([...want, name]);
  });
  const acceptAll = () => run("Aceitando", async () => { for (const v of pending) await api.acceptView(job.id, v); });

  return (
    <div className="views" id="views">
      <h4>Vistas extras {n > 0 ? `· ${n} — a geração usará o modelo multivista (2mv)` : "(opcional)"}</h4>
      <p className="muted">
        A foto de frente esconde a profundidade (ex.: um cone apontando para a câmera). Uma vista de lado ou de costas
        resolve. Use fotos reais, se o cliente tiver, ou gere por IA e corrija pelo prompt.
      </p>
      <div className="viewgrid">
        {VIEWS.map((v) => (
          <div key={v.name} className={`view ${meta[v.name]?.status === "pending" ? "pending" : ""}`}>
            <strong>
              {v.label}{" "}
              {views[v.name] && (meta[v.name]?.status === "pending"
                ? <span className="badge warn">aguardando aceite</span>
                : <span className="badge ok">{meta[v.name]?.source === "ai" ? "IA · aceita" : "foto"}</span>)}
            </strong>
            {generating && prog.views?.includes(v.name) ? (
              <div className="empty loading"><span className="spinner" /><small>gerando…</small></div>
            ) : views[v.name] ? (
              <img src={`${api.fileUrl(job.id, `view_${v.name}.png`)}?t=${views[v.name]}`} alt="" />
            ) : (
              <div className="empty muted">sem vista</div>
            )}
            <small className="muted">{v.hint}</small>
            {views[v.name] && meta[v.name]?.status === "pending" && (
              <div className="row">
                <button className="primary small" disabled={!!busy} onClick={() => run("Aceitando", () => api.acceptView(job.id, v.name))}>Aceitar</button>
                <button className="small" disabled={!!busy} onClick={() => reject(v.name)}>Rejeitar</button>
              </div>
            )}
            <div className="row">
              <label className="button small">
                Enviar foto
                <input type="file" accept="image/*" hidden onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) run("Enviando", () => api.uploadView(job.id, v.name, f));
                  e.target.value = "";
                }} />
              </label>
              {views[v.name] && <a className="button small" href={api.fileUrl(job.id, `view_${v.name}.png`)} download title="Edite em um programa de imagem e devolva com “Enviar foto”">Baixar</a>}
              {views[v.name] && meta[v.name]?.status !== "pending" &&
                <button className="small" disabled={!!busy} onClick={() => run("Removendo", () => api.deleteView(job.id, v.name))}>Remover</button>}
              {aiOk && <label className="row small"><input type="checkbox" checked={want.includes(v.name)}
                onChange={(e) => setWant(e.target.checked ? [...want, v.name] : want.filter((x) => x !== v.name))} /> gerar</label>}
            </div>
          </div>
        ))}
      </div>
      {generating && <ViewsLoader p={prog} onCancel={async () => {
        setProg((o) => ({ ...o, cancelling: true }));
        await api.cancelViews(job.id).catch((e) => setErr(e.message));
      }} />}
      {!generating && pending.length > 0 && (
        <div className="row approval">
          <span className="warn">
            {pending.length} vista(s) gerada(s) aguardando sua revisão. Confira se as laterais estão em perfil e se os
            detalhes batem com a foto. Para corrigir, rejeite, ajuste o prompt abaixo e gere de novo só as rejeitadas.
          </span>
          <button className="primary" disabled={!!busy} onClick={acceptAll}>Aceitar todas</button>
        </div>
      )}
      {aiOk === false && (
        <p className="warn">Geração de vistas por IA indisponível (MV-Adapter não instalado). Fotos enviadas funcionam normalmente.</p>
      )}
      {aiOk && (
        <details open={n === 0 || !!job.params.revised_from || pending.length > 0 || want.some((w) => !views[w])}>
          <summary>Gerar vistas por IA (MV-Adapter)</summary>
          <label>Prompt — descreva o que a frente não mostra
            <textarea rows={2} value={prompt} onChange={(e) => setPrompt(e.target.value)}
              placeholder="ex.: pointed cone bra seen in profile, cones pointing forward" />
          </label>
          <label>Prompt negativo
            <textarea rows={2} value={neg} onChange={(e) => setNeg(e.target.value)} />
          </label>
          <div className="row">
            <label>Seed<input type="number" value={seed} onChange={(e) => setSeed(Number(e.target.value))} /></label>
            <button className="primary" disabled={!!busy || generating || !hasCutout || !want.length} onClick={() => generate()}>Gerar vistas</button>
            <button disabled={!!busy || generating || !hasCutout || !want.length} onClick={() => { const s = Math.floor(Math.random() * 1e6); setSeed(s); generate(s); }}>Outra tentativa</button>
            {hasCutout && !want.length && <span className="muted">Marque “gerar” em pelo menos uma vista.</span>}
            {!hasCutout && <span className="muted">Selecione o objeto primeiro.</span>}
          </div>
          <small className="muted">
            Prompts em inglês funcionam melhor. Só as vistas marcadas em “gerar” são substituídas (~4 min na 5070 Ti);
            elas voltam como “aguardando aceite”.
          </small>
        </details>
      )}
      {busy && !generating && <p className="muted">{busy}…</p>}
      {err && <pre className="error">{err}</pre>}
    </div>
  );
}

const STAGES: Record<string, string> = {
  queue: "Aguardando a GPU (outra geração em andamento)",
  load: "Carregando o modelo de vistas (SDXL + MV-Adapter)",
  encode: "Preparando o prompt",
  denoise: "Gerando as vistas",
  decode: "Finalizando as imagens",
};

function ViewsLoader({ p, onCancel }: { p: ViewsProgress; onCancel: () => void }) {
  const total = p.total || 40;
  const step = p.step || 0;
  // carregar o modelo pesa ~20% do tempo; os passos de difusão, o resto
  const pct = p.stage === "denoise" || p.stage === "decode" ? 20 + (80 * step) / total : p.stage === "encode" ? 18 : p.stage === "load" ? 8 : 2;
  const elapsed = p.elapsed || 0;
  const eta = pct > 25 ? Math.max(0, (elapsed / pct) * (100 - pct)) : null;
  const fmt = (s: number) => (s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.round(s)} s`);
  return (
    <div className="views-loader" role="status" aria-live="polite">
      <span className="spinner" />
      <div className="grow">
        <strong>{p.cancelling ? "Cancelando…" : STAGES[p.stage || "queue"]}</strong>
        <div className="bar"><i style={{ width: `${pct}%` }} /></div>
        <small className="muted">
          {p.stage === "denoise" || p.stage === "decode" ? `Passo ${step}/${total} · ` : ""}
          {fmt(elapsed)} decorridos{eta != null ? ` · ~${fmt(eta)} restantes` : ""}
          {p.views?.length ? ` · ${p.views.length} vista(s)` : ""}
        </small>
      </div>
      <button className="small" disabled={p.cancelling} onClick={onCancel}>{p.cancelling ? "Cancelando…" : "Cancelar"}</button>
    </div>
  );
}
