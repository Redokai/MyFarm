import { useEffect, useState } from "react";
import { api, Material, Rates, SlicerCfg } from "../api";

const RATE_LABELS: [string, string][] = [
  ["waste_pct", "Perdas de material (%)"],
  ["machine_cost_per_h", "Máquina: depreciação + manutenção (R$/h)"],
  ["printer_power_w", "Consumo médio da impressora (W)"],
  ["energy_cost_per_kwh", "Energia (R$/kWh)"],
  ["labor_cost_per_h", "Mão de obra (R$/h)"],
  ["post_process_min", "Pós-processamento por peça (min)"],
  ["modeling_min", "Revisão/ajuste do modelo por pedido (min)"],
  ["ai_fee", "Taxa fixa de modelagem IA (R$)"],
  ["assembly_min_per_part", "Colagem/acabamento por peça separada (min)"],
  ["margin_pct", "Margem (%)"],
  ["minimum_price", "Valor mínimo do pedido (R$)"],
];

export default function SettingsView() {
  const [rates, setRates] = useState<Rates>({});
  const [slicer, setSlicer] = useState<SlicerCfg>({ machine: "", process: "", infill_pct: 15, supports: true });
  const [profiles, setProfiles] = useState<{ user_dir: string; machine: string[]; process: string[]; filament: string[] }>({ user_dir: "", machine: [], process: [], filament: [] });
  const [materials, setMaterials] = useState<Material[]>([]);
  const [msg, setMsg] = useState("");

  const loadAll = async (reload = false) => {
    const [s, m] = await Promise.all([api.settings(), api.materials()]);
    const p = await api.profiles(reload, s.slicer.machine);
    setRates(s.rates); setSlicer(s.slicer); setProfiles(p); setMaterials(m);
  };
  useEffect(() => { loadAll(); }, []);

  const pickMachine = async (machine: string) => {
    setSlicer((s) => ({ ...s, machine }));
    setProfiles(await api.profiles(false, machine));
  };
  const badProcess = !!slicer.process && profiles.process.length > 0 && !profiles.process.includes(slicer.process);

  const save = async () => {
    await api.saveSettings({ rates, slicer });
    for (const m of materials) await api.saveMaterial(m);
    await loadAll();
    setMsg("Salvo ✔");
    setTimeout(() => setMsg(""), 2000);
  };
  const setMat = (i: number, k: keyof Material, val: any) => setMaterials((ms) => ms.map((m, j) => (j === i ? { ...m, [k]: val } : m)));

  return (
    <div className="panel settings">
      <h2>Configurações</h2>

      <h3>OrcaSlicer</h3>
      <p className="muted">Perfis de usuário em: {profiles.user_dir || "não encontrados"} <button onClick={() => loadAll(true)}>Recarregar</button></p>
      <div className="grid2">
        <label>Impressora
          <select value={slicer.machine} onChange={(e) => pickMachine(e.target.value)}>
            <option value="">—</option>
            {profiles.machine.map((n) => <option key={n}>{n}</option>)}
          </select>
        </label>
        <label>Processo (qualidade)
          <select value={slicer.process} onChange={(e) => setSlicer({ ...slicer, process: e.target.value })}>
            <option value="">—</option>
            {badProcess && <option>{slicer.process}</option>}
            {profiles.process.map((n) => <option key={n}>{n}</option>)}
          </select>
          {badProcess && <small className="warn">Este processo é de outra impressora: o tempo e o preço saem errados. Escolha outro da lista.</small>}
        </label>
        <label>Preenchimento padrão (%)<input type="number" value={slicer.infill_pct} onChange={(e) => setSlicer({ ...slicer, infill_pct: Number(e.target.value) })} /></label>
        <label className="row"><input type="checkbox" checked={slicer.supports} onChange={(e) => setSlicer({ ...slicer, supports: e.target.checked })} /> Suportes por padrão</label>
      </div>

      <h3>Materiais</h3>
      <table className="edit">
        <thead><tr><th>Nome</th><th>Perfil de filamento Orca</th><th>R$/kg</th><th>Densidade</th><th></th></tr></thead>
        <tbody>
          {materials.map((m, i) => (
            <tr key={m.id ?? `n${i}`}>
              <td><input value={m.name} onChange={(e) => setMat(i, "name", e.target.value)} /></td>
              <td>
                <select value={m.orca_filament} onChange={(e) => setMat(i, "orca_filament", e.target.value)}>
                  <option value="">— (usar estimativa)</option>
                  {m.orca_filament && !profiles.filament.includes(m.orca_filament) && <option value={m.orca_filament}>{m.orca_filament} (outra impressora)</option>}
                  {profiles.filament.map((n) => <option key={n}>{n}</option>)}
                </select>
              </td>
              <td><input type="number" value={m.cost_per_kg} onChange={(e) => setMat(i, "cost_per_kg", Number(e.target.value))} /></td>
              <td><input type="number" step={0.01} value={m.density} onChange={(e) => setMat(i, "density", Number(e.target.value))} /></td>
              <td><button onClick={async () => { if (m.id) await api.deleteMaterial(m.id); setMaterials((ms) => ms.filter((_, j) => j !== i)); }}>✕</button></td>
            </tr>
          ))}
        </tbody>
      </table>
      <button onClick={() => setMaterials([...materials, { name: "Novo", orca_filament: "", cost_per_kg: 120, density: 1.24, active: true }])}>+ Material</button>

      <h3>Custos e margem</h3>
      <div className="grid2">
        {RATE_LABELS.map(([k, label]) => (
          <label key={k}>{label}<input type="number" step="any" value={rates[k] ?? 0} onChange={(e) => setRates({ ...rates, [k]: Number(e.target.value) })} /></label>
        ))}
      </div>

      <button className="primary" onClick={save}>Salvar</button> <span className="ok">{msg}</span>
    </div>
  );
}
