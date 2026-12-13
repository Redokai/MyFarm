import { ReactNode } from "react";

// Parâmetros da geração 3D, usados no novo pedido e nos rascunhos/revisões.
export type GenParamsState = {
  model: string; height_mm: number; steps: number; guidance_scale: number; octree_resolution: number;
  seed: number; num_variations: number; flat_base_mm: number;
};

export const DEFAULT_GEN: GenParamsState = {
  model: "2mini", height_mm: 80, steps: 30, guidance_scale: 5, octree_resolution: 380,
  seed: 1234, num_variations: 2, flat_base_mm: 0,
};

const MODELS = [
  { key: "2mini", label: "Hunyuan3D 2mini (rápido, ~6 GB)" },
  { key: "2mini-turbo", label: "Hunyuan3D 2mini Turbo (mais rápido)" },
  { key: "2.0", label: "Hunyuan3D 2.0 (mais detalhe, ~10 GB)" },
  { key: "2.0-turbo", label: "Hunyuan3D 2.0 Turbo" },
];
const MV_MODELS = [
  { key: "2mv", label: "Hunyuan3D 2mv multivista" },
  { key: "2mv-turbo", label: "Hunyuan3D 2mv Turbo multivista (mais rápido)" },
];
export const modelLabel = (key: string) => [...MODELS, ...MV_MODELS].find((m) => m.key === key)?.label ?? key;

/** Parâmetros salvos no pedido, completados com os padrões. */
export function genFromJob(params: Record<string, any>): GenParamsState {
  const out: any = { ...DEFAULT_GEN };
  for (const k of Object.keys(DEFAULT_GEN)) if (params[k] != null) out[k] = params[k];
  return out;
}

/** Com vistas extras o servidor só usa os modelos 2mv; sem vistas, só os de uma foto. */
export function effectiveModel(model: string, hasViews: boolean): string {
  const turbo = model.includes("turbo");
  const mv = model.startsWith("2mv");
  if (hasViews) return turbo ? "2mv-turbo" : "2mv";
  return mv ? (turbo ? "2.0-turbo" : "2.0") : model;
}

export default function GenParams({ p, onChange, hasViews = false, showHeight = true, extra }: {
  p: GenParamsState; onChange: (p: GenParamsState) => void; hasViews?: boolean; showHeight?: boolean; extra?: ReactNode;
}) {
  const num = (k: keyof GenParamsState, label: string, hint: string, min: number, max: number, step = 1) => (
    <label>{label}
      <input type="number" min={min} max={max} step={step} value={Number.isNaN(p[k]) ? "" : p[k]}
        onChange={(e) => onChange({ ...p, [k]: e.target.valueAsNumber })} />
      <small className="muted">{hint}</small>
    </label>
  );
  return (
    <div className="gen-params">
      <label>Modelo de IA
        <select value={effectiveModel(p.model, hasViews)} onChange={(e) => onChange({ ...p, model: e.target.value })}>
          {(hasViews ? MV_MODELS : MODELS).map((m) => <option key={m.key} value={m.key}>{m.label}</option>)}
        </select>
        {hasViews && <small className="muted">Há vistas extras: só os modelos multivista as usam.</small>}
      </label>
      <div className="grid3">
        {showHeight && num("height_mm", "Altura final (mm)", "Tamanho da peça", 1, 2000)}
        {num("octree_resolution", "Octree res.", "Detalhe da malha, até 512; maior é mais lento", 64, 512, 16)}
        {num("steps", "Steps", "Refinamento, até 100; maior é mais lento", 1, 100)}
        {num("guidance_scale", "Guidance", "Fidelidade à imagem, 0 a 20", 0, 20, 0.5)}
        {num("num_variations", "Variações", "Quantos modelos gerar, até 6", 1, 6)}
        {num("seed", "Seed", "Mude para tentar outro resultado", 0, 4294967295)}
        {num("flat_base_mm", "Base plana (mm)", "Corte para apoiar na mesa; 0 desliga", 0, 50, 0.5)}
      </div>
      {extra}
    </div>
  );
}

/** Campo vazio vira NaN; avisa antes de enviar. */
export const genInvalid = (p: GenParamsState) => Object.values(p).some((v) => typeof v === "number" && Number.isNaN(v));
