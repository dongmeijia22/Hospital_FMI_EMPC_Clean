"""FMI 2.0 CS master, SI boundary, 900 s receding-horizon dispatch.

Python 3.10+, numpy, pandas, matplotlib; pyfmi preferred, otherwise fmpy.
Run --inspect-only before simulation. The bundled forecast dispatcher is a
transparent example, NOT the trained ICNN/DFS+PGD solver. To use a real solver:
  --controller my_empc:solve
The callable receives a request dict (SI units) and returns a command dict.
Existing IcnnBasedOptimizer.py / case_study.py are never imported or modified.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import itertools
import json
import logging
import math
import platform
import shutil
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

LOG = logging.getLogger("cosimulation_empc")
START_TIME = 16934400.0
STOP_TIME = 17539200.0
STEP_SIZE = 900.0
FMU_NAME = "Model3_ThreeChillersPumps_PID.fmu"
BASELINE_COMMIT = "5f05582ebbefa4fee633f3646125b1e549ccc008"
INPUTS = {
    **{f"u_chi_on[{i}]": ("Boolean", None) for i in range(1, 4)},
    **{f"u_chi_TSet[{i}]": ("Real", "K") for i in range(1, 4)},
    **{f"u_chp_speed[{i}]": ("Real", "1") for i in range(1, 4)},
    "u_S_ch": ("Real", "W"), "u_S_dis": ("Real", "W"),
    "u_TRoomSet": ("Real", "K"),
}
OUTPUTS = {
    "y_SOC": ("Real", "1"), "y_E_tes": ("Real", "J"),
    "y_Psys": ("Real", "W"),
    **{f"y_{group}[{i}]": ("Real", "W")
       for group in ("Pchi", "Pchp", "Pctp") for i in range(1, 4)},
    **{name: ("Real", "K") for name in ("y_TRoom", "y_TSupCHW", "y_TReturn")},
    "y_Q_cool": ("Real", "W"),
}
OPTIONAL_OUTPUTS = {
    "y_TOutdoor": ("Real", "K"), "y_S_ch": ("Real", "W"),
    "y_S_dis": ("Real", "W"), "y_Q_plant": ("Real", "W"),
    "y_Q_balance_error": ("Real", "W"), "y_Q_tes_spill": ("Real", "W"),
    "y_dpCHW": ("Real", "Pa"), "y_Eelectric": ("Real", "J"),
}
INTERNAL_DIAGNOSTICS = ("pidRoom.y", "y_fan", "y_valve", "m_chw", "S_ch", "S_dis")
RECEIVERS = {**{f"chi{i}.on": f"u_chi_on[{i}]" for i in range(1, 4)},
             **{f"chi{i}.TSet": f"u_chi_TSet[{i}]" for i in range(1, 4)},
             **{f"mov_chp{i}.y": f"u_chp_speed[{i}]" for i in range(1, 4)},
             "pidRoom.u_s": "u_TRoomSet"}


class InterfaceError(RuntimeError):
    """The FMU does not implement the agreed interface."""


@dataclass
class Config:
    start_time: float = START_TIME
    stop_time: float = STOP_TIME
    step_size: float = STEP_SIZE
    horizon: int = 16
    capacity_j: float = 3650 * 3.6e6
    charge_max_w: float = 500000.0
    discharge_max_w: float = 700000.0
    eta_ch: float = 0.95
    eta_dis: float = 0.92
    precool_c: float = 22.0
    valley_price: float = 0.35
    flat_price: float = 0.70
    peak_price: float = 1.20
    dwell_steps: int = 2
    soc_min: float = 0.05
    soc_max: float = 1.0
    sample_step: float = STEP_SIZE
    chiller_policy: str = "all_on"

    def validate(self) -> None:
        for name in ("start_time", "stop_time", "step_size", "capacity_j",
                     "charge_max_w", "discharge_max_w", "precool_c",
                     "valley_price", "flat_price", "peak_price"):
            if not math.isfinite(getattr(self, name)):
                raise ValueError(f"Non-finite configuration: {name}")
        if self.step_size <= 0 or self.stop_time <= self.start_time:
            raise ValueError("Require stop > start and step_size > 0")
        steps = (self.stop_time - self.start_time) / self.step_size
        if not math.isclose(steps, round(steps), abs_tol=1e-8):
            raise ValueError("Simulation duration must be an integer number of steps")
        if not 18 <= self.precool_c <= 26 or self.horizon < 1:
            raise ValueError("Require 18 <= precool_c <= 26 and horizon >= 1")
        if self.capacity_j <= 0 or not 0 < self.eta_ch <= 1 or not 0 < self.eta_dis <= 1:
            raise ValueError("Invalid TES capacity or efficiency")
        if min(self.valley_price, self.flat_price, self.peak_price) < 0:
            raise ValueError("Tariffs must be nonnegative")
        if not 0 <= self.soc_min < self.soc_max <= 1:
            raise ValueError("Require 0 <= SOC_MIN < SOC_MAX <= 1")
        if self.sample_step <= 0 or not math.isclose(self.step_size/self.sample_step,
                round(self.step_size/self.sample_step), abs_tol=1e-8):
            raise ValueError("sample_step must divide the control interval exactly")


def parse_interface(fmu_path: Path) -> tuple[ET.Element, dict[str, dict[str, Any]]]:
    with zipfile.ZipFile(fmu_path) as archive:
        root = ET.fromstring(archive.read("modelDescription.xml"))
        if root.get("fmiVersion") != "2.0" or root.find("CoSimulation") is None:
            raise InterfaceError("Export as FMI 2.0 Co-Simulation, not Model Exchange")
        type_units = {}
        types = root.find("TypeDefinitions")
        if types is not None:
            for item in types:
                if len(item):
                    type_units[item.get("name")] = item[0].get("unit")
        variables = {}
        model_variables = root.find("ModelVariables")
        if model_variables is None:
            raise InterfaceError("Missing ModelVariables")
        for item in model_variables:
            typed = next((x for x in item if x.tag in
                          ("Real", "Boolean", "Integer", "String", "Enumeration")), None)
            if typed is None:
                continue
            name = item.get("name")
            variables[name] = {
                "vr": int(item.get("valueReference")), "type": typed.tag,
                "causality": item.get("causality", "local"),
                "unit": typed.get("unit", type_units.get(typed.get("declaredType"))),
                "start": typed.get("start"),
            }
    errors = []
    for causality, specs in (("input", INPUTS), ("output", OUTPUTS)):
        for name, (kind, unit) in specs.items():
            variable = variables.get(name)
            if variable is None:
                errors.append(f"missing {causality}: {name}")
                continue
            if variable["causality"] != causality or variable["type"] != kind:
                errors.append(f"{name}: expected {causality} {kind}, got {variable}")
            if unit is not None and variable["unit"] != unit:
                if not (unit == "1" and variable["unit"] in (None, "", "1")):
                    errors.append(f"{name}: expected unit {unit}, got {variable['unit']}")
    for name, (kind, unit) in OPTIONAL_OUTPUTS.items():
        if name in variables:
            v = variables[name]
            if v["causality"] != "output" or v["type"] != kind or v["unit"] != unit:
                errors.append(f"Optional diagnostic {name} has incompatible metadata: {v}")
    cs = root.find("CoSimulation")
    if cs.get("needsExecutionTool", "false") == "true":
        errors.append("FMU requires an external execution tool")
    if errors:
        raise InterfaceError("FMU interface mismatch; re-export the updated .mo:\n  "
                             + "\n  ".join(errors))
    return root, variables


class FmuSession:
    """A common get/set/do_step facade over PyFMI and FMPy, with safe teardown."""

    def __init__(self, fmu_path: Path, backend: str = "auto"):
        self.path = fmu_path.resolve()
        self.root, self.variables = parse_interface(self.path)
        self.backend = backend
        self.model = None
        self.unzip_dir = None
        self.initialized = False
        self.current_time = None
        self.output_names = list(OUTPUTS) + [n for n in OPTIONAL_OUTPUTS if n in self.variables]
        self.output_names += [n for n in INTERNAL_DIAGNOSTICS if n in self.variables]

    def initialize(self, config: Config, initial_command: dict[str, Any]) -> None:
        import os
        os.chdir(Path(__file__).resolve().parent)
        if self.backend in ("auto", "pyfmi"):
            try:
                pyfmi = importlib.import_module("pyfmi")
            except (ImportError, OSError) as exc:
                if self.backend == "pyfmi":
                    raise RuntimeError("PyFMI is unavailable") from exc
                LOG.info("PyFMI unavailable (%s); selecting FMPy", exc)
                self.backend = "fmpy"
            else:
                self.backend = "pyfmi"
                self.model = pyfmi.load_fmu(str(self.path), kind="CS", log_level=3)
        if self.backend == "fmpy":
            try:
                from fmpy import extract, read_model_description
                from fmpy.fmi2 import FMU2Slave
            except ImportError as exc:
                raise RuntimeError("Install pyfmi or fmpy in this Python environment") from exc
            md = read_model_description(str(self.path), validate=True)
            self.unzip_dir = extract(str(self.path))
            self.model = FMU2Slave(guid=md.guid,
                                  modelIdentifier=md.coSimulation.modelIdentifier,
                                  unzipDirectory=self.unzip_dir,
                                  instanceName="plant_empc")
            self.model.instantiate()
            self.model.setupExperiment(startTime=config.start_time,
                                       stopTime=config.stop_time, tolerance=1e-6)
            # Inputs MUST be seeded before exitInitializationMode: no zero-K starts.
            self.set_command(initial_command)
            self.model.enterInitializationMode()
            self.set_command(initial_command)
            self.model.exitInitializationMode()
        else:
            self.model.setup_experiment(start_time=config.start_time,
                                        stop_time=config.stop_time, tolerance=1e-6)
            self.set_command(initial_command)
            self.model.enter_initialization_mode()
            self.set_command(initial_command)
            self.model.exit_initialization_mode()
        self.initialized = True
        self.current_time = config.start_time

    def set_command(self, command: dict[str, Any]) -> None:
        for name, value in flatten_command(command).items():
            if self.backend == "pyfmi":
                self.model.set(name, value)
            else:
                vr = [self.variables[name]["vr"]]
                if self.variables[name]["type"] == "Boolean":
                    self.model.setBoolean(vr, [bool(value)])
                else:
                    self.model.setReal(vr, [float(value)])

    def read(self) -> dict[str, float]:
        values = {}
        for name in self.output_names:
            if self.backend == "pyfmi":
                values[name] = float(self.model.get(name)[0])
            else:
                values[name] = float(self.model.getReal([self.variables[name]["vr"]])[0])
        if not all(math.isfinite(v) for v in values.values()):
            raise RuntimeError(f"Non-finite FMU feedback: {values}")
        if not -1e-5 <= values["y_SOC"] <= 1 + 1e-5:
            raise RuntimeError(f"TES state outside physical bounds: SOC={values['y_SOC']}")
        if not 250 < values["y_TRoom"] < 350:
            raise RuntimeError(f"Invalid room temperature (K): {values['y_TRoom']}")
        expected = sum(values[f"y_{g}[{i}]"] for g in ("Pchi", "Pchp", "Pctp")
                       for i in range(1, 4))
        if not math.isclose(expected, values["y_Psys"], rel_tol=1e-5, abs_tol=1):
            raise RuntimeError("y_Psys does not equal sum of the nine equipment powers")
        return values

    def read_commands(self) -> dict[str, float]:
        """FMI input readback and actual actuator receiver values; not sent-command copies."""
        values = {}
        for name in list(INPUTS) + [n for n in RECEIVERS if n in self.variables]:
            v = self.variables[name]
            if self.backend == "pyfmi":
                value = self.model.get(name)[0]
            elif v['type'] == 'Boolean':
                value = self.model.getBoolean([v['vr']])[0]
            else:
                value = self.model.getReal([v['vr']])[0]
            values['received__'+name] = float(value)
        return values

    def do_step(self, current_time: float, step_size: float, new_step: bool = True) -> None:
        if not math.isclose(current_time, self.current_time, abs_tol=1e-6):
            raise RuntimeError("FMI master/FMU communication time mismatch")
        if self.backend == "pyfmi":
            status = self.model.do_step(current_time, step_size, new_step=new_step)
        else:
            # Use the status-returning binding: FMPy's doStep() discards the code.
            status = self.model.fmi2DoStep(self.model.component, current_time,
                                           step_size, True)
        if status is None or int(status) not in (0, 1):
            # Never retry a failed macro step without restoring FMU state first.
            raise RuntimeError(f"FMI doStep failed/pending/discarded: status={status}, t={current_time}")
        if int(status) == 1:
            LOG.warning("FMU returned Warning at t=%s; inspect FMU log", current_time)
        self.current_time = current_time + step_size
        return int(status)

    def close(self) -> None:
        try:
            if self.model is not None:
                try:
                    if self.initialized:
                        self.model.terminate()
                finally:
                    if self.backend == "fmpy":
                        self.model.freeInstance()
                    elif hasattr(self.model, "free_instance"):
                        self.model.free_instance()
        except Exception:
            LOG.warning("FMU cleanup reported an error", exc_info=True)
        finally:
            self.model = None
            if self.unzip_dir:
                shutil.rmtree(self.unzip_dir, ignore_errors=True)
                self.unzip_dir = None


def flatten_command(command: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for key in ("u_chi_on", "u_chi_TSet", "u_chp_speed"):
        for i, value in enumerate(command[key], 1):
            result[f"{key}[{i}]"] = value
    for key in ("u_S_ch", "u_S_dis", "u_TRoomSet"):
        result[key] = command[key]
    return result


def validate_command(command: dict[str, Any], soc: float, config: Config) -> dict[str, Any]:
    """Reject unit/type mistakes, enforce interlock and one-step TES feasibility."""
    result = {}
    for key, low, high in (("u_chi_TSet", 278.71, 280.15),
                           ("u_chp_speed", 0.2, 1.0)):
        values = list(command[key])
        if len(values) != 3:
            raise ValueError(f"{key} must have exactly three entries")
        result[key] = [float(v) for v in values]
        if any(not math.isfinite(v) or v < low - 1e-9 or v > high + 1e-9
               for v in result[key]):
            raise ValueError(f"{key} must be in [{low}, {high}], got {values}")
    flags = list(command["u_chi_on"])
    if len(flags) != 3 or any(not isinstance(v, (bool, np.bool_)) and
                              not (type(v) is int and v in (0, 1)) for v in flags):
        raise ValueError("u_chi_on must be three bools or integer 0/1; strings are invalid")
    result["u_chi_on"] = [bool(v) for v in flags]
    for key in ("u_S_ch", "u_S_dis", "u_TRoomSet"):
        result[key] = float(command[key])
        if not math.isfinite(result[key]):
            raise ValueError(f"{key} is not finite")
    if not 291.15 <= result["u_TRoomSet"] <= 299.15:
        raise ValueError("u_TRoomSet must be Kelvin in [291.15, 299.15]")
    if min(result["u_S_ch"], result["u_S_dis"]) < 0:
        raise ValueError("TES power must be nonnegative W")
    if result["u_S_ch"] > 0 and result["u_S_dis"] > 0:
        raise ValueError("TES charge and discharge are mutually exclusive")
    soc = float(np.clip(soc, 0, 1))
    # 0.995 headroom prevents boundary chatter under a held 900 s command.
    result["u_S_ch"] = min(result["u_S_ch"], config.charge_max_w,
                            0.995 * max(0, config.soc_max-soc)*config.capacity_j / (config.eta_ch*config.step_size))
    result["u_S_dis"] = min(result["u_S_dis"], config.discharge_max_w,
                             0.995*max(0, soc-config.soc_min)*config.capacity_j*config.eta_dis/config.step_size)
    return result


def tariff_at(current_time: float, config: Config) -> tuple[str, float]:
    """Requested Guangdong schedule; rates are configurable example CNY/kWh."""
    hour = (current_time % 86400) / 3600
    if hour < 8:
        return "valley", config.valley_price
    if 10 <= hour < 12 or 14 <= hour < 19:
        return "peak", config.peak_price
    return "flat", config.flat_price


def nominal_load_w(current_time: float) -> float:
    hours = [0, 7, 8, 9, 12, 14, 18, 20, 24]
    loads = [250, 300, 700, 1200, 1000, 1600, 1500, 600, 250]
    return 1000 * float(np.interp((current_time % 86400)/3600, hours, loads))


@dataclass
class ControllerContext:
    config: Config
    feedback: dict[str, float] = field(default_factory=dict)
    previous: dict[str, Any] | None = None
    chiller_age: list[int] = field(default_factory=lambda: [100, 100, 100])
    load_table: pd.DataFrame | None = None
    hook: Callable | None = None
    scenario: str = "empc"

    def request(self, t: float, soc: float, room_k: float) -> dict[str, Any]:
        cfg = self.config
        times = [t + i*cfg.step_size for i in range(cfg.horizon)]
        if self.load_table is not None:
            loads = np.interp(times, self.load_table.time_s, self.load_table.load_w).tolist()
        else:
            measured = max(0.0, self.feedback.get("y_Q_cool", nominal_load_w(t)))
            ratio = float(np.clip(measured/max(nominal_load_w(t), 1), 0.4, 2))
            loads = [ratio*nominal_load_w(ti) for ti in times]
        return {
            "time_s": t, "step_s": cfg.step_size, "soc_fraction": soc,
            "tes_energy_j": soc*cfg.capacity_j, "room_temperature_k": room_k,
            "feedback_si": dict(self.feedback), "previous_command": self.previous,
            "forecast_time_s": times, "forecast_load_w": loads,
            "forecast_price_cny_kwh": [tariff_at(ti, cfg)[1] for ti in times],
            "tes": {"capacity_j": cfg.capacity_j, "charge_max_w": cfg.charge_max_w,
                    "discharge_max_w": cfg.discharge_max_w,
                    "soc_min": cfg.soc_min, "soc_max": cfg.soc_max,
                    "eta_ch": cfg.eta_ch, "eta_dis": cfg.eta_dis},
            "equipment": {"chiller_capacity_w": [1758000, 1758000, 717000],
                          "pump_flow_kg_s": [91.67, 91.67, 37.78]},
            "unit_contract": "Temperatures K, powers W, energy J, SOC fraction, speed fraction",
        }


def solve_empc_step(current_time: float, current_soc: float, current_room_temp: float,
                    *, context: ControllerContext | None = None) -> dict[str, Any]:
    """Public extension point. ICNN/DFS+PGD hook: solve(request_si) -> u_cmd.

    Legacy optimizer uses degC/kW/kWh. Convert explicitly in that hook; its signed
    S_tes kW maps to charge=max(S_tes,0)*1000, discharge=max(-S_tes,0)*1000.
    Do not pass a reduced active-device solution vector directly to the FMU.
    """
    ctx = context or ControllerContext(Config())
    cfg = ctx.config
    request = ctx.request(current_time, current_soc, current_room_temp)
    if ctx.hook is not None and ctx.scenario != "baseline":
        return ctx.hook(request)
    mode, price = tariff_at(current_time, cfg)
    charge = discharge = 0.0
    target_c = 26.0
    if ctx.scenario != "baseline":
        if mode == "valley":
            hours_to_eight = max(cfg.step_size/3600, 8-(current_time % 86400)/3600)
            charge = min(cfg.charge_max_w, max(0, 0.95-current_soc)*cfg.capacity_j /
                         (cfg.eta_ch*hours_to_eight*3600))
            target_c = cfg.precool_c
        elif mode == "peak":
            hour = (current_time % 86400)/3600
            peak_hours_left = (12-hour+5) if hour < 12 else (19-hour)
            discharge = min(cfg.discharge_max_w,
                            max(0, current_soc-cfg.soc_min)*cfg.capacity_j*cfg.eta_dis /
                            max(cfg.step_size, peak_hours_left*3600),
                            0.8*request["forecast_load_w"][0])
        else:
            target_c = 24.5
    if ctx.scenario == "no_tes":
        # Attribution check: same predictor, temperature policy and equipment scheduler,
        # with TES dispatch disabled. Still an algorithm-level ablation, not identical actuators.
        charge = discharge = 0.0
    # Enumerate subsets for a conservative capacity-feasible example. This is
    # not the user's trained surrogate optimizer and does not dispatch PLRs.
    demand = max(request["forecast_load_w"][:4])*1.2 + charge - discharge
    capacity = [1758000, 1758000, 717000]
    chosen = [True, True, True]
    if ctx.scenario != "baseline" and cfg.chiller_policy == "enumerate":
        candidates = []
        for flags in itertools.product((False, True), repeat=3):
            total = sum(q for q, on in zip(capacity, flags) if on)
            if total < max(demand, 400000):
                continue
            if ctx.previous and any(on != old and age < cfg.dwell_steps for on, old, age
                                    in zip(flags, ctx.previous["u_chi_on"], ctx.chiller_age)):
                continue
            candidates.append((total, list(flags)))
        if candidates:
            chosen = min(candidates, key=lambda item: item[0])[1]
    # Pump banks remain hydraulically connected even with chillers disabled.
    # Keep every pump >= 0.2; there are no branch isolation/check valves here.
    prior_speed = ctx.previous["u_chp_speed"][0] if ctx.previous else 0.85
    pressure = ctx.feedback.get("y_dpCHW", 180000.0)
    speed = float(np.clip(prior_speed + 0.15*(180000-pressure)/180000, 0.35, 1.0))
    t_chiller = 279.15 if mode == "valley" else 280.15
    return {"u_chi_on": chosen, "u_chi_TSet": [t_chiller]*3,
            "u_chp_speed": [speed]*3, "u_S_ch": charge, "u_S_dis": discharge,
            "u_TRoomSet": target_c+273.15}


def initial_command() -> dict[str, Any]:
    return {"u_chi_on": [True]*3, "u_chi_TSet": [279.15]*3,
            "u_chp_speed": [0.85]*3, "u_S_ch": 0.0, "u_S_dis": 0.0,
            "u_TRoomSet": 299.15}


def save_frame(frame: pd.DataFrame, path: Path) -> None:
    temp = path.with_suffix(".tmp.csv")
    frame.to_csv(temp, index=False, encoding="utf-8-sig")
    temp.replace(path)


def run_scenario(fmu_path: Path, config: Config, output_dir: Path, backend: str,
                 context: ControllerContext) -> pd.DataFrame:
    config.validate()
    rows = []
    samples = []
    session = FmuSession(fmu_path, backend)
    total = round((config.stop_time-config.start_time)/config.step_size)
    file_name = "baseline_results.csv" if context.scenario == "baseline" else "cosimulation_results.csv"
    samples_file = "baseline_samples.csv" if context.scenario == "baseline" else "cosimulation_samples.csv"
    run_tick = time.perf_counter()
    status_counts = {0: 0, 1: 0}
    try:
        session.initialize(config, initial_command())
        initial = session.read()
        samples.append(dict(time_s=config.start_time, step=-1, phase="initialized", **initial,
                            **flatten_command(initial_command()),
                            **(session.read_commands() if hasattr(session, 'read_commands') else {})))
        for k in range(total):
            t = config.start_time + k*config.step_size
            feedback = session.read()
            context.feedback = feedback
            tick = time.perf_counter()
            # Invalid solver output is fatal: never silently treat it as optimized control.
            proposal = solve_empc_step(t, feedback["y_SOC"], feedback["y_TRoom"], context=context)
            command = validate_command(proposal, feedback["y_SOC"], config)
            solve_s = time.perf_counter()-tick
            session.set_command(command)
            # Capture left-end power AFTER applying the current command.
            applied = session.read()
            readback = session.read_commands() if hasattr(session, 'read_commands') else {}
            samples.append(dict(time_s=t,step=k,phase="after_set",**applied,
                                **flatten_command(command),**readback))
            step_tick = time.perf_counter()
            for j in range(round(config.step_size/config.sample_step)):
                sub_t = t + j*config.sample_step
                status = session.do_step(sub_t, config.sample_step, new_step=True)
                status_counts[0 if status is None else status] += 1
                after = session.read()
                received = session.read_commands() if hasattr(session, 'read_commands') else {}
                samples.append(dict(time_s=sub_t+config.sample_step,step=k,phase="after_step",
                                    fmi_status=0 if status is None else status,**after,
                                    **flatten_command(command),**received))
            step_wall_s = time.perf_counter()-step_tick
            mode, price = tariff_at(t, config)
            if "y_Eelectric" in after:
                energy_kwh = (after["y_Eelectric"]-feedback["y_Eelectric"])/3.6e6
                energy_method = "FMU_integral"
            else:
                energy_kwh = 0.5*(applied["y_Psys"]+after["y_Psys"])*config.step_size/3.6e6
                energy_method = "trapezoid_estimate"
            if energy_kwh < -1e-6:
                raise RuntimeError("Electrical energy integral decreased")
            row = {"step": k, "scenario": context.scenario, "time_s": t,
                   "time_end_s": t+config.step_size,
                   "local_time": (pd.Timestamp("2001-01-01", tz="Asia/Shanghai") +
                                  pd.Timedelta(seconds=t)).isoformat(),
                   "tariff_period": mode, "price_cny_kwh": price,
                   "energy_kwh": energy_kwh, "cost_cny": energy_kwh*price,
                   "energy_method": energy_method, "solve_seconds": solve_s,
                   "step_wall_s": step_wall_s,
                   "forecast_load_w": context.request(t, feedback["y_SOC"],
                                                       feedback["y_TRoom"])["forecast_load_w"][0]}
            row.update({f"before__{name}": value for name, value in feedback.items()})
            row.update(after)
            row.update(received)
            row.update(flatten_command(command))
            rows.append(row)
            previous = context.previous or initial_command()
            context.chiller_age = [age+1 if new == old else 1 for age, new, old
                                   in zip(context.chiller_age, command["u_chi_on"], previous["u_chi_on"])]
            context.previous = command
            if k % 16 == 0 or k == total-1:
                save_frame(pd.DataFrame(rows), output_dir/file_name)
                save_frame(pd.DataFrame(samples), output_dir/samples_file)
                LOG.info("%s %d/%d: room=%.2f C SOC=%.3f P=%.1f kW", context.scenario,
                         k+1, total, after["y_TRoom"]-273.15,
                         after["y_SOC"], after["y_Psys"]/1000)
        return pd.DataFrame(rows)
    finally:
        if rows:
            save_frame(pd.DataFrame(rows), output_dir/file_name)
        if samples:
            save_frame(pd.DataFrame(samples), output_dir/samples_file)
        runtime = dict(scenario=context.scenario, backend=session.backend if hasattr(session,'backend') else 'test',
                       completed_control_steps=len(rows), fmi_status_counts=status_counts,
                       wall_seconds=time.perf_counter()-run_tick, control_step_s=config.step_size,
                       sample_step_s=config.sample_step)
        (output_dir/(context.scenario+'_runtime.json')).write_text(json.dumps(runtime,indent=2),encoding='utf-8')
        session.close()


def plot_results(frame: pd.DataFrame, output_dir: Path,
                 baseline: pd.DataFrame | None = None) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10,
                         "axes.spines.top": False, "axes.spines.right": False,
                         "savefig.dpi": 300, "pdf.fonttype": 42})
    day = (frame.time_end_s-frame.time_s.iloc[0])/86400

    def finish(fig, name):
        fig.tight_layout()
        fig.savefig(output_dir/(name+".png"), dpi=300, bbox_inches="tight")
        fig.savefig(output_dir/(name+".pdf"), bbox_inches="tight")
        plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 3.6))
    ax.fill_between(day, 18, 26, color="#d9ead3", alpha=0.5, label="Flexible band: 18–26 C")
    ax.plot(day, frame.y_TRoom-273.15, color="#1f77b4", label="Room")
    ax.step(day, frame.u_TRoomSet-273.15, where="pre", color="#2ca02c", ls="--", label="Setpoint")
    if "y_TOutdoor" in frame:
        ax.plot(day, frame.y_TOutdoor-273.15, color="#d07d26", alpha=0.7, label="Outdoor")
    else:
        ax.text(0.02, 0.95, "Outdoor output unavailable", transform=ax.transAxes, va="top")
    ax.set(xlabel="Elapsed days", ylabel="Temperature (C)")
    ax.legend(ncol=4, loc="upper center", fontsize=8)
    ax.grid(alpha=0.2)
    finish(fig, "figure1_room_temperature")

    fig, axes = plt.subplots(2, 1, figsize=(10, 5.4), sharex=True)
    axes[0].plot(day, frame.y_SOC, color="#4477aa", label="SOC")
    axes[0].set(ylabel="SOC", ylim=(-0.03, 1.03))
    for key, label, color in (("u_S_ch", "Charge command", "#228833"),
                               ("u_S_dis", "Discharge command", "#cc6677")):
        axes[1].step(day, frame[key]/1000, where="pre", label=label, color=color)
    for key, label in (("y_S_ch", "Actual charge, endpoint"), ("y_S_dis", "Actual discharge, endpoint")):
        if key in frame:
            axes[1].plot(day, frame[key]/1000, ls=":", lw=1, label=label)
    axes[1].axhline(500, color="gray", ls="--", lw=0.7, label="500 kW charge limit")
    axes[1].axhline(700, color="black", ls="--", lw=0.7, label="700 kW discharge limit")
    axes[1].set(xlabel="Elapsed days", ylabel="Thermal power (kW)")
    for ax in axes:
        ax.grid(alpha=0.2)
        ax.legend(loc="upper right", fontsize=8, ncol=2)
    finish(fig, "figure2_tes")

    fig, ax = plt.subplots(figsize=(10, 3.8))
    chi = sum(frame[f"y_Pchi[{i}]"] for i in range(1, 4))/1000
    ax.plot(day, chi, color="#66ccee", label="Chiller electrical power")
    power_label = ("Baseline system power" if frame.scenario.iloc[0] == "baseline"
                   else "Controlled system power")
    ax.plot(day, frame.y_Psys/1000, color="#332288", label=power_label)
    if baseline is not None:
        if len(baseline) != len(frame) or not np.allclose(baseline.time_end_s, frame.time_end_s):
            raise ValueError("Baseline and controlled time grids differ")
        ax.plot(day, baseline.y_Psys/1000, color="#cc6677", alpha=0.8,
                label="Simulated baseline: no TES, room 26 C")
    else:
        ax.text(0.02, 0.96, "No baseline run; peak reduction is not established",
                transform=ax.transAxes, va="top", fontsize=8)
    ax.set(xlabel="Elapsed days", ylabel="Electrical power (kW)")
    ax.grid(alpha=0.2)
    ax.legend(fontsize=8)
    finish(fig, "figure3_plant_power")


def resolve_fmu(value: str | None) -> Path:
    if value:
        path = Path(value).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(path)
        return path
    for path in (Path(__file__).with_name(FMU_NAME), Path.cwd()/FMU_NAME,
                 Path(__file__).resolve().parent/"cosim_fmu/standard_interface"/FMU_NAME,
                 Path(__file__).resolve().parent/"cosim_fmu"/FMU_NAME):
        if path.is_file():
            return path.resolve()
    raise FileNotFoundError(f"Specify --fmu PATH/{FMU_NAME}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fmu")
    parser.add_argument("--backend", choices=("auto", "pyfmi", "fmpy"), default="auto")
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).parent/"cosimulation_output")
    parser.add_argument("--start-time", type=float, default=START_TIME)
    parser.add_argument("--stop-time", type=float, default=STOP_TIME)
    parser.add_argument("--step-size", type=float, default=STEP_SIZE)
    parser.add_argument("--sample-step", type=float, default=STEP_SIZE,
                        help="Observation/communication interval; controls still held for step-size")
    parser.add_argument("--chiller-policy", choices=("enumerate", "all_on"), default="all_on",
                        help="all_on avoids switching unisolated parallel chiller branches")
    parser.add_argument("--horizon", type=int, default=16)
    parser.add_argument("--precool-c", type=float, default=22)
    parser.add_argument("--valley-price", type=float, default=0.35)
    parser.add_argument("--flat-price", type=float, default=0.70)
    parser.add_argument("--peak-price", type=float, default=1.20)
    parser.add_argument("--controller", help="External module:function accepting request_si -> u_cmd")
    parser.add_argument("--load-forecast-csv", type=Path, help="Columns time_s,load_w; cover horizon too")
    parser.add_argument("--baseline", action="store_true", help="Run a separate real baseline simulation")
    parser.add_argument("--scenario", choices=("empc", "baseline", "no_tes"), default="empc",
                        help="Use baseline to run only that policy in a separate process")
    parser.add_argument("--inspect-only", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("fontTools").setLevel(logging.WARNING)
    cfg = Config(start_time=args.start_time, stop_time=args.stop_time, step_size=args.step_size,
                 sample_step=args.sample_step,
                 chiller_policy=args.chiller_policy,
                 horizon=args.horizon, precool_c=args.precool_c,
                 valley_price=args.valley_price, flat_price=args.flat_price, peak_price=args.peak_price)
    cfg.validate()
    fmu_path = resolve_fmu(args.fmu)
    root, variables = parse_interface(fmu_path)
    LOG.info("Interface verified: %s, %d variables", root.get("modelName"), len(variables))
    if args.inspect_only:
        print(json.dumps({name: variables[name] for name in (*INPUTS, *OUTPUTS)}, indent=2))
        return 0
    args.output_dir.mkdir(parents=True, exist_ok=True)
    if args.baseline and args.scenario == "baseline":
        raise ValueError("--baseline comparison requires --scenario empc")
    ctx = ControllerContext(cfg, scenario=args.scenario)
    if args.controller:
        module, sep, function = args.controller.partition(":")
        if not sep:
            raise ValueError("Use --controller module:function")
        ctx.hook = getattr(importlib.import_module(module), function)
    if args.load_forecast_csv:
        table = pd.read_csv(args.load_forecast_csv)
        if not {"time_s", "load_w"}.issubset(table.columns):
            raise ValueError("Forecast requires columns time_s,load_w (SI units)")
        table = table[["time_s", "load_w"]].astype(float).sort_values("time_s")
        if (not np.isfinite(table.to_numpy()).all() or table.time_s.duplicated().any()
                or (table.load_w < 0).any()):
            raise ValueError("Forecast requires finite values, unique times and nonnegative loads")
        last_forecast = cfg.stop_time + (cfg.horizon-2)*cfg.step_size
        if table.time_s.iloc[0] > cfg.start_time or table.time_s.iloc[-1] < last_forecast:
            raise ValueError("Forecast CSV does not cover the full rolling horizon")
        ctx.load_table = table
    manifest = {"config": asdict(cfg), "fmu_path": str(fmu_path),
                "fmu_sha256": hashlib.sha256(fmu_path.read_bytes()).hexdigest(),
                "controller": args.controller or "example_forecast_dispatcher",
                "scenario": args.scenario,
                "python": sys.version, "platform": platform.platform(),
                "optimizer_reference_commit": BASELINE_COMMIT,
                "power_scope": "chillers + CHW pumps + condenser pumps; tower fans excluded",
                "tariff_note": "Requested time bands; example rates, not an official billing tariff"}
    manifest_path = args.output_dir/"run_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    frame = run_scenario(fmu_path, cfg, args.output_dir, args.backend, ctx)
    baseline = None
    if args.baseline:
        cs = root.find("CoSimulation")
        if cs.get("canBeInstantiatedOnlyOncePerProcess", "false") == "true":
            raise InterfaceError("This FMU permits only one instance per process; run baseline separately")
        base_ctx = ControllerContext(cfg, load_table=ctx.load_table, scenario="baseline")
        baseline = run_scenario(fmu_path, cfg, args.output_dir, args.backend, base_ctx)
    plot_results(frame, args.output_dir, baseline)
    summary = {"steps": len(frame), "energy_kwh": float(frame.energy_kwh.sum()),
               "cost_cny": float(frame.cost_cny.sum()),
               "room_min_c": float(frame.y_TRoom.min()-273.15),
               "room_max_c": float(frame.y_TRoom.max()-273.15),
               "initial_soc": float(frame['before__y_SOC'].iloc[0]),
               "final_soc": float(frame.y_SOC.iloc[-1]),
               "sampled_peak_kw": float(frame.y_Psys.max()/1000)}
    if baseline is not None:
        summary.update(baseline_energy_kwh=float(baseline.energy_kwh.sum()),
                       baseline_cost_cny=float(baseline.cost_cny.sum()),
                       baseline_final_soc=float(baseline.y_SOC.iloc[-1]),
                       comparison_note="Whole-policy comparison; check terminal SOC and room trajectories before attributing savings",
                       sampled_peak_reduction_kw=float((baseline.y_Psys.max()-frame.y_Psys.max())/1000))
    (args.output_dir/"summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    LOG.info("Completed: %s", summary)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        LOG.exception("Co-simulation failed; completed intervals remain in the CSV")
        raise SystemExit(1)
