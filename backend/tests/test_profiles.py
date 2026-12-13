"""Perfis do Orca: só os que servem na impressora escolhida."""
import pytest

from app.slicer import orca


def _e(user, **data):
    return {"path": None, "data": data, "user": user}


@pytest.fixture(autouse=True)
def index(monkeypatch):
    idx = {
        "machine": {"Hi": _e(False), "Hi - Minha": _e(True, inherits="Hi"), "CR": _e(True)},
        "process": {
            "0.20 @Hi": _e(False, compatible_printers=["Hi"]),
            "0.20 @Outra": _e(False, compatible_printers=["Outra"]),
            "base": _e(False, instantiation="false", compatible_printers=["Hi"]),
            "Meu @Hi": _e(True, inherits="0.20 @Hi"),
            "0.20 @CR": _e(True, compatible_printers=["CR"]),
        },
        "filament": {"PLA livre": _e(True), "PLA @Hi": _e(False, compatible_printers=["Hi"]), "PLA marca X": _e(False)},
    }
    monkeypatch.setattr(orca, "_index", lambda: idx)


def test_compatible_follows_machine_inheritance():
    assert orca.compatible("process", "0.20 @Hi", "Hi - Minha")
    assert orca.compatible("process", "Meu @Hi", "Hi - Minha")
    assert not orca.compatible("process", "0.20 @CR", "Hi - Minha")
    assert not orca.compatible("process", "não existe", "Hi - Minha")


def test_profiles_for_lists_own_and_system_profiles_of_the_printer():
    p = orca.profiles_for("Hi - Minha")
    assert p["machine"] == ["CR", "Hi - Minha"]
    assert p["process"] == ["0.20 @Hi", "Meu @Hi"]
    assert p["filament"] == ["PLA @Hi", "PLA livre"]
