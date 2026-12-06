from collections import deque

import torch

from numerical_experiment.chilled_water_optimization.All_ICNN_optim.BinaryTree import BTree, generate_in_preorder, \
    generate_in_preorder_
from numerical_experiment.chilled_water_optimization.utils import init_nn, PICNN, init_pump_net


# 利用DFS+剪枝搜索可行解
class BinarySolver(object):
    def __init__(self, chiller_num, pump_num, ch_capacity, pu_flow, constraint):
        self.ch_seq_list = None
        self.pu_seq_list = None
        self.seq_list = None
        self.chiller_num = chiller_num
        self.pump_num = pump_num

        # 初始化冷机、水泵搜索树
        self.ch_tree = BTree(0)
        self.ch_boolTree = BTree(False)
        self.pu_tree = BTree(0)
        self.pu_boolTree = BTree(False)

        # 生成冷机水泵搜索树
        generate_in_preorder(self.ch_tree, self.chiller_num)
        generate_in_preorder_(self.ch_boolTree, self.chiller_num)
        generate_in_preorder(self.pu_tree, self.pump_num)
        generate_in_preorder_(self.pu_boolTree, self.pump_num)

        self.ch_capacity = ch_capacity
        self.pu_flow = pu_flow
        self.constraint = constraint  # 总冷量约束
        self.flow_constraint = get_flow(constraint)  # 总流量约束

    def operator(self, tree, BoolTree, num, capacity_list, constraint):

        def dfs(tree, BoolTree, height, queue, constraint, capacity, acc_capacity):

            # 将当前节点加入启停队列，布尔树对应节点置为True
            queue.append(tree.data)
            BoolTree.data = True

            # 计算剩余负荷、剩余出力
            if height < num:
                curr_capacity = tree.data * capacity_list[height]
                constraint -= curr_capacity
                constraint = torch.relu(constraint)
                capacity -= capacity_list[height]
                acc_capacity += curr_capacity

            # 如果到最后一层还存在剩余负荷，则该启停序列不可行
            if constraint > 0 >= height:
                return

            if height > 0:
                # 剪枝：只有当剩余出力大于剩余负荷时才进行下一层搜索
                if capacity >= constraint:
                    if tree.left is not None and not BoolTree.left.data:
                        dfs(tree.left, BoolTree.left, height - 1, queue, constraint, capacity, acc_capacity)
                        queue.pop()
                        capacity += capacity_list[height - 1]
                    if tree.right is not None and not BoolTree.right.data:
                        dfs(tree.right, BoolTree.right, height - 1, queue, constraint, capacity, acc_capacity)
                        queue.pop()
                        capacity += capacity_list[height - 1]
                else:
                    return

            else:
                # 只有搜索到此处（最后一层且满足以上所有条件）的启停序列是可行序列
                sequence = tensorArrange(queue).__reversed__()
                self.seq_list = sequence if self.seq_list is None else torch.vstack((self.seq_list, sequence))
                # print_MSG(sequence)
                return

        que = deque()
        total_capacity = torch.sum(capacity_list)
        acc_capacity = 0

        if total_capacity >= constraint > 0:
            dfs(tree, BoolTree, num,  que, constraint, total_capacity, acc_capacity)
            self.seq_list = self.seq_list.reshape(-1, num)
        else:
            print("负荷超出范围！！")
            return


# 去除根节点0并将启停队列转为tensor
def tensorArrange(queue):
    seq = queue.copy()
    seq.popleft()
    seq = torch.tensor(seq)
    return seq


def print_MSG(queue):
    print(queue)
    print()


# 计算给定冷负荷下水泵的最小流量
def get_flow(CL):
    c = 4.186
    rho = 1000
    deltaT = 8  # 按最大温差计算
    return CL * 3600 / (c * rho * deltaT)


if __name__ == "__main__":
    constraint = 1000  # 冷负荷约束

    activ = PICNN.smooth_leaky_ReLU(0.01)  # 激活函数
    unctrl_var = torch.tensor([31, 29, 12, 165], dtype=torch.float64)  # Tco, Tci, Tchi, Hset
    ch_capacity = torch.tensor([1758, 1758, 717])  # 冷机额定制冷量
    pu_flow = torch.tensor([330, 330, 136])  # 水泵额定流量

    # ch_net = init_nn(nconvex_activ=activ, convex_activ=activ)  # 冷机PICNN模型
    # pu_net = init_pump_net()  # 水泵FICNN模型

    solver = BinarySolver(chiller_num=3, pump_num=3, ch_capacity=ch_capacity, pu_flow=pu_flow, constraint=constraint)

    print("冷机序列：")
    solver.operator(tree=solver.ch_tree, BoolTree=solver.ch_boolTree, num=solver.chiller_num,
                    capacity_list=solver.ch_capacity, constraint=solver.constraint)

    print(solver.seq_list)
    solver.seq_list = None
    print("水泵序列：")
    solver.operator(tree=solver.pu_tree, BoolTree=solver.pu_boolTree, num=solver.pump_num,
                    capacity_list=solver.pu_flow, constraint=solver.flow_constraint)
    print(solver.seq_list)
