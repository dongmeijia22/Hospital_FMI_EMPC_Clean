from pathlib import Path
import matplotlib.pyplot as plt
import numpy as np
import torch
from sklearn.metrics import r2_score, mean_absolute_error, mean_absolute_percentage_error, mean_squared_error

import os
import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
from src import PICNN, FICNN


def init_pump_net():
    netList = []
    activFunc = 'relu' #设置激活函数标识符
    for i in range(2):
        index = i + 2
        PNet = FICNN.ICNN(layers=(2, 4, 1), activ=activFunc) #创建一个新的泵模型实例 PNet，未载入权重。使用 FICNN.ICNN 类，指定网络结构 layers=(2,4,1)（输入层 2，隐层 4，输出层 1）和激活函数标识 activ=activFunc。
        PNet.load_state_dict(torch.load(Path(__file__).resolve().parent / "param" / ("CHP"+str(index)+".pkl"), map_location="cpu"))   #从指定路径加载预训练的模型参数，并将其应用于 PNet 实例。
        PNet.eval() 
        if index == 2:
            netList.append(PNet)
            netList.append(PNet)
        else:
            netList.append(PNet)

    return netList


def init_nn(path, nconvex_in=3, convex_in=2, n_out=1, nhiddens=None, nconvex_activ=None, convex_activ=None, ch_group=None):
    """
    :param nconvex_in: 非凸输入神经元个数
    :param convex_in: 凸输入神经元个数
    :param n_out: 输出神经元个数
    :param nhiddens: 隐藏层神经元个数
    :param nconvex_activ: 非凸输入激活函数
    :param convex_activ: 凸输入激活函数
    :param ch_group: 冷机配置
    :return: net_list: 冷机模型列表
    """
    activ = PICNN.smooth_leaky_ReLU(0.01)
    if nhiddens is None:
        nhiddens = [5, 3]
    if nconvex_activ is None:
        nconvex_activ = activ
    if convex_activ is None:
        convex_activ = activ
    if ch_group is None:
        ch_group = [2, 1]

    nconvex_layer = [nconvex_in] + nhiddens
    convex_layer = [convex_in] + nhiddens + [n_out]

    net = load_net(path, nconvex_activ, convex_activ, nconvex_layer, convex_layer, ch_group)
    net_list = []
    for i in range(len(ch_group)):
        for j in range(ch_group[i]):#根据 ch_group[i]（第 i 型号对应的冷机台数）重复执行内体，将 net[i] 追加到 net_list 中 ch_group[i] 次。最终 net_list 的顺序是先把型号0的所有台数加入，再把型号1 的所有台数加入，依此类推，返回的 net_list 可以直接按物理设备顺序使用
            net_list.append(net[i])

    return net_list


def load_net(path, nconvex_activ, convex_activ, nconvex_layer, convex_layer, ch_group):
    if not Path(path).is_absolute():
        path = str(Path(__file__).resolve().parent / "param" / Path(path).name)
    Net = []
    for _ in range(len(ch_group)):
        picnn = PICNN.PICNN(nonconvex_activation=nconvex_activ,
                            convex_activation=convex_activ,
                            nonconvex_layersizes=nconvex_layer,
                            convex_layersizes=convex_layer)
        Net.append(picnn)
    for k in range(len(Net)):
        Net[k].load(path + str(k + 1))
        Net[k].eval()
    return Net


# 生成预设参数的子问题
def subproblem(**params):
    params["DC"] = get_sub(params["DC"], params["SEQ1"])
    params["NET"] = get_sub(params["NET"], params["SEQ1"])
    params["DF"] = get_sub(params["DF"], params["SEQ2"])
    params["COM"] = get_sub(params["COM"], params["SEQ2"])

    return params


# 删除指定元素
def del_elem(arr, index):
    arr1 = arr[0:index]
    arr2 = arr[index + 1:]
    if isinstance(arr, torch.Tensor):
        return torch.cat((arr1, arr2), dim=0)
    if isinstance(arr, list):
        return arr1 + arr2


# 递归生成子问题
def get_sub(arr, seq, index=0):
    if index + 1 <= len(seq):
        if seq[index] == 0:
            arr = del_elem(arr, index)
            seq = del_elem(seq, index)
            arr = get_sub(arr, seq, index)
        else:
            index += 1
            arr = get_sub(arr, seq, index)
    return arr


# 01穷举
def bi_enum(seq_len):
    seq_list = []
    augmented_seq = [0 for _ in range(seq_len + 1)]
    while augmented_seq[0] == 0:
        j = seq_len
        while augmented_seq[j] == 1:
            j -= 1
        augmented_seq[j] = 1
        for i in range(j + 1, seq_len + 1):
            augmented_seq[i] = 0
        seq = augmented_seq[1:]
        seq_list.append(seq)
    return seq_list


def is_constrained(solu, ub, lb):
    for plr in solu:
        if plr[0] > ub or plr[0] < lb:
            return False
    return True


def is_load_on(load, seqCurr):
    if load >= np.sum(seqCurr):
        return True
    else:
        return False


def init_chiller_inputs(ctrl_var, unctrl_var):
    # 构造非凸输入      
    input_x = torch.tensor([unctrl_var[0], unctrl_var[1], unctrl_var[2]]).unsqueeze(0) # 

    # 构造凸输入
    tchs = ctrl_var[0] 
    plr = ctrl_var[1:] #
    input_y = [torch.tensor([plr[i].detach(), tchs.detach()]).unsqueeze(0) for i in range(plr.shape[0])]
    input_y = torch.cat(input_y, dim=0)

    return input_x, input_y


def chiller_power_calc(netlist, x, y):
    power = torch.tensor(0, dtype=torch.float64).reshape(1, 1)#reshape 将标量0转换为（1，1）的矩阵
    index = 0 # 
    for net in netlist:
        if y[index][0] == 0: 
            power += 0
        else:
            power += net(x, y[index])
        index += 1
    return power


def reset_omega(param, omega, H):
    delta = np.square(param[1] * omega) - 4 * param[0] * (param[2] * np.square(omega) - H)
    omega[delta < 0] = 0
    return omega


def get_flow(b, omega, H):
    delta = np.square(b[1] * omega) - 4 * b[0] * (b[2] * np.square(omega) - H)
    flow = 0 if delta < 0 else (-b[0] * omega - np.sqrt(delta)) / (2 * b[0])
    return flow, delta


def get_eta(b, omega, H):
    flow, delta = get_flow(b, omega, H)
    return b[3] * np.square(flow / omega) + b[4] * (flow / omega) + b[5], flow, delta


def pump_power_calc(param, omega, H):
    rho = 1000
    g = 9.8
    item_power = np.empty(param.shape[0])
    for i in range(param.shape[0]):
        eta, flow, delta = get_eta(param[i], omega[i], H)
        power = 0 if delta < 0 else rho * g * H * flow / (1000 * 3600 * eta)
        item_power[i] = power
    return np.sum(item_power)


def fitness_calc(chiller_power, pump_power, sum_flow, tchs, tchr, sum_Qev, constraint):
    c = 4.186
    rho = 1000
    term1 = torch.square(c * rho * sum_flow * (tchr - tchs) / 3600 - constraint)
    term2 = torch.square(sum_Qev - constraint)

    fitness = chiller_power + pump_power + term1 + term2

    return fitness


def split_data(x, y, frac=0.8):
    num_train_set = round(x.shape[0] * frac)
    train_x = x[:num_train_set, :]
    train_y = y[:num_train_set, :]

    test_x = x[num_train_set:, :]
    test_y = y[num_train_set:, :]

    return train_x, train_y, test_x, test_y


def plot_print(train_pred, train_label, test_pred, test_label, title):
    fig_1, axes_1 = plt.subplots(2, 1, figsize=(20, 6))
    plt.subplots_adjust(left=0.02, right=0.98, top=0.95, bottom=0.05)
    axes_1[0].plot(np.arange(train_label.shape[0]), train_label, "b-", linewidth=0.8)
    axes_1[0].plot(np.arange(train_pred.shape[0]), train_pred, "r-", linewidth=0.8)
    axes_1[0].set_xlim(0, train_pred.shape[0])
    axes_1[0].legend(labels=('Ture values', 'Predict values'), loc='upper left')
    axes_1[0].set_title("train set prediction of " + str(title) + " # pump")
    axes_1[1].plot(np.arange(test_label.shape[0]), test_label, "b-", linewidth=0.8)
    axes_1[1].plot(np.arange(test_pred.shape[0]), test_pred, "r-", linewidth=0.8)
    axes_1[1].set_xlim(0, test_pred.shape[0])
    axes_1[1].legend(labels=('Ture values', 'Predict values'), loc='upper left')
    axes_1[1].set_title("test set prediction of " + str(title) + " # pump")
    plt.tight_layout()
    plt.show()

    train_label = train_label.numpy()
    test_label = test_label.numpy()

    r2_train = r2_score(train_label, train_pred)
    print("R2 of rearranged train set: %.2f" % r2_train)
    print("MSE of rearranged train set: %.2f" % mean_squared_error(train_label, train_pred))
    print("MAE of rearranged train set: %.2f" % mean_absolute_error(train_label, train_pred))
    print("MAPE of rearranged train set: %.2f" % mean_absolute_percentage_error(train_label, train_pred))

    r2_test = r2_score(test_label, test_pred)
    print("------------------------------------------------")
    print("R2 of rearranged test set: %.2f" % r2_test)
    print("MSE of rearranged test set: %.2f" % mean_squared_error(test_label, test_pred))
    print("MAE of rearranged test set: %.2f" % mean_absolute_error(test_label, test_pred))
    print("MAPE of rearranged test set: %.2f" % mean_absolute_percentage_error(test_label, test_pred))


if __name__ == "__main__":
    param = np.array([[-1.02e-04, 0.0503, 41.4028568, -2.58E-06, 0.0026, 0.1684],
                      [-1.02e-04, 0.0503, 41.4028568, -2.58E-06, 0.0026, 0.1684],
                      [-3.68E-04, 0.1148, 38.84119915, -1.23E-05, 0.0062, -1.57E-05]])

    omega = np.linspace(0.6, 1.0, 100)
    power1 = pump_power_calc(param[0], omega, 20)
    power2 = pump_power_calc(param[2], omega, 20)

    fig, axes = plt.subplots(2, 1, figsize=(20, 8))
    plt.subplots_adjust(left=0.02, right=0.99, top=0.95, bottom=0.05)
    axes[0].plot(np.arange(power1.shape[0]), power1, "b-", linewidth=0.8)
    axes[0].set_xlim(0, power1.shape[0])
    axes[0].set_title("Pump No.1")
    axes[1].plot(np.arange(power2.shape[0]), power2, "b-", linewidth=0.8)
    axes[1].set_xlim(0, power2.shape[0])
    axes[1].set_title("Pump No.2")
    plt.show()
