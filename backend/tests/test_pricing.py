import pytest

from app.pricing import PriceInputs, Rates, compute_quote
from app.slicer.orca import estimate, parse_duration, parse_gcode


def test_quote_components():
    rates = Rates(
        filament_cost_per_kg=100, waste_pct=10, machine_cost_per_h=2, printer_power_w=500,
        energy_cost_per_kwh=1, labor_cost_per_h=60, post_process_min=10, modeling_min=20,
        ai_fee=5, margin_pct=50, minimum_price=0,
    )
    q = compute_quote(PriceInputs(filament_g=100, print_time_s=7200), rates)
    assert q.material == pytest.approx(11.0)  # 0.1 kg * 100 * 1.1
    assert q.machine == pytest.approx(4.0)
    assert q.energy == pytest.approx(1.0)  # 2h * 0.5 kW * 1
    assert q.labor == pytest.approx(30.0)  # 30 min * 60/h
    assert q.subtotal == pytest.approx(51.0)
    assert q.total == pytest.approx(76.5)
    assert not q.minimum_applied


def test_quantity_and_minimum():
    rates = Rates(minimum_price=1000)
    q = compute_quote(PriceInputs(filament_g=10, print_time_s=600, quantity=3), rates)
    assert q.minimum_applied and q.total == 1000
    assert q.unit_price == pytest.approx(333.33)
    assert q.grams == 30


def test_parse_duration():
    assert parse_duration("1d 2h 3m 4s") == 86400 + 7200 + 180 + 4
    assert parse_duration("45m 10s") == 2710


def test_parse_gcode_orca_footer():
    g = """; HEADER_BLOCK_START
; model printing time: 1h 20m 5s; total estimated time: 1h 25m 30s
; HEADER_BLOCK_END
G1 X0
; filament used [mm] = 6500.12
; filament used [g] = 19.38
; total filament used [g] = 19.38
; estimated printing time (normal mode) = 1h 25m 30s
"""
    t, grams, mm = parse_gcode(g)
    assert t == 5130 and grams == pytest.approx(19.38) and mm == pytest.approx(6500.12)


def test_parse_gcode_missing():
    with pytest.raises(ValueError):
        parse_gcode("G1 X1")


def test_estimate_reasonable():
    # cubo 2cm: vol 8 cm3, área 24 cm2
    r = estimate(8, 24, density=1.24, infill=0.15)
    assert 3 < r.filament_g < 10
    assert r.print_time_s > 300


def test_scale_uniform_and_per_axis():
    import trimesh

    from app.mesh.process import MeshOptions, prepare_for_print

    box = trimesh.creation.box((10, 20, 40))
    m, st = prepare_for_print(box, MeshOptions(target_height_mm=80), ai_y_up=False)
    assert st.size_mm == (20.0, 40.0, 80.0)  # proporcional
    m, st = prepare_for_print(box, MeshOptions(target_size_mm=(50, 40, 80)), ai_y_up=False)
    assert st.size_mm == (50.0, 40.0, 80.0)  # só X mudou de proporção
    assert m.bounds[0][2] == 0  # apoiado na mesa
