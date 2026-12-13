"""Integração com o CLI do OrcaSlicer.

O CLI precisa de perfis "achatados" (sem herança), então resolvemos a cadeia
`inherits` dos perfis de usuário até os perfis de sistema e gravamos um JSON completo.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..config import settings

KINDS = ("machine", "process", "filament")


@dataclass
class SliceResult:
    print_time_s: float
    filament_g: float
    filament_mm: float | None
    gcode_path: Path | None
    source: str  # "orca" ou "estimate"
    log: str = ""
    per_filament_g: list[float] | None = None  # gramas por filamento (multicolor), inclui purga
    tool_changes: int = 0


# ---------------------------------------------------------------- perfis
def user_profile_dir() -> Path | None:
    if settings.orca_user_profiles:
        return settings.orca_user_profiles
    base = Path(os.environ.get("APPDATA", "")) / "OrcaSlicer" / "user"
    if not base.exists():
        return None
    dirs = [d for d in base.iterdir() if d.is_dir()]
    # prefere a pasta com mais perfis (a da conta em uso)
    return max(dirs, key=lambda d: sum(1 for _ in d.rglob("*.json")), default=None)


def _read_json(p: Path) -> dict:
    for enc in ("utf-8", "utf-8-sig", "latin-1"):
        try:
            return json.loads(p.read_text(encoding=enc))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    return {}


@lru_cache(maxsize=1)
def _index() -> dict[str, dict[str, dict]]:
    """kind -> name -> {path, data, user}"""
    idx: dict[str, dict[str, dict]] = {k: {} for k in KINDS}
    roots: list[tuple[Path, bool]] = []
    if settings.orca_system_profiles.exists():
        roots.append((settings.orca_system_profiles, False))
    up = user_profile_dir()
    if up:
        roots.append((up, True))
    for root, is_user in roots:
        for kind in KINDS:
            for p in root.rglob(f"{kind}/**/*.json") if not is_user else (root / kind).rglob("*.json"):
                d = _read_json(p)
                name = d.get("name") or p.stem
                if is_user or name not in idx[kind]:
                    idx[kind][name] = {"path": p, "data": d, "user": is_user}
    return idx


def reload_profiles() -> None:
    _index.cache_clear()


def list_profiles(user_only: bool = True) -> dict[str, list[str]]:
    idx = _index()
    out = {}
    for kind in KINDS:
        names = [n for n, v in idx[kind].items() if (v["user"] or not user_only)]
        if not user_only:
            # sistema: só perfis "instanciáveis"
            names = [n for n in names if idx[kind][n]["data"].get("instantiation", "true") == "true" or idx[kind][n]["user"]]
        out[kind] = sorted(names)
    return out


def resolve(kind: str, name: str, _depth: int = 0) -> dict:
    if _depth > 20:
        raise ValueError(f"Herança circular em {kind}/{name}")
    entry = _index()[kind].get(name)
    if entry is None:
        raise KeyError(f"Perfil {kind} não encontrado: {name}")
    data = dict(entry["data"])
    parent = data.get("inherits")
    if parent:
        base = resolve(kind, parent, _depth + 1)
        base.update(data)
        data = base
    return data


def system_ancestor(kind: str, name: str) -> str:
    """Primeiro perfil de sistema na cadeia de herança (o próprio, se já for de sistema)."""
    idx = _index()[kind]
    cur = name
    for _ in range(20):
        e = idx.get(cur)
        if e is None or not e["user"]:
            return cur
        parent = e["data"].get("inherits")
        if not parent:
            return cur
        cur = parent
    return cur


def compatible(kind: str, name: str, machine: str) -> bool:
    """O perfil de processo/filamento foi feito para esta impressora? (perfil sem lista serve para todas)"""
    try:
        printers = resolve(kind, name).get("compatible_printers") or []
    except (KeyError, ValueError):
        return False
    return not printers or machine in printers or system_ancestor("machine", machine) in printers


def profiles_for(machine: str) -> dict[str, list[str]]:
    """Impressoras do usuário + processos e filamentos (do usuário e padrão do Orca) que servem em `machine`."""
    mine, every = list_profiles(True), list_profiles(False)
    if machine not in _index()["machine"]:
        return mine
    out = {"machine": mine["machine"]}
    for kind in ("process", "filament"):
        own = set(mine[kind])
        # dos perfis de sistema, só os que citam a impressora: os genéricos sem lista são de outras marcas
        out[kind] = [n for n in every[kind] if compatible(kind, n, machine) and (n in own or resolve(kind, n).get("compatible_printers"))]
    return out


def flatten(kind: str, name: str, machine: str | None = None) -> dict:
    d = resolve(kind, name)
    d.pop("inherits", None)
    d["type"] = kind
    d["name"] = name
    d["from"] = "User"
    if kind == "machine":
        # o CLI do Orca verifica compatibilidade pelo perfil de sistema herdado
        sys_name = system_ancestor("machine", name)
        if sys_name != name:
            d["inherits"] = sys_name
    elif machine:
        # evita "process not compatible with printer" com impressoras de usuário
        d["compatible_printers"] = sorted({machine, system_ancestor("machine", machine)})
        d["compatible_printers_condition"] = ""
        d["compatible_prints"] = []
        d["compatible_prints_condition"] = ""
    return d


def filament_info(name: str) -> dict:
    d = resolve("filament", name)

    def first(key, default):
        v = d.get(key, default)
        if isinstance(v, list):
            v = v[0] if v else default
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    return {
        "density": first("filament_density", 1.24),
        "diameter": first("filament_diameter", 1.75),
        "cost_per_kg": first("filament_cost", 0.0),
        "type": (d.get("filament_type") or ["PLA"])[0] if isinstance(d.get("filament_type"), list) else d.get("filament_type", "PLA"),
    }


# ---------------------------------------------------------------- G-code
_TIME_PATTERNS = [
    re.compile(r";\s*estimated printing time \(normal mode\)\s*=\s*(.+)", re.I),
    re.compile(r";\s*total estimated time:\s*([^;\n]+)", re.I),
    re.compile(r";\s*model printing time:\s*([^;\n]+)", re.I),
]
_G_PATTERNS = [
    re.compile(r";\s*total filament used \[g\]\s*=\s*([\d.]+)", re.I),
    re.compile(r";\s*filament used \[g\]\s*=\s*([\d.,\s]+)", re.I),
]
_MM_PATTERN = re.compile(r";\s*filament used \[mm\]\s*=\s*([\d.,\s]+)", re.I)


def parse_duration(text: str) -> float:
    """'1d 2h 3m 4s' -> segundos."""
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    total = 0.0
    for val, unit in re.findall(r"([\d.]+)\s*([dhms])", text.strip().lower()):
        total += float(val) * units[unit]
    return total


def _sum_list(s: str) -> float:
    return sum(float(x) for x in re.split(r"[,\s]+", s.strip()) if x)


def parse_gcode(text: str) -> tuple[float, float, float | None]:
    t = None
    for pat in _TIME_PATTERNS:
        m = pat.search(text)
        if m:
            t = parse_duration(m.group(1))
            break
    g = None
    for pat in _G_PATTERNS:
        m = pat.search(text)
        if m:
            g = _sum_list(m.group(1))
            break
    mm_m = _MM_PATTERN.search(text)
    mm = _sum_list(mm_m.group(1)) if mm_m else None
    if t is None or g is None:
        raise ValueError("Não encontrei tempo/gramas no G-code")
    return t, g, mm


def parse_per_filament_g(text: str) -> list[float] | None:
    m = re.search(r";\s*filament used \[g\]\s*=\s*([\d.,\s]+)", text, re.I)
    if not m:
        return None
    return [float(x) for x in re.split(r"[,\s]+", m.group(1).strip()) if x]


def count_tool_changes(gcode: Path) -> int:
    """Trocas de filamento no G-code (T0..T3 em linhas próprias, exceto a seleção inicial)."""
    n = 0
    pat = re.compile(rb"^T(\d+)\s*(?:;|$)", re.M)
    last = None
    with gcode.open("rb") as f:
        for chunk_line in f:
            m = pat.match(chunk_line)
            if m:
                t = m.group(1)
                if last is not None and t != last:
                    n += 1
                last = t
    return n


def _read_gcode_meta(p: Path) -> str:
    # metadados ficam no cabeçalho e no rodapé; evita ler arquivos enormes inteiros
    size = p.stat().st_size
    with p.open("rb") as f:
        head = f.read(64 * 1024)
        if size > 256 * 1024:
            f.seek(-192 * 1024, os.SEEK_END)
        tail = f.read()
    return (head + b"\n" + tail).decode("utf-8", errors="ignore")


# ---------------------------------------------------------------- fatiar
def slice_stl(
    stl: Path,
    machine: str,
    process: str,
    filament: str | list[str],
    out_dir: Path,
    overrides: dict | None = None,
    colors: list[str] | None = None,
) -> SliceResult:
    exe = settings.orca_exe
    if not exe.exists():
        raise FileNotFoundError(f"OrcaSlicer não encontrado em {exe}")
    out_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="orca_", dir=out_dir))

    fil_names = [filament] if isinstance(filament, str) else list(filament)
    n = len(fil_names)
    proc_d = flatten("process", process, machine)
    if n > 1:
        # multicolor: sem filament_map com uma entrada por filamento o CLI trava (0xC0000005) ao fatiar 3MF pintado
        proc_d["filament_map"] = ["1"] * n
        proc_d.setdefault("flush_volumes_matrix", [("0" if i == j else "280") for i in range(n) for j in range(n)])
        proc_d.setdefault("flush_volumes_vector", ["140"] * (2 * n))
    for k, v in (overrides or {}).items():
        proc_d[k] = v
    files = {}
    for kind, data in (("machine", flatten("machine", machine)), ("process", proc_d)):
        f = work / f"{kind}.json"
        f.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        files[kind] = f
    # um ou vários filamentos (multicolor: um por cor, na ordem dos extrusores/slots)
    fil_files = []
    for i, name in enumerate(fil_names):
        fd = flatten("filament", name, machine)
        if colors and i < len(colors):
            fd["filament_colour"] = [colors[i]]
        f = work / f"filament_{i + 1}.json"
        f.write_text(json.dumps(fd, ensure_ascii=False, indent=1), encoding="utf-8")
        fil_files.append(str(f))

    model = work / f"model{Path(stl).suffix.lower()}"
    shutil.copy(stl, model)
    cmd = [
        str(exe),
        "--arrange", "1",
        "--orient", "0",
        "--slice", "0",
        "--load-settings", f"{files['machine']};{files['process']}",
        "--load-filaments", ";".join(fil_files),
        "--outputdir", str(work),
        str(model),
    ]
    cp = subprocess.run(cmd, capture_output=True, timeout=settings.slice_timeout_s, cwd=work)
    log = (cp.stdout + cp.stderr).decode("utf-8", errors="ignore")
    for lf in work.glob("*.log"):  # no Windows o Orca escreve o diagnóstico em arquivo
        log += lf.read_text(encoding="utf-8", errors="ignore")
    gcodes = sorted(work.glob("*.gcode"))
    result_json = work / "result.json"
    if result_json.exists():
        log += "\nresult.json: " + result_json.read_text(encoding="utf-8", errors="ignore")
    if not gcodes:
        raise RuntimeError(f"OrcaSlicer não gerou G-code (código {cp.returncode}).\n{log[-2000:]}")
    meta = _read_gcode_meta(gcodes[0])
    t, g, mm = parse_gcode(meta)
    final = out_dir / "model.gcode"
    shutil.move(str(gcodes[0]), final)
    shutil.rmtree(work, ignore_errors=True)
    return SliceResult(t, g, mm, final, "orca", log[-4000:], per_filament_g=parse_per_filament_g(meta), tool_changes=count_tool_changes(final))


def estimate(
    volume_cm3: float,
    area_cm2: float,
    density: float = 1.24,
    infill: float = 0.15,
    wall_mm: float = 1.2,
    flow_mm3_s: float = 5.0,  # vazão média real (calibrado: cubo 20mm no Creality Hi)
    overhead_s: float = 300,
) -> SliceResult:
    """Fallback sem fatiador: casca sólida + preenchimento interno."""
    shell_cm3 = min(volume_cm3, area_cm2 * wall_mm / 10)
    core_cm3 = max(volume_cm3 - shell_cm3, 0)
    plastic_cm3 = shell_cm3 + core_cm3 * infill
    grams = plastic_cm3 * density * 1.05  # +5% suportes/skirt
    seconds = plastic_cm3 * 1000 / flow_mm3_s + overhead_s
    return SliceResult(seconds, grams, None, None, "estimate")
