"""Testes da API usam banco e pastas temporários e a IA simulada (nunca os pedidos reais)."""
import os
import sys
import tempfile
from pathlib import Path

_tmp = Path(tempfile.mkdtemp(prefix="p3q-test-"))
os.environ["P3Q_DATA_DIR"] = str(_tmp)
os.environ["P3Q_DB_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["P3Q_MOCK_AI"] = "true"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
