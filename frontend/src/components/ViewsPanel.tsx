import { useEffect, useState } from "react";
import { api, Job, ViewName } from "../api";

const VIEWS: { name: ViewName; label: string; hint: string }[] = [
  { name: "left", label: "Lateral esquerda", hint: "lado esquerdo do personagem: rosto virado para a esquerda da imagem" },
  { name: "back", label: "Costas", hint: "vista de trás, mesma altura da frente" },
  { name: "right", label: "Lateral direita", hint: "rosto virado para a direita da imagem" },
];
const DEFAULT_PROMPT = "high quality, 3d figurine, toy, clean studio render, consistent design";
const DEFAULT_NEG = "watermark, ugly, deformed, noisy, blurry, low contrast, extra limbs, text";

/** Vistas extras para o Hunyuan3D-2mv: geradas por IA (com prompt de correção) ou fotos reais. */
export default function ViewsPanel({ job, hasCutout, onChange }: { job: Job; hasCutout: boolean; onChange: () => Promise<unknown> }) {
  const views = job.views ?? {};
  const [aiOk, setAiOk] = useState<boolean | null>(null);
  const [want, setWant] = useState<ViewName[]>(["left", "back"]);
  const [prompt, setPrompt] = useState(DEFAULT_PROMPT);
  const [neg, setNeg] = useState(DEFAULT_NEG);
  const [seed, setSeed] = useState(42);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");

  useEffect(() => { api.health().then((h) => setAiOk(!!h.views_ai)).catch(() => setAiOk(false)); }, []);

  const run = async (label: string, fn: () => Promise<unknown>) => {
    setBusy(label); setErr("");
    try { await fn(); await onChange(); } catch (e: any) { setErr(e.message); } finally { setBusy(""); }
  };
  const generate = (s = seed) => run("Gerando vistas (1–2 min)", () => api.generateViews(job.id, { views: want, prompt, negative_prompt: neg, seed: s }));
  const n = Object.keys(views).length;

  return (
    <div className="views">
      <h4>Vistas extras {n > 0 ? `· ${n} — a geração usará o modelo multivista (2mv)` : "(opcional)"}</h4>
      <p className="muted">
        A foto de frente esconde a profundidade (ex.: um cone apontando para a câmera). Uma vista de lado ou de costas
        resolve. Use fotos reais, se o cliente tiver, ou gere por IA e corrija pelo prompt.
      </p>
      <div className="viewgrid">
        {VIEWS.map((v) => (
          <div key={v.name} className="view">
            <strong>{v.label}</strong>
            {views[v.name] ? (
              <img src={`${api.fileUrl(job.id, `view_${v.name}.png`)}?t=${views[v.name]}`} alt="" />
            ) : (
              <div className="empty muted">sem vista</div>
            )}
            <small className="muted">{v.hint}</small>
            <div className="row">
              <label className="button small">
                Enviar foto
                <input type="file" accept="image/*" hidden onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) run("Enviando", () => api.uploadView(job.id, v.name, f));
                  e.target.value = "";
                }} />
              </label>
              {views[v.name] && <button className="small" disabled={!!busy} onClick={() => run("Removendo", () => api.deleteView(job.id, v.name))}>Remover</button>}
              {aiOk && <label className="row small"><input type="checkbox" checked={want.includes(v.name)}
                onChange={(e) => setWant(e.target.checked ? [...want, v.name] : want.filter((x) => x !== v.name))} /> gerar</label>}
            </div>
          </div>
        ))}
      </div>
      {aiOk === false && (
        <p className="warn">Geração de vistas por IA indisponível (MV-Adapter não instalado). Fotos enviadas funcionam normalmente.</p>
      )}
      {aiOk && (
        <details open={n === 0}>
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
            <button className="primary" disabled={!!busy || !hasCutout || !want.length} onClick={() => generate()}>Gerar vistas</button>
            <button disabled={!!busy || !hasCutout || !want.length} onClick={() => { const s = Math.floor(Math.random() * 1e6); setSeed(s); generate(s); }}>Outra tentativa</button>
            {!hasCutout && <span className="muted">Selecione o objeto primeiro.</span>}
          </div>
          <small className="muted">Prompts em inglês funcionam melhor. As vistas geradas substituem as marcadas acima.</small>
        </details>
      )}
      {busy && <p className="muted">{busy}…</p>}
      {err && <pre className="error">{err}</pre>}
    </div>
  );
}
