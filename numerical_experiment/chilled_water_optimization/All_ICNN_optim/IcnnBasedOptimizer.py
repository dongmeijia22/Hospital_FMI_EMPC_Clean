import time
import csv
from pathlib import Path
import matplotlib.pyplot as plt
import numpy as np
import torch
from numerical_experiment.chilled_water_optimization.conf.tes_spec import (
    E_INITIAL_KWH, DT_HOURS, SOC_MIN, ETA_DIS, normalize_tes_config,
    validate_dt_hours, signed_power_bounds, apply_tes_step,
)

# 【参数自检】统一TES手册规格；网络、损失权重与优化器主迭代不变。

from numerical_experiment.chilled_water_optimization.All_ICNN_optim.BinarySolver_V2 import BinarySolver
from numerical_experiment.chilled_water_optimization.Deterministic_optimizer import Optim
from numerical_experiment.chilled_water_optimization.conf.determinisitcs import SysConfig
from numerical_experiment.chilled_water_optimization.optim import (
    SGD_optim_torch, BFGS_optim_torch, PSO_optim_torch, 
    PSO_optim_MIP_torch, ELR_strategy
)
from numerical_experiment.chilled_water_optimization.utils import (
    init_nn, init_pump_net, PICNN, subproblem, get_sub
)
from numerical_experiment.chilled_water_optimization.All_ICNN_optim.BinarySolverWithConstraint import BiSolverWithConstraint

plt.rc('font', family='Times New Roman')
# baobao

class Config(SysConfig):
    """
    【重构】Config类 - 支持滚动优化、爬坡约束、蓄冷决策变量
    ============================================================
    核心修改：S_tes 作为决策变量参与优化
    ============================================================
    决策变量结构：
    - 无蓄冷：x = [Tcho, PLR1, PLR2, ..., ω1, ω2, ...]
    - 有蓄冷：x = [Tcho, PLR1, PLR2, ..., ω1, ω2, ..., S_tes]
    
    S_tes 的含义：
    - S_tes > 0：蓄冷模式，冷机多制冷 S_tes kW
    - S_tes < 0：放冷模式，冷机少制冷 |S_tes| kW
    
    冷量平衡方程（解绑）：
    Q_chiller = Q_load + S_tes
    """

    def __init__(self, subs, unctrl_var, constraint, price=1.0,
                 future_prices=None, future_constraints=None, horizon=4,
                 use_rolling=False,
               prev_power=None, tes_soc=E_INITIAL_KWH, tes_config=None,
               tes_dt_hours: float = DT_HOURS):
        self.nom_flow = subs["DF"]
        super().__init__(subs, unctrl_var, constraint, price, 
                   prev_power=prev_power, tes_soc=tes_soc, tes_config=tes_config,
                   tes_dt_hours=tes_dt_hours)

        # ========== 决策变量边界 ==========
        self.upper_PLR = torch.ones_like(self.nom_capacity) * self.max_PLR
        self.lower_PLR = torch.ones_like(self.nom_capacity) * self.min_PLR
        self.upper_ratio = torch.ones_like(self.nom_flow) * self.max_omega
        self.lower_ratio = torch.ones_like(self.nom_flow) * self.min_omega
        
        if self.use_tes:
            # 【核心】S_tes 作为决策变量，边界为 [-discharge_max, +charge_max]
            self.upper_bound = torch.hstack((
                torch.tensor(self.max_Tcho), 
                self.upper_PLR, 
                self.upper_ratio,
                torch.tensor([self.tes_charge_max])  # S_tes 上界
            ))
            self.lower_bound = torch.hstack((
                torch.tensor(self.min_Tcho), 
                self.lower_PLR, 
                self.lower_ratio,
                torch.tensor([-self.tes_discharge_max])  # S_tes 下界
            ))
            # 更新维度
            self.dim = self.dim + 1  # 增加 S_tes 维度
        else:
            self.upper_bound = torch.hstack((torch.tensor(self.max_Tcho), self.upper_PLR, self.upper_ratio))
            self.lower_bound = torch.hstack((torch.tensor(self.min_Tcho), self.lower_PLR, self.lower_ratio))

        # ========== 滚动优化参数 ==========
        self.use_rolling = use_rolling
        self.horizon = horizon
        self.future_prices = future_prices if future_prices is not None else []
        self.future_constraints = future_constraints if future_constraints is not None else []

        # 每一步(时段)决策变量维度
        self.step_dim = (self.dim1 + 1) + self.dim2 + (1 if self.use_tes else 0)
        # 真正的滚动优化：把每一步的控制变量都作为决策变量
        if self.use_rolling and self.horizon > 1:
            self.dim = self.step_dim * self.horizon
            self._build_rolling_bounds()

    @staticmethod
    def _tcho_bounds_by_price(price: float):
        """Mirror SysConfig._set_temperature_bounds_by_price but without side effects."""
        if price <= 0.5:
            return 5.0, 7.0
        if price <= 0.9:
            return 6.0, 8.0
        return 7.0, 10.0

    def _pad_horizon(self, values, pad_value, length):
        values = list(values) if values is not None else []
        if len(values) >= length:
            return values[:length]
        return values + [pad_value] * (length - len(values))

    def _horizon_prices(self):
        return [float(self.price)] + self._pad_horizon(self.future_prices, float(self.price), self.horizon - 1)

    def _horizon_constraints(self):
        return [float(self.constraint)] + self._pad_horizon(self.future_constraints, float(self.constraint), self.horizon - 1)

    def _build_rolling_bounds(self):
        """Repeat per-step bounds across the horizon, allowing per-step Tcho bounds based on that step's price."""
        prices = self._horizon_prices()
        upper_chunks = []
        lower_chunks = []

        for step_price in prices:
            tcho_min, tcho_max = self._tcho_bounds_by_price(step_price)
            if self.use_tes:
                upper_chunks.append(torch.hstack((
                    torch.tensor(tcho_max),
                    self.upper_PLR,
                    self.upper_ratio,
                    torch.tensor([self.tes_charge_max])
                )))
                lower_chunks.append(torch.hstack((
                    torch.tensor(tcho_min),
                    self.lower_PLR,
                    self.lower_ratio,
                    torch.tensor([-self.tes_discharge_max])
                )))
            else:
                upper_chunks.append(torch.hstack((torch.tensor(tcho_max), self.upper_PLR, self.upper_ratio)))
                lower_chunks.append(torch.hstack((torch.tensor(tcho_min), self.lower_PLR, self.lower_ratio)))

        self.upper_bound = torch.hstack(upper_chunks)
        self.lower_bound = torch.hstack(lower_chunks)

    def _split_steps(self, x: torch.Tensor):
        x = x.flatten()
        if not (self.use_rolling and self.horizon > 1):
            return [x]
        steps = []
        for k in range(self.horizon):
            start = k * self.step_dim
            end = start + self.step_dim
            steps.append(x[start:end])
        return steps

    def obj_func(self, x):
        x = x.flatten()
        # ========== 【修复】正确解析决策变量，包含 S_tes ==========
        if self.use_tes:
            ch_vars = x[:self.dim1 + 1]      # tcho, plr1, plr2, ...
            ratio = x[self.dim1 + 1:-1]      # ω1, ω2, ...
            S_tes = x[-1]                    # 蓄冷决策变量
        else:
            ch_vars = x[:self.dim1 + 1]
            ratio = x[self.dim1 + 1:]
            S_tes = torch.tensor(0.0, dtype=torch.float64)

        # 计算当前时刻的功率
        chiller_power = self.get_chiller_power(ch_vars)
        pump_power = self.get_pump_power(ratio)
        current_power = chiller_power + pump_power

        tchr = self.unctrl_var[2]
        tchs = ch_vars[0]
        sum_Qev = torch.sum(ch_vars[1:] * self.nom_capacity)
        sum_flow = torch.sum(ratio * self.nom_flow)

        # ========== 【修复】使用等效负荷 ==========
        # TES 启用时：Q_eq = Q_load + S_tes
        constraint_eq = self.constraint + S_tes
        f_constraint = self.c * self.rho * sum_flow * (tchr - tchs) / 3600 - constraint_eq
        Q_constraint = sum_Qev - constraint_eq

        term1 = torch.square(f_constraint)
        term2 = torch.square(Q_constraint)

        # ============================================================
        # 【核心】滚动优化累加目标函数
        # ============================================================
        # 简化：使用当前功率作为未来功率估计，并向量化价格累加
        horizon_steps = max(int(self.horizon), 1)
        future = list(self.future_prices) if self.future_prices is not None else []
        future = future[: max(0, horizon_steps - 1)]
        n_missing = max(0, (horizon_steps - 1) - len(future))
        sum_future = torch.tensor(float(sum(future)), dtype=torch.float64)
        total_cost = current_power * (torch.tensor(float(self.price), dtype=torch.float64) * (1 + n_missing) + sum_future)

        # 加上约束惩罚项
        if self.use_tes:
            soc_penalty, power_penalty, incentive = self.calculate_tes_penalties(S_tes)
            tes_total_penalty = soc_penalty + power_penalty + incentive
        else:
            tes_total_penalty = 0.0

        term_ramp = self.calculate_ramp_penalty(current_power)

        # 【新增】高价时放冷奖励（S_tes < 0 且 price > threshold）
        discharge_reward = 0.0
        if self.use_tes and float(self.price) > float(self.tes_high_price_threshold):
            discharge = torch.clamp(-S_tes, min=0.0)
            price_excess = torch.tensor(float(self.price) - float(self.tes_high_price_threshold), dtype=torch.float64)
            discharge_reward = -self.beta_tes_discharge_reward * price_excess * discharge

        fitness = (
            total_cost
            + self.beta1 * term1
            + self.beta2 * term2
            + term_ramp
            + tes_total_penalty
            + discharge_reward
        )
        return fitness

    # ========== 【重构】真正的滚动优化目标函数（MPC 风格） ==========
    def obj_func_rolling(self, x):
        r"""
        真正的滚动优化：在窗口内对每一步的控制量同时决策，并用 SOC 状态方程把各步耦合。

        决策变量（窗口长度 N=horizon）：
        - 无 TES：x = [x0, x1, ..., x(N-1)]，每步 xk = [Tcho_k, PLR_k..., ω_k...]
        - 有 TES：每步额外包含 S_tes_k

        目标函数（窗口内总电费 + 约束罚）：
        $$J = \sum_{k=0}^{N-1} price_k\,P_k + \beta_1\,term1_k + \beta_2\,term2_k + ramp\_penalty + tes\_penalty$$

        其中 SOC 动态：
        $$SOC_{k+1}=SOC_k + \Delta t\,(\eta_c\,max(0,S_k) - max(0,-S_k)/\eta_d)$$
        """
        x = x.flatten()

        # 非滚动模式时，退化为单步目标
        if not (self.use_rolling and self.horizon > 1):
            return self.obj_func(x)

        prices = torch.tensor(self._horizon_prices(), dtype=torch.float64)
        loads = torch.tensor(self._horizon_constraints(), dtype=torch.float64)

        # Reshape decision vector into (horizon, step_dim)
        x_steps = x.reshape(self.horizon, self.step_dim)
        tcho = x_steps[:, 0]
        plr = x_steps[:, 1: self.dim1 + 1]
        omega = x_steps[:, self.dim1 + 1: self.dim1 + 1 + self.dim2]
        if self.use_tes:
            s_tes = x_steps[:, -1]
        else:
            s_tes = torch.zeros((self.horizon,), dtype=torch.float64)

        # --- 功率（批处理） ---
        ch_vars_batch = torch.cat([tcho.unsqueeze(1), plr], dim=1)
        chiller_power = self._get_chiller_power_batch(ch_vars_batch).reshape(-1)
        pump_power = self._get_pump_power_batch(omega).reshape(-1)
        pk = chiller_power + pump_power  # (horizon,)

        # --- 约束（使用等效负荷） ---
        constraint_eq = loads + s_tes
        tchr = self.unctrl_var[2]
        sum_Qev = torch.sum(plr * self.nom_capacity, dim=1)
        sum_flow = torch.sum(omega * self.nom_flow, dim=1)
        f_constraint = self.c * self.rho * sum_flow * (tchr - tcho) / 3600 - constraint_eq
        q_constraint = sum_Qev - constraint_eq
        term1 = torch.square(f_constraint)
        term2 = torch.square(q_constraint)

        total = torch.sum(prices * pk + self.beta1 * term1 + self.beta2 * term2)

        # --- 爬坡（窗口内约束，向量化） ---
        if self.prev_power is not None:
            prev0 = torch.tensor(float(self.prev_power), dtype=torch.float64)
            delta0 = torch.abs(pk[0] - prev0)
            vio0 = torch.clamp(delta0 - self.ramp_limit, min=0)
            total = total + self.beta_ramp * torch.square(vio0)

        if self.horizon > 1:
            deltas = torch.abs(pk[1:] - pk[:-1])
            vios = torch.clamp(deltas - self.ramp_limit, min=0)
            total = total + self.beta_ramp * torch.sum(torch.square(vios))

        # --- TES SOC 动态与物理惩罚（向量化） ---
        if self.use_tes:
            dt = torch.tensor(float(getattr(self, 'tes_dt_hours', DT_HOURS)), dtype=torch.float64)
            soc0 = torch.tensor(float(self.tes_soc), dtype=torch.float64)

            soc_min = torch.tensor(float(getattr(self, 'tes_soc_min', SOC_MIN * self.tes_capacity)), dtype=torch.float64)
            soc_max = torch.tensor(float(getattr(self, 'tes_soc_max', self.tes_capacity)), dtype=torch.float64)

            charge = torch.clamp(s_tes, min=0)
            discharge = torch.clamp(-s_tes, min=0)
            delta_soc = dt * (charge * self.tes_charge_eff - discharge / self.tes_discharge_eff)

            # soc_k is SOC at the beginning of step k
            if self.horizon == 1:
                soc_k = soc0.unsqueeze(0)
            else:
                soc_k = soc0 + torch.cat([
                    torch.zeros((1,), dtype=torch.float64),
                    torch.cumsum(delta_soc, dim=0)[:-1],
                ])
            soc_next = soc_k + delta_soc

            soc_upper = torch.clamp(soc_next - soc_max, min=0)
            soc_lower = torch.clamp(soc_min - soc_next, min=0)
            total = total + self.beta_tes_soc * torch.sum(torch.square(soc_upper) + torch.square(soc_lower))

            available = torch.clamp(soc_k - soc_min, min=0.0)
            max_discharge = available * self.tes_discharge_eff / dt
            discharge_violation = torch.clamp(discharge - max_discharge, min=0)
            total = total + self.beta_tes_power * torch.sum(torch.square(discharge_violation))

            # 【新增】终端 SOC 惩罚（鼓励窗口末端释放蓄冷）
            terminal_target = torch.tensor(float(self.tes_terminal_target), dtype=torch.float64)
            terminal_soc = soc_next[-1]
            total = total + self.beta_tes_terminal * torch.square(terminal_soc - terminal_target)

            # 【新增】高价时放冷奖励（按价格偏离阈值加权）
            price_excess = torch.clamp(prices - self.tes_high_price_threshold, min=0.0)
            discharge_reward = -self.beta_tes_discharge_reward * torch.sum(price_excess * discharge)
            total = total + discharge_reward

        return total

    def _get_chiller_power_batch(self, ch_vars_batch: torch.Tensor) -> torch.Tensor:
        """Batch chiller power for multiple time steps.

        Args:
            ch_vars_batch: (T, dim1+1) = [Tcho, PLR1..PLR_dim1] per step.
        Returns:
            (T,) power per step.
        """
        ch_vars_batch = ch_vars_batch.to(dtype=torch.float64)
        T = ch_vars_batch.shape[0]
        tchs = ch_vars_batch[:, 0]
        plr_scaled = ch_vars_batch[:, 1:] * self.nom_capacity  # (T, dim1)

        xs = torch.tensor([self.unctrl_var[0], self.unctrl_var[1], self.unctrl_var[2]], dtype=torch.float64)
        xs = xs.reshape(1, -1).repeat(T, 1)  # (T, 3)

        power = torch.zeros((T,), dtype=torch.float64)
        for j, net in enumerate(self.net_list):
            yj = torch.stack([plr_scaled[:, j], tchs], dim=1)  # (T, 2)
            mask_on = (yj[:, 0] != 0)
            if torch.any(mask_on):
                out = net(xs, yj).reshape(-1)
                power = power + out * mask_on.to(dtype=torch.float64)
        return power

    def _get_pump_power_batch(self, omega_batch: torch.Tensor) -> torch.Tensor:
        """Batch pump power for multiple time steps.

        Args:
            omega_batch: (T, dim2)
        Returns:
            (T,) power per step.
        """
        omega_batch = omega_batch.to(dtype=torch.float64)
        T = omega_batch.shape[0]
        H = torch.full((T,), float(self.H), dtype=torch.float64)

        power = torch.zeros((T,), dtype=torch.float64)
        for j in range(omega_batch.shape[1]):
            z = torch.stack([omega_batch[:, j], H], dim=1)  # (T, 2)
            out = self.b_list[j](z).reshape(-1)
            power = power + out
        return power

    def obj_func_std(self, x):
        """【重构】标准化目标函数 - 支持 S_tes 决策变量"""
        x = x.flatten()
        # 反标准化 Tcho
        tcho = x[0] * (self.max_Tcho - self.min_Tcho) + self.min_Tcho
        if self.use_tes:
            # S_tes 反标准化：从 [0, 1] 映射到 [-discharge_max, +charge_max]
            S_tes_std = x[-1]
            S_tes = S_tes_std * (self.tes_charge_max + self.tes_discharge_max) - self.tes_discharge_max
            x_orig = torch.hstack((tcho, x[1:-1], S_tes))
        else:
            x_orig = torch.hstack((tcho, x[1:]))
        return self.obj_func(x_orig)

    def obj_power(self, x):
        """【重构】计算分项能耗 - 支持 S_tes 决策变量"""
        x = x.flatten()
        if self.use_tes:
            ch_vars = x[:self.dim1 + 1]
            ratio = x[self.dim1 + 1:-1]
            S_tes = x[-1]
        else:
            ch_vars = x[:self.dim1 + 1]
            ratio = x[self.dim1 + 1:]
            S_tes = torch.tensor(0.0, dtype=torch.float64)

        chiller_power = self.get_chiller_power(ch_vars)
        pump_power = self.get_pump_power(ratio)
        total_power = chiller_power + pump_power
        # 电费必须乘以时间步长：P(kW) × price(元/kWh) × dt(h) = 元/时段
        total_cost = self.price * total_power * float(getattr(self, 'tes_dt_hours', DT_HOURS))
        # 计算冷机制冷量
        sum_Qev = torch.sum(ch_vars[1:] * self.nom_capacity)
        return total_power, chiller_power, pump_power, total_cost, S_tes, sum_Qev

    def obj_grad_s(self, X):
        grad = torch.autograd.grad(self.obj_func(X), X)
        length = torch.linalg.norm(grad[0])
        return grad[0] / length

    def obj_grad(self, X):
        grad = torch.autograd.grad(self.obj_func(X), X)
        return grad[0]

    def obj_grad_std(self, X):
        grad = torch.autograd.grad(self.obj_func_std(X), X)
        length = torch.linalg.norm(grad[0])
        return grad[0] / length

    def get_pump_power(self, ratio):
        pu_power = 0
        for i in range(ratio.shape[0]):
            pu_vars = torch.hstack([ratio[i], self.H])
            pu_power += self.b_list[i](pu_vars)
        return pu_power

    def get_seed(self):
        """
        【重构】生成初始解 - 包含 S_tes 决策变量
        S_tes 初始值策略：谷时蓄冷，峰时放冷
        """
        if self.price <= 0.5:  # 谷时
            tcho_init = 6.0
            S_tes_init = self.tes_charge_max * 0.3 if self.use_tes else 0.0
        elif self.price <= 0.9:  # 平时
            tcho_init = 7.0
            S_tes_init = 0.0
        else:  # 峰时
            tcho_init = 8.5
            S_tes_init = -self.tes_discharge_max * 0.3 if self.use_tes else 0.0

        tcho = torch.tensor([tcho_init], dtype=torch.float64)
        plr = torch.ones_like(self.nom_capacity) * 0.5
        ratio = torch.ones_like(self.nom_flow) * 0.7

        if self.use_tes:
            S_tes = torch.tensor([S_tes_init], dtype=torch.float64)
            seed_step = torch.hstack((tcho, plr, ratio, S_tes))
        else:
            seed_step = torch.hstack((tcho, plr, ratio))

        if self.use_rolling and self.horizon > 1:
            seed = torch.hstack([seed_step for _ in range(self.horizon)])
        else:
            seed = seed_step

        seed.requires_grad = True
        return seed

    def get_seed_std(self):
        """【重构】生成标准化初始解"""
        tcho = torch.tensor([0.2], dtype=torch.float64)
        plr = torch.ones_like(self.nom_capacity) * 0.5
        ratio = torch.ones_like(self.nom_flow) * 0.7

        if self.use_tes:
            S_tes_std = torch.tensor([self.tes_discharge_max / (self.tes_charge_max + self.tes_discharge_max)], dtype=torch.float64)  # 【非对称功率】700/1200才对应0 kW
            seed_step = torch.hstack((tcho, plr, ratio, S_tes_std))
        else:
            seed_step = torch.hstack((tcho, plr, ratio))

        if self.use_rolling and self.horizon > 1:
            seed = torch.hstack([seed_step for _ in range(self.horizon)])
        else:
            seed = seed_step

        seed.requires_grad = True
        return seed

    def project_tes_schedule_std(self, x_std):
        """【TES约束投影】仅处理TES分量；依时间顺序执行能量可行投影。

        保留原SGD/PGD迭代主循环，在候选解投影阶段防止窗口累计耗尽底冰。
        有符号S的正负分解保证每一步充放冷互斥，放冷不超过当步建筑负荷。
        """
        projected = x_std.detach().clone().flatten()
        if not self.use_tes:
            return projected
        energy = float(self.tes_soc)
        steps = self.horizon if self.use_rolling and self.horizon > 1 else 1
        loads = self._horizon_constraints()
        span = self.tes_charge_max + self.tes_discharge_max
        for k in range(steps):
            index = (k + 1) * self.step_dim - 1
            signed = float(projected[index]) * span - self.tes_discharge_max
            operation = apply_tes_step(energy, signed, self.tes_config,
                                       self.tes_dt_hours, load_kw=loads[k])
            projected[index] = (operation['S_tes'] + self.tes_discharge_max) / span
            energy = operation['new_soc']
        return projected

    def project_tes_schedule(self, x_physical):
        """【TES约束】BFGS/PSO物理变量候选的统一安全投影，其他分量不改。"""
        projected = x_physical.detach().clone().flatten()
        if not self.use_tes:
            return projected.reshape(x_physical.shape)
        energy = float(self.tes_soc)
        steps = self.horizon if self.use_rolling and self.horizon > 1 else 1
        loads = self._horizon_constraints()
        for k in range(steps):
            index = (k + 1) * self.step_dim - 1
            operation = apply_tes_step(energy, float(projected[index]), self.tes_config,
                                       self.tes_dt_hours, load_kw=loads[k])
            projected[index] = operation['S_tes']
            energy = operation['new_soc']
        return projected.reshape(x_physical.shape)

    def enum_bound(self):
        """
        【修复】检查当前序列是否能满足负荷约束
        当启用 TES 时，需要考虑蓄冷放冷能力：
        - 放冷时，冷机只需满足 constraint - discharge_available
        - 蓄冷时，冷机需要满足 constraint + charge_available
        """
        lower_Qev = torch.sum(self.nom_capacity) * self.min_PLR
        upper_Qev = torch.sum(self.nom_capacity) * self.max_PLR
        lower_flow = torch.sum(self.nom_flow * self.min_omega)
        upper_flow = torch.sum(self.nom_flow * self.max_omega)
        tchr = self.unctrl_var[2]
        
        lower_CL = self.c * self.rho * lower_flow * (tchr - self.max_Tcho) / 3600
        upper_CL = self.c * self.rho * upper_flow * (tchr - self.min_Tcho) / 3600

        # 【修复】当启用 TES 时，调整约束范围
        effective_constraint_min = float(self.constraint)  # 放冷时冷机最少需要出力
        effective_constraint_max = float(self.constraint)  # 蓄冷时冷机最多需要出力
        
        if self.use_tes:
            dt = float(getattr(self, 'tes_dt_hours', DT_HOURS))
            if dt <= 0:
                raise ValueError('TES步长必须为正小时值')
            soc_min = float(getattr(self, 'tes_soc_min', SOC_MIN * self.tes_capacity))
            soc_max = float(getattr(self, 'tes_soc_max', self.tes_capacity))

            # 计算可放冷量（受 SOC 和 discharge_max 限制）
            discharge_available = min(
                self.tes_discharge_max,
                max(0.0, float(self.tes_soc) - soc_min) * getattr(self, 'tes_discharge_eff', ETA_DIS) / dt
            )
            # 计算可蓄冷量（受 charge_max 和剩余容量限制）
            charge_available = min(
                self.tes_charge_max,
                max(0.0, soc_max - float(self.tes_soc)) / (getattr(self, 'tes_charge_eff', 0.95) * dt)
            )
            
            # 放冷时：冷机只需满足 constraint - discharge_available
            effective_constraint_min = max(0, float(self.constraint) - discharge_available)
            # 蓄冷时：冷机需要满足 constraint + charge_available  
            effective_constraint_max = float(self.constraint) + charge_available

        # 检查条件：冷机出力范围 [lower_Qev, upper_Qev] 与有效约束范围 [effective_constraint_min, effective_constraint_max] 有交集
        has_overlap = (lower_Qev <= effective_constraint_max) and (upper_Qev >= effective_constraint_min)
        flow_ok = (upper_CL >= lower_Qev) and (upper_Qev >= lower_CL)
        
        if has_overlap and flow_ok:
            return True
        else:
            return False


def within_bound(x, upper_bound, lower_bound):
    ub_bools = upper_bound >= x
    lb_bools = lower_bound <= x
    if False in ub_bools or False in lb_bools:
        return False
    else:
        return True


def dfs(
    ch_capacity,
    pu_flow,
    constraint,
    mut_steps=2,
    mdt_steps=2,
    num_pred=1,
    lb_plr=0.3,
    pred_cls=None,
    ctp_flow=None,
    ct_flow=None
):
    """
    使用 BiSolverWithConstraint 生成冷机/冷冻泵启停序列。

    返回:
        seq_1: 冷机启停序列 (torch.Tensor)
        seq_2: 冷冻泵启停序列 (torch.Tensor)
    """
    # --- 负荷预测序列处理 ---
    if pred_cls is None:
        if isinstance(constraint, torch.Tensor):
            pred_cls = constraint.flatten().to(dtype=torch.float64)
            if pred_cls.numel() == 1:
                pred_cls = pred_cls.repeat(num_pred)
        else:
            pred_cls = torch.tensor([float(constraint)] * num_pred, dtype=torch.float64)
    else:
        pred_cls = torch.tensor(pred_cls, dtype=torch.float64).flatten()

    if pred_cls.numel() != num_pred:
        raise ValueError(f"pred_cls length must be {num_pred}, got {pred_cls.numel()}")

    # --- 设备容量字典（只需要冷机和冷冻泵） ---
    capacity = {
        "ch": torch.as_tensor(ch_capacity, dtype=torch.float64),
        "chp": torch.as_tensor(pu_flow, dtype=torch.float64),
    }

    solver = BiSolverWithConstraint(
        capacity=capacity,
        mut_steps=mut_steps,
        mdt_steps=mdt_steps,
        num_pred=num_pred,
        lb_plr=lb_plr
    )

    # 冷机序列
    solver.operator("ch", pred_cls)
    seq_1 = solver.seq_list.clone() if solver.seq_list is not None else None

    # 冷冻泵序列（由预测冷负荷自动换算所需流量）
    solver.operator("chp", pred_cls)
    seq_2 = solver.seq_list.clone() if solver.seq_list is not None else None

    return seq_1, seq_2


def plot_iter(axes, val, i, j, seq1, seq2, sec):
    val = val.squeeze(0).detach().numpy()
    horizon = np.arange(0, val.shape[0])
    axes[i, j].plot(horizon, val, marker="o", markerfacecolor="white", markersize=2)
    axes[i, j].set_xlim(0, val.shape[0])
    axes[i, j].text(x=0.98, y=0.95, ha='right', va='top',
                    s='Chiller sequence: {}\nPump sequence: {}'.format(seq1.tolist(), seq2.tolist()),
                    fontsize=10, transform=axes[i, j].transAxes)
    axes[i, j].text(x=0.98, y=0.15, ha='right', va='top', s='Solution: {}'.format(np.round(val[-1], 2)),
                    fontsize=10, transform=axes[i, j].transAxes)
    axes[i, j].set_xlabel("Epoch")
    axes[i, j].set_ylabel("Function value")
    axes[i, j].set_title("Runtime:{}s".format(round(sec, 2)), fontsize=10, loc="right")
    plt.tight_layout()


def plot_evo(val, sec):
    val = val.detach().numpy()
    fig, ax = plt.subplots(1, 1, figsize=(10, 2.5))
    horizon = np.arange(0, val.shape[0])
    ax.plot(horizon, val, marker="o", markerfacecolor="white", markersize=2)
    ax.set_xlim(0, val.shape[0])
    ax.text(x=0.98, y=0.15, ha='right', va='top', s='Solution: ' + str(round(val[-1], 2)),
            fontsize=10, transform=ax.transAxes)
    ax.set_xlabel("Epoch")
    ax.set_ylabel("Function value")
    ax.set_title("Runtime:{}s".format(round(sec, 2)), fontsize=10, loc="right")
    plt.tight_layout()


def export_plot_data_csv(path, constraints, ch_seq_list, pu_seq_list, solution_list, value_list):
    """Write solver summaries to a CSV so the results can be plotted in other tools."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not (len(constraints) == len(ch_seq_list) == len(pu_seq_list) == len(solution_list) == len(value_list)):
        raise ValueError("All exported lists must have the same length")
    
    fieldnames = ["Iteration", "Constraint", "ChillerSeq", "PumpSeq", "Solution", "Objective"]
    with path.open("w", newline="") as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        for idx, (constraint, ch_seq, pu_seq, solution, obj_val) in enumerate(
                zip(constraints, ch_seq_list, pu_seq_list, solution_list, value_list)):
            writer.writerow({
                "Iteration": idx,
                "Constraint": constraint,
                "ChillerSeq": ";".join(map(str, ch_seq)),
                "PumpSeq": ";".join(map(str, pu_seq)),
                "Solution": ";".join(f"{float(val):.6f}" for val in solution),
                "Objective": f"{float(obj_val):.6f}"
            })


def export_history_csv(path, values, constraint, ch_seq, pu_seq):
    """Dump epoch-wise objective values and sequences that produced the plotted curve."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    values = np.asarray(values).reshape(-1)
    seq1 = ";".join(map(str, ch_seq)) if ch_seq is not None else ""
    seq2 = ";".join(map(str, pu_seq)) if pu_seq is not None else ""
    
    with path.open("w", newline="") as csvfile:
        writer = csv.writer(csvfile)
        writer.writerow(["Epoch", "Objective", "Constraint", "ChillerSeq", "PumpSeq"])
        for epoch, val in enumerate(values):
            writer.writerow([epoch, f"{float(val):.6f}", constraint, seq1, seq2])


class ICNN_Optim(Optim):
    """
    【修改】ICNN优化器类 - 支持滚动优化、爬坡约束、蓄冷单元
    """
    def __init__(self, num_chiller, num_pump, unctrl_var, constraint, optim, price=1.0,
                 future_prices=None, future_constraints=None, horizon=4, use_rolling=False,
                 prev_power=None, tes_soc=E_INITIAL_KWH, tes_config=None,
                 tes_dt_hours: float = DT_HOURS):
        super().__init__(num_chiller, num_pump, unctrl_var, constraint)
        self.price = price
        self.future_prices = future_prices if future_prices is not None else []
        self.future_constraints = future_constraints if future_constraints is not None else []
        self.horizon = horizon
        self.use_rolling = use_rolling
        self.prev_power = prev_power
        self.tes_soc = tes_soc
        self.tes_config = normalize_tes_config(tes_config)
        self.tes_dt_hours = validate_dt_hours(tes_dt_hours)

        if optim == 'SGD':
            self.optim = SGD_optim_torch.SGD
        elif optim == 'BFGS':
            self.optim = BFGS_optim_torch.BFGS
        elif optim == 'PSO':
            self.optim = PSO_optim_torch.PSO
        elif optim == 'PSO_MIP':
            self.optim = PSO_optim_MIP_torch.PSO_MIP
        elif optim == 'ELR':
            self.optim = None
        self.last_history = None

    def _create_config(self, SUBI):
        """【修改】创建Config对象，支持滚动优化、爬坡约束、蓄冷单元"""
        return Config(
            subs=SUBI,
            unctrl_var=self.unctrl_var,
            constraint=self.constraint,
            price=self.price,
            future_prices=self.future_prices,
            future_constraints=self.future_constraints,
            horizon=self.horizon,
            use_rolling=self.use_rolling,
            prev_power=self.prev_power,
            tes_soc=self.tes_soc,
            tes_config=self.tes_config,
            tes_dt_hours=self.tes_dt_hours
        )

    def _get_obj_func(self, obj):
        """【修复】根据模式选择目标函数 - 正确处理 S_tes 的反标准化"""
        if self.use_rolling:
            def obj_func_std_rolling(x):
                x = x.flatten()
                # x 是滚动窗口的拼接向量；每步只对 Tcho 和 S_tes 做标准化反变换。
                if not (obj.use_rolling and obj.horizon > 1):
                    tcho = x[0] * (obj.max_Tcho - obj.min_Tcho) + obj.min_Tcho
                    if obj.use_tes:
                        S_tes_std = x[-1]
                        S_tes = S_tes_std * (obj.tes_charge_max + obj.tes_discharge_max) - obj.tes_discharge_max
                        x_orig = torch.hstack((tcho, x[1:-1], S_tes))
                    else:
                        x_orig = torch.hstack((tcho, x[1:]))
                    return obj.obj_func_rolling(x_orig)

                step_dim = obj.step_dim
                chunks = []
                prices = obj._horizon_prices()
                for k in range(obj.horizon):
                    start = k * step_dim
                    end = start + step_dim
                    xk = x[start:end]

                    # 反标准化 Tcho
                    tcho_min, tcho_max = obj._tcho_bounds_by_price(float(prices[k]))
                    tcho_k = xk[0] * (tcho_max - tcho_min) + tcho_min
                    if obj.use_tes:
                        # xk: [tcho_std, plr..., omega..., S_tes_std]
                        S_tes_std = xk[-1]
                        S_tes = S_tes_std * (obj.tes_charge_max + obj.tes_discharge_max) - obj.tes_discharge_max
                        chunks.append(torch.hstack((tcho_k, xk[1:-1], S_tes)))
                    else:
                        chunks.append(torch.hstack((tcho_k, xk[1:])))

                x_orig = torch.hstack(chunks)
                return obj.obj_func_rolling(x_orig)

            def obj_grad_std_rolling(X):
                grad = torch.autograd.grad(obj_func_std_rolling(X), X)
                length = torch.linalg.norm(grad[0])
                return grad[0] / length
            
            return obj_func_std_rolling, obj_grad_std_rolling
        else:
            return obj.obj_func_std, obj.obj_grad_std

    def enumerate(self, ch_capacity, ch_net, pu_flow, pu_net):
        xCurr = torch.zeros_like(ch_capacity)
        valCurr = torch.inf
        for seq1 in self.seq_list1:
            for seq2 in self.seq_list2:
                SUBI = subproblem(SEQ1=seq1, SEQ2=seq2, DC=ch_capacity, NET=ch_net, DF=pu_flow, COM=pu_net)
                obj = Config(subs=SUBI, unctrl_var=self.unctrl_var, constraint=self.constraint, price=self.price)
                if obj.enum_bound():
                    print("\nChiller sequence: {}".format(seq1))
                    print("Pump sequence: {}".format(seq2))
                    seedVal = obj.seed.reshape(-1, 1)
                    optimizer = SGD_optim_torch.SGD(obj.obj_func, obj.obj_grad, seedVal)
                    xNext, valNext = optimizer.solve()
                    if valNext < valCurr:
                        xCurr = xNext
                        valCurr = valNext
        print("\nBest Solution:\n{}".format(xCurr.flatten()))
        print("Minimum JVal: {}".format(valCurr))

    def search_SGD(self, ch_capacity, ch_net, pu_flow, pu_net):
        self.last_history = None
        constraint_for_dfs = self.constraint

        # 【TES容量筛选修正】同时保留可放冷低负荷和可充冷高负荷的设备组合。
        # 原先只用load+0.5*charge_max会丢弃峰期减载组合；DFS算法本身不变。
        demands = [float(self.constraint)]
        if self.tes_config.get('enabled', False):
            lo, hi = signed_power_bounds(self.tes_soc, self.tes_config,
                                          self.tes_dt_hours, self.constraint)
            demands = [max(1e-6, float(self.constraint) + lo),
                       float(self.constraint) + hi]
        cap_sum = float(torch.sum(torch.as_tensor(ch_capacity, dtype=torch.float64)).item())
        ch_sequences, pu_sequences = [], []
        for demand in demands:
            seq_ch, seq_pu = dfs(ch_capacity, pu_flow, min(demand, cap_sum))
            if seq_ch is not None and seq_pu is not None:
                ch_sequences.append(seq_ch)
                pu_sequences.append(seq_pu)
        self.seq_list1 = torch.unique(torch.cat(ch_sequences), dim=0) if ch_sequences else None
        self.seq_list2 = torch.unique(torch.cat(pu_sequences), dim=0) if pu_sequences else None

        # 【修复】添加调试信息和序列类型转换
        if self.seq_list1 is None or self.seq_list2 is None:
            raise RuntimeError(
                f"DFS failed to generate sequences: seq_list1={self.seq_list1}, seq_list2={self.seq_list2}"
            )
        
        # 确保序列是整数类型（0/1）
        self.seq_list1 = self.seq_list1.to(dtype=torch.int64)
        self.seq_list2 = self.seq_list2.to(dtype=torch.int64)
        
        BestSeq1 = None
        BestSeq2 = None
        xCurr = None
        valCurr = float('inf')

        enum_ok = 0
        solve_ok = 0
        bound_ok = 0

        for i in range(self.seq_list1.shape[0]):
            for j in range(self.seq_list2.shape[0]):
                # 【修复】将序列转为列表供 subproblem 使用
                seq1_list = self.seq_list1[i].tolist()
                seq2_list = self.seq_list2[j].tolist()
                SUBI = subproblem(SEQ1=seq1_list, SEQ2=seq2_list, DC=ch_capacity, NET=ch_net,
                                  DF=pu_flow, COM=pu_net)
                obj = self._create_config(SUBI)
                
                if obj.enum_bound():
                    enum_ok += 1
                    seedVal = obj.get_seed_std().reshape(-1, 1)
                    obj_func, grad_func = self._get_obj_func(obj)
                    optimizer = self.optim(obj_func, grad_func, seedVal)
                    xNext, valNext = optimizer.solve()

                    solve_ok += 1

                    # Robustness: SGD is unconstrained; in MPC mode it can easily leave the feasible box.
                    # If xNext contains NaN/Inf, or leaves bounds, within_bound() will reject everything -> bound_ok=0.
                    # We project the solution back into the valid box in the SAME parameterization used by obj_func:
                    #   - Tcho and S_tes are standardized in [0, 1]
                    #   - PLR and omega are already in physical ranges
                    if not isinstance(xNext, torch.Tensor):
                        xNext = torch.tensor(xNext, dtype=torch.float64)
                    xStd = xNext.flatten().detach().to(dtype=torch.float64)
                    if (not torch.isfinite(xStd).all()) or (not torch.isfinite(valNext).all() if isinstance(valNext, torch.Tensor) else False):
                        # Skip pathological candidates.
                        continue

                    # Project to bounds in the standardized parameterization.
                    step_dim = obj.step_dim
                    use_tes = bool(getattr(obj, 'use_tes', False))
                    for k_step in range(obj.horizon if (obj.use_rolling and obj.horizon > 1) else 1):
                        base = k_step * step_dim
                        # Tcho_std in [0, 1]
                        xStd[base] = torch.clamp(xStd[base], 0.0, 1.0)

                        # PLR + omega are physical and should be within per-step physical bounds.
                        # bounds slice excludes Tcho (std) and excludes S_tes (std) if enabled.
                        phys_start = base + 1
                        phys_end = base + step_dim - (1 if use_tes else 0)
                        if phys_end > phys_start:
                            ub = obj.upper_bound[phys_start:phys_end]
                            lb = obj.lower_bound[phys_start:phys_end]
                            xStd[phys_start:phys_end] = torch.maximum(torch.minimum(xStd[phys_start:phys_end], ub), lb)

                        # S_tes_std in [0, 1]
                        if use_tes:
                            xStd[base + step_dim - 1] = torch.clamp(xStd[base + step_dim - 1], 0.0, 1.0)

                    # 【5%底冰保护】逐步投影TES功率，防止窗口内累计能量越界。
                    xStd = obj.project_tes_schedule_std(xStd)

                    # Re-evaluate objective on the projected point to keep value/arg consistent.
                    with torch.no_grad():
                        valProj = obj_func(xStd.reshape(-1, 1))
                    valNext_scalar = float(valProj.item()) if isinstance(valProj, torch.Tensor) else float(valProj)
                    xNext = xStd.reshape(-1, 1)

                    # 将标准化空间的解反标准化回物理量空间（用于边界判断与输出）
                    if obj.use_rolling and obj.horizon > 1:
                        prices = obj._horizon_prices()
                        for k_step in range(obj.horizon):
                            base = k_step * step_dim
                            tcho_min, tcho_max = obj._tcho_bounds_by_price(float(prices[k_step]))
                            xNext[base] = xNext[base] * (tcho_max - tcho_min) + tcho_min
                            if getattr(obj, 'use_tes', False):
                                S_tes_std = xNext[base + step_dim - 1]
                                S_tes = S_tes_std * (obj.tes_charge_max + obj.tes_discharge_max) - obj.tes_discharge_max
                                xNext[base + step_dim - 1] = S_tes
                    else:
                        xNext[0] = xNext[0] * (obj.max_Tcho - obj.min_Tcho) + obj.min_Tcho
                        if getattr(obj, 'use_tes', False):
                            S_tes_std = xNext[-1]
                            S_tes = S_tes_std * (obj.tes_charge_max + obj.tes_discharge_max) - obj.tes_discharge_max
                            xNext[-1] = S_tes
                    
                    if valNext_scalar < valCurr and within_bound(xNext.flatten(), obj.upper_bound, obj.lower_bound):
                        bound_ok += 1
                        # MPC：只执行并返回第 0 步的控制量，滚动到下一时刻重新优化
                        if obj.use_rolling and obj.horizon > 1:
                            xCurr = xNext[:obj.step_dim]
                        else:
                            xCurr = xNext
                        valCurr = valNext_scalar
                        BestSeq1 = self.seq_list1[i]
                        BestSeq2 = self.seq_list2[j]
                        self.last_history = np.asarray(optimizer.path, dtype=float)

        if xCurr is None or BestSeq1 is None or BestSeq2 is None:
            raise RuntimeError(
                f"SGD search failed: no feasible solution found. "
                f"constraint={float(self.constraint):.3f}, price={float(self.price):.3f}, "
                f"use_rolling={self.use_rolling}, horizon={self.horizon}, tes_soc={float(self.tes_soc):.3f}"
                f" (candidates: enum_ok={enum_ok}, solve_ok={solve_ok}, bound_ok={bound_ok})"
            )

        print("\n最优冷机序列: {}".format(BestSeq1.tolist()))
        print("最优水泵序列: {}".format(BestSeq2.tolist()))
        print("最优解:\n{}".format(xCurr.flatten().tolist()))
        print("最优值: {}".format(valCurr))
        return BestSeq1.tolist(), BestSeq2.tolist(), xCurr.flatten().tolist(), valCurr

    def search_BFGS(self, ch_capacity, ch_net, pu_flow, pu_net):
        self.seq_list1, self.seq_list2 = dfs(ch_capacity, pu_flow, self.constraint)
        BestSeq1 = torch.zeros_like(self.seq_list1[0])
        BestSeq2 = torch.zeros_like(self.seq_list2[0])
        xCurr = torch.zeros_like(ch_capacity)
        valCurr = torch.inf

        for i in range(self.seq_list1.shape[0]):
            for j in range(self.seq_list2.shape[0]):
                SUBI = subproblem(SEQ1=self.seq_list1[i], SEQ2=self.seq_list2[j], DC=ch_capacity, NET=ch_net,
                                  DF=pu_flow, COM=pu_net)
                obj = self._create_config(SUBI)
                
                if obj.enum_bound():
                    print("\nChiller sequence: {}".format(self.seq_list1[i]))
                    print("Pump sequence: {}".format(self.seq_list2[j]))
                    seedVal = obj.get_seed().reshape(-1, 1)
                    
                    if self.use_rolling:
                        optimizer = self.optim(obj.obj_func_rolling, obj.obj_grad_s, seedVal)
                    else:
                        optimizer = self.optim(obj.obj_func, obj.obj_grad_s, seedVal)
                    
                    xNext, valNext = optimizer.solve()
                    # 【TES边界投影】不改优化器迭代，只约束候选的储能分量。
                    xNext = obj.project_tes_schedule(xNext)
                    with torch.no_grad():
                        valNext = obj.obj_func_rolling(xNext) if self.use_rolling else obj.obj_func(xNext)
                    if valNext < valCurr and within_bound(xNext.flatten(), obj.upper_bound, obj.lower_bound):
                        xCurr = xNext
                        valCurr = valNext
                        BestSeq1 = self.seq_list1[i]
                        BestSeq2 = self.seq_list2[j]

        print("\n最优冷机序列: {}".format(BestSeq1.tolist()))
        print("最优水泵序列: {}".format(BestSeq2.tolist()))
        print("最优解:\n{}".format(xCurr.flatten().tolist()))
        print("最优值: {}".format(valCurr.item()))
        return BestSeq1.tolist(), BestSeq2.tolist(), xCurr.flatten().tolist(), valCurr.item()

    def search_DFS_PSO(self, ch_capacity, ch_net, pu_flow, pu_net):
        constraint_for_dfs = self.constraint
        if self.tes_config.get('enabled', False):
            # 【量纲修正】能量kWh扣底冰后乘效率并除0.25h，得到可放冷功率kW。
            lower, _ = signed_power_bounds(self.tes_soc, self.tes_config,
                                            self.tes_dt_hours, self.constraint)
            constraint_for_dfs = max(1e-6, float(self.constraint) + lower)

        self.seq_list1, self.seq_list2 = dfs(ch_capacity, pu_flow, constraint_for_dfs)
        BestSeq1 = torch.zeros_like(self.seq_list1[0])
        BestSeq2 = torch.zeros_like(self.seq_list2[0])
        xCurr = torch.zeros_like(ch_capacity)
        valCurr = torch.inf

        for i in range(self.seq_list1.shape[0]):
            for j in range(self.seq_list2.shape[0]):
                SUBI = subproblem(SEQ1=self.seq_list1[i], SEQ2=self.seq_list2[j], DC=ch_capacity, NET=ch_net,
                                  DF=pu_flow, COM=pu_net)
                obj = self._create_config(SUBI)
                optimizer = self.optim(obj)
                xNext, valNext = optimizer.solve()
                # 【TES边界投影】不改优化器迭代，只约束候选的储能分量。
                xNext = obj.project_tes_schedule(xNext)
                with torch.no_grad():
                    valNext = obj.obj_func_rolling(xNext) if self.use_rolling else obj.obj_func(xNext)
                
                if valNext < valCurr:
                    xCurr = xNext
                    valCurr = valNext
                    BestSeq1 = self.seq_list1[i]
                    BestSeq2 = self.seq_list2[j]
                del SUBI, obj, optimizer

        print("\n最优冷机序列: {}".format(BestSeq1.tolist()))
        print("最优水泵序列: {}".format(BestSeq2.tolist()))
        print("最优解:\n{}".format(xCurr.flatten().tolist()))
        print("最优值: {}".format(valCurr.item()))
        return BestSeq1.tolist(), BestSeq2.tolist(), xCurr.flatten().tolist(), valCurr.item()

    def search_PSO(self, ch_capacity, ch_net, pu_flow, pu_net):
        seq1 = [1] * ch_capacity.shape[0]
        seq2 = [1] * pu_flow.shape[0]
        SUBI = subproblem(SEQ1=seq1, SEQ2=seq2, DC=ch_capacity, NET=ch_net, DF=pu_flow, COM=pu_net)
        obj = self._create_config(SUBI)
        optimizer = self.optim(obj)
        xCurr, valCurr = optimizer.solve()
        # 【TES边界投影】沿用原PSO迭代，仅把候选的储能分量投影到可行窗口。
        xCurr = obj.project_tes_schedule(xCurr)
        with torch.no_grad():
            valCurr = obj.obj_func_rolling(xCurr) if self.use_rolling else obj.obj_func(xCurr)
        self.last_history = optimizer.fitnessList.detach().cpu().numpy()
        plot_evo(optimizer.fitnessList, optimizer.time)
        del SUBI, obj, optimizer
        print("最优解:\n{}".format(xCurr.flatten().tolist()))
        print("最优值: {}".format(valCurr.item()))
        return seq1, seq2, xCurr.flatten().tolist(), valCurr.item()

    def search_ELR(self, ch_capacity, ch_net, pu_flow, pu_net):
        seq1, plr = ELR_strategy.solve(ch_capacity, self.constraint)
        flow = 3600 * self.constraint / (4.186 * 1000 * (12 - 7))
        seq2, omega = ELR_strategy.solve(pu_flow, flow)
        
        SUBI = subproblem(SEQ1=seq1, SEQ2=seq2, DC=ch_capacity, NET=ch_net, DF=pu_flow, COM=pu_net)
        obj = self._create_config(SUBI)
        # Build an ELR control vector in the SAME reduced-space layout used by Config:
        #   x = [Tcho, active_plr..., active_omega..., (optional) S_tes]
        # This avoids downstream shape/index mismatches in case_study -> Config.obj_power().
        plr_t = torch.tensor(get_sub(plr, seq1), dtype=torch.float64)
        omega_t = torch.tensor(get_sub(omega, seq2), dtype=torch.float64)

        tcho = torch.tensor([7.0], dtype=torch.float64)
        tes_enabled = isinstance(self.tes_config, dict) and self.tes_config.get('enabled', False)
        if tes_enabled:
            s_tes = torch.tensor([0.0], dtype=torch.float64)
            x_elr = torch.hstack((tcho, plr_t, omega_t, s_tes))
        else:
            x_elr = torch.hstack((tcho, plr_t, omega_t))

        chiller_power = obj.get_chiller_power(torch.hstack((tcho, plr_t)))
        pump_power = obj.get_pump_power(omega_t)
        return seq1, seq2, x_elr.tolist(), float(chiller_power + pump_power)


if __name__ == "__main__":
    start_time = time.time()
    constraints = [3200]  # 冷负荷约束
    activ = PICNN.smooth_leaky_ReLU(0.01)
    unctrl_var = torch.tensor([31, 29, 12, 165], dtype=torch.float64)  # Tco, Tci, Tchi, Hset
    ch_capacity = torch.tensor([1758, 1758, 717])
    pu_flow = torch.tensor([330, 330, 136])

    ch_net = init_nn(
        path='../param/CH_Params_',
        nconvex_activ=activ,
        convex_activ=activ
    )
    pu_net = init_pump_net()

    BestChSeqList = []
    BestPuSeqList = []
    BestSoluList = []
    BestValList = []
    
    export_dir = Path(__file__).resolve().parent / "results"
    k = 0

    for constraint in constraints:
        print("\n---------Iteration {}---------".format(k))
        print("Cooling Load: {} kW".format(constraint))
        optim = ICNN_Optim(num_chiller=3, num_pump=3, unctrl_var=unctrl_var, constraint=constraint, optim='SGD')
        
        BestChSeq, BestPuSeq, BestSolu, BestVal = optim.search_SGD(ch_capacity, ch_net, pu_flow, pu_net)
        
        BestChSeqList.append(BestChSeq)
        BestPuSeqList.append(BestPuSeq)
        BestSoluList.append(BestSolu)
        BestValList.append(BestVal)
        
        history = optim.last_history
        if history is not None:
            history_path = export_dir / f"ICNN_optimizer_history_{constraint}_{k}.csv"
            export_history_csv(history_path, history, constraint, BestChSeq, BestPuSeq)
            print(f"Exported history data to {history_path}")
        k += 1

    end_time = time.time()
    print("运行时长（s）：", end_time - start_time)
    
    export_plot_data_csv(export_dir / "ICNN_optimizer_plot_data.csv", constraints, BestChSeqList, BestPuSeqList,
                         BestSoluList, BestValList)
    print(f"Exported plotting data to {export_dir / 'ICNN_optimizer_plot_data.csv'}")
    
    plt.show()
    print("plt show finished")
