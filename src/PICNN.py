import matplotlib.pyplot as plt
import numpy as np
import torch
from sklearn.metrics import r2_score
from tqdm import *


def appL(input, w, b=None):
    return torch.nn.functional.linear(input, w, b)


def weight(x, y):
    ps = torch.nn.parameter.Parameter(torch.empty((y, x), dtype=torch.float64))
    if x > 0 and y > 0:
        torch.nn.init.kaiming_uniform_(ps, a=np.sqrt(5))
    return ps


def bias(x):
    ps = torch.nn.parameter.Parameter(torch.empty(x, dtype=torch.float64))
    torch.nn.init.normal_(ps)
    return ps


class PICNN(torch.nn.Module):

    def __init__(self
                 , nonconvex_activation
                 , convex_activation
                 , nonconvex_layersizes
                 , convex_layersizes
                 ):

        super(PICNN, self).__init__()

        assert len(nonconvex_layersizes) + 1 == len(convex_layersizes)

        self.nhidden = len(convex_layersizes) - 1

        def id(x):
            return x

        self.g = [convex_activation for i in range(self.nhidden)]
        self.gtilde = [nonconvex_activation for i in range(self.nhidden - 1)]

        self.nonconvex_layersizes = nonconvex_layersizes
        self.convex_layersizes = convex_layersizes

        # more-or-less following the nomenclature from
        # arXiv:1609.07152

        # shorthand:
        # zsize = convex layer sizes
        # usize = nonconvex layer sizes
        zsize = convex_layersizes
        usize = nonconvex_layersizes
        ysize = zsize[0]

        Wzz = []
        Wyz = []
        bz = []
        by = []
        bz1 = []

        Wuz = []
        Wuy = []
        Wuz1 = []

        Wuutilde = []
        btilde = []

        for lay in range(self.nhidden):  # u:k[i] z:l[i]
            Wzz.append(weight(zsize[lay], zsize[lay + 1]))  # Wz:l[i+1] x l[i]
            Wyz.append(weight(ysize, zsize[lay + 1]))  # Wy:l[i+1] x ly
            bz.append(bias(zsize[lay]))  # bz:l[i]
            by.append(bias(ysize))  # by:ly
            bz1.append(bias(zsize[lay + 1]))  # b:l[i+1]

            Wuz.append(weight(usize[lay], zsize[lay]))  # Wzu:l[i] x k[i]
            Wuy.append(weight(usize[lay], ysize))  # Wyu:ly x k[i]
            Wuz1.append(weight(usize[lay], zsize[lay + 1]))  # Wu:l[i+1] x k[i]

        for lay in range(self.nhidden - 1):
            Wuutilde.append(weight(usize[lay], usize[lay + 1]))
            btilde.append(bias(usize[lay + 1]))

        self.Wzz = Wzz
        self.Wyz = Wyz

        self.bz = bz
        self.by = by
        self.bz1 = bz1

        self.Wuz = Wuz
        self.Wuz1 = Wuz1
        self.Wuy = Wuy
        self.Wuutilde = Wuutilde
        self.btilde = btilde

        # enforce convexivity
        for wzz in self.Wzz:
            for p in wzz:
                p.data.copy_(p.data.abs())

        # the authors fix the weights in the first layer to zero.
        Wzz[0].data.copy_(torch.zeros_like(Wzz[0].data))
        Wzz[0].requires_grad = False

    def parameters(self):
        for p in self.parameterdict().values():
            for q in p:
                yield q

        # return iter([q for p in self.parameterdict().values() for q in p])

    def parameterdict(self):
        return \
            {"Wzz": self.Wzz
                , "Wyz": self.Wyz
                , "bz": self.bz
                , "by": self.by
                , "bz1": self.bz1
                , "Wuz": self.Wuz
                , "Wuz1": self.Wuz1
                , "Wuy": self.Wuy
                , "Wuutilde": self.Wuutilde
                , "btilde": self.btilde
             }

    def save(self, path):
        return torch.save(self.parameterdict(), path)

    def load(self, path):
        d = torch.load(path)

        self.Wzz = d["Wzz"]
        self.Wyz = d["Wyz"]
        self.bz = d["bz"]
        self.by = d["by"]
        self.bz1 = d["bz1"]
        self.Wuz = d["Wuz"]
        self.Wuz1 = d["Wuz1"]
        self.Wuy = d["Wuy"]
        self.Wuutilde = d["Wuutilde"]
        self.btilde = d["btilde"]

        return d

    def forward(self, xs, ys):
        ui = xs
        zi = torch.zeros_like(ys)

        for i in range(self.nhidden):
            if self.nonconvex_layersizes[i]:
                zterm = zi * torch.relu(appL(ui, self.Wuz[i], self.bz[i]))
                yterm = ys * appL(ui, self.Wuy[i], self.by[i])
                uterm = appL(ui, self.Wuz1[i], self.bz1[i])
            else:
                zterm = torch.relu(zi)
                yterm = ys
                uterm = self.bz1[i]

            zi = \
                self.g[i](
                    appL(zterm, self.Wzz[i])
                    + appL(yterm, self.Wyz[i])
                    + uterm
                )

            if i < self.nhidden - 1 and self.nonconvex_layersizes[i]:
                # no need to update ui the last time through.
                ui = self.gtilde[i](appL(ui, self.Wuutilde[i], self.btilde[i]))

        return zi

    def loss(self, x, y, labels):
        return torch.sum((self.forward(x, y) - labels) ** 2)

    def enforce_convexity(self):

        # apply param = max(0, param) = relu(param) to all parameters that need to be non-negative
        for w in self.Wzz:
            w.data.copy_(torch.relu(w.data))

    def get_convexity_regularisation_term(self):

        L2_reg = 0.0

        for w in self.Wzz:
            L2_reg += torch.sum(torch.square(torch.relu(-w.data)))

        return L2_reg


# a piecewise function x0 the changeover point from f to g
def piecewise(x0, f, g):
    def h(x):
        return \
            torch.heaviside(x0 - x, torch.zeros_like(x)) * f(x) \
            + torch.heaviside(x - x0, torch.ones_like(x)) * g(x)

    return h


# a polynomial of degree len(cs)-1 with cs as the coefficients
def poly(cs):
    def h(x):
        tot = 0
        for i in range(len(cs)):
            tot += cs[i] * x ** i
        return tot

    return h


# a quadratically interpolated leaky relu function
# with m0 the slope below zero
# and m1 the slope above one
# a quadratic of the form m0*x + (m1 - m0)/2 * x*x interpolates between them
def quad_LReLU(m0, m1):
    a = 0
    b = m0
    c = (m1 - m0) / 2
    pospart = piecewise(1, poly([a, b, c]), poly([-c, m1]))
    return piecewise(0, poly([0, m0]), pospart)


# an alternative function that is slower but more differentiable
def smooth_leaky_ReLU(a):
    sqrtpi = np.sqrt(np.pi)

    def f(x):
        return 0.5 * ((1 - a) * torch.exp(-torch.square(x)) + sqrtpi * x * (1 + torch.erf(x) + a * torch.erfc(x)))

    return f


def train(net, x, y, train_labels, learning_rate, num_epochs):
    optimizer = torch.optim.Adam(params=net.parameters(), lr=learning_rate)
    train_loss = []

    for epoch in trange(num_epochs):
        optimizer.zero_grad()
        l = net.loss(x, y, train_labels)
        l.backward()
        optimizer.step()
        net.enforce_convexity()
        train_loss.append(l.item() / train_labels.shape[0])

    print(min(train_loss), '\n', np.argmin(train_loss))
    plt.plot(np.arange(1, num_epochs + 1), train_loss, 'r-')
    plt.yscale('log')
    plt.grid()
    plt.xlabel('epoch')
    plt.ylabel('mse')
    plt.title("train loss")
    plt.show()


if __name__ == '__main__':
    torch.manual_seed(1)

    net = PICNN(nonconvex_activation=torch.nn.functional.softplus,
                convex_activation=torch.nn.functional.softplus,
                nonconvex_layersizes=[1, 3, 2],
                convex_layersizes=[2, 3, 2, 1])

    x1 = torch.linspace(-10, 10, steps=300) + torch.rand(300) - 0.5
    x2 = torch.linspace(-10, 10, steps=300) + torch.rand(300) - 0.5
    x3 = torch.linspace(0, 10, steps=300) + torch.rand(300) - 0.5
    X = [torch.tensor([np.random.choice(x1), np.random.choice(x2), np.random.choice(x3)]).unsqueeze(0) for i in range(1000)]
    X = torch.cat(X, dim=0)

    train_labels = torch.square(X[:, 0]) + torch.square(X[:, 1]) + 10 * torch.sin(X[:, 0]) + 10 * torch.sin(X[:, 1]) + X[:, 2]
    train_labels = train_labels.unsqueeze(1)
    train_x = X[:, 2].unsqueeze(1)
    train_y = X[:, :2]

    learning_rate = 0.001
    num_epochs = 8000
    seed = 100

    train(net, train_x, train_y, train_labels, learning_rate=learning_rate, num_epochs=num_epochs)
    net.save(path="PICNN_params_convexity_test")
    net.eval()

    preds_train = net(train_x, train_y)
    preds_train = preds_train.detach().numpy()
    print(r2_score(train_labels, preds_train))

    Y = torch.empty(seed, seed)
    x1 = np.linspace(-10, 10, 100)
    x2 = np.linspace(-10, 10, 100)
    x3 = np.ones_like(x1, float)
    X1, X2 = np.meshgrid(x1, x2)
    x1 = torch.tensor(x1).float()
    x2 = torch.tensor(x2).float()
    x3 = torch.tensor(x3).float()

    test_x = x3.unsqueeze(1)
    for elem in range(seed):
        test_y = [torch.tensor([X1[elem][i], X2[elem][i]]).unsqueeze(0) for i in range(X2[elem].shape[0])]
        test_y = torch.cat(test_y, dim=0)

        Y[elem, :] = net(test_x.float(), test_y.float()).squeeze(1)
    Y = Y.detach().numpy()

    plt.figure()
    ax = plt.axes(projection='3d')
    ax.plot_surface(X1, X2, Y, rstride=3, cstride=3, cmap='jet', edgecolor='black')
    ax.set_xlabel('x1')
    ax.set_ylabel('x2')
    ax.set_zlabel('y')
    ax.contour(X1, X2, Y, zdir='z', offset=-50, cmap='jet')
    ax.set_zlim(-50, 200)
    ax.set_xlim(-10, 10)
    ax.set_ylim(-10, 10)
    plt.show()

    plt.figure()
    plt.contour(X1, X2, Y)
    plt.xlabel('x1')
    plt.ylabel('x2')
    plt.show()

