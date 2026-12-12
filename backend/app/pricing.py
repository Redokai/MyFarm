"""Fórmula de orçamento. Pura (sem I/O) para ser fácil de testar."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class PriceInputs:
    filament_g: float
    print_time_s: float
    quantity: int = 1
    # multicolor/peças: [(gramas, R$/kg)] por filamento; se vazio usa filament_g × rates.filament_cost_per_kg
    filaments: list[tuple[float, float]] | None = None
    extra_labor_min: float = 0.0  # ex.: colagem/montagem das peças, por unidade
    color_changes: int = 0  # informativo


@dataclass
class Rates:
    filament_cost_per_kg: float = 120.0  # R$/kg
    waste_pct: float = 10.0  # perdas, purga, falhas
    machine_cost_per_h: float = 3.0  # depreciação + manutenção
    printer_power_w: float = 350.0
    energy_cost_per_kwh: float = 0.95
    labor_cost_per_h: float = 40.0
    post_process_min: float = 15.0  # remoção de suporte, acabamento (por peça)
    modeling_min: float = 20.0  # revisão/ajuste do modelo IA (por pedido)
    ai_fee: float = 0.0  # taxa fixa opcional de geração
    assembly_min_per_part: float = 5.0  # colagem/acabamento por peça separada
    margin_pct: float = 60.0
    minimum_price: float = 30.0


@dataclass
class Quote:
    material: float
    machine: float
    energy: float
    labor: float
    ai_fee: float
    subtotal: float
    margin: float
    total: float
    unit_price: float
    minimum_applied: bool
    hours: float
    grams: float
    breakdown: dict = field(default_factory=dict)

    def dict(self):
        return asdict(self)


def r2(x: float) -> float:
    return round(x + 1e-9, 2)


def compute_quote(inp: PriceInputs, rates: Rates) -> Quote:
    q = max(1, inp.quantity)
    grams = inp.filament_g * q
    hours = inp.print_time_s / 3600 * q

    if inp.filaments:
        raw = sum(g * c / 1000 for g, c in inp.filaments) * q
    else:
        raw = grams / 1000 * rates.filament_cost_per_kg
    material = raw * (1 + rates.waste_pct / 100)
    machine = hours * rates.machine_cost_per_h
    energy = hours * rates.printer_power_w / 1000 * rates.energy_cost_per_kwh
    labor_min = (rates.post_process_min + inp.extra_labor_min) * q + rates.modeling_min
    labor = labor_min / 60 * rates.labor_cost_per_h

    subtotal = material + machine + energy + labor + rates.ai_fee
    margin = subtotal * rates.margin_pct / 100
    total = subtotal + margin
    minimum_applied = total < rates.minimum_price
    if minimum_applied:
        total = rates.minimum_price

    return Quote(
        material=r2(material),
        machine=r2(machine),
        energy=r2(energy),
        labor=r2(labor),
        ai_fee=r2(rates.ai_fee),
        subtotal=r2(subtotal),
        margin=r2(margin),
        total=r2(total),
        unit_price=r2(total / q),
        minimum_applied=minimum_applied,
        hours=round(hours, 2),
        grams=round(grams, 1),
        breakdown={"labor_min": labor_min, "quantity": q, "color_changes": inp.color_changes,
                   "filaments": [{"g": round(g * q, 2), "cost_per_kg": c} for g, c in (inp.filaments or [])]},
    )
