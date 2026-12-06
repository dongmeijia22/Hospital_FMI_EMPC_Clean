"""Adapter between the ICNN optimizer and an FMI co-simulation master.

The ICNN optimizer returns a *reduced* solution vector that only contains the
devices that are switched on.  This module turns that vector into a full-length
control command, applies the CPS interface conventions (degC / kW / kPa / kWh),
and provides a deterministic fallback when the optimizer fails or times out.

Units at the adapter boundary
-----------------------------
Tcho                  degC
Q_load                kW
Tco / Tci / Tchi      degC
pump delta pressure   kPa   (this is what the FICNN was trained on, not metres)
S_tes                 kW    (+charge / -discharge)
SOC                   kWh
price                 CNY/kWh
dt                    h
"""

from __future__ import annotations

import io
import logging
import math
import sys
import threading
import time
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

import torch

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from numerical_experiment.chilled_water_optimization.conf.tes_spec import (
    E_INITIAL_KWH, E_TES_MAX, S_CH_MAX, S_DIS_MAX, ETA_CH, ETA_DIS,
    SOC_MIN, SOC_MAX, DT_HOURS, normalize_tes_config, signed_power_bounds, apply_tes_step,
)

LOGGER = logging.getLogger(__name__)

# Defaults aligned with Model3_ThreeChillersPumps_PID.mo
DEFAULT_CH_CAPACITY = (1758.0, 1758.0, 717.0)      # kW
DEFAULT_PU_FLOW = (330.0, 330.0, 136.0)            # m3/h (nominal, used by the optimizer)
DEFAULT_TES_CONFIG = {
    "enabled": True,
    "capacity": E_TES_MAX,     # 【手册标准】3650 kWh
    "charge_max": S_CH_MAX,    # 【手册标准】500 kW
    "discharge_max": S_DIS_MAX, # 【手册标准】700 kW
    "charge_eff": ETA_CH,     # 【手册标准】0.95
    "discharge_eff": ETA_DIS,  # 【手册标准】0.92
    "soc_min_ratio": SOC_MIN,  # 【底冰】防冻保留5%
    "soc_max_ratio": SOC_MAX,
    "terminal_soc_target": E_TES_MAX * SOC_MIN,  # 【底冰】182.5 kWh
    "beta_terminal_soc": 2000.0,
    "high_price_threshold": 0.9,
    "beta_discharge_reward": 200.0,
}


class OptimizerError(RuntimeError):
    """Raised when the optimizer returns an unusable solution."""


class OptimizerTimeout(OptimizerError):
    """Raised when the optimizer does not finish inside the time budget."""


@dataclass
class PlantFeedback:
    """Measurements read from the physical model before each optimization step."""

    Q_load_kw: float
    Tco_C: float
    Tci_C: float
    Tchi_C: float
    dp_kpa: float
    soc_kwh: float
    prev_power_kw: float | None = None

    def as_unctrl_var(self) -> torch.Tensor:
        return torch.tensor(
            [self.Tco_C, self.Tci_C, self.Tchi_C, self.dp_kpa], dtype=torch.float64
        )


@dataclass
class SolverResult:
    """Raw result returned by ``ICNN_Optim.search_SGD`` plus a power estimate."""

    seq1: list[int]                      # chiller on/off, full length
    seq2: list[int]                      # chilled-water pump on/off, full length
    solution: list[float]                # reduced vector
    objective: float
    predicted_power_kw: float | None = None


@dataclass
class ControlCommand:
    """Full-length command sent to the physical model."""

    chiller_on: list[int]
    chiller_plr: list[float]
    pump_on: list[int]
    pump_omega: list[float]
    tcho_C: float
    s_tes_kw: float
    predicted_power_kw: float | None = None
    predicted_energy_kwh: float | None = None
    energy_cost_yuan: float | None = None
    objective: float | None = None
    feasible: bool = True
    fallback_reason: str | None = None
    projected: bool = False
    warnings: list[str] = field(default_factory=list)
    solve_seconds: float | None = None

    def as_dict(self) -> dict:
        return {
            "chiller_on": list(self.chiller_on),
            "chiller_plr": list(self.chiller_plr),
            "pump_on": list(self.pump_on),
            "pump_omega": list(self.pump_omega),
            "tcho_C": self.tcho_C,
            "s_tes_kw": self.s_tes_kw,
            "predicted_power_kw": self.predicted_power_kw,
            "predicted_energy_kwh": self.predicted_energy_kwh,
            "energy_cost_yuan": self.energy_cost_yuan,
            "objective": self.objective,
            "feasible": self.feasible,
            "fallback_reason": self.fallback_reason,
            "projected": self.projected,
            "warnings": list(self.warnings),
            "solve_seconds": self.solve_seconds,
        }


def tcho_bounds_for_price(price_yuan_per_kwh: float) -> tuple[float, float]:
    """Mirror ``Config._tcho_bounds_by_price`` without side effects."""
    if price_yuan_per_kwh <= 0.5:
        return 5.0, 7.0
    if price_yuan_per_kwh <= 0.9:
        return 6.0, 8.0
    return 7.0, 10.0


class OptimizerAdapter:
    """Run one MPC step and produce an interface-safe control command."""

    def __init__(
        self,
        ch_capacity: Sequence[float] = DEFAULT_CH_CAPACITY,
        pu_flow: Sequence[float] = DEFAULT_PU_FLOW,
        ch_net=None,
        pu_net=None,
        tes_config: dict | None = None,
        horizon: int = 24,
        use_rolling: bool = True,
        solver: str = "SGD",
        dt_hours: float = 0.25,
        tcho_ramp_limit_c: float | None = 0.5,
        optimize_timeout_s: float | None = 120.0,
        suppress_optimizer_stdout: bool = True,
        power_estimator: Callable[..., float] | None = None,
    ) -> None:
        self.ch_capacity = torch.as_tensor(ch_capacity, dtype=torch.float64)
        self.pu_flow = torch.as_tensor(pu_flow, dtype=torch.float64)
        self.ch_net = ch_net
        self.pu_net = pu_net

        self.tes_config = normalize_tes_config({**DEFAULT_TES_CONFIG, **dict(tes_config or {})}, enabled=bool((tes_config or {}).get("enabled", False)))
        self.tes_enabled = bool(self.tes_config.get("enabled", False))

        self.horizon = max(int(horizon), 1)
        self.use_rolling = bool(use_rolling and self.horizon > 1)
        self.solver = str(solver).upper()
        self.dt_hours = float(dt_hours)
        assert math.isfinite(self.dt_hours) and math.isclose(self.dt_hours, DT_HOURS), \
            "国家标准15分钟决策须显式使用0.25小时，不得把900秒直接作小时相乘"

        self.tcho_ramp_limit_c = (
            None if tcho_ramp_limit_c is None else abs(float(tcho_ramp_limit_c))
        )
        self.optimize_timeout_s = (
            None if optimize_timeout_s is None else float(optimize_timeout_s)
        )
        self.suppress_optimizer_stdout = bool(suppress_optimizer_stdout)
        self.power_estimator = power_estimator

        self._last_tcho_c: float | None = None
        self._last_command: ControlCommand | None = None
        self._last_feedback: PlantFeedback | None = None

        self.n_ch = int(self.ch_capacity.numel())
        self.n_pu = int(self.pu_flow.numel())

    # ------------------------------------------------------------------ public
    def reset(self) -> None:
        self._last_tcho_c = None
        self._last_command = None
        self._last_feedback = None

    def decide(
        self,
        feedback: PlantFeedback,
        price_yuan_per_kwh: float,
        future_prices: Sequence[float] | None = None,
        future_constraints: Sequence[float] | None = None,
        prev_command: ControlCommand | None = None,
    ) -> ControlCommand:
        """Run one optimization step.

        ``prev_command`` is only used by the safe fallback.  The rate limiter
        always uses the *last command produced by this adapter*, so a caller
        cannot accidentally bypass it by passing a stale command.
        """
        price = float(price_yuan_per_kwh)
        started = time.perf_counter()
        self._last_feedback = feedback

        if not self._feedback_is_finite(feedback):
            command = self._fallback(
                "non-finite feedback from physical model", prev_command
            )
            command.solve_seconds = time.perf_counter() - started
            self._last_command = command
            return command

        try:
            result = self._run_with_timeout(
                lambda: self._call_optimizer(
                    feedback=feedback,
                    price=price,
                    future_prices=future_prices,
                    future_constraints=future_constraints,
                ),
                self.optimize_timeout_s,
            )
            command = self._build_command(result, feedback, price)
        except OptimizerTimeout as exc:
            LOGGER.warning("Optimizer timeout: %s", exc)
            result = None
            command = self._fallback(f"timeout: {exc}", prev_command)
        except Exception as exc:  # noqa: BLE001 - the driver must survive anything
            LOGGER.warning("Optimizer failed: %s", exc, exc_info=True)
            command = self._fallback(f"{type(exc).__name__}: {exc}", prev_command)

        command.solve_seconds = time.perf_counter() - started
        if command.feasible:
            self._last_tcho_c = command.tcho_C
        self._last_command = command
        return command

    # -------------------------------------------------------------- optimizer
    def _call_optimizer(
        self,
        feedback: PlantFeedback,
        price: float,
        future_prices: Sequence[float] | None,
        future_constraints: Sequence[float] | None,
    ) -> SolverResult:
        from numerical_experiment.chilled_water_optimization.All_ICNN_optim.IcnnBasedOptimizer import (
            ICNN_Optim,
        )

        unctrl_var = feedback.as_unctrl_var()
        optim = ICNN_Optim(
            num_chiller=self.n_ch,
            num_pump=self.n_pu,
            unctrl_var=unctrl_var,
            constraint=float(feedback.Q_load_kw),
            optim=self.solver,
            price=float(price),
            future_prices=None if future_prices is None else list(future_prices),
            future_constraints=None
            if future_constraints is None
            else list(future_constraints),
            horizon=self.horizon,
            use_rolling=self.use_rolling,
            prev_power=feedback.prev_power_kw,
            tes_soc=float(feedback.soc_kwh) if self.tes_enabled else 0.0,
            tes_config=dict(self.tes_config) if self.tes_enabled else None,
            tes_dt_hours=self.dt_hours,
        )

        if self.suppress_optimizer_stdout:
            buf = io.StringIO()
            with redirect_stdout(buf), redirect_stderr(buf):
                seq1, seq2, solution, objective = optim.search_SGD(
                    self.ch_capacity, self.ch_net, self.pu_flow, self.pu_net
                )
        else:
            seq1, seq2, solution, objective = optim.search_SGD(
                self.ch_capacity, self.ch_net, self.pu_flow, self.pu_net
            )

        predicted_power = self._estimate_power(
            seq1=seq1,
            seq2=seq2,
            solution=solution,
            feedback=feedback,
            price=price,
        )
        return SolverResult(
            seq1=[int(v) for v in seq1],
            seq2=[int(v) for v in seq2],
            solution=[float(v) for v in solution],
            objective=float(objective),
            predicted_power_kw=predicted_power,
        )

    def _estimate_power(
        self,
        seq1: Sequence[int],
        seq2: Sequence[int],
        solution: Sequence[float],
        feedback: PlantFeedback,
        price: float,
    ) -> float:
        if self.power_estimator is not None:
            return float(
                self.power_estimator(
                    seq1=seq1,
                    seq2=seq2,
                    solution=solution,
                    feedback=feedback,
                    price=price,
                )
            )

        from numerical_experiment.chilled_water_optimization.All_ICNN_optim.IcnnBasedOptimizer import (
            Config,
        )
        from numerical_experiment.chilled_water_optimization.utils import subproblem

        subi = subproblem(
            SEQ1=list(seq1),
            SEQ2=list(seq2),
            DC=self.ch_capacity,
            NET=self.ch_net,
            DF=self.pu_flow,
            COM=self.pu_net,
        )
        config = Config(
            subs=subi,
            unctrl_var=feedback.as_unctrl_var(),
            constraint=float(feedback.Q_load_kw),
            price=float(price),
            tes_soc=float(feedback.soc_kwh) if self.tes_enabled else 0.0,
            tes_config=dict(self.tes_config) if self.tes_enabled else None,
            tes_dt_hours=self.dt_hours,
        )
        x = torch.tensor(solution, dtype=torch.float64).reshape(-1, 1)
        total_power, _chiller_power, _pump_power, _cost, _s_tes, _cooling = (
            config.obj_power(x)
        )
        return float(total_power.detach())

    # ---------------------------------------------------------------- unpacking
    def unpack_solution(
        self,
        seq1: Sequence[int],
        seq2: Sequence[int],
        solution: Sequence[float],
    ) -> tuple[list[float], list[float], float, float]:
        """Expand the reduced solution into full-length physical arrays.

        Returns ``(plr_full, omega_full, tcho_C, s_tes_kw)``.
        """
        seq1 = [int(v) for v in seq1]
        seq2 = [int(v) for v in seq2]
        solution = [float(v) for v in solution]

        if len(seq1) != self.n_ch:
            raise OptimizerError(f"chiller sequence length {len(seq1)} != {self.n_ch}")
        if len(seq2) != self.n_pu:
            raise OptimizerError(f"pump sequence length {len(seq2)} != {self.n_pu}")
        if not solution:
            raise OptimizerError("empty solution vector")

        n_on_ch = sum(seq1)
        n_on_pu = sum(seq2)
        extra = 1 if self.tes_enabled else 0
        expected = 1 + n_on_ch + n_on_pu + extra
        if len(solution) != expected:
            raise OptimizerError(
                "solution length mismatch: "
                f"got {len(solution)}, expected {expected} "
                f"(1 Tcho + {n_on_ch} PLR + {n_on_pu} omega + {extra} S_tes)"
            )

        tcho = solution[0]
        plr_active = solution[1 : 1 + n_on_ch]
        omega_active = solution[1 + n_on_ch : 1 + n_on_ch + n_on_pu]
        s_tes = solution[-1] if self.tes_enabled else 0.0

        plr_full = [0.0] * self.n_ch
        omega_full = [0.0] * self.n_pu
        for index, value in zip(self._on_indices(seq1), plr_active):
            plr_full[index] = float(value)
        for index, value in zip(self._on_indices(seq2), omega_active):
            omega_full[index] = float(value)

        return plr_full, omega_full, float(tcho), float(s_tes)

    @staticmethod
    def _on_indices(seq: Sequence[int]) -> list[int]:
        return [i for i, flag in enumerate(seq) if int(flag) == 1]

    # -------------------------------------------------------------- conversion
    def _build_command(
        self,
        result: SolverResult,
        feedback: PlantFeedback,
        price: float,
    ) -> ControlCommand:
        plr_full, omega_full, tcho_raw, s_tes_raw = self.unpack_solution(
            result.seq1, result.seq2, result.solution
        )
        warnings_list: list[str] = []

        if not all(
            _is_finite(v) for v in [tcho_raw, s_tes_raw, *plr_full, *omega_full]
        ):
            raise OptimizerError("optimizer returned non-finite controls")

        tcho = self._clip_tcho(tcho_raw, price, warnings_list)
        tcho = self._rate_limit_tcho(tcho, price, warnings_list)

        plr_full = [min(max(v, 0.0), 1.0) for v in plr_full]

        n_on_ch = sum(int(v) for v in result.seq1)
        n_on_pu = sum(int(v) for v in result.seq2)
        raw_omega_active = [
            float(v) for v in result.solution[1 + n_on_ch : 1 + n_on_ch + n_on_pu]
        ]
        omega_active = [min(max(v, 0.0), 1.0) for v in raw_omega_active]
        omega_full = [0.0] * self.n_pu
        for index, value in zip(self._on_indices(result.seq2), omega_active):
            omega_full[index] = value
        if any(
            abs(v - o) > 1e-6 for v, o in zip(omega_active, raw_omega_active)
        ):
            warnings_list.append("omega projected into [0, 1]")

        s_tes = self._clip_s_tes(s_tes_raw, feedback, warnings_list)

        predicted_power = result.predicted_power_kw
        predicted_energy = (
            None if predicted_power is None else predicted_power * self.dt_hours
        )
        energy_cost = (
            None
            if predicted_power is None
            else predicted_power * self.dt_hours * float(price)
        )

        return ControlCommand(
            chiller_on=[int(v) for v in result.seq1],
            chiller_plr=plr_full,
            pump_on=[int(v) for v in result.seq2],
            pump_omega=omega_full,
            tcho_C=tcho,
            s_tes_kw=s_tes,
            predicted_power_kw=predicted_power,
            predicted_energy_kwh=predicted_energy,
            energy_cost_yuan=energy_cost,
            objective=result.objective,
            feasible=True,
            projected=bool(warnings_list),
            warnings=warnings_list,
        )

    def _clip_tcho(self, tcho: float, price: float, warnings_list: list[str]) -> float:
        lo, hi = tcho_bounds_for_price(price)
        clipped = min(max(tcho, lo), hi)
        if abs(clipped - tcho) > 1e-9:
            warnings_list.append(f"Tcho clipped into [{lo}, {hi}] degC")
        return clipped

    def _rate_limit_tcho(
        self, tcho: float, price: float, warnings_list: list[str]
    ) -> float:
        if self._last_tcho_c is None or self.tcho_ramp_limit_c is None:
            return tcho
        lo, hi = tcho_bounds_for_price(price)
        lower = max(lo, self._last_tcho_c - self.tcho_ramp_limit_c)
        upper = min(hi, self._last_tcho_c + self.tcho_ramp_limit_c)
        limited = min(max(tcho, lower), upper)
        if abs(limited - tcho) > 1e-9:
            warnings_list.append(
                f"Tcho rate-limited to {limited:.3f} degC "
                f"(+-{self.tcho_ramp_limit_c} degC/step)"
            )
        return limited

    def _clip_s_tes(
        self,
        s_tes: float,
        feedback: PlantFeedback,
        warnings_list: list[str],
    ) -> float:
        if not self.tes_enabled:
            return 0.0

        soc = float(feedback.soc_kwh)
        lo, hi = signed_power_bounds(soc, self.tes_config, self.dt_hours)
        clipped = max(lo, min(float(s_tes), hi))
        if abs(clipped - float(s_tes)) > 1e-9:
            warnings_list.append("S_tes clipped by 500/700 kW limit and 5%-100% SOC window")
        return clipped

    # ---------------------------------------------------------------- fallback
    def safe_command(
        self, reason: str, prev_command: ControlCommand | None = None
    ) -> ControlCommand:
        """Public entry point for the driver-level last-resort fallback."""
        return self._fallback(reason, prev_command)

    def _fallback(self, reason: str, prev_command: ControlCommand | None) -> ControlCommand:
        base = prev_command or self._last_command
        chiller_on = list(base.chiller_on) if base else [1] * self.n_ch
        chiller_plr = list(base.chiller_plr) if base else [0.5] * self.n_ch
        pump_on = list(base.pump_on) if base else [1] * self.n_pu

        tcho = 7.0
        self._last_tcho_c = tcho
        return ControlCommand(
            chiller_on=chiller_on,
            chiller_plr=chiller_plr,
            pump_on=pump_on,
            pump_omega=[0.7] * self.n_pu,
            tcho_C=tcho,
            s_tes_kw=0.0,
            predicted_power_kw=None,
            predicted_energy_kwh=None,
            energy_cost_yuan=None,
            objective=None,
            feasible=False,
            fallback_reason=str(reason),
            projected=False,
            warnings=[],
        )

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _feedback_is_finite(feedback: PlantFeedback) -> bool:
        values = [
            feedback.Q_load_kw,
            feedback.Tco_C,
            feedback.Tci_C,
            feedback.Tchi_C,
            feedback.dp_kpa,
            feedback.soc_kwh,
        ]
        return all(_is_finite(float(v)) for v in values)

    def _run_with_timeout(self, fn: Callable[[], SolverResult], timeout_s: float | None):
        if timeout_s is None or timeout_s <= 0:
            return fn()

        result: dict = {}

        def target() -> None:
            try:
                result["value"] = fn()
            except BaseException as exc:  # noqa: BLE001 - forwarded to caller
                result["error"] = exc

        thread = threading.Thread(target=target, name="icnn-optim", daemon=True)
        thread.start()
        thread.join(timeout_s)
        if thread.is_alive():
            # Python cannot kill a CPU-bound thread.  The daemon thread is left
            # to finish on its own; the driver keeps running with a safe command.
            raise OptimizerTimeout(
                f"optimizer exceeded {timeout_s:.1f} s; continuing with fallback"
            )
        if "error" in result:
            raise result["error"]
        return result["value"]


def load_default_assets(module_dir: Path | None = None):
    """Load the PICNN/FICNN weights exactly as the case study does."""
    from numerical_experiment.chilled_water_optimization.utils import (
        init_nn,
        init_pump_net,
    )
    from src import PICNN

    module_dir = Path(module_dir or Path(__file__).resolve().parent)
    activ = PICNN.smooth_leaky_ReLU(0.01)
    with _chdir(module_dir):
        ch_net = init_nn(
            path="../param/CH_Params_", nconvex_activ=activ, convex_activ=activ
        )
        pu_net = init_pump_net()
    return ch_net, pu_net


@contextmanager
def _chdir(path: Path):
    previous = Path.cwd()
    try:
        import os

        os.chdir(path)
        yield
    finally:
        import os

        os.chdir(previous)


def _is_finite(value: float) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False
