import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="P3Q_", env_file=ROOT / ".env", extra="ignore")

    data_dir: Path = ROOT / "data"
    db_url: str = f"sqlite:///{(ROOT / 'data' / 'app.db').as_posix()}"

    # IA
    hf_model_path: str = "tencent/Hunyuan3D-2mini"
    hf_subfolder: str = "hunyuan3d-dit-v2-mini"
    device: str = "cuda"
    # Se True, não carrega IA (útil para testar UI/orçamento sem GPU)
    mock_ai: bool = False

    # OrcaSlicer
    orca_exe: Path = Path(r"C:\Program Files\OrcaSlicer\orca-slicer.exe")
    orca_system_profiles: Path = Path(r"C:\Program Files\OrcaSlicer\resources\profiles")
    orca_user_profiles: Path | None = None  # autodetecta em %APPDATA%\OrcaSlicer\user\<id>
    slice_timeout_s: int = 600

    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]


settings = Settings()
settings.data_dir.mkdir(parents=True, exist_ok=True)

# Pesos do Hunyuan3D são grandes: permite apontar o cache HF para outro disco (.env: HF_HOME=D:\...)
_env = ROOT / ".env"
if _env.exists():
    for line in _env.read_text(encoding="utf-8").splitlines():
        if line.startswith(("HF_HOME=", "HY3DGEN_MODELS=")):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())
os.environ.setdefault("HY3DGEN_MODELS", str(Path(os.environ.get("HF_HOME", Path.home() / ".cache")) / "hy3dgen"))

# Modelos disponíveis (repo HF, subpasta). Todos só geram forma (sem textura).
AI_MODELS: dict[str, tuple[str, str]] = {
    "2mini": ("tencent/Hunyuan3D-2mini", "hunyuan3d-dit-v2-mini"),
    "2mini-turbo": ("tencent/Hunyuan3D-2mini", "hunyuan3d-dit-v2-mini-turbo"),
    "2.0": ("tencent/Hunyuan3D-2", "hunyuan3d-dit-v2-0"),
    "2.0-turbo": ("tencent/Hunyuan3D-2", "hunyuan3d-dit-v2-0-turbo"),
    # multivista: frente + lateral esquerda / costas / lateral direita
    "2mv": ("tencent/Hunyuan3D-2mv", "hunyuan3d-dit-v2-mv"),
    "2mv-turbo": ("tencent/Hunyuan3D-2mv", "hunyuan3d-dit-v2-mv-turbo"),
}
MV_MODELS = {"2mv", "2mv-turbo"}
VIEW_NAMES = ("left", "back", "right")  # além da frente (o recorte principal)
