export type MeshStats = {
  vertices: number;
  faces: number;
  watertight: boolean;
  volume_cm3: number;
  area_cm2: number;
  size_mm: [number, number, number];
  bodies: number;
};
export type PaletteEntry = { hex: string; material_id: number | null };
export type ColorPart = { slot: number; stl: string; hex: string; stats: MeshStats };
export type ColorState = {
  params: { max_regions: number; min_area_pct: number; scale_pct: number };
  n_regions: number;
  region_area_pct: number[];
  regions_bin: string;
  palette: PaletteEntry[];
  region_slots: number[];
  used_slots: number[];
  slot_area_pct: number[];
  painted_3mf: string;
  parts?: ColorPart[];
  parts_zip?: string;
  parts_resolution?: number;
};
export type CutSpec = {
  axis: "x" | "y" | "z"; pos: number; tilt_a: number; tilt_b: number; keep: number[];
  connector: "none" | "cube" | "cone" | "trapezoid"; size_mm: number; depth_mm: number; count: number; clearance_mm: number; swap: boolean;
};
export type CutPreview = {
  origin: number[]; u: number[]; v: number[]; normal: number[];
  islands: { index: number; area_mm2: number; outer: [number, number][][]; holes: [number, number][][] }[];
};
export type CutState = {
  specs: CutSpec[];
  parts?: { slot: number; stl: string; print_stl: string; hex: string; reoriented: boolean; stats: MeshStats }[];
  info?: { connectors: { count: number; size_mm: number; depth_mm: number }[]; crumbs: number }[];
  warnings?: string[]; zip?: string; stamp?: number;
};
export type Variant = { index: number; seed: number | null; stl: string; stats: MeshStats; color?: ColorState; cut?: CutState };
export type QuoteResult = {
  material: number; machine: number; energy: number; labor: number; ai_fee: number;
  subtotal: number; margin: number; total: number; unit_price: number;
  minimum_applied: boolean; hours: number; grams: number;
};
export type QuoteRecord = {
  id: number; job_id: string; created_at: string; variant: number;
  inputs: { material: string; quantity: number; mode?: string; [k: string]: unknown };
  slice: {
    source: string; print_time_s: number; filament_g: number; gcode?: string; slicer_error?: string; profile_warning?: string; mode?: string;
    per_filament_g?: number[]; tool_changes?: number;
    parts?: { slot: number; hex: string; material: string; g: number; print_time_s: number; source: string; gcode: string | null }[];
  };
  result: QuoteResult;
};
export type Job = {
  id: string; created_at: string; kind: "ai" | "stl";
  status: "draft" | "queued" | "running" | "done" | "error";
  progress: number; message: string; customer: string; notes: string; image_name: string;
  params: Record<string, any>; variants: Variant[]; selected: number;
  gen_seconds: number; peak_vram_gb: number; error: string;
  quotes?: QuoteRecord[];
  views?: Partial<Record<ViewName, number>>;
};
export type ViewName = "left" | "back" | "right";
export type ViewsProgress = { running: boolean; stage?: "queue" | "load" | "encode" | "denoise" | "decode"; step?: number; total?: number; elapsed?: number; views?: ViewName[]; cancelling?: boolean };
export type ViewMeta = { source: "ai" | "photo"; status: "pending" | "accepted"; prompt?: string; negative_prompt?: string; seed?: number };
export const pendingViews = (job: Job): ViewName[] =>
  (Object.keys(job.views ?? {}) as ViewName[]).filter((n) => (job.params.views_meta?.[n] as ViewMeta | undefined)?.status === "pending");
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
  uploadView: (id: string, name: ViewName, image: File) => {
    const f = new FormData();
    f.append("image", image);
    return req<Partial<Record<ViewName, number>>>(`/api/jobs/${id}/views/${name}`, { method: "POST", body: f });
  },
  viewsProgress: (id: string) => req<ViewsProgress>(`/api/jobs/${id}/views-progress`),
  cancelViews: (id: string) => req<{ ok: boolean; running: boolean }>(`/api/jobs/${id}/views-cancel`, { method: "POST" }),
  acceptView: (id: string, name: ViewName) => req<Partial<Record<ViewName, number>>>(`/api/jobs/${id}/views/${name}/accept`, { method: "POST" }),
  deleteView: (id: string, name: ViewName) => req<Partial<Record<ViewName, number>>>(`/api/jobs/${id}/views/${name}`, { method: "DELETE" }),
  generateViews: (id: string, body: { views: ViewName[]; prompt: string; negative_prompt: string; seed: number }) =>
    req<{ views: Partial<Record<ViewName, number>> }>(`/api/jobs/${id}/generate-views`, json("POST", body)),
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
  cancelJob: (id: string) => req<{ ok: boolean }>(`/api/jobs/${id}/cancel`, { method: "POST" }),
  revise: (id: string) => req<Job>(`/api/jobs/${id}/revise`, { method: "POST" }),
  regenerate: (id: string, body: object) => req<Job>(`/api/jobs/${id}/regenerate`, json("POST", body)),
  regions: (id: string, i: number, body: object) => req<Variant>(`/api/jobs/${id}/variants/${i}/regions`, json("POST", body)),
  saveColors: (id: string, i: number, palette: PaletteEntry[], region_slots: number[]) =>
    req<Variant>(`/api/jobs/${id}/variants/${i}/colors`, json("PUT", { palette, region_slots })),
  split: (id: string, i: number, resolution: number) => req<Variant>(`/api/jobs/${id}/variants/${i}/split`, json("POST", { resolution })),
  previewCuts: (id: string, i: number, cuts: CutSpec[]) => req<{ cuts: CutPreview[] }>(`/api/jobs/${id}/variants/${i}/cuts/preview`, json("POST", { cuts })),
  applyCuts: (id: string, i: number, cuts: CutSpec[]) => req<Variant>(`/api/jobs/${id}/variants/${i}/cuts`, json("POST", { cuts })),
  clearCuts: (id: string, i: number) => req<Variant>(`/api/jobs/${id}/variants/${i}/cuts`, { method: "DELETE" }),
  clearColors: (id: string, i: number) => req<Variant>(`/api/jobs/${id}/variants/${i}/colors`, { method: "DELETE" }),
  regionLabels: async (id: string, name: string) => new Uint16Array(await (await fetch(`/api/jobs/${id}/files/${name}?t=${Date.now()}`)).arrayBuffer()),
  quote: (id: string, body: object) => req<QuoteRecord>(`/api/jobs/${id}/quote`, json("POST", body)),
  settings: () => req<{ rates: Rates; slicer: SlicerCfg }>("/api/settings"),
  saveSettings: (body: object) => req<{ rates: Rates; slicer: SlicerCfg }>("/api/settings", json("PUT", body)),
  profiles: (reload = false, machine = "") => req<{ user_dir: string; machine: string[]; process: string[]; filament: string[] }>(`/api/orca/profiles?reload=${reload}&machine=${encodeURIComponent(machine)}`),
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
