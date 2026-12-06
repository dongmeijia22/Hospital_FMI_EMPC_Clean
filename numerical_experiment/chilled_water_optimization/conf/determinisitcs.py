import torch
from numerical_experiment.chilled_water_optimization.conf.tes_spec import (
    E_INITIAL_KWH, DT_HOURS, SOC_MIN, normalize_tes_config,
    validate_dt_hours, apply_tes_step,
)

# 【规格自检】导入tes_spec即校验3650 kWh / 500-700 kW / 900 s量纲。

from numerical_experiment.chilled_water_optimization.utils import PICNN, init_nn, init_chiller_inputs, \
    chiller_power_calc, subproblem
import numerical_experiment.chilled_water_optimization.conf.torch_utils as utils


class SysConfig(object):
    """
    系统配置类
    
    【新增功能】
    1. 爬坡约束（Ramping Constraint）：限制设备功率变化速率
    2. 蓄冷单元（Thermal Energy Storage）：低电价存冷，高电价放冷
    """
    
    def __init__(self, subs, unctrl_var, constraint, price=1.0,
                 prev_power=None, tes_soc=E_INITIAL_KWH, tes_config=None,
                 tes_dt_hours: float = DT_HOURS):
        """
        :param subs: 子问题参数字典
        :param unctrl_var: 不可控变量 [Tco, Tci, Tchi, H]
        :param constraint: 冷负荷约束 (kW)
        :param price: 当前时段电价 (元/kWh)，默认为1.0
        :param prev_power: 【新增】上一时段的系统功率（用于爬坡约束）
        :param tes_soc: 【新增】当前蓄冷量状态 (kWh)
        :param tes_config: 【新增】蓄冷系统配置字典
        """
        self.nom_capacity = subs["DC"]
        self.net_list = subs["NET"]
        self.b_list = subs["COM"]

        self.dim1 = self.nom_capacity.shape[0]
        self.dim2 = self.b_list.shape[0] if type(self.b_list) == torch.Tensor else len(self.b_list)
        self.dim = self.dim1 + self.dim2 + 1

        self.max_PLR = 1.0
        self.min_PLR = 0.3
        
        # 【新增】电价敏感的供水温度策略
        # 根据电价动态调整供水温度范围，实现时间灵活性
        self._set_temperature_bounds_by_price(price)
        
        self.max_omega = 1.0
        self.min_omega = 0.3

        # 【修改】惩罚系数从1改为1000，确保约束条件有足够权重
        self.beta1 = 1000  # 流量约束惩罚系数
        self.beta2 = 1000  # 负荷约束惩罚系数
        self.c = 4.186
        self.rho = 1000

        self.H = unctrl_var[-1]
        self.unctrl_var = unctrl_var
        self.constraint = constraint
        self.price = price  # 电价 (元/kWh)

        # ========== 【新增】TES 时间步长（小时） ==========
        # S_tes 单位为 kW，SOC 单位为 kWh，必须乘以 dt(hours) 才能做能量累积。
        # 【时间量纲修正】默认900秒=0.25小时；非法输入不再默默回退1小时。
        self.tes_dt_hours = validate_dt_hours(tes_dt_hours)
        # ==========================================
        
        # ========== 【新增】爬坡约束参数 ==========
        self.prev_power = prev_power  # 上一时段功率 (kW)
        self.ramp_limit = 200.0       # 最大爬坡速率 (kW/时段)
        self.beta_ramp = 5000         # 【增大】爬坡约束惩罚系数（从500增加到5000）
        # ==========================================
        
        # ========== 【新增】蓄冷单元参数 ==========
        self._init_tes(tes_soc, tes_config)
        # ==========================================

        # self.seed = self.get_seed()
        # self.seed = self.get_seed_std()
    
    def _init_tes(self, tes_soc, tes_config):
        """
        【重构】初始化蓄冷单元（Thermal Energy Storage）参数
        
        ============================================================
        核心设计：S_tes 作为决策变量，而不是后处理
        ============================================================
        
        决策变量 S_tes 的含义：
        - S_tes > 0：蓄冷模式，冷机多制冷 S_tes kW 存入蓄冷罐
        - S_tes < 0：放冷模式，从蓄冷罐取 |S_tes| kW 冷量
        - S_tes = 0：平衡模式，冷机制冷量 = 负荷需求
        
        物理约束方程（解绑冷量与负荷的硬约束）：
        Q_chiller = Q_load + S_tes
        
        即：制冷量(t) = 建筑负荷(t) + 蓄冷量(t) - 放冷量(t)
        
        SOC 状态方程：
        E(k+1) = E(k) + dt_h × (η_charge × max(0, S_tes) - max(0, -S_tes) / η_discharge)
        SOC = E / capacity；旧成员tes_soc仍使用kWh。
        """
        # 【手册规格对齐】统一容量、功率、效率、底冰窗口，保留原成员名与损失权重。
        self.tes_config = normalize_tes_config(tes_config)
        self.use_tes = bool(self.tes_config['enabled'])
        self.tes_capacity = self.tes_config['capacity']
        self.tes_soc_min = self.tes_config['soc_min_ratio'] * self.tes_capacity
        self.tes_soc_max = self.tes_config['soc_max_ratio'] * self.tes_capacity
        self.tes_soc = float(tes_soc)
        import math
        assert math.isfinite(self.tes_soc), 'tes_soc必须是有限kWh值'
        # 兼容历史调用传0：优化初态至少保留5%底冰，不能再按满槽放空。
        self.tes_soc = max(self.tes_soc_min, min(self.tes_soc, self.tes_soc_max))
        self.tes_charge_max = self.tes_config['charge_max']
        self.tes_discharge_max = self.tes_config['discharge_max']
        self.tes_charge_eff = self.tes_config['charge_eff']
        self.tes_discharge_eff = self.tes_config['discharge_eff']

        # 【重要】惩罚系数要足够大，确保约束生效
        self.beta_tes_soc = 5000      # SOC边界约束惩罚（SOC超限时的惩罚）
        self.beta_tes_power = 5000    # 蓄冷功率边界约束惩罚

        # ========== 【新增】终端 SOC 惩罚与高价放冷奖励 ==========
        # 终端能量目标（默认保留5%底冰，不能以0 kWh为优化目标）
        self.tes_terminal_target = self.tes_config['terminal_soc_target']  # 【底冰】默认182.5 kWh
        # 终端 SOC 惩罚权重
        self.beta_tes_terminal = self.tes_config.get('beta_terminal_soc', 2000.0)
        # 高价时放冷奖励
        self.tes_high_price_threshold = self.tes_config.get('high_price_threshold', 0.9)
        self.beta_tes_discharge_reward = self.tes_config.get('beta_discharge_reward', 200.0)
        
        # 根据电价确定蓄冷倾向性权重（引导优化方向）
        self._set_tes_strategy_by_price(self.price)
    
    def _set_temperature_bounds_by_price(self, price):
        """
        【新增】根据电价动态设置供水温度范围
        电价策略：
        - 谷时（低电价0.4）：温度范围5-7℃，鼓励低温运行（多用电但便宜）
        - 平时（中电价0.8）：温度范围6-8℃，平衡运行
        - 峰时（高电价1.2）：温度范围7-10℃，鼓励高温运行（省电但COP略低）
        """
        if price <= 0.5:  # 谷时电价（≤0.5元/kWh）
            self.min_Tcho = 5.0
            self.max_Tcho = 7.0
            self.temp_strategy = "Valley (Low Temp)"
        elif price <= 0.9:  # 平时电价（0.5-0.9元/kWh）
            self.min_Tcho = 6.0
            self.max_Tcho = 8.0
            self.temp_strategy = "Normal (Mid Temp)"
        else:  # 峰时电价（>0.9元/kWh）
            self.min_Tcho = 7.0
            self.max_Tcho = 10.0
            self.temp_strategy = "Peak (High Temp)"
        
        # print(f"【温度策略】电价={price:.2f}, 范围=[{self.min_Tcho:.1f}, {self.max_Tcho:.1f}]℃, 策略={self.temp_strategy}")

    def _set_tes_strategy_by_price(self, price):
        """
        【重构】根据电价设置蓄冷倾向性权重
        
        ============================================================
        策略逻辑：通过权重引导 S_tes 的优化方向
        ============================================================
        
        谷时（低电价）：蓄冷成本低，鼓励 S_tes > 0（蓄冷）
        平时（中电价）：中性策略
        峰时（高电价）：蓄冷成本高，鼓励 S_tes < 0（放冷）
        
        权重体现在目标函数中：
        J += tes_incentive_weight × S_tes
        
        当 tes_incentive_weight < 0 时，优化器倾向于让 S_tes > 0（蓄冷）
        当 tes_incentive_weight > 0 时，优化器倾向于让 S_tes < 0（放冷）
        """
        if price <= 0.5:  # 谷时 - 鼓励蓄冷
            self.tes_mode = "CHARGE"
            # 负权重：让 S_tes 变大（蓄冷）能降低目标函数
            self.tes_incentive_weight = -price * 0.5  # 蓄冷有收益
        elif price <= 0.9:  # 平时 - 中性
            self.tes_mode = "BALANCE"
            self.tes_incentive_weight = 0.0  # 中性
        else:  # 峰时 - 鼓励放冷
            self.tes_mode = "DISCHARGE"
            # 正权重：让 S_tes 变小（放冷）能降低目标函数
            self.tes_incentive_weight = price * 0.5  # 放冷有收益
    
    def calculate_tes_penalties(self, S_tes):
        """
        【新增】计算蓄冷相关的惩罚项
        
        :param S_tes: 蓄冷决策变量 (>0蓄冷, <0放冷)
        :return: (soc_penalty, power_penalty, incentive)
        """
        # ========== 1. SOC 边界约束 ==========
        # 计算预期的新 SOC（kWh）
        # S_tes 为功率(kW)，需要乘以 dt(hours) 转为能量(kWh)
        dt = self.tes_dt_hours
        if S_tes > 0:
            # 蓄冷：SOC 增加
            new_soc = self.tes_soc + S_tes * self.tes_charge_eff * dt
        else:
            # 放冷：SOC 减少
            new_soc = self.tes_soc + S_tes / self.tes_discharge_eff * dt  # S_tes < 0
        
        # SOC 上下限违反惩罚（支持 SOC 运行窗口）
        soc_max = torch.tensor(float(getattr(self, 'tes_soc_max', self.tes_capacity)), dtype=new_soc.dtype)
        soc_min = torch.tensor(float(getattr(self, 'tes_soc_min', SOC_MIN * self.tes_capacity)), dtype=new_soc.dtype)

        soc_upper_violation = torch.clamp(new_soc - soc_max, min=0)
        soc_lower_violation = torch.clamp(soc_min - new_soc, min=0)
        soc_penalty = self.beta_tes_soc * (torch.square(soc_upper_violation) + 
                                           torch.square(soc_lower_violation))
        
        # ========== 2. 功率边界约束 ==========
        # 蓄冷功率上限违反
        charge_violation = torch.clamp(S_tes - self.tes_charge_max, min=0)
        # 放冷功率上限违反（S_tes < -discharge_max）
        discharge_violation = torch.clamp(-S_tes - self.tes_discharge_max, min=0)
        power_penalty = self.beta_tes_power * (torch.square(charge_violation) + 
                                                torch.square(discharge_violation))
        
        # ========== 3. 电价激励项 ==========
        # 引导 S_tes 根据电价做出合理决策
        incentive = self.tes_incentive_weight * S_tes
        
        return soc_penalty, power_penalty, incentive
    
    def calculate_tes_operation(self, S_tes_value):
        """
        【重构】根据 S_tes 决策变量计算蓄冷操作结果
        
        :param S_tes_value: 蓄冷决策变量值（标量，可以是tensor或float）
        :return: dict 包含 Q_charge, Q_discharge, new_soc
        """
        # 【统一状态方程】实际功率、SOC投影共用kW/kWh/小时实现。
        value = S_tes_value.item() if isinstance(S_tes_value, torch.Tensor) else float(S_tes_value)
        return apply_tes_step(self.tes_soc, value, self.tes_config,
                              self.tes_dt_hours, load_kw=self.constraint)

    def calculate_ramp_penalty(self, current_power):
        """
        【新增】计算爬坡约束惩罚项
        
        爬坡约束：|P(k) - P(k-1)| ≤ ΔP_max
        
        惩罚项：β_ramp × max(0, |ΔP| - ΔP_max)²
        
        :param current_power: 当前时段功率 (kW)
        :return: 爬坡惩罚值
        """
        if self.prev_power is None:
            return 0.0
        
        # 计算功率变化量
        delta_power = torch.abs(current_power - self.prev_power)
        
        # 超出爬坡限制的部分
        ramp_violation = torch.clamp(delta_power - self.ramp_limit, min=0)
        
        # 惩罚项
        ramp_penalty = self.beta_ramp * torch.square(ramp_violation)
        
        return ramp_penalty

    # 枚举方案合理性检验
    def enum_bound(self):
        lower_Qev = torch.sum(self.nom_capacity) * self.min_PLR
        upper_Qev = torch.sum(self.nom_capacity) * self.max_PLR

        lower_omega = torch.ones(self.b_list.shape[0]) * self.min_omega
        upper_omega = torch.ones(self.b_list.shape[0]) * self.max_omega
        lower_flow = self.get_sum_flow(lower_omega)
        upper_flow = self.get_sum_flow(upper_omega)
        tchr = self.unctrl_var[2]
        lower_CL = self.c * self.rho * lower_flow * (tchr - self.max_Tcho) / 3600
        upper_CL = self.c * self.rho * upper_flow * (tchr - self.min_Tcho) / 3600

        if (lower_Qev <= self.constraint <= upper_Qev) and (upper_CL >= lower_Qev) and (upper_Qev >= lower_CL):
            return True
        else:
            return False

    def get_chiller_power(self, ctrl_var):
        ctrl_var_ = torch.hstack((ctrl_var[0], ctrl_var[1:self.dim1 + 1] * self.nom_capacity))
        x, y = init_chiller_inputs(ctrl_var_, self.unctrl_var)
        return chiller_power_calc(self.net_list, x, y)

    def get_pump_power(self, omega):
        return utils.pump_power_calc(self.b_list, omega, self.H)

    def get_sum_flow(self, omega):
        return_list = [utils.get_flow(self.b_list[k], omega[k], self.H) for k in range(self.b_list.shape[0])]
        sum_flow = 0
        for item in return_list:
            sum_flow += item[0]
        return sum_flow

    def obj_func(self, X):
        """
        【重构】目标函数 - S_tes 作为决策变量
        
        ============================================================
        核心修改：解绑冷量与负荷的硬约束
        ============================================================
        
        原约束（错误）：Q_chiller = Q_load（冷机制冷量必须等于负荷）
        新约束（正确）：Q_chiller = Q_load + S_tes（允许制冷量不等于负荷）
        
        物理含义：
        - 当 S_tes > 0：Q_chiller > Q_load，多余冷量存入蓄冷罐
        - 当 S_tes < 0：Q_chiller < Q_load，从蓄冷罐取冷补充
        
        目标函数：
        J = price × P_total 
            + β₁ × (流量约束违反)²
            + β₂ × (冷量平衡约束违反)²
            + β_ramp × (爬坡约束违反)²
            + β_tes_soc × (SOC边界违反)²
            + β_tes_power × (蓄冷功率边界违反)²
            + tes_incentive_weight × S_tes  (电价激励项)
        """
        X = X.reshape(1, -1)
        fitness = torch.empty(X.shape[0])
        
        for i in range(X.shape[0]):
            x = X[i]
            
            # ========== 解析决策变量 ==========
            if self.use_tes:
                # 启用蓄冷：x = [Tcho, PLR1, PLR2, ..., ω1, ω2, ..., S_tes]
                ch_vars = x[:self.dim1 + 1]      # tcho, plr1, plr2, ...
                omega = x[self.dim1 + 1:-1]      # ω1, ω2, ...
                S_tes = x[-1]                     # 蓄冷决策变量
            else:
                # 不启用蓄冷：x = [Tcho, PLR1, PLR2, ..., ω1, ω2, ...]
                ch_vars = x[:self.dim1 + 1]
                omega = x[self.dim1 + 1:]
                S_tes = torch.tensor(0.0, dtype=torch.float64)
            
            # ========== 计算功率 ==========
            chiller_power = self.get_chiller_power(ch_vars)
            pump_power = self.get_pump_power(omega)
            total_power = chiller_power + pump_power

            # ========== 计算冷量 ==========
            tchr = self.unctrl_var[2]
            tchs = ch_vars[0]
            sum_Qev = torch.sum(ch_vars[1:] * self.nom_capacity)  # 冷机总制冷量
            sum_flow = self.get_sum_flow(omega)

            # ========== 流量约束 ==========
            f_constraint = self.c * self.rho * sum_flow * (tchr - tchs) / 3600 - self.constraint
            term1 = torch.square(f_constraint)
            
            # ========== 【核心修改】冷量平衡约束（解绑） ==========
            # 新约束：Q_chiller = Q_load + S_tes
            # 即：制冷量 = 负荷 + 蓄冷量（S_tes>0）或 - 放冷量（S_tes<0）
            if self.use_tes:
                # 冷量平衡方程：Q_chiller - Q_load - S_tes = 0
                Q_balance_error = sum_Qev - self.constraint - S_tes
                term2 = torch.square(Q_balance_error)
                
                # 蓄冷相关惩罚
                soc_penalty, power_penalty, incentive = self.calculate_tes_penalties(S_tes)
                tes_total_penalty = soc_penalty + power_penalty + incentive
            else:
                # 无蓄冷：Q_chiller = Q_load
                Q_constraint = sum_Qev - self.constraint
                term2 = torch.square(Q_constraint)
                tes_total_penalty = 0.0
            
            # ========== 爬坡约束惩罚 ==========
            term_ramp = self.calculate_ramp_penalty(total_power)
            
            # ========== 总目标函数 ==========
            fitness[i] = (self.price * total_power + 
                         self.beta1 * term1 + 
                         self.beta2 * term2 + 
                         term_ramp +
                         tes_total_penalty)

        return fitness

    def obj_grad_s(self, X):
        grad = torch.autograd.grad(self.obj_func(X), X)
        length = torch.linalg.norm(grad[0])
        return grad[0] / length

    def obj_grad(self, X):
        grad = torch.autograd.grad(self.obj_func(X), X)
        return grad[0]

    def get_seed(self):
        tcho = torch.tensor([6], dtype=torch.float64)
        # plr = torch.ones_like(self.nom_capacity) * self.max_PLR
        # omega = torch.ones(self.b_list.shape[0]) * self.max_omega
        plr = torch.ones_like(self.nom_capacity) * 0.5
        omega = torch.ones(self.b_list.shape[0]) * 0.7
        seed = torch.hstack((tcho, plr, omega))
        seed.requires_grad = True
        return seed.reshape(-1, 1)

    def get_seed_mul(self):
        tcho = torch.tensor([7], dtype=torch.float64)
        plr = torch.ones_like(self.nom_capacity) * self.max_PLR
        omega = torch.ones(self.b_list.shape[0])
        mu = torch.tensor(0)
        c = torch.tensor(10)
        z1, z2 = torch.zeros_like(self.nom_capacity), torch.zeros_like(self.nom_capacity)
        z3, z4 = torch.zeros_like(self.nom_capacity), torch.zeros_like(self.nom_capacity)
        z5, z6 = torch.zeros(self.b_list.shape[0]), torch.zeros(self.b_list.shape[0])
        seed = torch.hstack((tcho, plr, omega, mu, c, z1, z2, z3, z4, z5, z6))
        seed.requires_grad = True
        return seed.reshape(-1, 1)


if __name__ == "__main__":
    activ = PICNN.smooth_leaky_ReLU(0.01)  # 激活函数
    unctrl_var = torch.tensor([31, 29, 12, 165], dtype=torch.float64)  # Tco, Tci, Tchi, Hset
    constraint = 3000  # 冷负荷约束

    ch_capacity = torch.tensor([1758, 1758, 717])  # 冷机额定制冷量
    net_list = init_nn(nconvex_activ=activ, convex_activ=activ)  # 冷机PICNN模型
    param = torch.tensor([[-1.02e-04, 0.0503, 41.4028568, -2.58E-06, 0.0026, 0.1684],
                          [-1.02e-04, 0.0503, 41.4028568, -2.58E-06, 0.0026, 0.1684],
                          [-3.68E-04, 0.1148, 38.84119915, -1.23E-05, 0.0062, -1.57E-05]])  # 水泵系数

    seq1 = [1, 1, 0]
    seq2 = [1, 0, 0]

    SUBI = subproblem(SEQ1=seq1, SEQ2=seq2, DC=ch_capacity, NET=net_list, COM=param)

    obj = SysConfig(subs=SUBI, unctrl_var=unctrl_var, constraint=constraint)
    print(obj.enum_bound())

    fVal = obj.obj_func(obj.seed)
    fGrad = obj.obj_grad(obj.seed)

    print(fVal)
    print(fGrad)
