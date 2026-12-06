import json

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import torch
import torch.nn as nn
from tqdm import trange
from src import IsolationForest as IF

from sklearn.metrics import r2_score, mean_absolute_error, mean_absolute_percentage_error, mean_squared_error


class ICNN(nn.Module):
    def __init__(self, activ, layers, scale=None, device="cpu"):
        super(ICNN, self).__init__()
        self.tparams = None
        weight_dims = list(zip(layers[1:], layers))
        self.As = nn.ParameterList()
        self.Ws = nn.ParameterList()
        self.bs = nn.ParameterList()
        self.scale = scale
        first_idim = weight_dims[0][1]
        self.layers = layers
        self.activ_id = activ
        self.device = device
        for odim, idim in weight_dims:
            self.As.append(nn.Parameter(torch.tensor(np.random.normal(size=(odim, first_idim)), device=self.device)))
            self.Ws.append(
                nn.Parameter(torch.tensor(np.random.uniform(size=(odim, idim), low=0, high=1), device=self.device)))
            self.bs.append(nn.Parameter(torch.tensor(np.random.normal(size=(odim,)), device=self.device)))
        if activ == "relu":
            self.activ = nn.ReLU()
        elif activ == "linear":
            self.activ = lambda x: x
        else:
            raise Exception("Unsupported activation function")

    def forward(self, z):
        z0 = z.clone()
        layers = list(zip(self.As, self.Ws, self.bs))

        for (A, W, b) in layers[:-1]:
            z = self.activ(z0 @ torch.t(A) + z @ torch.t(W) + b)

        out_A, out_W, out_b = layers[-1]
        z = z0 @ torch.t(out_A) + z @ torch.t(out_W) + out_b
        if self.scale is not None:
            return z * self.scale
        else:
            return z

    def loss(self, x, y):
        return torch.sum((self.forward(x) - y) ** 2)

    def project_ws(self):
        for w in self.Ws:
            w.data = torch.clamp(w.data, 0, np.inf)

    def NN_train(self, x, y, tparams, verbose=True):
        """
        Train the net to minimize a least squares objective between itself and the given fit_fn on the interval [a, b]
        by fitting regularly sampled points [a, a+dx, a+2dx, ..., b].

        fit_fn - (np.ndarray) -> (np.ndarray): map an input tensor to an output tensor
        a - (torch.double): beginning of interval
        b - (torch.double): end of interval
        dx - (torch.double): step size
        tparams - TParams: parameters to use for training
        """
        self.tparams = tparams

        opt = torch.optim.Adam(params=self.parameters(), lr=tparams.lr, betas=(tparams.b1, tparams.b2))

        if verbose:
            rng = trange(tparams.iters)
        else:
            rng = range(tparams.iters)

        for itr in rng:
            opt.zero_grad()
            loss_this_itr = self.loss(x, y)
            loss_this_itr.backward()
            opt.step()
            self.project_ws()

    def plot(self, x, y):
        x_pt = torch.tensor(x, dtype=torch.double, device=self.device).view([-1, 1])
        y_true = y.numpy()
        y_est = self.forward(x_pt).cpu().detach().numpy()

        plt.plot(x, y_true, label="True")
        plt.plot(x, y_est, label="Estimate")
        plt.show()


class TParams:
    def __init__(self, lr=0.001, b1=None, b2=None, iters=1000):
        self.lr = lr
        self.b1 = b1
        self.b2 = b2
        self.iters = iters

    def __str__(self):
        return json.dumps({
            "lr": self.lr,
            "b1": self.b1,
            "b2": self.b2,
            "iters": self.iters
        })


def import_data(path, sheet, is_drop):
    data_set = pd.read_excel(io=path, sheet_name=sheet, usecols=['水泵功率', '水泵流量', '水泵压差', '水泵转速'])

    if is_drop:
        is_outliers = IF.IF_pred(data_set)
        data_set = IF.IF_drop(is_outliers, data_set)

    print(data_set.describe())

    Power = torch.from_numpy(data_set['水泵功率'].values)
    flowRate = torch.from_numpy(data_set['水泵流量'].values)
    pressDiff = torch.from_numpy(data_set['水泵压差'].values)
    speedRatio = torch.from_numpy(data_set['水泵转速'].values)

    x = [torch.tensor([speedRatio[i], pressDiff[i]]).unsqueeze(0) for i in range(speedRatio.shape[0])]
    x = torch.cat(x, dim=0)
    y = Power.unsqueeze(1)

    return x, y


# Original stand-alone training demo referenced an unavailable external drive.
# Network/training functions above are preserved; use an explicit training dataset.
