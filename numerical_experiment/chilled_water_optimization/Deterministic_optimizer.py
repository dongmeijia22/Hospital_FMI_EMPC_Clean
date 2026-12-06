import torch

from numerical_experiment.chilled_water_optimization.utils import PICNN, init_nn, subproblem, bi_enum
from numerical_experiment.chilled_water_optimization.conf.determinisitcs import SysConfig
from numerical_experiment.chilled_water_optimization.optim import BFGS_optim_torch, adam_optim_torch, SGD_optim_torch


class Optim(object):
    def __init__(self, num_chiller, num_pump, unctrl_var, constraint):
        self.seq_list1 = bi_enum(num_chiller)
        self.seq_list2 = bi_enum(num_pump)
        self.constraint = constraint
        self.unctrl_var = unctrl_var

    def iter(self, ch_capacity, net_list, pu_flow, param):
        xCurr = torch.zeros_like(ch_capacity)
        valCurr = torch.inf
        for seq1 in self.seq_list1:
            for seq2 in self.seq_list2:
                SUBI = subproblem(SEQ1=seq1, SEQ2=seq2, DC=ch_capacity, NET=net_list, COM=param)
                obj = SysConfig(subs=SUBI, unctrl_var=self.unctrl_var, constraint=self.constraint)
                if obj.enum_bound():
                    print("\nChiller sequence: {}".format(seq1))
                    print("Pump sequence: {}".format(seq2))
                    seedVal = obj.seed.reshape(-1, 1)
                    optimizer = SGD_optim_torch.SGD(obj.obj_func, obj.obj_grad, seedVal)
                    xNext, valNext = optimizer.solve()
                    # optimizer = adam_optim_torch.Adam(obj.obj_func, obj.obj_grad, seedVal)
                    # xNext, valNext, _ = optimizer.get_solu()
                    # optimizer = BFGS_optim_torch.BFGS(obj.obj_func, obj.obj_grad, seedVal)
                    # optimizer.solve()
                    if valNext < valCurr:
                        xCurr = xNext
                        valCurr = valNext
        print("\nBest Solution:\n{}".format(xCurr.flatten()))
        print("Minimum JVal: {}".format(valCurr))


if __name__ == "__main__":
    activ = PICNN.smooth_leaky_ReLU(0.01)  # 激活函数
    unctrl_var = [31, 29, 12, 15]  # Tco, Tci, Tchi, Hset
    constraint = 3000  # 冷负荷约束

    ch_capacity = torch.tensor([1758, 1758, 717])  # 冷机额定制冷量
    net_list = init_nn(nconvex_activ=activ, convex_activ=activ)  # 冷机PICNN模型
    param = torch.tensor([[-1.02e-04, 0.0503, 41.4028568, -2.58E-06, 0.0026, 0.1684],
                          [-1.02e-04, 0.0503, 41.4028568, -2.58E-06, 0.0026, 0.1684],
                          [-3.68E-04, 0.1148, 38.84119915, -1.23E-05, 0.0062, -1.57E-05]])  # 水泵系数
    optim = Optim(num_chiller=3, num_pump=3, unctrl_var=unctrl_var, constraint=3000)
    optim.iter(ch_capacity, net_list, param)
