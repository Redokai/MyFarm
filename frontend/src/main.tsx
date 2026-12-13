import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, Job } from "./api";
import JobView from "./components/JobView";
import NewJob from "./components/NewJob";
import SettingsView from "./components/SettingsView";
import "./style.css";

function useHash() {
  const [h, setH] = useState(window.location.hash.slice(1));
  useEffect(() => {
    const f = () => setH(window.location.hash.slice(1));
    window.addEventListener("hashchange", f);
    return () => window.removeEventListener("hashchange", f);
  }, []);
  return h;
}

function App() {
  const route = useHash();
  const [jobs, setJobs] = useState<Job[]>([]);
  const [health, setHealth] = useState<any>(null);
  const refresh = () => api.jobs().then(setJobs).catch(() => {});

  useEffect(() => {
    refresh();
    api.health().then(setHealth).catch(() => setHealth({ offline: true }));
    const t = setInterval(refresh, 5000);
    return () => clearInterval(t);
  }, []);

  return (
    <div className="app">
      <aside>
        <h1>Print3D<span>Quote</span></h1>
        <nav>
          <a href="#" className={!route ? "on" : ""}>+ Novo pedido</a>
          <a href="#settings" className={route === "settings" ? "on" : ""}>Configurações</a>
        </nav>
        <div className="history">
          {jobs.map((j) => (
            <a key={j.id} href={`#${j.id}`} className={route === j.id ? "on" : ""}>
              {j.kind === "ai" ? <img src={api.fileUrl(j.id, "input.png")} alt="" /> : <div className="stlicon">STL</div>}
              <div>
                <strong>{j.customer || j.image_name}</strong>
                <small>{new Date(j.created_at + (j.created_at.endsWith("Z") ? "" : "Z")).toLocaleString("pt-BR")} · <span className={`badge ${j.status}`}>{j.status}</span></small>
              </div>
            </a>
          ))}
        </div>
        <footer>
          {health?.offline ? <span className="error">Backend offline</span>
            : health && <>{health.gpu ?? "sem GPU"}{health.mock_ai ? " · IA simulada" : ""}{health.orca ? " · Orca ✔" : " · Orca ✕"}</>}
        </footer>
      </aside>
      <main>
        {!route && <NewJob onCreated={(j) => { refresh(); window.location.hash = j.id; }} />}
        {route === "settings" && <SettingsView />}
        {route && route !== "settings" && <JobView key={route} id={route} onChanged={refresh} />}
      </main>
    </div>
  );
}

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
