import math
import time
from collections import deque

import torch

from numerical_experiment.chilled_water_optimization.All_ICNN_optim.BinaryTree import BTree, generate_in_preorder, \
    generate_in_preorder_, generate_in_preorder_Dura
from numerical_experiment.chilled_water_optimization.All_ICNN_optim.prune_4 import EquipmentPatternAnalyzer


class BiSolverWithConstraint(object):
    # print(f"[DEBUG] unit={unit}, constraint={self.constraint}, "
    #   f"max_capacity={torch.sum(self.capacity[unit])}, lb_plr={self.lb_plr}")
    
    def __init__(self, capacity, mut_steps, mdt_steps, num_pred, lb_plr=0.3):
        """
        :param capacity: 字典{'ch':[额定制冷量], 'chp':[额定流量], 'ctp':[额定流量], 'ct':[额定流量]}
        :param mut_steps: MUT时间步
        :param mdt_steps: MDT时间步
        :param num_pred: 预测步长
        :param lb_plr: 负荷率下限值，默认为0.3
        """

        ch_num = capacity['ch'].shape[0]
        chp_num = capacity['chp'].shape[0]
        self.num_unit = {'ch': ch_num, 'chp': chp_num}
        self.name_unit = {'ch': '冷机', 'chp': '冷冻泵'}
        self.capacity = capacity
        self.mut_steps = mut_steps
        self.mdt_steps = mdt_steps
        self.lb_plr = lb_plr
        self.pred_cls = None
        self.num_pred = num_pred  # 使用传入的参数

        # 按照设备初始化搜索树字典，每个key对应一个高度为 num_pred * num_unit 的搜索树
        self.tree_dict = {'ch': None, 'chp': None,}
        self.boolTree_dict = {'ch': None, 'chp': None}
        self.duraTree_dict = {'ch': None, 'chp': None}
        self.Height = None
        self.constraint = None
        # self.capacity_left = []
        self.seq_list = None

        self.acc_solu_1 = 0  # 最大出力 + MUDT
        self.acc_solu_2 = 0  # 最小出力 > 0.3
        self.acc_solu_3 = 0  # 设备对称性

        self.c = 4.186
        self.rho = 1000

    # 计算给定冷负荷下冷冻水的最小流量
    def get_chp_flow(self, CL, deltaT=8):
        # 按最大温差8℃计算
        return CL * 3600 / (self.c * self.rho * deltaT)

    # 计算给定冷负荷下冷却水的最小流量

    # 初始化搜索树
    def init_tree(self, num):
        tree = BTree(0)
        boolTree = BTree(False)
        duraTree = BTree(-2)
        generate_in_preorder(tree, num)
        generate_in_preorder_(boolTree, num)
        generate_in_preorder_Dura(duraTree, num, self.mdt_steps)
        return tree, boolTree, duraTree

    def operator(self, unit, pred_cls, durations=None):

        # ========== Fast path: single-step feasibility by enumeration ==========
        # The original tree-based DFS mixes the root node (fixed 0) into the unit-index mapping.
        # When num_pred==1 this can accidentally ignore one unit (typically the last chiller),
        # causing infeasibility for high loads and falling back to the "all-on" default.
        # For the common MPC usage in this repo, num_pred is currently 1; enumeration is exact,
        # simpler, and avoids subtle indexing bugs.
        def enumerate_single_step_sequences(constraint_value: torch.Tensor) -> torch.Tensor | None:
            constraint_scalar = float(constraint_value.flatten()[0].item())
            cap = self.capacity[unit].to(dtype=torch.float64).flatten()
            n = int(cap.numel())

            # Build all 2^n on/off patterns.
            patterns = []
            for mask in range(1 << n):
                seq = [(mask >> i) & 1 for i in range(n)]
                patterns.append(seq)
            seqs = torch.tensor(patterns, dtype=torch.float64, device=cap.device)

            max_output = torch.matmul(seqs, cap)  # (2^n,)
            eps = 1e-9

            # Feasible if load is within [lb_plr*max_output, max_output] when max_output>0.
            # Special case: if max_output==0, only feasible when constraint==0.
            if constraint_scalar <= eps:
                feasible = max_output <= eps
            else:
                feasible = (max_output >= constraint_scalar - eps) & (
                    (constraint_scalar + eps) >= (self.lb_plr * max_output)
                )

            idx = torch.where(feasible)[0]
            if idx.numel() == 0:
                return None

            # Keep deterministic ordering; prefer fewer units on (helps avoid unnecessary starts).
            seqs_ok = seqs[idx]
            on_counts = torch.sum(seqs_ok, dim=1)
            order = torch.argsort(on_counts)
            return seqs_ok[order]

        # 判断是否可以关机
        def off_available(duration):
            if duration < 0:
                return True  # 当前关机➡️可以关机
            else:
                return True if duration >= self.mut_steps else False  # 判断MUT

        # 判断是否可以开机
        def on_available(duration):
            if duration > 0:
                return True  # 当前开机➡️可以开机
            else:
                return True if -duration >= self.mdt_steps else False  # 判断MDT

        # 关机后更新
        def switch_off(duration):
            if duration > 0:
                return -1
            elif duration < 0:
                return duration - 1
            return None

        # 开机后更新
        def switch_on(duration):
            if duration < 0:
                return 1
            elif duration > 0:
                return duration + 1
            return None

        # 剪枝操作：只有当1.剩余出力大于剩余负荷、2.负荷率大于负荷率下限时才进行下一层搜索（第二个废弃）
        def pruning(constraint, capacity):
            return True if capacity >= constraint else False

        def tensor_arrange(queue, unit):
            seq = queue.copy()
            seq.popleft()  # 去掉根节点
            seq = torch.as_tensor(
                seq,
                dtype=self.capacity[unit].dtype,
                device=self.capacity[unit].device
            )
            max_output = torch.mm(
                seq.reshape(self.num_pred, self.num_unit[unit]),
                self.capacity[unit].__reversed__().reshape(self.num_unit[unit], 1),
            )
            max_plr = self.constraint.reshape(self.num_pred, 1) / max_output
            if (max_plr >= self.lb_plr).all():
                self.seq_list = seq if self.seq_list is None else torch.vstack((self.seq_list, seq))
                self.acc_solu_2 += 1


        def find_first_occurrence(a, b):
            """
            在张量a中按行查找张量b中每行第一次出现的行索引

            参数:
                a: 2D张量, 形状为 (m, k)
                b: 2D张量, 形状为 (n, k)

            返回:
                包含b中每行在a中第一次出现行索引的1D张量, 形状为 (n,)
            """
            # 确保输入是2D张量
            assert a.dim() == 2 and b.dim() == 2, "输入必须是2D张量"
            assert a.shape[1] == b.shape[1], "两个张量的列数必须相同"

            # 扩展维度以便进行广播比较
            # a_expanded: (m, 1, k), b_expanded: (1, n, k)
            a_expanded = a.unsqueeze(1)  # 形状: (m, 1, k)
            b_expanded = b.unsqueeze(0)  # 形状: (1, n, k)

            # 比较每个元素是否相等
            # equal: (m, n, k)
            equal = a_expanded == b_expanded

            # 检查整行是否相等
            # row_equal: (m, n)
            row_equal = equal.all(dim=2)

            # 找到每列第一个True的索引（即b中每行在a中第一次出现的行索引）
            # 使用argmax找到每列第一个True的位置
            result_indices = row_equal.int().argmax(dim=0)

            # 检查是否有行没有匹配到
            # 如果一行在a中完全不存在，argmax会返回0（因为全是False时argmax返回第一个元素）
            # 我们需要验证这些索引确实是匹配的
            return result_indices

        def symmetric_arrange():
            # 单步时对称性剪枝效果有限，保留原接口
            sym_seq = torch.zeros(self.seq_list.shape[0], self.num_unit[unit])
            sym_seq[:, :] = self.seq_list[:, : self.num_unit[unit]]
            uniq_seq, _ = torch.unique(sym_seq, dim=0, return_inverse=True)
            first_occurrence = find_first_occurrence(sym_seq, uniq_seq)
            seq = torch.index_select(self.seq_list, 0, first_occurrence)
            return uniq_seq.shape[0], seq



        def dfs(tree, boolTree, height, unit, queue, durations, constraint, capacity, acc_capacity):
            time_index = 0
            # 【修复】单步情况下 h 直接等于 height（height 从 num_unit 递减到 0）
            # 原公式 h = num_unit - (Height - height - 1) % num_unit 在单步时计算错误
            if self.num_pred == 1:
                h = height if height > 0 else 1
            else:
                h = self.num_unit[unit] - (self.Height - height - 1) % self.num_unit[unit]
            unit_index = self.num_unit[unit] - h + 1
            unit_index = 0 if unit_index == self.num_unit[unit] else unit_index

            if h == self.num_unit[unit] or height == self.Height:
                constraint = self.constraint[torch.tensor([time_index])]
                capacity = torch.sum(self.capacity[unit])
                acc_capacity = 0

            queue.append(tree.data)
            boolTree.data = True

            if h <= self.num_unit[unit]:
                curr_capacity = tree.data * self.capacity[unit][h - 1]
                constraint = constraint - curr_capacity
                if constraint <= 0:
                    constraint = torch.tensor(0.0, dtype=constraint.dtype, device=constraint.device)

            if h - 1 == 0 and constraint > 0:
                return

            if height > 0:
                if pruning(constraint, capacity):
                    # 【修复】h-2 可能为负数，需要安全处理
                    cap_restore_idx = max(0, h - 2)
                    if tree.left is not None and not boolTree.left.data and off_available(durations[unit_index][-1]):
                        durations[unit_index].append(switch_off(durations[unit_index][-1]))
                        dfs(tree.left, boolTree.left, height - 1, unit, queue, durations, constraint, capacity, acc_capacity)
                        queue.pop()
                        durations[unit_index].pop()
                        if h > 1:
                            capacity += self.capacity[unit][cap_restore_idx]
                    if tree.right is not None and not boolTree.right.data and on_available(durations[unit_index][-1]):
                        durations[unit_index].append(switch_on(durations[unit_index][-1]))
                        dfs(tree.right, boolTree.right, height - 1, unit, queue, durations, constraint, capacity, acc_capacity)
                        queue.pop()
                        durations[unit_index].pop()
                        if h > 1:
                            capacity += self.capacity[unit][cap_restore_idx]
                else:
                    return
            else:
                self.acc_solu_1 += 1
                tensor_arrange(queue, unit)
                return

        self.seq_list = None
        self.pred_cls = pred_cls
        que = deque()
        if unit == "ch":
            self.constraint = self.pred_cls
        elif unit == "chp":
            self.constraint = self.get_chp_flow(self.pred_cls)

        # --- Single-step: exact enumeration (recommended) ---
        if int(self.num_pred) == 1:
            original_lb_plr = float(self.lb_plr)
            max_retry = 100
            retry_count = 0
            while self.seq_list is None and retry_count < max_retry:
                self.seq_list = enumerate_single_step_sequences(self.constraint)
                if self.seq_list is not None:
                    break

                print(f"未找到{self.name_unit[unit]}启停序列！(lb_plr={self.lb_plr:.3f}, 重试 {retry_count+1}/{max_retry})")
                self.lb_plr -= 0.01
                if self.lb_plr < 0.01:
                    self.lb_plr = 0.01
                retry_count += 1

            self.lb_plr = original_lb_plr

            if self.seq_list is None:
                # If still none, report whether it's a capacity shortfall.
                req = float(self.constraint.flatten()[0].item())
                cap_sum = float(torch.sum(self.capacity[unit]).item())
                if req > cap_sum + 1e-6:
                    print(
                        f"[警告] {self.name_unit[unit]}无法找到可行序列："
                        f"需求={req:.1f} 超过最大出力={cap_sum:.1f}，使用全开默认方案"
                    )
                else:
                    print(f"[警告] {self.name_unit[unit]}无法找到可行序列，使用全开默认方案")
                default_seq = torch.ones(self.num_unit[unit], dtype=self.capacity[unit].dtype)
                self.seq_list = default_seq.unsqueeze(0)

            # Keep output shape consistent with downstream code.
            self.seq_list = self.seq_list.reshape(-1, self.num_unit[unit] * self.num_pred)
            return

        durations = [deque([-2]) for _ in range(self.num_unit[unit])] if durations is None else durations

        tree, boolTree, _ = self.init_tree(self.num_pred * self.num_unit[unit])
        self.Height = self.num_unit[unit] * self.num_pred

        dfs(tree, boolTree, self.Height, unit, que, durations, self.constraint[0], self.capacity[unit], 0)

        original_lb_plr = self.lb_plr
        max_retry = 100  # 【修复】添加最大重试次数，防止无限循环
        retry_count = 0
        while self.seq_list is None and retry_count < max_retry:
            print(f"未找到{self.name_unit[unit]}启停序列！(lb_plr={self.lb_plr:.3f}, 重试 {retry_count+1}/{max_retry})")
            self.lb_plr -= 0.01
            if self.lb_plr < 0.01:  # 负荷率下限不能太低
                self.lb_plr = 0.01
            que = deque()
            durations = [deque([-2]) for _ in range(self.num_unit[unit])]
            tree, boolTree, _ = self.init_tree(self.num_pred * self.num_unit[unit])
            self.Height = self.num_unit[unit] * self.num_pred
            dfs(tree, boolTree, self.Height, unit, que, durations, self.constraint[0], self.capacity[unit], 0)
            retry_count += 1
        
        self.lb_plr = original_lb_plr  # 恢复原始值
        
        if self.seq_list is None:
            # 【修复】如果仍然找不到，生成一个全开的默认序列
            print(f"[警告] {self.name_unit[unit]}无法找到可行序列，使用全开默认方案")
            default_seq = torch.ones(self.num_unit[unit], dtype=self.capacity[unit].dtype)
            self.seq_list = default_seq.unsqueeze(0)

        self.seq_list = self.seq_list.reshape(-1, self.num_unit[unit] * self.num_pred)
        self.acc_solu_3, self.seq_list = symmetric_arrange()         
           


if __name__ == '__main__':
    '''
    改进方向：
        1. 找到对称性剪枝之前的真实的启停序列 ✅
        2. 由于优化针对的是每一个时间步的工况，需要统计每一个时间步下的启停方案（第四类剪枝或者简化） ✅
    '''

    start = time.time()

    # 【修复】定义设备容量
    ch_capacity = torch.tensor([1758, 1758, 717], dtype=torch.float64)
    pu_flow = torch.tensor([330, 330, 136], dtype=torch.float64)
    
    capacity = {
        "ch": ch_capacity,
        "chp": pu_flow,
    }

    mut_steps = 2
    mdt_steps = 2
    pred_cls = torch.tensor([1000], dtype=torch.float64)  # 单步
    num_pred = 1

    solver = BiSolverWithConstraint(capacity, mut_steps, mdt_steps, num_pred)

    print("----------------------------- 冷机 -----------------------------")
    solver.operator("ch", pred_cls)
    print(solver.seq_list)

    print("--------------------------- 冷冻泵 -----------------------------")
    solver.operator("chp", pred_cls)
    print(solver.seq_list)

    end = time.time()
    print("运行时长（s）：", end - start)
