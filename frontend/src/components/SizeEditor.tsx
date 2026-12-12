import { useState } from "react";

type Size = [number, number, number];
const AXES = ["X (largura)", "Y (profundidade)", "Z (altura)"];
const r1 = (n: number) => Math.round(n * 10) / 10;

/** Dimensões X/Y/Z em mm. Cadeado fechado: muda os três na mesma proporção. Aberto: cada eixo livre. */
export default function SizeEditor({
  current,
  busy,
  onApply,
  onResetProportions,
}: {
  current: Size;
  busy: boolean;
  onApply: (size: Size) => void;
  onResetProportions: (height: number) => void;
}) {
  const [size, setSize] = useState<Size>(current.map(r1) as Size);
  const [pct, setPct] = useState(100);
  const [lock, setLockState] = useState(() => localStorage.getItem("p3q.sizeLock") !== "0");
  const setLock = (v: boolean) => { localStorage.setItem("p3q.sizeLock", v ? "1" : "0"); setLockState(v); };

  const setAxis = (i: number, val: number) => {
    if (!(val > 0)) {
      setSize((s) => s.map((v, j) => (j === i ? val : v)) as Size);
      return;
    }
    if (lock) {
      const f = val / current[i];
      setSize(current.map((v, j) => (j === i ? val : r1(v * f))) as Size);
      setPct(Math.round(f * 1000) / 10);
    } else {
      setSize((s) => s.map((v, j) => (j === i ? val : v)) as Size);
    }
  };
  const setPercent = (p: number) => {
    setPct(p);
    if (p > 0) setSize(current.map((v) => r1((v * p) / 100)) as Size);
  };

  const changed = size.some((v, i) => Math.abs(v - current[i]) > 0.05);
  const valid = size.every((v) => v > 0 && v <= 2000);

  return (
    <div className="size-editor">
      {AXES.map((label, i) => (
        <label key={i}>
          {label}
          <input type="number" step={0.5} min={0.5} value={size[i]} onChange={(e) => setAxis(i, Number(e.target.value))} />
        </label>
      ))}
      <button
        className={`lock ${lock ? "on" : ""}`}
        title={lock ? "Proporções travadas: clique para alterar um eixo só" : "Eixos livres: clique para manter proporções"}
        onClick={() => setLock(!lock)}
      >
        {lock ? "🔒" : "🔓"}
      </button>
      {lock && (
        <label>
          Escala (%)
          <input type="number" step={5} value={pct} onChange={(e) => setPercent(Number(e.target.value))} />
        </label>
      )}
      <button className="primary" disabled={busy || !valid} onClick={() => onApply(size)}>
        {changed ? "Aplicar dimensões" : "Aplicar"}
      </button>
      {!lock && (
        <button disabled={busy} title="Volta à proporção gerada pela IA, mantendo a altura Z" onClick={() => onResetProportions(size[2])}>
          Restaurar proporção original
        </button>
      )}
    </div>
  );
}
