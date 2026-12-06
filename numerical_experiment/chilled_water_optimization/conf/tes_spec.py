"""按用户指定《实用供热空调设计手册》规格统一TES边界；kW/kWh/h。

SOC是0~1比例；兼容原算法的tes_soc字段仍存储能量kWh，不可混用。
本模块不改ICNN结构、损失项权重、优化器迭代算法或水温Tcho边界。
"""
import math

E_TES_MAX = 3650.0  # 【规格对齐】有效容量kWh，原5000。
E_TES_MAX_J = 1.314e10
S_CH_MAX = 500.0  # kW，制冰工况上限，原1000。
S_DIS_MAX = 700.0  # kW，融冰释冷上限，原1000。
ETA_CH = 0.95
ETA_DIS = 0.92  # 【规格对齐】放冷耗能必须除以该效率，原0.95。
DELTA_T = 900.0  # 秒。
DT_HOURS = DELTA_T / 3600.0  # 0.25 h；功率kW乘小时才是kWh。
SOC_MIN = 0.05  # 5%底冰不得用于削峰。
SOC_MAX = 1.0
SOC_INITIAL = 0.30  # 与既有MWORKS初值30%一致。
E_INITIAL_KWH = SOC_INITIAL * E_TES_MAX

# 【参数量纲自检】模块导入即执行；入口脚本导入本模块即可共享自检。
assert math.isclose(E_TES_MAX * 3.6e6, E_TES_MAX_J)
assert math.isclose(DT_HOURS, 0.25) and math.isclose(DELTA_T, 900.0)
assert 0 < S_CH_MAX <= E_TES_MAX / DT_HOURS
assert 0 < S_DIS_MAX <= E_TES_MAX / DT_HOURS
assert 0 < ETA_CH <= 1 and 0 < ETA_DIS <= 1
assert 0 <= SOC_MIN <= SOC_INITIAL <= SOC_MAX <= 1
assert math.isclose(ETA_CH*S_CH_MAX*DT_HOURS, 118.75)
assert math.isclose(S_DIS_MAX*DT_HOURS/ETA_DIS, 190.2173913043478)


def normalize_tes_config(overrides=None, enabled=False):
    """合并TES配置并校验；显式容量扫描仍允许，但不允许突破5%底冰。

    terminal_soc_target沿用旧API的kWh单位，默认目标改为可达的底冰能量。
    """
    config = dict(enabled=enabled, capacity=E_TES_MAX, charge_max=S_CH_MAX,
                  discharge_max=S_DIS_MAX, charge_eff=ETA_CH,
                  discharge_eff=ETA_DIS, soc_min_ratio=SOC_MIN,
                  soc_max_ratio=SOC_MAX, initial_soc_ratio=SOC_INITIAL,
                  beta_terminal_soc=2000.0, high_price_threshold=0.9,
                  beta_discharge_reward=200.0)
    config.update(dict(overrides or {}))
    for key in ('capacity', 'charge_max', 'discharge_max', 'charge_eff',
                'discharge_eff', 'soc_min_ratio', 'soc_max_ratio', 'initial_soc_ratio'):
        config[key] = float(config[key])
        assert math.isfinite(config[key]), 'TES参数必须有限: ' + key
    assert config['capacity'] > 0, 'TES容量必须为正，单位kWh'
    assert 0 < config['charge_max'] <= S_CH_MAX, '制冰功率须为kW且不超过500'
    assert 0 < config['discharge_max'] <= S_DIS_MAX, '放冷功率须为kW且不超过700'
    assert 0 < config['charge_eff'] <= 1 and 0 < config['discharge_eff'] <= 1
    assert SOC_MIN <= config['soc_min_ratio'] < config['soc_max_ratio'] <= SOC_MAX
    assert config['soc_min_ratio'] <= config['initial_soc_ratio'] <= config['soc_max_ratio']
    config.setdefault('terminal_soc_target', config['capacity']*config['soc_min_ratio'])
    target = float(config['terminal_soc_target'])
    assert math.isfinite(target), '终端目标能量须为有限kWh'
    # 【约束对齐】旧配置target=0不可再驱动底冰放空；投影到安全能量窗口。
    config['terminal_soc_target'] = max(config['capacity']*config['soc_min_ratio'],
        min(target, config['capacity']*config['soc_max_ratio']))
    return config


def validate_dt_hours(dt_hours):
    dt = float(dt_hours)
    assert math.isfinite(dt) and dt > 0, 'TES时间步长必须为正小时数，不可传900秒'
    assert dt <= 24, 'tes_dt_hours单位为小时；900秒应传0.25'
    return dt


def signed_power_bounds(energy_kwh, config, dt_hours=DT_HOURS, load_kw=None):
    """单步可行[-放冷,+充冷]kW；先扣除底冰，再按效率和步长换算。"""
    dt = validate_dt_hours(dt_hours)
    energy = float(energy_kwh)
    assert math.isfinite(energy), '储能状态必须为有限kWh'
    low = config['capacity']*config['soc_min_ratio']
    high = config['capacity']*config['soc_max_ratio']
    charge = min(config['charge_max'], max(0.0, high-energy)/(config['charge_eff']*dt))
    discharge = min(config['discharge_max'], max(0.0, energy-low)*config['discharge_eff']/dt)
    if load_kw is not None:
        # 【负荷耦合】不允许放冷超过建筑负荷而产生负的冷站需求。
        discharge = min(discharge, max(0.0, float(load_kw)))
    return -discharge, charge


def apply_tes_step(energy_kwh, signed_kw, config, dt_hours=DT_HOURS, load_kw=None):
    """投影一个有符号决策并更新能量；正/负分解天然严格充放互斥。"""
    dt = validate_dt_hours(dt_hours)
    power = float(signed_kw)
    assert math.isfinite(power), 'TES决策必须为有限kW'
    lo, hi = signed_power_bounds(energy_kwh, config, dt, load_kw)
    power = max(lo, min(power, hi))
    charge, discharge = max(power, 0.0), max(-power, 0.0)
    new_energy = float(energy_kwh) + dt*(config['charge_eff']*charge-discharge/config['discharge_eff'])
    assert charge*discharge == 0, '同一时段不得同时充放冷'
    return dict(Q_charge=charge, Q_discharge=discharge, new_soc=new_energy,
                S_tes=power, SOC=new_energy/config['capacity'])


def room_temperature_bounds_c(time_seconds):
    """仅为空间温度模型/FMU提供柔性边界；不替换冷水出水温度Tcho。

    谷段00~08允许20~22°C；峰段10~12、14~19上限26°C；平段22~26°C。
    原离线ICNN仅预测设备功率，未包含室温动态，不能据此宣称已满足室温。
    """
    hour = (float(time_seconds) % 86400)/3600
    if hour < 8:
        return 20.0, 22.0
    if 10 <= hour < 12 or 14 <= hour < 19:
        return 22.0, 26.0
    return 22.0, 26.0
