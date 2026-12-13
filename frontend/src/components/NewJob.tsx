import { useState } from "react";
import { api, Job } from "../api";

const MODELS = [
  { key: "2mini", label: "Hunyuan3D 2mini (rápido, ~6 GB)" },
  { key: "2mini-turbo", label: "Hunyuan3D 2mini Turbo (mais rápido)" },
  { key: "2.0", label: "Hunyuan3D 2.0 (mais detalhe, ~10 GB)" },
  { key: "2.0-turbo", label: "Hunyuan3D 2.0 Turbo" },
];

export default function NewJob({ onCreated }: { onCreated: (j: Job) => void }) {
  const [mode, setMode] = useState<"image" | "stl">("image");
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<string>("");
  const [customer, setCustomer] = useState("");
  const [notes, setNotes] = useState("");
  const [p, setP] = useState({
    model: "2mini", height_mm: 80, steps: 30, guidance_scale: 5, octree_resolution: 380,
    seed: 1234, num_variations: 2, flat_base_mm: 0, remove_background: true, multiview: false,
  });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const set = (k: string, v: any) => setP((o) => ({ ...o, [k]: v }));

  const pick = (f: File | null) => {
    setFile(f);
    setPreview(f && mode === "image" ? URL.createObjectURL(f) : "");
  };

  const submit = async () => {
    if (!file) return;
    setBusy(true);
    setErr("");
    try {
      const j = mode === "image"
        ? await api.createDraft(file, p, customer, notes)
        : await api.createStlJob(file, p.height_mm, customer);
      onCreated(j);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  const num = (k: keyof typeof p, step = 1) => (
    <input type="number" step={step} value={p[k] as number} onChange={(e) => set(k, Number(e.target.value))} />
  );

  return (
    <div className="panel">
      <h2>Novo pedido</h2>
      <div className="tabs">
        <button className={mode === "image" ? "on" : ""} onClick={() => { setMode("image"); pick(null); }}>A partir de imagem (IA)</button>
        <button className={mode === "stl" ? "on" : ""} onClick={() => { setMode("stl"); pick(null); }}>Já tenho o STL/3MF/OBJ</button>
      </div>

      <div
        className="drop"
        onDragOver={(e) => e.preventDefault()}
        onDrop={(e) => { e.preventDefault(); pick(e.dataTransfer.files[0] ?? null); }}
      >
        {preview ? <img src={preview} alt="" /> : <span>{file ? file.name : "Arraste o arquivo aqui ou clique"}</span>}
        <input type="file" accept={mode === "image" ? "image/*" : ".stl,.obj,.3mf,.ply,.glb"} onChange={(e) => pick(e.target.files?.[0] ?? null)} />
      </div>

      <div className="grid2">
        <label>Cliente<input value={customer} onChange={(e) => setCustomer(e.target.value)} /></label>
        <label>Altura final (mm){num("height_mm")}</label>
      </div>
      {mode === "image" && (
        <>
          <label>Observações<textarea rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} /></label>
          <label>Modelo de IA
            <select value={p.model} onChange={(e) => set("model", e.target.value)}>
              {MODELS.map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}
            </select>
          </label>
          <label className="row check">
            <input type="checkbox" checked={p.multiview} onChange={(e) => set("multiview", e.target.checked)} />
            <span><strong>Multivista</strong> — gerar também vistas de lado e de costas por IA, que você aprova antes do 3D.
              Mais fiel em profundidade (ex.: sutiã cônico, nariz, laços); +~4 min. O 3D passa a usar o modelo 2mv.</span>
          </label>
          <details>
            <summary>Parâmetros avançados (mesmos do ComfyUI)</summary>
            <div className="grid3">
              <label>Variações{num("num_variations")}</label>
              <label>Seed{num("seed")}</label>
              <label>Steps{num("steps")}</label>
              <label>Guidance{num("guidance_scale", 0.5)}</label>
              <label>Octree res.{num("octree_resolution", 16)}</label>
              <label>Base plana (mm){num("flat_base_mm", 0.5)}</label>
            </div>
            <label className="row"><input type="checkbox" checked={p.remove_background} onChange={(e) => set("remove_background", e.target.checked)} /> Remover fundo automaticamente</label>
          </details>
        </>
      )}
      {err && <p className="error">{err}</p>}
      <button className="primary" disabled={!file || busy} onClick={submit}>
        {busy ? "Enviando…" : mode === "image" ? "Continuar: selecionar objeto" : "Carregar modelo"}
      </button>
    </div>
  );
}
