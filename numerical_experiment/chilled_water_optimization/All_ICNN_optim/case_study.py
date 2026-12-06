"""case_study.py - 冷水系统优化案例研究（含分时/实时电价）

【修改说明】
- 2025-12-11：优化电价计算逻辑，添加可视化图表。
- 2026-03：扩展时域到 7 天（15 分钟粒度共 672 点），并支持从按日拆分的 RTP CSV
    自动聚合为连续序列（缺失点用线性插值 + 前后填充补齐）。

说明：本文件只改数据读取/对齐/可视化与实验编排，不改 ICNN 核心求解逻辑。
"""

import time
import os
import re
import sys
import io
from contextlib import redirect_stdout, redirect_stderr
import matplotlib.pyplot as plt
import pandas as pd
import numpy as np

# 【参数自检】本模块所有TES功率为kW、能量为kWh、步长为小时。
import torch
from pathlib import Path
from datetime import datetime, timedelta

# Ensure repository root is importable regardless of current working directory.
# This lets `python path/to/case_study.py` work without manually setting PYTHONPATH.
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from numerical_experiment.chilled_water_optimization.conf.tes_spec import (
    E_INITIAL_KWH, E_TES_MAX, S_CH_MAX, S_DIS_MAX, ETA_CH, ETA_DIS,
    DT_HOURS, SOC_MIN, SOC_MAX, SOC_INITIAL, normalize_tes_config, apply_tes_step,
)
                           
from numerical_experiment.chilled_water_optimization.All_ICNN_optim.IcnnBasedOptimizer import ICNN_Optim
from numerical_experiment.chilled_water_optimization.utils import init_nn, init_pump_net, PICNN
from numerical_experiment.chilled_water_optimization.All_ICNN_optim.BinarySolverWithConstraint import BiSolverWithConstraint

try:
    # Optional: cooling load prediction for MPC future constraints.
    from cooling_load_pred import CoolingLoadPredictor
except Exception:
    CoolingLoadPredictor = None

# 【修改】设置matplotlib中文显示 - 修复版
import matplotlib

# Allow running in non-interactive / CI mode.
# - CASE_STUDY_NO_PLOT=1: use Agg backend and skip plt.show()
# - CASE_STUDY_SHOW_PLOTS=0: skip plt.show()
_NO_PLOT = str(os.environ.get('CASE_STUDY_NO_PLOT', '0')).lower() in ('1', 'true', 'yes')
if _NO_PLOT:
    matplotlib.use('Agg')
else:
    matplotlib.use('TkAgg')
    
plt.rcParams['axes.unicode_minus'] = False  # 解决负号显示问题


# ================== 【重构】实时动态电价RTP配置（15分钟间隔） ==================
"""
实时动态电价（Real-Time Pricing, RTP）说明：
- 时间分辨率：15分钟（每小时4个时段）
- 电价特点：15分钟之前才能知道，需要快速调节
- 电价波动：在基准电价基础上叠加随机波动，模拟市场实时变化
- 一天共 24*4 = 96 个时段

基准电价时段定义（元/kWh）：
  - 峰时段 (11:00-14:00, 18:00-21:00): 1.0-1.4 元/kWh（波动大）
  - 高时段 (08:00-11:00, 14:00-18:00): 0.7-1.0 元/kWh
  - 平时段 (06:00-08:00, 21:00-23:00): 0.5-0.8 元/kWh
  - 谷时段 (23:00-06:00): 0.3-0.5 元/kWh（波动小）
"""

import numpy as np

# 基准电价参数
RTP_PEAK_BASE = 1.2      # 峰时基准电价
RTP_HIGH_BASE = 0.85     # 高时基准电价
RTP_NORMAL_BASE = 0.65   # 平时基准电价
RTP_VALLEY_BASE = 0.4    # 谷时基准电价

# 波动幅度（标准差系数）
RTP_PEAK_VOLATILITY = 0.15     # 峰时波动 ±15%
RTP_HIGH_VOLATILITY = 0.10     # 高时波动 ±10%
RTP_NORMAL_VOLATILITY = 0.08  # 平时波动 ±8%
RTP_VALLEY_VOLATILITY = 0.05  # 谷时波动 ±5%

# 电价上下限
RTP_PRICE_MIN = 0.25     # 最低电价
RTP_PRICE_MAX = 1.8      # 最高电价（极端情况）

# 常量电价兼容参数（保留旧模式）
FIXED_PRICE = 0.4

# 时间步长配置
TIME_STEP_MINUTES = 15   # 15分钟时间步长
STEPS_PER_HOUR = 60 // TIME_STEP_MINUTES  # 每小时4个时段
STEPS_PER_DAY = 24 * STEPS_PER_HOUR       # 每天96个时段
DAYS = 7                                  # 连续仿真天数
T = DAYS * STEPS_PER_DAY                  # 总时段数（7天=672）

# MUT/MDT 配置（以15分钟为单位）
# 冷机最小启停时长：通常要求至少运行30分钟或停机30分钟
MUT_STEPS_DEFAULT = 2    # 最小运行时长 = 2 * 15 = 30分钟
MDT_STEPS_DEFAULT = 2    # 最小停机时长 = 2 * 15 = 30分钟

# 实时电价CSV自动检索目录（默认在data目录下查找）
RTP_PRICE_SEARCH_DIR = Path(__file__).resolve().parent / "../../../data"


def _resolve_case_study_path(path_like):
    """Resolve user path relative to this script directory when not absolute."""
    p = Path(path_like)
    if p.is_absolute():
        return p
    return (Path(__file__).resolve().parent / p).resolve()


def _iter_date_str(start_date: str, end_date: str):
    """Yield date strings in YYYY-MM-DD from start to end (inclusive)."""
    d0 = datetime.strptime(start_date, "%Y-%m-%d").date()
    d1 = datetime.strptime(end_date, "%Y-%m-%d").date()
    if d1 < d0:
        raise ValueError(f"结束日期早于开始日期: {start_date} -> {end_date}")
    cur = d0
    while cur <= d1:
        yield cur.strftime("%Y-%m-%d")
        cur += timedelta(days=1)


def _normalize_time_slot(v):
    """Normalize raw time text to HH:MM for 15-minute slot alignment."""
    s = str(v).strip()
    if not s:
        return s
    if re.fullmatch(r"\d{2}:\d{2}", s):
        return s
    try:
        ts = pd.to_datetime(s, errors='coerce')
        if not pd.isna(ts):
            return f"{int(ts.hour):02d}:{int(ts.minute):02d}"
    except Exception:
        pass
    # Fallback: try to extract HH:MM from mixed strings.
    m = re.search(r"(\d{2}:\d{2})", s)
    return m.group(1) if m else s


def _build_expected_day_slots():
    return [f"{h:02d}:{m:02d}" for h in range(24) for m in (0, 15, 30, 45)]


def _load_daily_rtp_range(range_csv_path: Path, realtime_col="实时价格(元/MWh)"):
    """
    Load range RTP from split daily files when combined CSV doesn't exist.
    Expected filename pattern:
      <prefix>_YYYY-MM-DD_YYYY-MM-DD.csv
    and daily files:
      <prefix>_YYYY-MM-DD.csv
    """
    stem = range_csv_path.stem
    m = re.match(r"^(?P<prefix>.+)_(?P<d0>\d{4}-\d{2}-\d{2})_(?P<d1>\d{4}-\d{2}-\d{2})$", stem)
    if m is None:
        return None

    prefix = m.group("prefix")
    d0 = m.group("d0")
    d1 = m.group("d1")
    base_dir = range_csv_path.parent
    expected_slots = _build_expected_day_slots()
    all_prices = []

    for d in _iter_date_str(d0, d1):
        daily_path = base_dir / f"{prefix}_{d}.csv"
        if not daily_path.exists():
            raise FileNotFoundError(f"缺少日实时电价文件: {daily_path}")

        df = pd.read_csv(daily_path)
        if df.empty:
            raise ValueError(f"实时电价CSV为空: {daily_path}")

        normalized_cols = {_normalize_col_name(c): c for c in df.columns}

        target_col = None
        if _normalize_col_name(realtime_col) in normalized_cols:
            target_col = normalized_cols[_normalize_col_name(realtime_col)]
        else:
            for norm_col, orig_col in normalized_cols.items():
                if ("实时" in norm_col and "价格" in norm_col) or ("实时价格" in norm_col):
                    target_col = orig_col
                    break
        if target_col is None:
            if df.shape[1] >= 3:
                target_col = df.columns[2]
            else:
                raise ValueError(f"CSV列数不足，无法读取实时电价列: {daily_path}")

        time_col = None
        for c in df.columns:
            norm_c = _normalize_col_name(c).lower()
            if norm_c in ("time", "时间") or ("time" in norm_c) or ("时间" in norm_c):
                time_col = c
                break

        daily_price = pd.to_numeric(df[target_col], errors='coerce')
        if time_col is None:
            # No explicit time column: assume row order corresponds to 00:00..23:45.
            day_df = pd.DataFrame({"slot": expected_slots, "price": daily_price.values[:len(expected_slots)]})
        else:
            slot_series = df[time_col].apply(_normalize_time_slot)
            raw_day_df = pd.DataFrame({"slot": slot_series, "price": daily_price.values})
            raw_day_df = raw_day_df.drop_duplicates(subset=["slot"], keep='first')
            day_df = pd.DataFrame({"slot": expected_slots}).merge(raw_day_df, on="slot", how="left")

        nan_count = int(pd.isna(day_df["price"]).sum())
        if nan_count > 0:
            print(f"【警告】{daily_path.name} 缺失/无效电价 {nan_count} 个时段，已执行插值与前后填充。")
        filled = pd.to_numeric(day_df["price"], errors='coerce').interpolate(limit_direction='both').ffill().bfill()
        if filled.isna().all():
            raise ValueError(f"实时电价列为空或无法解析为数值: {daily_path}")

        all_prices.extend((filled.values / 1000.0).tolist())

    return all_prices


def get_rtp_base_price(step_index):
    """
    【新增】获取指定15分钟时段的基准电价
    :param step_index: 时段索引 (0-95 对应 00:00-23:45)
    :return: 基准电价和波动系数
    """
    step_index = step_index % STEPS_PER_DAY
    hour = step_index // STEPS_PER_HOUR  # 对应的小时 (0-23)
    
    # 峰时段 (11:00-14:00, 18:00-21:00)
    if (11 <= hour < 14) or (18 <= hour < 21):
        return RTP_PEAK_BASE, RTP_PEAK_VOLATILITY
    # 高时段 (08:00-11:00, 14:00-18:00)
    elif (8 <= hour < 11) or (14 <= hour < 18):
        return RTP_HIGH_BASE, RTP_HIGH_VOLATILITY
    # 平时段 (06:00-08:00, 21:00-23:00)
    elif (6 <= hour < 8) or (21 <= hour < 23):
        return RTP_NORMAL_BASE, RTP_NORMAL_VOLATILITY
    # 谷时段 (23:00-06:00)
    else:
        return RTP_VALLEY_BASE, RTP_VALLEY_VOLATILITY


def generate_rtp_price(step_index, seed=None):
    """
    【新增】生成单个时段的实时电价（模拟15分钟前才知道）
    :param step_index: 时段索引
    :param seed: 随机种子（用于复现）
    :return: 实时电价 (元/kWh)
    """
    if seed is not None:
        np.random.seed(seed + step_index)
    
    base_price, volatility = get_rtp_base_price(step_index)
    
    # 生成随机波动（正态分布）
    noise = np.random.normal(0, base_price * volatility)
    
    # 加入一些"尖峰"事件（模拟市场突发情况，5%概率）
    if np.random.random() < 0.05:
        spike = np.random.uniform(0.1, 0.3) * np.sign(np.random.randn())
        noise += spike
    
    price = base_price + noise
    
    # 限制在合理范围内
    price = np.clip(price, RTP_PRICE_MIN, RTP_PRICE_MAX)
    
    return round(price, 3)


def generate_rtp_price_list(num_steps=T, seed=None):
    """
    【新增】生成实时电价序列（模拟一天的RTP电价）
    :param num_steps: 时段数（默认T=7天）
    :param seed: 随机种子（用于复现实验）
    :return: 电价列表
    """
    if seed is not None:
        np.random.seed(seed)
    
    prices = []
    for i in range(num_steps):
        price = generate_rtp_price(i, seed=None if seed is None else seed + i)
        prices.append(price)
    
    return prices


def generate_rtp_price_with_trend(num_steps=T, seed=None):
    """
    【新增】生成带趋势的实时电价（模拟市场走势）
    包含：基准电价 + 随机游走趋势 + 短期波动
    :param num_steps: 时段数
    :param seed: 随机种子
    :return: 电价列表
    """
    if seed is not None:
        np.random.seed(seed)
    
    prices = []
    trend = 0  # 趋势项（随机游走）
    
    for i in range(num_steps):
        base_price, volatility = get_rtp_base_price(i)
        
        # 趋势更新（带均值回归的随机游走）
        trend = 0.9 * trend + np.random.normal(0, 0.02)
        trend = np.clip(trend, -0.15, 0.15)
        
        # 短期波动
        noise = np.random.normal(0, base_price * volatility)
        
        price = base_price * (1 + trend) + noise
        price = np.clip(price, RTP_PRICE_MIN, RTP_PRICE_MAX)
        prices.append(round(price, 3))
    
    return prices


def _normalize_col_name(col_name):
    """
    统一列名格式，便于匹配
    """
    if col_name is None:
        return ""
    return str(col_name).strip().replace(" ", "")


def _find_rtp_csv(search_dir):
    """
    在指定目录中查找包含实时电价列的CSV文件
    :param search_dir: 搜索目录
    :return: 匹配的CSV路径或None
    """
    if search_dir is None or not Path(search_dir).exists():
        return None
    for csv_path in Path(search_dir).rglob("*.csv"):
        try:
            header = pd.read_csv(csv_path, nrows=0)
        except Exception:
            continue
        cols = [_normalize_col_name(c) for c in header.columns]
        for col in cols:
            if ("实时" in col and "价格" in col) or ("实时价格" in col):
                return csv_path
    return None


def load_rtp_price_from_csv(csv_path=None,
                            realtime_col="实时价格(元/MWh)",
                            num_steps=None):
    """
    从CSV读取实时电价列表（单位从元/MWh转换为元/kWh）
    CSV列格式：time，日前价格(元/MWh)，实时价格(元/MWh)
    :param csv_path: CSV路径，None时自动搜索
    :param realtime_col: 实时价格列名（默认）
    :return: 电价列表（元/kWh）
    """
    if csv_path is None:
        csv_path = _find_rtp_csv(RTP_PRICE_SEARCH_DIR)
        if csv_path is None:
            raise FileNotFoundError("未找到包含实时电价列的CSV文件，请在init_case中传入rtp_price_csv_path。")

    csv_path = _resolve_case_study_path(csv_path)
    if not csv_path.exists():
        # Support range-path input, e.g. 广东省_2026-01-30_2026-02-05.csv,
        # by aggregating daily files 广东省_YYYY-MM-DD.csv.
        range_prices = _load_daily_rtp_range(csv_path, realtime_col=realtime_col)
        if range_prices is None:
            raise FileNotFoundError(f"实时电价CSV不存在: {csv_path}")
        price_list = range_prices
        if num_steps is not None:
            num_steps = int(num_steps)
            if num_steps <= 0:
                raise ValueError(f"num_steps必须为正数，当前={num_steps}")
            if len(price_list) < num_steps:
                raise ValueError(f"实时电价数据不足：需要{num_steps}条，实际{len(price_list)}条")
            price_list = price_list[:num_steps]
        return price_list

    df = pd.read_csv(csv_path)
    if df.empty:
        raise ValueError(f"实时电价CSV为空: {csv_path}")

    # 优先按列名匹配
    normalized_cols = {_normalize_col_name(c): c for c in df.columns}
    target_col = None
    if _normalize_col_name(realtime_col) in normalized_cols:
        target_col = normalized_cols[_normalize_col_name(realtime_col)]
    else:
        # 模糊匹配含“实时”“价格”的列名
        for norm_col, orig_col in normalized_cols.items():
            if ("实时" in norm_col and "价格" in norm_col) or ("实时价格" in norm_col):
                target_col = orig_col
                break

    # 若仍未找到，按第三列读取（time, day-ahead, real-time）
    if target_col is None:
        if df.shape[1] >= 3:
            target_col = df.columns[2]
        else:
            raise ValueError("CSV列数不足，无法读取实时电价列。")

    raw_price_series = pd.to_numeric(df[target_col], errors='coerce')
    nan_count = int(raw_price_series.isna().sum())
    if nan_count > 0:
        # 保持时间序列连续：先线性插值，再前后填充。
        print(f"【警告】实时电价列包含 {nan_count} 个NaN，已执行插值与前后填充。")
    price_series = raw_price_series.interpolate(limit_direction='both').ffill().bfill()
    if price_series.empty or price_series.isna().all():
        raise ValueError("实时电价列为空或无法解析为数值。")

    # 单位换算：元/MWh -> 元/kWh
    price_list = (price_series.values / 1000.0).tolist()
    if num_steps is not None:
        num_steps = int(num_steps)
        if num_steps <= 0:
            raise ValueError(f"num_steps必须为正数，当前={num_steps}")
        if len(price_list) < num_steps:
            raise ValueError(f"实时电价数据不足：需要{num_steps}条，实际{len(price_list)}条")
        price_list = price_list[:num_steps]
    return price_list


def step_to_time_str(step_index):
    """
    【新增】将时段索引转换为时间字符串
    :param step_index: 时段索引 (0-95)
    :return: 时间字符串 (如 "08:15")
    """
    step_index = step_index % STEPS_PER_DAY
    hour = step_index // STEPS_PER_HOUR
    minute = (step_index % STEPS_PER_HOUR) * TIME_STEP_MINUTES
    return f"{hour:02d}:{minute:02d}"


def time_str_to_step(time_str):
    """
    【新增】将时间字符串转换为时段索引
    :param time_str: 时间字符串 (如 "08:15")
    :return: 时段索引
    """
    hour, minute = map(int, time_str.split(':'))
    return hour * STEPS_PER_HOUR + minute // TIME_STEP_MINUTES


# 保留旧接口兼容性
PEAK_PRICE = RTP_PEAK_BASE
HIGH_PRICE = RTP_HIGH_BASE
NORMAL_PRICE = RTP_NORMAL_BASE
LOW_PRICE = RTP_NORMAL_BASE
VALLEY_PRICE = RTP_VALLEY_BASE


def get_tou_price(hour):
    """
    【兼容】根据小时获取分时电价 (Time-of-Use pricing)
    注意：此函数保留用于兼容旧代码，新代码应使用 RTP 函数
    :param hour: 小时 (0-23)
    :return: 电价 (元/kWh)
    """
    hour = hour % 24
    # 峰时段
    if (11 <= hour < 14) or (18 <= hour < 21):
        return RTP_PEAK_BASE
    # 高时段
    elif (8 <= hour < 11) or (14 <= hour < 18):
        return RTP_HIGH_BASE
    # 平时段
    elif (6 <= hour < 8) or (21 <= hour < 23):
        return RTP_NORMAL_BASE
    # 谷时段
    else:
        return RTP_VALLEY_BASE


def generate_price_list(num_hours=24):
    """
    【兼容】生成分时电价列表（小时级，用于兼容旧代码）
    :param num_hours: 小时数
    :return: 电价列表
    """
    return [get_tou_price(h) for h in range(num_hours)]


def _apply_hour_ticks(ax, time_hours):
    """统一把时间轴显示为小时。"""
    if time_hours is None or len(time_hours) == 0:
        return

    time_hours = np.asarray(time_hours, dtype=float)
    if time_hours.size == 0:
        return

    if time_hours.size > 1:
        step_h = float(np.median(np.diff(time_hours)))
        if not np.isfinite(step_h) or step_h <= 0:
            step_h = 1.0
    else:
        step_h = 1.0

    half = 0.5 * step_h
    x_min = max(0.0, float(time_hours[0]) - half)
    x_max = float(time_hours[-1]) + half
    ax.set_xlim(x_min, x_max)

    total_hours = x_max - x_min
    if total_hours <= 8:
        tick_step = 1.0
    elif total_hours <= 24:
        tick_step = 2.0
    elif total_hours <= 48:
        tick_step = 4.0
    else:
        tick_step = 6.0

    tick_start = np.ceil(x_min / tick_step) * tick_step
    ticks = np.arange(tick_start, x_max + 1e-9, tick_step)
    if ticks.size > 0:
        ax.set_xticks(ticks)
        ax.set_xticklabels([f'{t:.0f}' if abs(t - round(t)) < 1e-9 else f'{t:.1f}' for t in ticks])


def _apply_even_hour_ticks(ax, time_hours):
    """为拥挤子图强制使用稀疏的双数小时刻度。"""
    if time_hours is None or len(time_hours) == 0:
        return

    time_hours = np.asarray(time_hours, dtype=float)
    if time_hours.size == 0:
        return

    if time_hours.size > 1:
        step_h = float(np.median(np.diff(time_hours)))
        if not np.isfinite(step_h) or step_h <= 0:
            step_h = 1.0
    else:
        step_h = 1.0

    half = 0.5 * step_h
    x_min = max(0.0, float(time_hours[0]) - half)
    x_max = float(time_hours[-1]) + half
    ax.set_xlim(x_min, x_max)

    tick_start = np.ceil(x_min / 2.0) * 2.0
    ticks = np.arange(tick_start, x_max + 1e-9, 2.0)
    if ticks.size == 0:
        ticks = np.array([round(float(time_hours[0]))])
    ax.set_xticks(ticks)
    ax.set_xticklabels([f'{int(round(t))}' for t in ticks])


def _apply_day_ticks(ax, time_hours, n_points, time_step_minutes=TIME_STEP_MINUTES):
    """长时序图按天显示横轴，避免 672 点小时刻度拥挤。"""
    if time_hours is None or len(time_hours) == 0 or n_points <= 0:
        return

    time_hours = np.asarray(time_hours, dtype=float)
    max_days = int(np.ceil(float(n_points) / STEPS_PER_DAY))
    hours_per_day = 24.0

    # 时段末端时间轴：第k点在 (k+1)*dt，对应 day tick 放在 24, 48, ...
    tick_days = np.arange(1, max_days + 1)
    tick_positions = tick_days * hours_per_day
    tick_labels = [f'Day {d}' for d in tick_days]

    if time_hours.size > 1:
        step_h = float(np.median(np.diff(time_hours)))
        if not np.isfinite(step_h) or step_h <= 0:
            step_h = float(time_step_minutes) / 60.0
    else:
        step_h = float(time_step_minutes) / 60.0

    ax.set_xlim(max(0.0, float(time_hours[0]) - 0.5 * step_h), float(time_hours[-1]) + 0.5 * step_h)
    ax.set_xticks(tick_positions)
    ax.set_xticklabels(tick_labels)
    ax.set_xlabel('Time (Days)', fontsize=12, fontweight='bold')


def init_case(path="../../../data/荣军医院/case study.xlsx",
              sheet_name="Sheet2",
              cols="moving average load",
              max_points=None,
              use_rtp=True,
              rtp_seed=42,
              rtp_price_csv_path=None,
              time_step_minutes=15,
              price_mode: str | None = None):
    """
    【重构】初始化案例数据 - 支持15分钟实时电价
    :param path: 数据文件路径
    :param sheet_name: 工作表名
    :param cols: 列名
    :param max_points: 最大数据点数（用于快速测试），None表示使用全部数据
    :param use_rtp: 是否使用实时动态电价（RTP），False则使用TOU分时电价（保留兼容）
    :param rtp_seed: RTP电价随机种子（用于复现实验）
    :param rtp_price_csv_path: 实时电价CSV路径（优先使用文件数据）
    :param time_step_minutes: 时间步长（分钟），默认15分钟
    :param price_mode: 电价模式（rtp/tou/fixed）；若提供则优先于 use_rtp。
    :return: case_load, ch_net, pu_net, price_list
    """
    # Resolve path relative to this script to avoid depending on the process CWD.
    path = _resolve_case_study_path(path)

    # 载入负荷曲线
    case_load = pd.read_excel(str(path), sheet_name=sheet_name, usecols=[cols]).values.flatten().tolist()
    
    # 【修改】限制数据点数量，加快测试速度
    if max_points is not None and len(case_load) > max_points:
        case_load = case_load[:max_points]
        print(f"【提示】为加快测试，只使用前{max_points}个数据点")

    # 载入模型
    # 注意：下游的 init_nn / init_pump_net 使用了相对路径（../param/...），
    # 为了避免“从不同目录运行脚本导致找不到参数文件”，这里临时切到脚本目录执行加载。
    _cwd = os.getcwd()
    try:
        os.chdir(str(Path(__file__).resolve().parent))
        activ = PICNN.smooth_leaky_ReLU(0.01)  # 激活函数
        ch_net = init_nn(
            path='../param/CH_Params_',
            nconvex_activ=activ,
            convex_activ=activ
        )  # 冷机PICNN模型

        pu_net = init_pump_net()  # 水泵FICNN模型
    finally:
        os.chdir(_cwd)

    # 【重构】生成电价列表
    # 当显式指定 max_points 时，优先按 max_points 读取 RTP，
    # 便于在 use_load_prediction=True 场景下得到完整 7 天价格序列。
    num_points = int(max_points) if max_points is not None else len(case_load)
    if num_points <= 0:
        raise ValueError(f"无效时段数 num_points={num_points}")
    print(f"【初始化】共{num_points}个时间点，时间步长={time_step_minutes}分钟")
    
    mode = (price_mode or ('rtp' if use_rtp else 'tou')).strip().lower()
    if mode in ('fixed', 'fix'):
        price_list = [FIXED_PRICE for _ in range(num_points)]
        print(f"【常量电价模式】电价={FIXED_PRICE} 元/kWh，时间步长={time_step_minutes}分钟")
    elif mode in ('rtp',):
        # 使用CSV实时电价（元/MWh -> 元/kWh）
        price_list = load_rtp_price_from_csv(rtp_price_csv_path, num_steps=num_points)
        print(f"【初始化】共{len(price_list)}个实时电价数据点，时间步长={time_step_minutes}分钟")

        # 长度对齐：只顺序读取实时电价
        if len(price_list) < num_points:
            print(f"【警告】实时电价数据不足，仅{len(price_list)}个时段，将截断负荷数据以匹配。")
            case_load = case_load[:len(price_list)]
            num_points = len(case_load)
        elif len(price_list) > num_points:
            price_list = price_list[:num_points]

        print(f"【RTP电价】使用CSV实时电价，时间步长={time_step_minutes}分钟，共{num_points}个时段")
        print(f"  电价范围: {min(price_list):.3f} ~ {max(price_list):.3f} 元/kWh")
        print(f"  平均电价: {np.mean(price_list):.3f} 元/kWh")
    elif mode in ('tou',):
        # 使用传统分时电价（TOU）
        # 将小时级电价扩展到15分钟级
        steps_per_hour = 60 // time_step_minutes
        price_list = []
        for i in range(num_points):
            hour = (i // steps_per_hour) % 24
            price_list.append(get_tou_price(hour))
        print(f"【TOU电价】使用分时电价，时间步长={time_step_minutes}分钟")
    else:
        raise ValueError(f"未知 price_mode={price_mode!r}（支持 rtp/tou/fixed）")

    return case_load, ch_net, pu_net, price_list


# ================== 【修改】可视化函数 - 修复版 ==================
def plot_price_comparison(time_hours, price_list, power_list, cost_list, load_list, title_suffix=""):
    """
    【修改】绘制电价、功率、电费图（仅RTP） - 修复版
    :param time_hours: 时间列表（小时）
    :param price_list: 电价列表
    :param power_list: 功率列表（kW）
    :param cost_list: 电费列表（元）
    :param load_list: 负荷列表（kW）
    :param title_suffix: 标题后缀
    """
    # 【修复】数据验证和转换
    print(f"【调试】绘图数据长度: time={len(time_hours)}, price={len(price_list)}, power={len(power_list)}, load={len(load_list)}")
    
    # 确保所有数据都是numpy数组
    time_hours = np.array(time_hours)
    price_list = np.array(price_list)
    power_list = np.array(power_list)
    cost_list = np.array(cost_list)
    load_list = np.array(load_list)
    
    # 【修复】创建新的图形，避免多窗口问题
    plt.close('all')  # 关闭之前的所有图形
    fig = plt.figure(figsize=(15, 10))
    
    # 子图1: 分时电价曲线
    ax1 = fig.add_subplot(2, 2, 1)
    if len(price_list) > 0:
        ax1.plot(time_hours, price_list, linewidth=2.5, color='red', marker='o', markersize=5, label='RTP Price')
        ax1.fill_between(time_hours, price_list, alpha=0.2, color='red')
    ax1.set_xlabel('Time (hours)', fontsize=12, fontweight='bold')
    ax1.set_ylabel('Price (Yuan/kWh)', fontsize=12, fontweight='bold')
    ax1.set_title('Real-Time Price Curve', fontsize=14, fontweight='bold')
    ax1.legend(loc='upper right', fontsize=10)
    ax1.grid(True, alpha=0.4, linestyle='--')
    if len(time_hours) > 0:
        if len(time_hours) > STEPS_PER_DAY:
            _apply_day_ticks(ax1, time_hours, len(time_hours))
        else:
            _apply_hour_ticks(ax1, time_hours)
        ax1.set_ylim(0, max(price_list) * 1.2)
    
    # 子图2: 冷负荷曲线
    ax2 = fig.add_subplot(2, 2, 2)
    if len(load_list) > 0:
        ax2.plot(time_hours, load_list, linewidth=2.5, color='green', marker='s', markersize=5, label='Cooling Load')
        ax2.fill_between(time_hours, load_list, alpha=0.2, color='green')
    ax2.set_xlabel('Time (hours)', fontsize=12, fontweight='bold')
    ax2.set_ylabel('Cooling Load (kW)', fontsize=12, fontweight='bold')
    ax2.set_title('Cooling Load Curve', fontsize=14, fontweight='bold')
    ax2.legend(loc='upper right', fontsize=10)
    ax2.grid(True, alpha=0.4, linestyle='--')
    if len(time_hours) > 0:
        if len(time_hours) > STEPS_PER_DAY:
            _apply_day_ticks(ax2, time_hours, len(time_hours))
        else:
            _apply_hour_ticks(ax2, time_hours)
        ax2.set_ylim(0, max(load_list) * 1.1)
    
    # 子图3: 系统功率曲线
    ax3 = fig.add_subplot(2, 2, 3)
    if len(power_list) > 0:
        ax3.plot(time_hours, power_list, linewidth=2.5, color='orange', marker='^', markersize=5, label='System Power')
        ax3.fill_between(time_hours, power_list, alpha=0.2, color='orange')
    ax3.set_xlabel('Time (hours)', fontsize=12, fontweight='bold')
    ax3.set_ylabel('System Power (kW)', fontsize=12, fontweight='bold')
    ax3.set_title('Optimized System Power Curve', fontsize=14, fontweight='bold')
    ax3.legend(loc='upper right', fontsize=10)
    ax3.grid(True, alpha=0.4, linestyle='--')
    if len(time_hours) > 0:
        if len(time_hours) > STEPS_PER_DAY:
            _apply_day_ticks(ax3, time_hours, len(time_hours))
        else:
            _apply_hour_ticks(ax3, time_hours)
        if max(power_list) > 0:
            ax3.set_ylim(0, max(power_list) * 1.1)
    
    # 子图4: 逐时段电费（RTP）
    ax4 = fig.add_subplot(2, 2, 4)
    if len(power_list) > 0:
        if len(time_hours) > 1:
            bar_width = float(np.median(np.diff(time_hours))) * 0.6
        else:
            bar_width = 0.2
        ax4.bar(time_hours, cost_list, width=bar_width, label='RTP Step Cost', color='red', alpha=0.7, edgecolor='black')
    ax4.set_xlabel('Time (hours)', fontsize=12, fontweight='bold')
    ax4.set_ylabel('Cost (Yuan)', fontsize=12, fontweight='bold')
    ax4.set_title('Step Cost Under RTP', fontsize=14, fontweight='bold')
    ax4.legend(loc='upper right', fontsize=10)
    ax4.grid(True, alpha=0.4, axis='y', linestyle='--')
    if len(time_hours) > 0:
        if len(time_hours) > STEPS_PER_DAY:
            _apply_day_ticks(ax4, time_hours, len(time_hours))
        else:
            _apply_even_hour_ticks(ax4, time_hours)
    
    fig.suptitle(f'Chilled Water System Optimization - Price Factor Analysis {title_suffix}', 
                 fontsize=16, fontweight='bold')
    plt.tight_layout(rect=[0, 0, 1, 0.96])
    
    print(f"【调试】图表已创建，数据点数: {len(time_hours)}")
    return fig


def plot_cost_summary(tou_total, elr_total, tou_power_list, elr_power_list, price_list,
                      baseline_label='ELR Baseline'):
    """
    【修复】绘制电费汇总对比图 - 修复数据点丢失问题
    
    注意：这里的电费是纯电费 = 电价 × 功率 × Δt，不包含任何惩罚项！
    
    :param tou_total: TOU策略总电费（纯电费，不含惩罚项）
    :param elr_total: ELR策略总电费（纯电费，不含惩罚项）
    :param tou_power_list: TOU策略功率列表
    :param elr_power_list: ELR策略功率列表
    :param price_list: 电价列表
    """
    # 【修复】数据验证和长度检查
    print(f"【调试】汇总图数据: tou_total={tou_total:.2f}, elr_total={elr_total:.2f}")
    print(f"【调试】注意：电费为纯电费(电价×功率)，不含惩罚项")
    
    lengths = {
        'tou_power': len(tou_power_list),
        'elr_power': len(elr_power_list),
        'price': len(price_list)
    }
    print(f"【调试】功率列表长度: {lengths}")
    
    # 【修复】确保长度一致
    min_length = min(lengths.values())
    if min_length != max(lengths.values()):
        print(f"【警告】数据长度不一致！将截取到最小长度 {min_length}")
        tou_power_list = tou_power_list[:min_length]
        elr_power_list = elr_power_list[:min_length]
        price_list = price_list[:min_length]
    
    # 转换为numpy数组
    tou_power_list = np.array(tou_power_list)
    elr_power_list = np.array(elr_power_list)
    price_list = np.array(price_list)
    
    # 【修复】创建新图形
    fig = plt.figure(figsize=(14, 6))
    
    # 左图: 总电费对比柱状图
    ax1 = fig.add_subplot(1, 2, 1)
    categories = ['RTP Rolling Strategy', baseline_label]
    values = [tou_total, elr_total]
    colors = ['red', 'navy']
    bars = ax1.bar(categories, values, color=colors, alpha=0.7, edgecolor='black', linewidth=2.5, width=0.6)
    
    # 在柱状图上添加数值标签
    for bar, val in zip(bars, values):
        height = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width()/2, height + max(values)*0.02, 
                f'{val:.1f}', ha='center', va='bottom', fontsize=14, fontweight='bold')
    
    savings = elr_total - tou_total
    savings_pct = (savings / elr_total) * 100 if elr_total > 0 else 0
    ax1.set_ylabel('Total Cost (Yuan)', fontsize=13, fontweight='bold')
    ax1.set_title(f'Total Cost Comparison\nSavings: {savings:.1f} Yuan ({savings_pct:.1f}%)', 
                  fontsize=14, fontweight='bold')
    ax1.grid(True, alpha=0.4, axis='y', linestyle='--')
    ax1.set_ylim(0, max(values) * 1.15)
    
    # 右图: 功率-电价散点图
    ax2 = fig.add_subplot(1, 2, 2)
    if len(tou_power_list) > 0 and len(price_list) > 0:
        ax2.scatter(price_list, tou_power_list, c='red', s=100, alpha=0.6,
                    edgecolors='darkred', linewidths=1.5, label='RTP Strategy')
    
    ax2.set_xlabel('Price (Yuan/kWh)', fontsize=13, fontweight='bold')
    ax2.set_ylabel('System Power (kW)', fontsize=13, fontweight='bold')
    ax2.set_title('Price-Power Distribution (RTP Strategy)', fontsize=14, fontweight='bold')
    ax2.legend(loc='best', fontsize=11)
    ax2.grid(True, alpha=0.4, linestyle='--')
    
    # 设置坐标轴范围
    if len(price_list) > 0:
        ax2.set_xlim(min(price_list) * 0.9, max(price_list) * 1.1)
    if len(tou_power_list) > 0:
        ax2.set_ylim(min(tou_power_list) * 0.9, max(tou_power_list) * 1.1)
    
    fig.suptitle('Cost Optimization Summary', fontsize=16, fontweight='bold')
    plt.tight_layout(rect=[0, 0, 1, 0.95])
    
    print(f"【调试】汇总图表已创建")
    return fig


def _median_step_hours(time_hours, default=1.0):
    """Return the sampling interval in hours so kW can be converted to kWh."""
    values = np.asarray(time_hours, dtype=float)
    if values.size > 1:
        step = float(np.median(np.diff(values)))
        if np.isfinite(step) and step > 0:
            return step
    return float(default)


def plot_power_comparison(tou_power_list, elr_power_list, price_list, time_hours,
                          baseline_label='ELR Baseline'):
    """
    【重构】逐时段电费对比图表（Power × 对应电价 × Δt）
    把ELR基线和实时电价（RTP）滚动优化策略的“逐时段电费”画在同一张图上。
    同时右轴叠加实时电价，便于观察价格驱动效果。
    
    :param tou_power_list: RTP策略下的功率列表 (kW)
    :param elr_power_list: ELR策略下的功率列表 (kW)
    :param price_list: 电价列表 (元/kWh)
    :param time_hours: 时间小时列表
    """
    print(f"【调试】开始绘制功率对比图...")
    
    # 【修复】数据长度验证
    lengths = {
        'tou_power': len(tou_power_list),
        'elr_power': len(elr_power_list),
        'price': len(price_list),
        'time': len(time_hours)
    }
    print(f"【调试】数据长度检查: {lengths}")
    
    # 【修复】找出最小长度，确保所有数据长度一致
    min_length = min(lengths.values())
    if min_length != max(lengths.values()):
        print(f"【警告】数据长度不一致！将截取到最小长度 {min_length}")
        tou_power_list = tou_power_list[:min_length]
        elr_power_list = elr_power_list[:min_length]
        price_list = price_list[:min_length]
        time_hours = time_hours[:min_length]
    
    if min_length == 0:
        print(f"【错误】数据为空，无法绘图")
        return None
    
    # 转换为numpy数组
    tou_power_list = np.array(tou_power_list)
    elr_power_list = np.array(elr_power_list)
    price_list = np.array(price_list)
    time_hours = np.array(time_hours)
    
    # 创建新图形 - 使用单个大图展示对比
    fig = plt.figure(figsize=(16, 8))

    # 主图：逐时段电费对比曲线（双Y轴）
    ax1 = fig.add_subplot()

    # 【核心改动】将功率转换为“Power × 对应电价 × 时间步长”
    # - RTP策略：使用实时电价
    # - ELR策略：使用同一时刻RTP电价
    step_h = _median_step_hours(time_hours)
    rtp_cost_series = tou_power_list * price_list * step_h
    elr_cost_series = elr_power_list * price_list * step_h
    
    # 左Y轴：逐时段电费曲线
    line1 = ax1.plot(time_hours, rtp_cost_series, linewidth=3, color='red', 
                     marker='o', markersize=7, label='RTP Strategy Cost (Power×Price)', 
                     linestyle='-', alpha=0.8)
    line2 = ax1.plot(time_hours, elr_cost_series, linewidth=3, color='navy', 
                     marker='s', markersize=7, label=f'{baseline_label} Cost (Power×RTP)', 
                     linestyle='--', alpha=0.8)
    
    ax1.set_xlabel('Time (hours)', fontsize=14, fontweight='bold')
    ax1.set_ylabel('Step Cost (Yuan)', fontsize=14, fontweight='bold', color='black')
    ax1.tick_params(axis='y', labelcolor='black')
    ax1.grid(True, alpha=0.4, linestyle='--')
    
    # 右Y轴：电价曲线（作为参考）
    ax2 = ax1.twinx()
    line3 = ax2.plot(time_hours, price_list, linewidth=2.5, color='green', 
                     marker='D', markersize=6, label='Real-time Electricity Price (RTP)', 
                     linestyle=':', alpha=0.6)
    ax2.set_ylabel('Price (Yuan/kWh)', fontsize=14, fontweight='bold', color='green')
    ax2.tick_params(axis='y', labelcolor='green')
    
    # 合并图例
    lines = line1 + line2 + line3
    labels = [l.get_label() for l in lines]
    ax1.legend(lines, labels, loc='upper left', fontsize=12, framealpha=0.9)
    
    # 添加阴影区域标识电价时段
    valley_color = (0.6, 0.8, 1.0, 0.15)  # 淡蓝色
    normal_color = (1.0, 1.0, 0.6, 0.15)  # 淡黄色
    peak_color = (1.0, 0.6, 0.6, 0.15)    # 淡红色

    # 时间轴步长（小时）。time_hours 可能是 0.25,0.5,... 或 1,2,...
    if len(time_hours) > 1:
        step_h = float(np.median(np.diff(time_hours)))
        if not np.isfinite(step_h) or step_h <= 0:
            step_h = 1.0
    else:
        step_h = 1.0
    half = 0.5 * step_h
    
    for i, (hour, price) in enumerate(zip(time_hours, price_list)):
        if price <= 0.5:  # 谷时
            color = valley_color
            label = 'Valley' if i == 0 or price_list[i-1] > 0.5 else None
        elif price <= 0.9:  # 平时
            color = normal_color
            label = 'Normal' if i == 0 or price_list[i-1] <= 0.5 or price_list[i-1] > 0.9 else None
        else:  # 峰时
            color = peak_color
            label = 'Peak' if i == 0 or price_list[i-1] <= 0.9 else None
        
        # 每个时段用半个步长宽度着色，避免 15min 粒度下阴影覆盖过宽
        ax1.axvspan(time_hours[i] - half, time_hours[i] + half, color=color, zorder=0)
    
    # 计算并显示关键指标（逐时段电费差）
    cost_diff = elr_cost_series - rtp_cost_series
    avg_cost_diff = np.mean(np.abs(cost_diff))
    max_cost_diff = np.max(np.abs(cost_diff))
    
    title_text = (f'Step Cost Comparison: RTP Rolling vs ELR (Same RTP)\n'
                  f'Avg Cost Difference: {avg_cost_diff:.2f} Yuan  |  '
                  f'Max Cost Difference: {max_cost_diff:.2f} Yuan')
    
    ax1.set_title(title_text, fontsize=16, fontweight='bold', pad=20)
    
    # 设置坐标轴范围
    if len(time_hours) > STEPS_PER_DAY:
        _apply_day_ticks(ax1, time_hours, len(time_hours), time_step_minutes=TIME_STEP_MINUTES)
        ax1.set_xlabel('Time (Days)', fontsize=14, fontweight='bold')
    else:
        _apply_hour_ticks(ax1, time_hours)
    all_costs = np.concatenate([rtp_cost_series, elr_cost_series])
    cost_range = np.max(all_costs) - np.min(all_costs)
    if cost_range <= 1e-9:
        cost_range = max(np.max(all_costs), 1.0)
    ax1.set_ylim(np.min(all_costs) - cost_range*0.1, np.max(all_costs) + cost_range*0.1)
    
    ax2.set_ylim(0, max(price_list) * 1.2)
    
    plt.tight_layout()
    
    print(f"【调试】功率对比图表已创建")
    return fig


def plot_dynamic_vs_elr(dynamic_power_list, elr_power_list, price_list, time_hours,
                        dynamic_label='Dynamic Optimization (SGD)',
                        elr_label='ELR Baseline'):
    """Plot step-cost comparison between dynamic optimization and ELR on one figure."""
    print(f"【调试】开始绘制动态优化 vs ELR 对比图...")

    lengths = {
        'dynamic_power': len(dynamic_power_list),
        'elr_power': len(elr_power_list),
        'price': len(price_list),
        'time': len(time_hours)
    }
    min_length = min(lengths.values()) if lengths else 0
    if min_length == 0:
        print(f"【错误】动态优化/ELR 对比图数据为空: {lengths}")
        return None
    if min_length != max(lengths.values()):
        print(f"【警告】动态优化/ELR 数据长度不一致，截取到最小长度 {min_length}: {lengths}")

    dynamic_power = np.array(dynamic_power_list[:min_length], dtype=float)
    elr_power = np.array(elr_power_list[:min_length], dtype=float)
    price = np.array(price_list[:min_length], dtype=float)
    t = np.array(time_hours[:min_length], dtype=float)

    step_h = _median_step_hours(t)
    dynamic_cost = dynamic_power * price * step_h
    elr_cost = elr_power * price * step_h

    fig = plt.figure(figsize=(16, 8))
    ax1 = fig.add_subplot()

    l1 = ax1.plot(t, dynamic_cost, linewidth=3, color='crimson', marker='o', markersize=6,
                  linestyle='-', alpha=0.85, label=f'{dynamic_label} Cost (Power×RTP)')
    l2 = ax1.plot(t, elr_cost, linewidth=3, color='navy', marker='s', markersize=6,
                  linestyle='--', alpha=0.85, label=f'{elr_label} Cost (Power×RTP)')

    ax1.set_xlabel('Time (hours)', fontsize=14, fontweight='bold')
    ax1.set_ylabel('Step Cost (Yuan)', fontsize=14, fontweight='bold')
    ax1.grid(True, alpha=0.4, linestyle='--')

    ax2 = ax1.twinx()
    l3 = ax2.plot(t, price, linewidth=2.2, color='green', marker='D', markersize=5,
                  linestyle=':', alpha=0.65, label='Real-time Electricity Price (RTP)')
    ax2.set_ylabel('Price (Yuan/kWh)', fontsize=14, fontweight='bold', color='green')
    ax2.tick_params(axis='y', labelcolor='green')

    lines = l1 + l2 + l3
    labels = [ln.get_label() for ln in lines]
    ax1.legend(lines, labels, loc='upper left', fontsize=12, framealpha=0.9)

    # Background shading by RTP regimes (same style as existing plots)
    if len(t) > 1:
        step_h = float(np.median(np.diff(t)))
        if not np.isfinite(step_h) or step_h <= 0:
            step_h = 1.0
    else:
        step_h = 1.0
    half = 0.5 * step_h
    valley_color = (0.6, 0.8, 1.0, 0.12)
    normal_color = (1.0, 1.0, 0.6, 0.12)
    peak_color = (1.0, 0.6, 0.6, 0.12)
    for i, p in enumerate(price):
        if p <= 0.5:
            color = valley_color
        elif p <= 0.9:
            color = normal_color
        else:
            color = peak_color
        ax1.axvspan(t[i] - half, t[i] + half, color=color, zorder=0)

    diff = elr_cost - dynamic_cost
    avg_gain = float(np.mean(diff))
    total_gain = float(np.sum(diff))
    ax1.set_title(
        f'Dynamic Optimization vs ELR (Same RTP)\n'
        f'Avg Step-Cost Gain: {avg_gain:.2f} Yuan  |  Total Gain: {total_gain:.2f} Yuan',
        fontsize=16, fontweight='bold', pad=20
    )

    if len(t) > STEPS_PER_DAY:
        _apply_day_ticks(ax1, t, len(t), time_step_minutes=TIME_STEP_MINUTES)
        ax1.set_xlabel('Time (Days)', fontsize=14, fontweight='bold')
    else:
        _apply_hour_ticks(ax1, t)

    y_all = np.concatenate([dynamic_cost, elr_cost])
    y_span = np.max(y_all) - np.min(y_all)
    if y_span <= 1e-9:
        y_span = max(np.max(y_all), 1.0)
    ax1.set_ylim(np.min(y_all) - 0.1 * y_span, np.max(y_all) + 0.1 * y_span)
    ax2.set_ylim(0, max(price) * 1.2)

    plt.tight_layout()
    print(f"【调试】动态优化 vs ELR 对比图已创建")
    return fig


def plot_tes_soc(soc_history_kwh, capacity_kwh, tes_power_list=None,
                 time_step_minutes=TIME_STEP_MINUTES, title_suffix="", initial_soc_kwh=None):
    """Plot TES SOC and charge/discharge power on dual y-axes.

    - soc_history_kwh stores TES energy (kWh) at the end of each step.
    - SOC is defined as soc_kwh / capacity_kwh, typically in [0, 1].
    - Right axis plots TES power with sign convention: +discharge / -charge.
    """
    if soc_history_kwh is None or len(soc_history_kwh) == 0:
        print("【警告】TES SOC 历史为空，跳过 SOC 曲线绘制")
        return None

    capacity_kwh = float(capacity_kwh) if capacity_kwh is not None else 0.0
    if capacity_kwh <= 0:
        print(f"【警告】TES 容量无效(capacity={capacity_kwh})，跳过 SOC 曲线绘制")
        return None

    soc_kwh = np.array(soc_history_kwh, dtype=float)
    soc_kwh = np.clip(soc_kwh, 0.0, capacity_kwh)

    # 若提供 initial_soc_kwh，则把 SOC(0) 作为第 0 个点（时段开始）拼到序列前面。
    if initial_soc_kwh is not None:
        try:
            initial_soc_kwh = float(initial_soc_kwh)
        except Exception:
            initial_soc_kwh = None
    if initial_soc_kwh is not None:
        initial_soc_kwh = float(np.clip(initial_soc_kwh, 0.0, capacity_kwh))
        soc_kwh = np.concatenate([[initial_soc_kwh], soc_kwh])

    soc_ratio = soc_kwh / capacity_kwh

    n = len(soc_ratio)
    if n != STEPS_PER_DAY:
        print(f"【提示】SOC 时段数={n}（非{STEPS_PER_DAY}），将按实际长度绘制")

    dt_h = float(time_step_minutes) / 60.0
    # 若包含 initial SOC，则时间点为 [0, dt, 2dt, ..., (n-1)dt]
    # 否则 soc_history_kwh 为时段末端 SOC，时间点为 [dt, 2dt, ..., n*dt]
    if initial_soc_kwh is not None:
        time_hours = np.arange(n) * dt_h
    else:
        time_hours = (np.arange(n) + 1) * dt_h

    fig = plt.figure(figsize=(14, 6))
    ax = fig.add_subplot(1, 1, 1)

    ax.plot(time_hours, soc_ratio, linewidth=2.8, color='purple', marker='o', markersize=4, alpha=0.85)
    ax.fill_between(time_hours, soc_ratio, alpha=0.15, color='purple', label='TES SOC')
    ax.set_xlabel('Time (h)', fontsize=12, fontweight='bold')
    ax.set_ylabel('TES SOC (0-1)', fontsize=12, fontweight='bold', color='purple')
    ax.set_title(f'TES SOC and Charge/Discharge Power {title_suffix}'.strip(), fontsize=14, fontweight='bold')
    ax.grid(True, alpha=0.4, linestyle='--')
    if len(time_hours) > STEPS_PER_DAY:
        _apply_day_ticks(ax, time_hours, len(time_hours), time_step_minutes=time_step_minutes)
    else:
        _apply_hour_ticks(ax, time_hours)
    ax.set_ylim(0.0, 1.05)
    ax.tick_params(axis='y', labelcolor='purple')

    # 参考线：满充/空罐
    ax.axhline(0.0, color='gray', linestyle='--', linewidth=1.5, alpha=0.6)
    ax.axhline(1.0, color='gray', linestyle='--', linewidth=1.5, alpha=0.6)

    # 右侧显示功率（+放电/-充电）
    ax2 = ax.twinx()
    ax2.set_ylabel('TES Power (kW, +Discharge / -Charge)', fontsize=12, fontweight='bold', color='teal')
    ax2.tick_params(axis='y', labelcolor='teal')

    tes_power_plot = None
    if tes_power_list is not None and len(tes_power_list) > 0:
        tes_power_arr = np.array(tes_power_list, dtype=float)

        # 对齐长度：SOC 可能含 initial 点，功率按“时段”记录
        if initial_soc_kwh is not None and len(tes_power_arr) == max(n - 1, 0):
            tes_power_time = np.arange(1, n) * dt_h
        elif len(tes_power_arr) == n:
            tes_power_time = time_hours
        else:
            m = min(len(tes_power_arr), max(n - (1 if initial_soc_kwh is not None else 0), 0))
            tes_power_arr = tes_power_arr[:m]
            if initial_soc_kwh is not None:
                tes_power_time = np.arange(1, m + 1) * dt_h
            else:
                tes_power_time = np.arange(1, m + 1) * dt_h

        # 原定义：S_tes > 0 蓄冷，< 0 放冷
        # 用户要求：+放电(放冷) / -充电(蓄冷)
        tes_power_plot = -tes_power_arr

        ax2.plot(
            tes_power_time,
            tes_power_plot,
            linewidth=2.2,
            color='teal',
            marker='s',
            markersize=4,
            alpha=0.85,
            label='TES Power (+Discharge / -Charge)'
        )
        ax2.fill_between(tes_power_time, 0, tes_power_plot, color='teal', alpha=0.12)

        max_abs_power = max(float(np.max(np.abs(tes_power_plot))), 1.0)
        ax2.set_ylim(-1.2 * max_abs_power, 1.2 * max_abs_power)
        ax2.axhline(0.0, color='teal', linestyle='--', linewidth=1.2, alpha=0.6)

    # 标注容量
    ax.text(0.99, 0.02, f'Capacity = {capacity_kwh:.0f} kWh',
            transform=ax.transAxes, ha='right', va='bottom', fontsize=11, color='black', alpha=0.8)

    # 合并图例
    lines_l, labels_l = ax.get_legend_handles_labels()
    lines_r, labels_r = ax2.get_legend_handles_labels()
    if lines_l or lines_r:
        ax.legend(lines_l + lines_r, labels_l + labels_r, loc='upper left', fontsize=10)

    plt.tight_layout()
    print(f"【调试】SOC+功率双轴图已创建，SOC点数: {n}")
    return fig


class Case(object):
    """
    【修改】冷水系统优化案例类
    主要功能：
    1. 优化时使用功率作为目标（乘以电价），确保约束满足
    2. 记录每个时段的功率和电费，用于后续分析
    3. 添加可视化方法
    4. 【新增】支持滚动优化（Rolling Horizon / MPC）模式
    5. 【新增】爬坡约束（Ramping Constraint）：限制功率变化速率
    6. 【新增】蓄冷单元（Thermal Energy Storage）：低电价存冷，高电价放冷
    """
    
    # ========== 【新增】默认参数 ==========
    DEFAULT_HORIZON = 24          # 【时间说明】24步×15分钟=6小时窗口。
    DEFAULT_TES_CAPACITY = E_TES_MAX   # 默认蓄冷容量 (kWh)
    DEFAULT_RAMP_LIMIT = 200      # 默认爬坡限制 (kW/时段)
    
    def __init__(self, ch_capacity=torch.tensor([1758, 1758, 717], dtype=torch.float64), pu_flow=torch.tensor([330, 330, 136], dtype=torch.float64),
                 unctrl_var=torch.tensor([31, 29, 12, 165], dtype=torch.float64), 
                 use_tou_price=True, max_points=None, 
                 use_rolling=False, horizon=4,
                 use_ramp=True, ramp_limit=200,
                 use_tes=True, tes_config=None,
                 use_load_prediction: bool = False,
                 load_pred_path: str | None = None,
                 load_pred_model: str = "LSTM",
                 load_pred_num_steps: int = 24,
                 load_pred_datetime_col: str | None = None,
                 load_pred_load_col: str | None = None,
                 load_rtp_price_path: str | None = None,
                 debug_load_prediction: bool = False):
        """
        【修改】初始化Case类
        :param ch_capacity: 冷机额定制冷量
        :param pu_flow: 水泵额定流量
        :param unctrl_var: 不可控变量 [Tco, Tci, Tchi, H]
        :param use_tou_price: 是否使用RTP电价，False则使用常量电价兼容模式
        :param max_points: 最大数据点数（用于快速测试）
        :param use_rolling: 【新增】是否启用滚动优化模式
        :param horizon: 【新增】滚动窗口长度（默认4步）
        :param use_ramp: 【新增】是否启用爬坡约束
        :param ramp_limit: 【新增】最大爬坡速率 (kW/时段)
        :param use_tes: 【新增】是否启用蓄冷单元
        :param tes_config: 【新增】蓄冷系统配置字典
                :param use_load_prediction: 【新增】是否启用制冷负荷预测，用于提供滚动优化的 future_constraints
                    :param load_pred_path: 【新增】负荷预测输入数据路径（支持 .csv / .xlsx / .xls）。
                                推荐使用你提供的简化格式：至少包含“时间列 + 负荷列”，例如：
                                    '日期 时间', 'original load', 'expanded load'
                                如果文件恰好包含完整8列特征：
                                    ['Week of month','Day of week','Hour','is_weekend','Ta','RH','Tchi','Total']
                                也可以直接使用。
                :param load_pred_model: 【新增】负荷预测模型类型：LSTM/GRU/XGB/ADA
                :param load_pred_num_steps: 【新增】RNN预测 warm-up 窗口长度（默认24）
                    :param load_pred_datetime_col: 【新增】简化格式下的时间列名（不填则自动猜测，如 '日期 时间'）
                    :param load_pred_load_col: 【新增】简化格式下的负荷列名（不填则优先用 'expanded load'，否则 'original load'）
        """
        # 【修改】支持max_points参数限制数据量
        self.constraints, self.ch_net, self.pu_net, self.price_list = init_case(
            max_points=max_points,
            use_rtp=bool(use_tou_price),
            rtp_price_csv_path=load_rtp_price_path,
            price_mode=('rtp' if bool(use_tou_price) else 'fixed'),
        )
        try:
            _pl = np.asarray(self.price_list, dtype=float)
            _pl_min = float(np.nanmin(_pl)) if _pl.size else float('nan')
            _pl_max = float(np.nanmax(_pl)) if _pl.size else float('nan')
            print(f"[Init] price_list: n={len(self.price_list)}, min={_pl_min:.3f}, max={_pl_max:.3f}")
        except Exception:
            print(f"[Init] price_list: n={len(self.price_list)}")
        self.ch_capacity = ch_capacity
        self.pu_flow = pu_flow
        self.unctrl_var = unctrl_var
        self.use_tou_price = use_tou_price
        self.max_points = max_points if max_points is not None else len(self.price_list)

        # ========== 【新增】滚动优化参数（需在 load_prediction 之前可用） ==========
        self.use_rolling = use_rolling
        self.horizon = horizon
        # ================================================================

        # ========== 【新增】制冷负荷预测（用于滚动优化 future_constraints） ==========
        self.use_load_prediction = bool(use_load_prediction)
        self.load_pred_path = load_pred_path
        self.load_pred_model = str(load_pred_model).upper()
        self.load_pred_num_steps = int(load_pred_num_steps)
        self.load_pred_datetime_col = load_pred_datetime_col
        self.load_pred_load_col = load_pred_load_col
        self.debug_load_prediction = bool(debug_load_prediction)
        self.load_predictor = None
        self.load_pred_inputs = None

        if self.use_load_prediction:
            if CoolingLoadPredictor is None:
                raise ImportError(
                    "CoolingLoadPredictor is not available. Ensure cooling_load_pred is importable."
                )
            if not self.load_pred_path:
                raise ValueError("use_load_prediction=True requires load_pred_path")

            csv_path = _resolve_case_study_path(self.load_pred_path)
            if not csv_path.exists():
                raise FileNotFoundError(f"load_pred_path not found: {csv_path}")

            suffix = csv_path.suffix.lower()
            if suffix in ('.xlsx', '.xls'):
                try:
                    df = pd.read_excel(csv_path)
                except Exception as e:
                    raise RuntimeError(
                        f"Failed to read Excel file {csv_path}. "
                        f"If this is .xlsx, you may need to install 'openpyxl'. Original error: {e}"
                    ) from e
            else:
                df = pd.read_csv(csv_path)
            # Normalize columns: strip whitespace; drop unnamed trailing columns produced by extra commas.
            df = df.copy()
            df.columns = [str(c).strip() for c in df.columns]
            drop_cols = [c for c in df.columns if c.startswith('Unnamed:')]
            if drop_cols:
                df = df.drop(columns=drop_cols)

            required = ['Week of month', 'Day of week', 'Hour', 'is_weekend', 'Ta', 'RH', 'Tchi', 'Total']

            if all(c in df.columns for c in required):
                # Full-feature dataset.
                feature_df = df[required].copy()
            else:
                # Simple dataset: build features from datetime + load.
                # Notes:
                # - Only requires time + load (matches your CSV format).
                # - Ta/RH/Tchi are not read here; they are filled with defaults.
                # 1) find datetime column
                datetime_col = self.load_pred_datetime_col
                if not datetime_col:
                    for cand in ['日期 时间', '日期时间', 'datetime', 'time', 'Time', 'DATE', 'Date', '日期']:
                        if cand in df.columns:
                            datetime_col = cand
                            break
                if not datetime_col or datetime_col not in df.columns:
                    raise ValueError(
                        "load_pred_path does not contain required feature columns, and no datetime column was found. "
                        "Please pass load_pred_datetime_col."
                    )

                # 2) find load column
                load_col = self.load_pred_load_col
                if not load_col:
                    for cand in ['expanded load', 'original load', 'Total', 'load', 'Load']:
                        if cand in df.columns:
                            load_col = cand
                            break
                if not load_col or load_col not in df.columns:
                    raise ValueError(
                        "load_pred_path does not contain required feature columns, and no load column was found. "
                        "Please pass load_pred_load_col (e.g., 'expanded load')."
                    )

                ts_all = pd.to_datetime(df[datetime_col], errors='coerce')
                y_all = pd.to_numeric(df[load_col], errors='coerce')
                mask = (~ts_all.isna()) & (~y_all.isna())

                simple_df = pd.DataFrame({'ts': ts_all[mask].values, 'Total': y_all[mask].values})
                simple_df = simple_df.sort_values('ts').reset_index(drop=True)

                # 关键对齐：荣军医院原始数据常见为5分钟粒度；优化与电价使用15分钟粒度。
                # 这里统一按时间戳重采样到15分钟，避免后续 max_points=96 时仅截断前96条（只覆盖8小时）。
                force_15min = str(os.environ.get('CASE_STUDY_FORCE_15MIN_LOAD', '1')).lower() in ('1', 'true', 'yes')
                if force_15min and len(simple_df) > 0:
                    try:
                        ts_sorted = pd.to_datetime(simple_df['ts'])
                        if len(ts_sorted) > 1:
                            dmins = np.diff(ts_sorted.values).astype('timedelta64[s]').astype(np.float64) / 60.0
                            src_dt = float(np.nanmedian(dmins)) if np.isfinite(np.nanmedian(dmins)) else float('nan')
                        else:
                            src_dt = float('nan')

                        simple_df = simple_df.set_index('ts').sort_index()
                        simple_df = simple_df[~simple_df.index.duplicated(keep='first')]
                        simple_df = simple_df.resample('15min').mean()
                        simple_df['Total'] = pd.to_numeric(simple_df['Total'], errors='coerce').interpolate(
                            method='time', limit_direction='both'
                        ).ffill().bfill()
                        simple_df = simple_df.reset_index()

                        if np.isfinite(src_dt):
                            print(f"[Info] Load time-step aligned: source≈{src_dt:.1f} min -> target=15 min")
                        else:
                            print("[Info] Load time-step aligned to target=15 min")
                    except Exception as e:
                        print(f"[Warn] 15-minute resample failed, fallback to original cadence: {e}")

                # 默认使用全时段数据（例如 7 天 672 点）。
                # 如需兼容旧实验“只跑第一天”，可设置环境变量 CASE_STUDY_FIRST_DAY_ONLY=1。
                first_day_only = str(os.environ.get('CASE_STUDY_FIRST_DAY_ONLY', '0')).lower() in ('1', 'true', 'yes')
                if first_day_only:
                    try:
                        first_date = pd.to_datetime(simple_df['ts']).dt.date.min()
                        simple_df = simple_df[pd.to_datetime(simple_df['ts']).dt.date == first_date].reset_index(drop=True)
                        print(f"[Info] CASE_STUDY_FIRST_DAY_ONLY=1 -> 仅使用首日数据: {first_date}")
                    except Exception:
                        # If parsing fails unexpectedly, keep the original sorted rows.
                        pass

                ts = pd.to_datetime(simple_df['ts'])
                y_total = pd.to_numeric(simple_df['Total'], errors='coerce')

                # week-of-month: 1..5 (approx)
                wom = ((ts.dt.day - 1) // 7 + 1).astype(int)
                dow = ts.dt.dayofweek.astype(int)  # 0=Mon..6=Sun
                hour = ts.dt.hour.astype(int)
                is_weekend = (dow >= 5).astype(int)

                # Fill Ta/RH/Tchi with simple defaults (do not read extra columns here).
                default_ta = 30.0
                default_rh = 50.0
                default_tchi = float(self.unctrl_var[2]) if hasattr(self, 'unctrl_var') else 12.0
                ta = pd.Series([default_ta] * len(ts))
                rh = pd.Series([default_rh] * len(ts))
                tchi = pd.Series([default_tchi] * len(ts))

                feature_df = pd.DataFrame({
                    'Week of month': wom.values,
                    'Day of week': dow.values,
                    'Hour': hour.values,
                    'is_weekend': is_weekend.values,
                    'Ta': ta.values,
                    'RH': rh.values,
                    'Tchi': tchi.values,
                    'Total': y_total.values,
                })

                print(
                    "[Info] Load prediction inputs built from datetime+load only; "
                    "Ta/RH/Tchi filled with defaults (Ta=30, RH=50, Tchi=unctrl_var[2])."
                )

            # Use the dataset's observed load as current constraints.
            self.load_pred_inputs = feature_df[required].values
            self.constraints = feature_df['Total'].values.flatten().tolist()
            hours = feature_df['Hour'].values.astype(int).tolist()
            # Keep price_list aligned with the load series when prediction inputs are used..
            # self.price_list = [get_tou_price(h) for h in hours]

            # Apply max_points consistently.
            if self.max_points is not None:
                cur_n = len(self.constraints)
                target_n = int(self.max_points)

                if cur_n > target_n:
                    self.constraints = self.constraints[: target_n]
                    self.price_list = self.price_list[: target_n]
                    self.load_pred_inputs = self.load_pred_inputs[: target_n, :]
                elif 0 < cur_n < target_n:
                    print(
                        f"[Warning] 负荷输入仅 {cur_n} 条，少于目标 {target_n} 条；"
                        f"将采用线性插值扩展到 {target_n} 条以对齐优化时域。"
                    )

                    src_x = np.linspace(0.0, float(cur_n - 1), cur_n)
                    dst_x = np.linspace(0.0, float(cur_n - 1), target_n)

                    # 1) 扩展约束负荷
                    y = np.asarray(self.constraints, dtype=float)
                    y_new = np.interp(dst_x, src_x, y)
                    self.constraints = y_new.tolist()

                    # 2) 扩展预测输入特征（8列）
                    X = np.asarray(self.load_pred_inputs, dtype=float)
                    X_new = np.zeros((target_n, X.shape[1]), dtype=float)
                    for j in range(X.shape[1]):
                        X_new[:, j] = np.interp(dst_x, src_x, X[:, j])

                    # 离散特征列做取整与裁剪：
                    # [Week of month, Day of week, Hour, is_weekend, Ta, RH, Tchi, Total]
                    X_new[:, 0] = np.clip(np.round(X_new[:, 0]), 1, 5)   # Week of month
                    X_new[:, 1] = np.clip(np.round(X_new[:, 1]), 0, 6)   # Day of week
                    X_new[:, 2] = np.clip(np.round(X_new[:, 2]), 0, 23)  # Hour
                    X_new[:, 3] = np.clip(np.round(X_new[:, 3]), 0, 1)   # is_weekend
                    X_new[:, 7] = y_new                                   # Total

                    self.load_pred_inputs = X_new

                    # 3) 对齐价格长度（理论上 init_case 已对齐，这里做兜底）
                    if len(self.price_list) > target_n:
                        self.price_list = self.price_list[: target_n]
                    elif len(self.price_list) < target_n and len(self.price_list) > 0:
                        extra = target_n - len(self.price_list)
                        self.price_list = self.price_list + [self.price_list[-1]] * extra
                elif cur_n == 0:
                    raise ValueError("负荷输入为空，无法构造优化约束。")

            # Instantiate predictor only when rolling horizon needs forecasts.
            # For non-rolling runs (e.g., ELR baseline), we only need the historical load series.
            if self.use_rolling:
                self.load_predictor = CoolingLoadPredictor(
                    kind=self.load_pred_model,
                    num_steps_warmup=self.load_pred_num_steps,
                )
        # =====================================================
        
        # ========== 【新增】滚动优化参数 ==========
        # 已在前面初始化（用于 load_prediction 的条件逻辑）。
        # ==========================================
        
        # ========== 【新增】爬坡约束参数 ==========
        self.use_ramp = use_ramp
        self.ramp_limit = ramp_limit
        self.prev_power = None  # 上一时段功率，用于爬坡约束
        # ==========================================
        
        # ========== 【新增】蓄冷单元参数 ==========
        self.use_tes = use_tes
        _tes_defaults = {
            'capacity': E_TES_MAX,    # 【标准】有效容量3650 kWh
            'charge_max': S_CH_MAX,   # 【标准】夜间充冰上限500 kW
            'discharge_max': S_DIS_MAX, # 【标准】白天融冰上限700 kW
            'charge_eff': ETA_CH,     # 【标准】蓄冷效率0.95
            'discharge_eff': ETA_DIS, # 【标准】放冷效率0.92
            # ======== 【新增】SOC 运行窗口（类似电池 SoC window） ========
            # 例如把上限设为 0.9（soc_max_ratio=0.9）可避免“满充”策略偏置；
            # 若希望在 0.8-0.9 区间运行，可设 soc_min_ratio=0.8, soc_max_ratio=0.9。
            'soc_min_ratio': SOC_MIN,  # 【底冰】留5%防冻
            'soc_max_ratio': SOC_MAX,
            # ======== 【新增可调项】SOC 终端惩罚与高价放冷奖励 ========
            'terminal_soc_target': E_TES_MAX * SOC_MIN, # 【底冰】终端保留5%容量
            'beta_terminal_soc': 2000.0,     # 终端 SOC 惩罚权重
            'high_price_threshold': 0.9,     # 高价阈值 (元/kWh)
            'beta_discharge_reward': 200.0,  # 高价时放冷奖励权重
        }
        # 支持只覆盖部分字段（例如只改 capacity / soc_max_ratio）
        self.tes_config = normalize_tes_config({**_tes_defaults, **dict(tes_config or {})}, enabled=use_tes)
        # 【关键修复】SysConfig 里是通过 tes_config['enabled'] 判断是否启用 TES。
        # Case.use_tes 只是外层开关，如果不把 enabled 传下去，优化器阶段会把 TES 当成未启用。
        self.tes_config['enabled'] = bool(self.use_tes)
        # 运行窗口（kWh）
        _cap = float(self.tes_config.get('capacity', E_TES_MAX))
        _soc_min_ratio = float(self.tes_config.get('soc_min_ratio', SOC_MIN))
        _soc_max_ratio = float(self.tes_config.get('soc_max_ratio', 1.0))
        # 【安全窗】normalize_tes_config已经断言5%~100%，禁止静默放宽为0~100%。
        self.tes_soc_min_kwh = _soc_min_ratio * _cap
        self.tes_soc_max_kwh = _soc_max_ratio * _cap

        self.tes_soc = float(np.clip(self.tes_config['initial_soc_ratio'] * _cap,
            self.tes_soc_min_kwh, self.tes_soc_max_kwh))  # 【初始化】默认30%容量(kWh)
        self.initial_tes_soc = float(self.tes_soc)
        # 时间步长（小时），用于 SOC 更新：kW * dt(h) -> kWh
        self.time_step_minutes = TIME_STEP_MINUTES
        self.time_step_hours = DT_HOURS  # 【单位统一】900秒=0.25小时

        # 蓄冷量历史记录（按“时段结束”记录，方便与功率在时段末端对齐）
        self.tes_soc_history = []
        # ==========================================

        self.BestChSeqList = []
        self.BestPuSeqList = []
        self.BestSoluList = []
        self.BestValList = []      # 【修改】存储目标函数值（功率×电价+惩罚项）
        self.BestPowerList = []    # 【修改】存储每个时段的功率（kW）
        self.BestCostList = []     # 【修改】存储每个时段的电费（元 = kW × 元/kWh × h）
        self.BestCoolingList = []  # 【新增】存储每个时段的制冷量（kW）
        self.BestSTesList = []     # 【新增】存储每个时段的 S_tes（kW，>0蓄冷，<0放冷）
        
        self.N = len(self.constraints)  # 时段数
        print(f"【调试】初始化 Case，数据点数: {self.N}")
        
        # 【新增】打印初始化信息
        mode_str = 'Rolling Horizon' if use_rolling else 'Single Step'
        price_str = 'RTP Price' if use_tou_price else 'Constant Price (compat)'
        ramp_str = f', Ramp Limit={ramp_limit}kW' if use_ramp else ''
        tes_str = f', TES Capacity={self.tes_config["capacity"]}kWh' if use_tes else ''
        pred_str = f', LoadPred={self.load_pred_model}' if self.use_load_prediction else ''
        print(f"[Init] {self.N} time steps, {price_str}, {mode_str}" + 
              (f", Horizon={horizon}" if use_rolling else "") + ramp_str + tes_str)
        if self.use_load_prediction:
            print(f"[Init] Load prediction enabled (data={self.load_pred_path}){pred_str}")

    def _get_price(self, k):
        """【修改】获取第k个时段的电价"""
        if self.use_tou_price:
            return self.price_list[k % len(self.price_list)]
        else:
            return FIXED_PRICE
    
    # ========== 【新增】获取未来电价和负荷 ==========
    def _get_future_prices(self, k, horizon):
        """
        【新增】获取从第k+1步开始的未来horizon-1步电价
        
        用于滚动优化时，让优化器"看到"未来的电价信息。
        
        :param k: 当前时刻
        :param horizon: 滚动窗口长度
        :return: 未来电价列表 [price_k+1, price_k+2, ..., price_k+horizon-1]
        """
        future_prices = []
        for i in range(1, horizon):
            future_k = k + i
            future_prices.append(self._get_price(future_k))
        return future_prices
    
    def _get_future_constraints(self, k, horizon):
        """
        【新增】获取从第k+1步开始的未来horizon-1步负荷
        
        用于滚动优化时，让优化器"看到"未来的负荷信息。
        
        :param k: 当前时刻
        :param horizon: 滚动窗口长度
        :return: 未来负荷列表 [load_k+1, load_k+2, ..., load_k+horizon-1]
        """
        # Default: perfect information from the dataset (offline benchmarking).
        true_future = []
        for i in range(1, horizon):
            future_k = k + i
            if future_k < self.N:
                true_future.append(float(self.constraints[future_k]))
            else:
                true_future.append(float(self.constraints[-1]))

        # If a load prediction model is configured, use it to provide MPC with a forecast.
        # Practical note: at the very beginning (k is small), RNN predictors typically behave poorly due to
        # insufficient history. We use a simple fallback for the first few steps to avoid destabilizing MPC.
        if self.use_load_prediction and self.load_predictor is not None and self.load_pred_inputs is not None:
            min_history = 4
            if k < min_history:
                pred_future = [float(self.constraints[k])] * (horizon - 1)
                if self.debug_load_prediction:
                    print(
                        f"  [Pred] k={k} insufficient history (<{min_history}); "
                        f"using naive forecast (repeat current load)."
                    )
                return pred_future

            try:
                pred_future = self.load_predictor.forecast_future_constraints(self.load_pred_inputs, k, horizon)
                pred_future = [float(v) for v in pred_future]

                # Sanitize: enforce length, finite numbers, and reasonable bounds.
                if len(pred_future) != horizon - 1:
                    if len(pred_future) > horizon - 1:
                        pred_future = pred_future[: (horizon - 1)]
                    else:
                        pred_future = pred_future + [pred_future[-1] if pred_future else float(self.constraints[k])] * ((horizon - 1) - len(pred_future))

                max_load = float(torch.sum(self.ch_capacity)) if hasattr(self, 'ch_capacity') else float('inf')
                cleaned = []
                for v in pred_future:
                    if not np.isfinite(v):
                        v = float(self.constraints[k])
                    if v < 0:
                        v = 0.0
                    if np.isfinite(max_load):
                        v = float(np.clip(v, 0.0, max_load))
                    cleaned.append(float(v))
                pred_future = cleaned

                if self.debug_load_prediction:
                    print(
                        f"  [Pred] k={k} load_now={float(self.constraints[k]):.1f} "
                        f"pred_future={pred_future} true_future={true_future}"
                    )
                return pred_future
            except Exception as e:
                print(f"  [Warn] Load prediction failed at step {k}: {e} -> fallback to perfect future load")

        if self.use_load_prediction and self.debug_load_prediction:
            print(
                f"  [Pred] k={k} predictor not active; using true_future={true_future}. "
                f"(use_load_prediction={self.use_load_prediction}, predictor={self.load_predictor is not None}, "
                f"inputs={self.load_pred_inputs is not None})"
            )

        return true_future
    # =====================================================

    def _run_solver(self, solver_name, search_func):
        """
        【修改】通用求解器运行方法，支持滚动优化、爬坡约束、蓄冷单元
        :param solver_name: 求解器名称
        :param search_func: 搜索函数名称
        """
        print(f"\n{'='*50}")
        mode_str = '[Rolling]' if self.use_rolling else ''
        ramp_str = '[Ramp]' if self.use_ramp else ''
        tes_str = '[TES]' if self.use_tes else ''
        print(f"{mode_str}{ramp_str}{tes_str} Running {solver_name} solver...")
        if self.use_rolling:
            print(f"Rolling horizon: {self.horizon} steps")
        if self.use_tes:
            print(f"TES Capacity: {self.tes_config['capacity']} kWh, Initial SOC: {self.tes_soc:.1f} kWh")
        print(f"{'='*50}")

        # Console logging control (reduce spam for long horizons)
        # - CASE_STUDY_PRINT_EVERY=N : print every N steps (plus first/last)
        # - CASE_STUDY_QUIET=1       : suppress per-step info (errors still print)
        quiet = str(os.environ.get('CASE_STUDY_QUIET', '0')).lower() in ('1', 'true', 'yes')
        env_every = os.environ.get('CASE_STUDY_PRINT_EVERY', '').strip()
        if quiet:
            print_every = 0
        elif env_every:
            try:
                print_every = max(1, int(env_every))
            except Exception:
                print_every = 1
        else:
            # Sensible defaults:
            # - <= 1 day: print every step
            # - 1-2 days: print every 24 steps (~6 hours)
            # - > 2 days: print every 96 steps (~1 day)
            if self.N <= STEPS_PER_DAY:
                print_every = 1
            elif self.N <= 2 * STEPS_PER_DAY:
                print_every = 24
            else:
                print_every = STEPS_PER_DAY

        def _should_log_step(step_idx: int) -> bool:
            if print_every <= 0:
                return False
            if step_idx == 0 or step_idx == self.N - 1:
                return True
            return ((step_idx + 1) % print_every) == 0

        # Optimizer-internal verbosity (ICNN_Optim may print a lot per step).
        # Default: suppress; set CASE_STUDY_OPT_VERBOSE=1 to show.
        opt_verbose = str(os.environ.get('CASE_STUDY_OPT_VERBOSE', '0')).lower() in ('1', 'true', 'yes')
        
        for k, constraint in enumerate(self.constraints):
            price = self._get_price(k)
            do_log = _should_log_step(k)
            if do_log:
                print(f"\n---------Step {k+1}/{self.N}---------")
                print(f"Load: {constraint:.1f} kW, Price: {price} Yuan/kWh")
            
            # 【新增】获取未来电价和负荷（用于滚动优化）
            future_prices = self._get_future_prices(k, self.horizon) if self.use_rolling else None
            future_constraints = self._get_future_constraints(k, self.horizon) if self.use_rolling else None
            
            if self.use_rolling and do_log:
                print(f"  Future prices: {[f'{p:.2f}' for p in future_prices]}")
            
            # 【新增】蓄冷状态信息
            if self.use_tes and do_log:
                tes_mode = "CHARGE" if price <= 0.5 else ("DISCHARGE" if price > 0.9 else "BALANCE")
                print(f"  TES SOC: {self.tes_soc:.1f} kWh, Mode: {tes_mode}")
            
            # 【修改】创建优化器，传入所有参数
            tes_cfg = None
            if self.use_tes:
                tes_cfg = self.tes_config.copy()
                tes_cfg['enabled'] = True
            optim = ICNN_Optim(
                num_chiller=self.ch_capacity.shape[0],
                num_pump=self.pu_flow.shape[0],
                unctrl_var=self.unctrl_var,
                constraint=constraint,
                optim=solver_name,
                price=price,
                future_prices=future_prices,       # 滚动优化
                future_constraints=future_constraints,
                horizon=self.horizon,
                use_rolling=self.use_rolling,
                prev_power=self.prev_power if self.use_ramp else None,  # 【新增】爬坡约束
                tes_soc=self.tes_soc if self.use_tes else 0.0,          # 【新增】蓄冷状态
                tes_config=tes_cfg,   # 【新增】蓄冷配置（必须包含 enabled=True 才会在优化器阶段生效）
                tes_dt_hours=self.time_step_hours
            )
            
            # 调用对应的搜索方法
            search_method = getattr(optim, search_func)
            try:
                if opt_verbose:
                    BestChSeq, BestPuSeq, BestSolu, BestVal = search_method(
                        self.ch_capacity, self.ch_net, self.pu_flow, self.pu_net
                    )
                else:
                    # Redirect stdout/stderr to avoid console spam.
                    _buf = io.StringIO()
                    with redirect_stdout(_buf), redirect_stderr(_buf):
                        BestChSeq, BestPuSeq, BestSolu, BestVal = search_method(
                            self.ch_capacity, self.ch_net, self.pu_flow, self.pu_net
                        )
            except Exception as e:
                import traceback
                print(f"  -> [Error] Optimizer failed at step {k+1}: {e}")
                traceback.print_exc()
                # 终止本策略运行，避免后续使用无效解
                break
            
            # 保存结果
            self.BestChSeqList.append(BestChSeq)
            self.BestPuSeqList.append(BestPuSeq)
            self.BestSoluList.append(BestSolu)
            self.BestValList.append(BestVal)
            
            # 【修复】计算真实功率和电费
            # 使用 obj_power 方法获取实际功率（不含惩罚项）
            try:
                # 创建Config对象计算真实功率
                from numerical_experiment.chilled_water_optimization.utils import subproblem
                SUBI = subproblem(SEQ1=BestChSeq, SEQ2=BestPuSeq, 
                                 DC=self.ch_capacity, NET=self.ch_net, 
                                 DF=self.pu_flow, COM=self.pu_net)
                from numerical_experiment.chilled_water_optimization.All_ICNN_optim.IcnnBasedOptimizer import Config
                
                # 【重构】创建Config时传入蓄冷配置
                tes_cfg = self.tes_config.copy() if self.use_tes else {}
                tes_cfg['enabled'] = self.use_tes
                
                config = Config(
                    subs=SUBI, 
                    unctrl_var=self.unctrl_var, 
                    constraint=constraint, 
                    price=price,
                    tes_soc=self.tes_soc if self.use_tes else 0.0,
                    tes_config=tes_cfg,
                    tes_dt_hours=self.time_step_hours
                )
                
                # BestSolu 是优化后的解向量
                solu_tensor = torch.tensor(BestSolu, dtype=torch.float64).reshape(-1, 1)
                
                # 【重构】obj_power 现在返回6个值
                result = config.obj_power(solu_tensor)
                total_power, chiller_power, pump_power, total_cost, S_tes, chiller_cooling = result
                
                # 保存功率和电费
                actual_power = float(total_power)
                actual_cost = float(total_cost)
                actual_cooling = float(chiller_cooling)
                S_tes_value = float(S_tes) if isinstance(S_tes, torch.Tensor) else S_tes

                # 【新增】每个时段固定输出 S_tes，便于确认是否在蓄冷/放冷
                if self.use_tes and do_log:
                    print(f"  -> S_tes: {S_tes_value:.2f} kW ( +charge / -discharge )")

                if do_log:
                    print(f"  -> Power: {actual_power:.2f} kW (Chiller: {float(chiller_power):.2f}, Pump: {float(pump_power):.2f})")
                    print(f"  -> Cost: {actual_cost:.2f} Yuan, Cooling: {actual_cooling:.1f} kW")
                
                # ========== 【重构】蓄冷状态更新（基于 S_tes 决策变量） ==========
                if self.use_tes:
                    load_demand = constraint
                    dt_h = self.time_step_hours  # 【量纲】15分钟=0.25 h。
                    
                    # 【状态方程统一】正值充冷、负值放冷；底冰、功率和效率与优化器共用投影。
                    operation = apply_tes_step(
                        self.tes_soc, S_tes_value, self.tes_config, dt_h,
                        load_kw=max(0.0, float(constraint))
                    )
                    self.tes_soc = operation['new_soc']
                    if do_log:
                        print(f"  -> TES +{operation['Q_charge']:.1f}/-{operation['Q_discharge']:.1f} kW, "
                              f"SOC={self.tes_soc:.1f} kWh ({operation['SOC']:.1%})")
                    self.tes_soc_history.append(self.tes_soc)
                # ==========================================
                
                # 【新增】更新爬坡约束的前一时段功率
                if self.use_ramp:
                    if self.prev_power is not None:
                        ramp_delta = abs(actual_power - self.prev_power)
                        if ramp_delta > self.ramp_limit:
                            print(f"  -> [Warning] Ramp violation: {ramp_delta:.1f} kW > {self.ramp_limit} kW")
                    self.prev_power = actual_power
                
                # 保存制冷量
                chiller_cooling_save = actual_cooling
                
            except Exception as e:
                import traceback
                print(f"  -> [Error] Power calculation failed: {e}")
                traceback.print_exc()
                # 降级方案：使用目标函数值除以电价的粗略估计
                actual_power = BestVal / price if price > 0 else BestVal
                actual_cost = actual_power * price * self.time_step_hours  # 【量纲】kW×元/kWh×h
                chiller_cooling_save = constraint  # 假设等于负荷
                print(f"  -> Estimated - Power: {actual_power:.2f} kW, Cost: {actual_cost:.2f} Yuan")

                # 降级方案下无法可靠计算 S_tes
                S_tes_value = 0.0
                
                if self.use_ramp:
                    self.prev_power = actual_power
            
            self.BestPowerList.append(actual_power)
            self.BestCostList.append(actual_cost)
            self.BestCoolingList.append(chiller_cooling_save)
            if self.use_tes:
                self.BestSTesList.append(S_tes_value)
            else:
                self.BestSTesList.append(0.0)
            # BestCoolingList already appended above.

    def SGD_solver(self):
        """使用SGD求解器"""
        self._run_solver('SGD', 'search_SGD')

    def BFGS_solver(self):
        """使用BFGS求解器"""
        self._run_solver('BFGS', 'search_BFGS')

    def DFS_PSO_solver(self):
        """使用DFS+PSO求解器"""
        self._run_solver('PSO', 'search_DFS_PSO')

    def PSO_solver(self):
        """使用PSO求解器"""
        self._run_solver('PSO', 'search_PSO')

    def ELR_solver(self):
        """使用ELR求解器"""
        self._run_solver('ELR', 'search_ELR')

    def get_total_cost(self):
        """
        【修复】计算总电费 - 只计算纯电费，不包含惩罚项！
        电费 = Σ(电价 × 功率 × Δt)，不包含任何优化惩罚项
        """
        return sum(self.BestCostList)  # 【修复】使用BestCostList而非BestValList
    
    def get_total_power(self):
        """【修改】计算总功率"""
        return sum(self.BestPowerList)

    def get_results_summary(self):
        """
        【修复】获取结果摘要 - 修复数据点丢失问题
        total_cost: 纯电费 = Σ(电价 × 功率 × Δt)，Δt 为本时段小时数
        total_obj_value: 目标函数值（含惩罚项，仅供调试）
        
        【修复说明】确保所有返回的列表长度一致，使用实际运行的时段数
        """
        # 【修复】获取实际运行的时段数
        actual_steps = len(self.BestPowerList)
        if actual_steps != self.N:
            print(f"【警告】get_results_summary: 预期{self.N}个时段，实际{actual_steps}个")
        
        return {
            'total_cost': sum(self.BestCostList),      # 纯电费，不含惩罚项！
            'total_obj_value': sum(self.BestValList),  # 目标函数值（含惩罚项，仅供参考）
            'total_power': self.get_total_power(),
            'avg_power': np.mean(self.BestPowerList) if self.BestPowerList else 0,
            'price_list': [self._get_price(k) for k in range(actual_steps)],  # 【修复】使用实际长度
            'power_list': self.BestPowerList,
            'cost_list': self.BestCostList,            # 纯电费列表
            'obj_value_list': self.BestValList,        # 目标函数值列表（含惩罚项）
            'load_list': self.constraints[:actual_steps],  # 【修复】截取到实际长度
            'cooling_list': self.BestCoolingList,      # 【新增】制冷量列表
            's_tes_list': self.BestSTesList,           # 【新增】S_tes 决策量（+蓄冷/-放冷）
            'tes_soc_history': self.tes_soc_history if self.use_tes else [],  # 【新增】蓄冷量历史
            'initial_tes_soc': self.initial_tes_soc if self.use_tes else 0.0,
            'final_tes_soc': self.tes_soc if self.use_tes else 0  # 【新增】最终蓄冷量
        }

    def plot_results(self, save_path=None):
        """
        【修复】绘制优化结果图 - 修复数据点丢失问题
        :param save_path: 保存路径，None则不保存
        """
        if not self.BestPowerList:
            print("【警告】尚无优化结果，请先运行求解器")
            return
        
        # 【修复】确保所有数据长度一致，避免数据点丢失
        actual_steps = len(self.BestPowerList)  # 实际运行的时段数
        if actual_steps != self.N:
            print(f"【警告】数据长度不一致：预期{self.N}个时段，实际{actual_steps}个")
        
        # 【修复】使用实际运行的时段数生成数据
        dt_h = float(self.time_step_minutes) / 60.0
        time_hours = ((np.arange(actual_steps) + 1) * dt_h).tolist()
        price_list = [self._get_price(k) for k in range(actual_steps)]
        load_list = self.constraints[:actual_steps]  # 截取到实际长度
        
        fig = plot_price_comparison(
            time_hours, 
            price_list, 
            self.BestPowerList, 
            self.BestCostList,
            load_list,  # 使用截取后的负荷列表
            title_suffix=f"({'RTP Price' if self.use_tou_price else 'Constant Price'})"
        )
        
        if save_path:
            fig.savefig(save_path, dpi=150, bbox_inches='tight')
            print(f"【保存】图表已保存至: {save_path}")
        
        return fig

    def save_as_numpy(self, solver):
        """保存结果为numpy文件"""
        np.save(file="benchmark_data/BestChSeqList_" + solver, arr=np.asarray(self.BestChSeqList))
        np.save(file="benchmark_data/BestPuSeqList_" + solver, arr=np.asarray(self.BestPuSeqList))
        np.save(file="benchmark_data/BestSoluList_" + solver, arr=np.asarray(self.BestSoluList))
        np.save(file="benchmark_data/BestValList_" + solver, arr=np.asarray(self.BestValList))
        # 【修改】额外保存功率和电费数据
        np.save(file="benchmark_data/BestPowerList_" + solver, arr=np.asarray(self.BestPowerList))
        np.save(file="benchmark_data/BestCostList_" + solver, arr=np.asarray(self.BestCostList))


# ================== 【修改】主程序入口 ==================
if __name__ == "__main__":
    """
    【修改】简化的测试流程：
    1. 默认只运行前10个时段，加快验证速度
    2. 对比 RTP滚动优化 与 ELR基线（同一RTP场景）
    3. 【新增】支持滚动优化模式
    4. 自动生成对比图表
    """
    print("=" * 70)
    print("    冷水系统优化 - RTP电价对比示例")
    print("    【修改说明】2026-03 扩展到7天672点，支持RTP按日CSV聚合与缺失补齐")
    print("    【新增】滚动优化（Rolling Horizon / MPC）模式")
    print("=" * 70)
    
    # 【修改】设置测试参数
    # 默认跑满“连续7天实时电价”：15分钟粒度 * 24小时 * 7天 = 672 步。
    # 可用环境变量控制：
    # - CASE_STUDY_POINTS=60               -> 设置 TEST_POINTS=60
    # - CASE_STUDY_USE_TEST_POINTS=1       -> 使用 TEST_POINTS 进行短时调试
    _env_points = os.environ.get('CASE_STUDY_POINTS', '').strip()
    TEST_POINTS = int(_env_points) if _env_points else T  # 7天=672段；时域增大时会显著增加优化耗时与内存占用
    # 默认按 7 天全量对比（USE_TEST_POINTS=0 -> TARGET_POINTS=T）。
    USE_TEST_POINTS = str(os.environ.get('CASE_STUDY_USE_TEST_POINTS', '0')).lower() in ('1', 'true', 'yes')
    TARGET_POINTS = TEST_POINTS if USE_TEST_POINTS else T
    print(f"[Config] Comparison horizon points = {TARGET_POINTS} (USE_TEST_POINTS={USE_TEST_POINTS})")
    
    # ========== 【新增】滚动优化参数配置 ==========
    USE_ROLLING = True    # 是否启用滚动优化
    HORIZON = 24          # 滚动窗口长度（看未来24步/全天）
    # =============================================

    # ========== 【新增】TES 参数覆盖（用于容量调组/SoC窗口约束） ==========
    # 通过环境变量避免频繁改代码：
    # - CASE_STUDY_TES_CAPACITY=3650
    # - CASE_STUDY_TES_SOC_MAX_RATIO=0.9   （避免接近满充）
    # - CASE_STUDY_TES_SOC_MIN_RATIO=0.05   （避免接近放空）
    # 若你确实希望 SoC 限制在 0.8-0.9，则设 min=0.8,max=0.9（注意：初始 SOC 也会被裁剪到窗口内）
    tes_config_override = None
    _env_tes_cap = os.environ.get('CASE_STUDY_TES_CAPACITY', '').strip()
    _env_soc_min = os.environ.get('CASE_STUDY_TES_SOC_MIN_RATIO', '').strip()
    _env_soc_max = os.environ.get('CASE_STUDY_TES_SOC_MAX_RATIO', '').strip()
    if _env_tes_cap or _env_soc_min or _env_soc_max:
        tes_config_override = {}
        if _env_tes_cap:
            try:
                tes_config_override['capacity'] = float(_env_tes_cap)
            except Exception:
                print(f"[Warning] Invalid CASE_STUDY_TES_CAPACITY={_env_tes_cap}, ignored")
        if _env_soc_min:
            try:
                tes_config_override['soc_min_ratio'] = float(_env_soc_min)
            except Exception:
                print(f"[Warning] Invalid CASE_STUDY_TES_SOC_MIN_RATIO={_env_soc_min}, ignored")
        if _env_soc_max:
            try:
                tes_config_override['soc_max_ratio'] = float(_env_soc_max)
            except Exception:
                print(f"[Warning] Invalid CASE_STUDY_TES_SOC_MAX_RATIO={_env_soc_max}, ignored")
    # =============================================================

    # ========== 【新增】TES 容量扫参（外层调组/固定值选择） ==========
    # 用法示例：
    # - CASE_STUDY_TES_CAP_SWEEP=1000,1500,2000,3000,4000
    # - 可配合 CASE_STUDY_TES_SOC_MAX_RATIO=0.9 等一起使用
    _env_sweep = os.environ.get('CASE_STUDY_TES_CAP_SWEEP', '').strip()
    def _parse_capacity_sweep(s: str):
        s = (s or '').strip()
        if not s:
            return []
        # support "a:b:step" as a convenience
        if ':' in s and ',' not in s:
            parts = [p.strip() for p in s.split(':') if p.strip()]
            if len(parts) in (2, 3):
                a = float(parts[0])
                b = float(parts[1])
                step = float(parts[2]) if len(parts) == 3 else 1000.0
                if step <= 0:
                    step = 1000.0
                caps = []
                x = a
                # inclusive-ish loop
                while x <= b + 1e-9:
                    caps.append(float(x))
                    x += step
                return caps
        # default comma-separated list
        caps = []
        for item in s.split(','):
            item = item.strip()
            if not item:
                continue
            caps.append(float(item))
        return caps

    sweep_caps = []
    if _env_sweep:
        try:
            sweep_caps = _parse_capacity_sweep(_env_sweep)
            sweep_caps = [c for c in sweep_caps if c and c > 0]
        except Exception as e:
            print(f"[Warning] Invalid CASE_STUDY_TES_CAP_SWEEP={_env_sweep}: {e}")
            sweep_caps = []
    # =============================================================

    # ========== 【新增】制冷负荷预测配置（用于 future_constraints） ==========
    # 说明：启用后，将用 cooling_load_pred/ 中的模型预测未来负荷，替代“完美未来信息”。
    # 支持两种输入格式：
    # 1) 简化格式（推荐）：时间列 + 负荷列，例如：
    #    '日期 时间', 'expanded load'（或 'original load'）
    # 2) 完整8列特征格式：
    #    ['Week of month','Day of week','Hour','is_weekend','Ta','RH','Tchi','Total']
    USE_LOAD_PREDICTION = True 
    LOAD_PRED_CSV_PATH = "../../../data/荣军医院/rongjun_cooling_data.csv"  # e.g. r"F:\\path\\to\\case study.csv"
    LOAD_PRED_MODEL = "LSTM"   # "LSTM" / "GRU" / "XGB" / "ADA"
    DEBUG_LOAD_PREDICTION = True
    _env_dbg = os.environ.get('CASE_STUDY_DEBUG_PRED', '').strip()
    if _env_dbg:
        DEBUG_LOAD_PREDICTION = str(_env_dbg).lower() in ('1', 'true', 'yes')
    LOAD_RTP_PRICE_CSV_PATH = os.environ.get(
        'CASE_STUDY_RTP_CSV_PATH',
        "../../../data/荣军医院/广东省_2026-03-08_2026-03-14.csv"
    )  # 七天RTP数据（可通过环境变量覆盖）
    RUN_ELR_COMPARE = str(os.environ.get('CASE_STUDY_RUN_ELR_COMPARE', '1')).lower() in ('1', 'true', 'yes')
    # ==========================================================

    if not RUN_ELR_COMPARE:
        print("[Warning] CASE_STUDY_RUN_ELR_COMPARE=0 与当前对比目标不一致，已强制启用ELR对比。")

    # ================== ELR策略（基线） ==================
    # 以“ELR功率 × 当前RTP电价”统计电费，作为传统规则基线。
    print("\n" + "=" * 50)
    print("【策略2】使用ELR策略（同RTP场景）进行优化...")
    print("=" * 50)
    tik = time.time()
    case_elr = Case(
        use_tou_price=True,
        max_points=TARGET_POINTS,
        use_rolling=False,
        horizon=1,
        use_tes=False,
        # 基线也使用同一份7天负荷与RTP序列，确保对比公平。
        use_load_prediction=USE_LOAD_PREDICTION,
        load_pred_path=LOAD_PRED_CSV_PATH,
        load_pred_model=LOAD_PRED_MODEL,
        debug_load_prediction=False,
        load_rtp_price_path=LOAD_RTP_PRICE_CSV_PATH,
    )
    case_elr.ELR_solver()
    tok = time.time()
    time_elr = tok - tik
    elr_results = case_elr.get_results_summary()
    print(f"\n【结果】ELR策略（Power×当前RTP）:")
    print(f"  - 总电费: {elr_results['total_cost']:.2f} 元")
    print(f"  - 总功率: {elr_results['total_power']:.2f} kW")
    print(f"  - 优化耗时: {time_elr:.2f} 秒")

    # ================== RTP电价策略（单次 or 扫参） ==================
    if sweep_caps:
        print("\n" + "=" * 70)
        print(f"【扫参】TES capacity sweep: {sweep_caps}")
        print("=" * 70)

        out_dir = Path(__file__).resolve().parent / "results"
        out_dir.mkdir(parents=True, exist_ok=True)
        _ts = time.strftime("%Y%m%d-%H%M%S")
        sweep_rows = []

        for cap in sweep_caps:
            cfg = dict(tes_config_override or {})
            cfg['capacity'] = float(cap)

            print("\n" + "-" * 50)
            print(f"[Sweep] Running RTP+TES with capacity={cap} kWh")
            print("-" * 50)
            tik = time.time()
            case_tou = Case(
                use_tou_price=True,
                max_points=TARGET_POINTS,
                use_rolling=USE_ROLLING,
                horizon=HORIZON,
                tes_config=cfg,
                use_load_prediction=USE_LOAD_PREDICTION,
                load_pred_path=LOAD_PRED_CSV_PATH,
                load_pred_model=LOAD_PRED_MODEL,
                debug_load_prediction=(USE_LOAD_PREDICTION and DEBUG_LOAD_PREDICTION),
                load_rtp_price_path=LOAD_RTP_PRICE_CSV_PATH,
            )
            case_tou.SGD_solver()
            tok = time.time()
            tou_results = case_tou.get_results_summary()
            sweep_rows.append({
                'capacity_kwh': float(cap),
                'tou_total_cost': float(tou_results.get('total_cost', 0.0)),
                'tou_total_power': float(tou_results.get('total_power', 0.0)),
                'elr_total_cost': float(elr_results.get('total_cost', 0.0)),
                'savings_vs_elr': float(elr_results.get('total_cost', 0.0)) - float(tou_results.get('total_cost', 0.0)),
                'run_seconds': float(tok - tik),
                'soc_min_ratio': float(cfg.get('soc_min_ratio', SOC_MIN)) if cfg.get('soc_min_ratio', None) is not None else SOC_MIN,
                'soc_max_ratio': float(cfg.get('soc_max_ratio', 1.0)) if cfg.get('soc_max_ratio', None) is not None else 1.0,
                'horizon': int(HORIZON) if USE_ROLLING else 1,
                'steps': int(TARGET_POINTS),
            })

        df = pd.DataFrame(sweep_rows)
        df_sorted = df.sort_values(by=['tou_total_cost', 'capacity_kwh'], ascending=[True, True]).reset_index(drop=True)

        print("\n" + "=" * 70)
        print("【扫参结果】按 RTP 总电费从低到高排序")
        print("=" * 70)
        with pd.option_context('display.max_rows', 200, 'display.max_columns', 50, 'display.width', 160):
            print(df_sorted[['capacity_kwh', 'tou_total_cost', 'savings_vs_elr', 'run_seconds', 'soc_min_ratio', 'soc_max_ratio']])

        csv_path = out_dir / f"tes_capacity_sweep_{_ts}.csv"
        df_sorted.to_csv(csv_path, index=False, encoding='utf-8-sig')
        print(f"\n  -> 已保存: {csv_path}")
        latest_path = out_dir / "tes_capacity_sweep_latest.csv"
        df_sorted.to_csv(latest_path, index=False, encoding='utf-8-sig')
        print(f"  -> 已保存: {latest_path}")

        # 扫参模式下到此结束（避免继续走后续对比绘图逻辑）
        raise SystemExit(0)
    else:
        print("\n" + "=" * 50)
        if USE_ROLLING:
            print(f"【策略1】使用RTP电价 + 滚动优化（窗口={HORIZON}步）...")
        else:
            print("【策略1】使用RTP电价策略进行优化...")
        print("=" * 50)

        tik = time.time()
        case_tou = Case(
            use_tou_price=True,
            max_points=TARGET_POINTS,
            use_rolling=USE_ROLLING,
            horizon=HORIZON,
            tes_config=tes_config_override,
            use_load_prediction=USE_LOAD_PREDICTION,
            load_pred_path=LOAD_PRED_CSV_PATH,
            load_pred_model=LOAD_PRED_MODEL,
            debug_load_prediction=(USE_LOAD_PREDICTION and DEBUG_LOAD_PREDICTION),
            load_rtp_price_path=LOAD_RTP_PRICE_CSV_PATH,
        )
        case_tou.SGD_solver()  # 【修改】使用SGD求解器（更快）
        tok = time.time()
        time_tou = tok - tik

        tou_results = case_tou.get_results_summary()
        print(f"\n【结果】RTP电价策略:")
        print(f"  - 总电费: {tou_results['total_cost']:.2f} 元")
        print(f"  - 总功率: {tou_results['total_power']:.2f} kW")
        print(f"  - 优化耗时: {time_tou:.2f} 秒")
        if USE_ROLLING:
            print(f"  - 滚动窗口: {HORIZON} 步")

        sgd_vs_elr = elr_results['total_cost'] - tou_results['total_cost']
        sgd_vs_elr_pct = (sgd_vs_elr / elr_results['total_cost']) * 100 if elr_results['total_cost'] > 0 else 0
        print(f"\n【结果】动态优化相对ELR节省: {sgd_vs_elr:.2f} 元 ({sgd_vs_elr_pct:.1f}%)")
    
    # ELR基线在前面已计算
    
    # ================== 【修复】结果对比与可视化 ==================
    print("\n" + "=" * 70)
    print("    Optimization Strategy Comparison Results")
    print("=" * 70)
    
    savings = elr_results['total_cost'] - tou_results['total_cost']
    savings_pct = (savings / elr_results['total_cost']) * 100 if elr_results['total_cost'] > 0 else 0
    
    print(f"\n【修复】注意：电费为纯电费(电价×功率)，不含优化惩罚项！")
    print(f"RTP Rolling Total Cost: {tou_results['total_cost']:.2f} Yuan (pure electricity cost)")
    print(f"ELR Baseline Total Cost: {elr_results['total_cost']:.2f} Yuan (pure electricity cost)")
    print(f"Savings with RTP Rolling vs ELR: {savings:.2f} Yuan ({savings_pct:.1f}%)")
    
    # 【新增】显示目标函数值（含惩罚项），仅供调试参考
    if 'total_obj_value' in tou_results:
        print(f"\n【调试】目标函数值（含惩罚项，仅供参考）:")
        print(f"  RTP目标函数值: {tou_results['total_obj_value']:.2f}")
        print(f"  ELR目标函数值: {elr_results.get('total_obj_value', 0):.2f}")
    
    # 【修复】数据验证
    print(f"\n【数据检查】")
    def _preview_list(x, n=6):
        try:
            xs = list(x)
        except Exception:
            return str(x)
        if len(xs) <= 2 * n:
            return xs
        return xs[:n] + ['...'] + xs[-n:]

    print(f"  RTP - 功率列表长度: {len(tou_results['power_list'])}, 预览: {_preview_list(tou_results['power_list'])}")
    print(f"  RTP - 电价列表长度: {len(tou_results['price_list'])}, 预览: {_preview_list(tou_results['price_list'])}")
    print(f"  RTP - 负荷列表长度: {len(tou_results['load_list'])}, 预览: {_preview_list(tou_results['load_list'])}")
    print(f"  ELR - 功率列表长度: {len(elr_results['power_list'])}, 预览: {_preview_list(elr_results['power_list'])}")
    
    # 【修复】绘制RTP电价策略结果图
    print("\n【图表生成】正在生成可视化图表...")

    # 统一输出目录（与本脚本同级）
    out_dir = Path(__file__).resolve().parent / "results"
    out_dir.mkdir(parents=True, exist_ok=True)

    # 为本次运行生成唯一标识，避免覆盖旧结果
    _ts = time.strftime("%Y%m%d-%H%M%S")
    _steps = len(tou_results.get('power_list', []))
    _tes_enabled = int(bool(getattr(case_tou, 'use_tes', False)))
    _rolling_enabled = int(bool(USE_ROLLING))
    run_id = f"steps{_steps}_hor{HORIZON}_rolling{_rolling_enabled}_tes{_tes_enabled}_{_ts}"

    def _align_list(values, target_len, fill_value=np.nan):
        """Align a sequence to target length for tabular export."""
        if values is None:
            return [fill_value] * int(target_len)
        xs = list(values)
        if len(xs) >= target_len:
            return xs[:target_len]
        return xs + [fill_value] * (target_len - len(xs))

    def _export_run_data_csv():
        """Export aligned RTP/ELR step series for external plotting."""
        dt_h = float(TIME_STEP_MINUTES) / 60.0

        # Use available sequence lengths; keep export robust even when one strategy fails early.
        n = max(
            len(tou_results.get('power_list', [])),
            len(elr_results.get('power_list', [])),
            len(tou_results.get('price_list', [])),
            len(tou_results.get('load_list', [])),
            len(tou_results.get('cost_list', [])),
            len(elr_results.get('cost_list', [])),
        )
        if n <= 0:
            print("  -> 【提示】无可导出的时序数据，跳过CSV导出")
            return

        t_idx = np.arange(n, dtype=int)
        t_hours = (t_idx + 1) * dt_h

        price = np.asarray(_align_list(tou_results.get('price_list', []), n), dtype=float)
        load = np.asarray(_align_list(tou_results.get('load_list', []), n), dtype=float)

        rtp_power = np.asarray(_align_list(tou_results.get('power_list', []), n), dtype=float)
        elr_power = np.asarray(_align_list(elr_results.get('power_list', []), n), dtype=float)

        rtp_cost = np.asarray(_align_list(tou_results.get('cost_list', []), n), dtype=float)
        elr_cost = np.asarray(_align_list(elr_results.get('cost_list', []), n), dtype=float)

        # Fallback cost reconstruction where cost list has NaN but price/power exists.
        # 【15分钟量纲】缺失电费重建同样乘0.25小时，不能把kW当作kWh。
        rtp_cost = np.where(np.isnan(rtp_cost) & np.isfinite(price) & np.isfinite(rtp_power), price * rtp_power * dt_h, rtp_cost)
        elr_cost = np.where(np.isnan(elr_cost) & np.isfinite(price) & np.isfinite(elr_power), price * elr_power * dt_h, elr_cost)

        s_tes = np.asarray(_align_list(tou_results.get('s_tes_list', []), n), dtype=float)
        soc_hist = list(tou_results.get('tes_soc_history', []))
        init_soc = tou_results.get('initial_tes_soc', np.nan)
        if soc_hist:
            soc_series = [init_soc] + soc_hist
        else:
            soc_series = []
        soc_kwh = np.asarray(_align_list(soc_series, n + 1), dtype=float)
        soc_begin = soc_kwh[:-1]
        soc_end = soc_kwh[1:]

        df_export = pd.DataFrame({
            'step': t_idx,
            'time_hours': t_hours,
            'price_yuan_per_kwh': price,
            'load_kw': load,
            'rtp_power_kw': rtp_power,
            'elr_power_kw': elr_power,
            'rtp_cost_yuan': rtp_cost,
            'elr_cost_yuan': elr_cost,
            'rtp_minus_elr_cost_yuan': rtp_cost - elr_cost,
            's_tes_kw': s_tes,
            'tes_soc_begin_kwh': soc_begin,
            'tes_soc_end_kwh': soc_end,
        })

        csv_path = out_dir / f"timeseries_export_{run_id}.csv"
        df_export.to_csv(csv_path, index=False, encoding='utf-8-sig')
        print(f"  -> 已保存: {csv_path}")

        latest_path = out_dir / "timeseries_export_latest.csv"
        df_export.to_csv(latest_path, index=False, encoding='utf-8-sig')
        print(f"  -> 已保存: {latest_path}")

    def _save_fig_pair(fig, filename_prefix: str):
        if fig is None:
            return
        out_path = out_dir / f"{filename_prefix}_{run_id}.png"
        fig.savefig(out_path, dpi=150, bbox_inches='tight')
        print(f"  -> 已保存: {out_path}")

        latest_path = out_dir / f"{filename_prefix}_latest.png"
        fig.savefig(latest_path, dpi=150, bbox_inches='tight')
        print(f"  -> 已保存: {latest_path}")

    try:
        fig1 = case_tou.plot_results()
        print("  -> 图表1（RTP电价详细结果）已生成")

        _save_fig_pair(fig1, "rtp_detail")
    except Exception as e:
        print(f"  -> 【错误】图表1生成失败: {e}")
        import traceback
        traceback.print_exc()
    
    # 【修复】绘制汇总对比图
    try:
        fig2 = plot_cost_summary(
            tou_results['total_cost'], 
            elr_results['total_cost'],
            tou_results['power_list'],
            elr_results['power_list'],
            tou_results['price_list'],
            baseline_label='ELR Baseline'
        )
        print("  -> 图表2（策略对比汇总）已生成")

        _save_fig_pair(fig2, "cost_summary")
    except Exception as e:
        print(f"  -> 【错误】图表2生成失败: {e}")
        import traceback
        traceback.print_exc()
    
    # 【新增】绘制功率对比图表 - 核心对比图
    try:
        # Fig3/Fig4 统一使用“时段末端”的时间轴：t = (k+1)*dt
        dt_h = float(TIME_STEP_MINUTES) / 60.0
        n_steps = len(tou_results['power_list'])
        time_hours = ((np.arange(n_steps) + 1) * dt_h).tolist()
        fig3 = plot_power_comparison(
            tou_results['power_list'],
            elr_results['power_list'],
            tou_results['price_list'],
            time_hours,
            baseline_label='ELR Baseline'
        )
        print("  -> 图表3（功率曲线对比）已生成 ★核心图表★")

        _save_fig_pair(fig3, "power_comparison")
    except Exception as e:
        print(f"  -> 【错误】图表3生成失败: {e}")
        import traceback
        traceback.print_exc()

    # 【新增】绘制蓄冷罐 SOC 变化（按实际时刻数）
    try:
        if getattr(case_tou, 'use_tes', False):
            fig4 = plot_tes_soc(
                tou_results.get('tes_soc_history', []),
                getattr(case_tou, 'tes_config', {}).get('capacity', Case.DEFAULT_TES_CAPACITY),
                tes_power_list=tou_results.get('s_tes_list', case_tou.BestSTesList),
                time_step_minutes=TIME_STEP_MINUTES,
                title_suffix='(RTP Strategy)',
                initial_soc_kwh=tou_results.get('initial_tes_soc', 0.0)
            )
            if fig4 is not None:
                print("  -> 图表4（蓄冷罐SOC变化）已生成")

                _save_fig_pair(fig4, "tes_soc_rtp")
        else:
            print("  -> 【提示】未启用TES，跳过SOC曲线绘制")
    except Exception as e:
        print(f"  -> 【错误】图表4生成失败: {e}")
        import traceback
        traceback.print_exc()

    # 【新增】动态优化 vs ELR 同图对比（同一RTP场景）
    try:
        dt_h = float(TIME_STEP_MINUTES) / 60.0
        n_steps_elr = min(len(tou_results['power_list']), len(elr_results['power_list']), len(tou_results['price_list']))
        time_hours_elr = ((np.arange(n_steps_elr) + 1) * dt_h).tolist()
        fig5 = plot_dynamic_vs_elr(
            tou_results['power_list'][:n_steps_elr],
            elr_results['power_list'][:n_steps_elr],
            tou_results['price_list'][:n_steps_elr],
            time_hours_elr,
            dynamic_label='Dynamic Optimization (SGD)',
            elr_label='ELR Baseline'
        )
        if fig5 is not None:
            print("  -> 图表5（动态优化 vs ELR 同图对比）已生成 ★实验核心图★")
            _save_fig_pair(fig5, "dynamic_vs_elr")
    except Exception as e:
        print(f"  -> 【错误】图表5生成失败: {e}")
        import traceback
        traceback.print_exc()

    # 【新增】导出可直接绘图的时序CSV（RTP/ELR对齐）
    try:
        _export_run_data_csv()
    except Exception as e:
        print(f"  -> 【错误】时序CSV导出失败: {e}")
        import traceback
        traceback.print_exc()
    
    # 【修复】显示所有图表
    _SHOW_PLOTS = str(os.environ.get('CASE_STUDY_SHOW_PLOTS', '1')).lower() in ('1', 'true', 'yes')
    if (not _NO_PLOT) and _SHOW_PLOTS:
        print("\n【显示】正在显示图表窗口...")
        print("  提示：共生成4张图表，请逐一查看")
        print("  - 图表1: RTP电价详细结果（4个子图）")
        print("  - 图表2: 策略对比汇总（电费+功率分布）")
        print("  - 图表3: 功率曲线对比（双Y轴，展示电价对运行的影响）★★★")
        print(f"  - 图表4: 蓄冷罐SOC变化（共{len(tou_results.get('tes_soc_history', []))}个时刻）")
        print("  - 图表5: 动态优化 vs ELR 同图对比（同一RTP场景）★★★")
        try:
            plt.show(block=True)  # 阻塞显示，等待用户关闭窗口
            print("  -> 图表窗口已关闭")
        except Exception as e:
            print(f"  -> 【错误】显示失败: {e}")
    else:
        print("\n【显示】已跳过图表窗口（CASE_STUDY_NO_PLOT 或 CASE_STUDY_SHOW_PLOTS=0）")
    
    print("\n【完成】所有优化任务已完成！")
    print("="*70)
    
    # 清理
    del case_tou
    del case_elr
