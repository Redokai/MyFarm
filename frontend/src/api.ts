export type MeshStats = {
  vertices: number;
  faces: number;
  watertight: boolean;
  volume_cm3: number;
  area_cm2: number;
  size_mm: [number, number, number];
  bodies: number;
};
export type Variant = { index: number; seed: number | null; stl: string; stats: MeshStats };
export type QuoteResult = {
  material: number; machine: number; energy: number; labor: number; ai_fee: number;
  subtotal: number; margin: number; total: number; unit_price: number;
  minimum_applied: boolean; hours: number; grams: number;
};
export type QuoteRecord = {
  id: number; job_id: string; created_at: string; variant: number;
  inputs: { material: string; quantity: number; [k: string]: unknown };
  slice: { source: string; print_time_s: number; filament_g: number; gcode?: string; slicer_error?: string };
  result: QuoteResult;
};
export type Job = {
  id: string; created_at: string; kind: "ai" | "stl";
  status: "draft" | "queued" | "running" | "done" | "error";
  progress: number; message: string; customer: string; notes: string; image_name: string;
  params: Record<string, any>; variants: Variant[]; selected: number;
  gen_seconds: number; peak_vram_gb: number; error: string;
  quotes?: QuoteRecord[];
};
export type Selection = { points: [number, number, number][]; box: number[] | null; area_pct: number; stamp: number };
export type Detection = { box: number[]; score: number; label: string };
export type Material = { id?: number; name: string; orca_filament: string; cost_per_kg: number; density: number; active: boolean };
export type Rates = Record<string, number>;
export type SlicerCfg = { machine: string; process: string; infill_pct: number; supports: boolean };

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail ?? msg; } catch { /* ignore */ }
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return r.json();
}
const json = (method: string, body: unknown): RequestInit => ({
  method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});

export const api = {
  health: () => req<any>("/api/health"),
  jobs: () => req<Job[]>("/api/jobs"),
  job: (id: string) => req<Job>(`/api/jobs/${id}`),
  createJob: (image: File, params: object, customer: string, notes: string) => {
    const f = new FormData();
    f.append("image", image);
    f.append("params", JSON.stringify(params));
    f.append("customer", customer);
    f.append("notes", notes);
    return req<Job>("/api/jobs", { method: "POST", body: f });
  },
  createDraft: (image: File, params: object, customer: string, notes: string) => {
    const f = new FormData();
    f.append("image", image);
    f.append("params", JSON.stringify(params));
    f.append("customer", customer);
    f.append("notes", notes);
    return req<Job>("/api/jobs/draft", { method: "POST", body: f });
  },
  detect: (id: string, text: string) =>
    req<{ query: string; detections: Detection[]; selection?: Selection }>(`/api/jobs/${id}/detect`, json("POST", { text })),
  segment: (id: string, points: [number, number, number][], box: number[] | null) =>
    req<{ selection: Selection | null }>(`/api/jobs/${id}/segment`, json("POST", { points, box })),
  start: (id: string, body: object = {}) => req<Job>(`/api/jobs/${id}/start`, json("POST", body)),
  createStlJob: (stl: File, height_mm: number, customer: string) => {
    const f = new FormData();
    f.append("stl", stl);
    f.append("height_mm", String(height_mm || 0));
    f.append("customer", customer);
    return req<Job>("/api/jobs/stl", { method: "POST", body: f });
  },
  deleteJob: (id: string) => req(`/api/jobs/${id}`, { method: "DELETE" }),
  reprocess: (id: string, i: number, body: object) => req<Job>(`/api/jobs/${id}/variants/${i}/reprocess`, json("POST", body)),
  regenerate: (id: string, body: object) => req<Job>(`/api/jobs/${id}/regenerate`, json("POST", body)),
  quote: (id: string, body: object) => req<QuoteRecord>(`/api/jobs/${id}/quote`, json("POST", body)),
  settings: () => req<{ rates: Rates; slicer: SlicerCfg }>("/api/settings"),
  saveSettings: (body: object) => req<{ rates: Rates; slicer: SlicerCfg }>("/api/settings", json("PUT", body)),
  profiles: (reload = false) => req<{ user_dir: string; machine: string[]; process: string[]; filament: string[] }>(`/api/orca/profiles?reload=${reload}`),
  materials: () => req<Material[]>("/api/materials"),
  saveMaterial: (m: Material) => req<Material>("/api/materials", json("POST", m)),
  deleteMaterial: (id: number) => req(`/api/materials/${id}`, { method: "DELETE" }),
  fileUrl: (id: string, name: string) => `/api/jobs/${id}/files/${name}`,
};

export const brl = (v: number) => v.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
export const hms = (s: number) => {
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return h ? `${h}h ${m}min` : `${m}min`;
};
