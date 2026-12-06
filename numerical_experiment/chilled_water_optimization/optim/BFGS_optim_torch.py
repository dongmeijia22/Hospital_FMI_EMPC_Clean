import torch
import numpy
from matplotlib import pyplot as plt


def func(X):
    func_val = 5 * X[0, 0] ** 2 + 2 * X[1, 0] ** 2 + 3 * X[0, 0] - 10 * X[1, 0] + 4
    return func_val


def grad(X):
    grad_val = torch.autograd.grad(func(X), X)
    return grad_val[0]


class BFGS(object):

    def __init__(self, __func=func, __grad=grad, __seed=None, __epsilon=1.e-3, __maxIter=400):
        self.__func = __func
        self.__grad = __grad
        self.__seed = __seed
        self.__epsilon = __epsilon
        self.__maxIter = __maxIter

        self.__xPath = list()
        self.__fPath = list()
        self.__gPath = list()

    def solve(self):
        self.__init_path()

        xCurr = self.__init_seed(self.__seed)
        fCurr = self.__func(xCurr)
        gCurr = self.__grad(xCurr)
        HCurr = self.__init_H(xCurr.shape[0])

        self.__save_path(xCurr, fCurr, gCurr)

        for epoch in range(self.__maxIter):
            if self.__is_converged(gCurr):
                # self.__print_MSG()
                return xCurr, fCurr
                # break

            dCurr = -torch.matmul(HCurr, gCurr)
            alpha = self.__calc_alpha_by_ArmijoRule(xCurr, fCurr, gCurr, dCurr)
            sCurr = alpha * dCurr

            xNext = xCurr + sCurr
            fNext = self.__func(xNext)
            gNext = self.__grad(xNext)
            HNext = self.__update_D_by_BFGS(xCurr, gCurr, xNext, gNext, HCurr)

            if HNext is not None:
                xCurr, fCurr, gCurr, HCurr = xNext, fNext, gNext, HNext
                self.__save_path(xCurr, fCurr, gCurr)
            else:
                # self.__print_MSG()
                return xCurr, fCurr
                # self.show()
                # break
        else:
            if self.__is_converged(gCurr):
                # self.__print_MSG()
                return xCurr, fCurr
            else:
                # print("BFGS not converged after {} steps!".format(self.__maxIter))
                # self.__print_MSG()
                return xCurr, fCurr

    def show(self):
        if not self.__xPath:
            self.solve()

        plt.plot(numpy.arange(len(self.__fPath)), self.__fPath, "k.", markersize=1)
        plt.plot(0, self.__fPath[0], "go", label="starting point")
        plt.plot(len(self.__fPath) - 1, self.__fPath[-1], "r*", label="solution")
        plt.show()

    def get_solu(self):
        return len(self.__xPath) - 1, self.__xPath[-1], self.__fPath[-1], self.__gPath[-1], self.__xPath, self.__fPath, self.__gPath

    def __print_MSG(self):
        print("Iteration steps: {}".format(len(self.__xPath) - 1))
        print("Seed: {}".format(self.__xPath[0]))
        print("Solution: {}".format(self.__xPath[-1]))
        print("Gradient: {}".format(self.__gPath[-1]))
        print("Optimum: {}".format(self.__fPath[-1]))

    def __calc_alpha_by_ArmijoRule(self, xCurr, fCurr, gCurr, dCurr, sigma=0.2, beta=0.5):
        m = 0
        alpha = beta ** m
        xNext = xCurr + alpha * dCurr
        fNext = self.__func(xNext)

        while m < 20:
            if fNext <= fCurr + sigma * alpha * torch.matmul(gCurr.T, dCurr):
                break

            m += 1
            alpha = beta ** m
            xNext = xCurr + alpha * dCurr
            fNext = self.__func(xNext)

        return alpha

    def __update_D_by_BFGS(self, xCurr, gCurr, xNext, gNext, HCurr):
        xk = xNext - xCurr
        gk = gNext - gCurr

        if torch.norm(xk) > 1.e-10:
            vk = xk / torch.matmul(xk.T, gk) - torch.matmul(HCurr, gk) / torch.matmul(gk.T, torch.matmul(HCurr, gk))
            rk = torch.matmul(torch.matmul(gk.T, HCurr), gk)

            term1 = - torch.matmul(torch.matmul(torch.matmul(HCurr, gk), gk.T), HCurr) / rk
            term2 = torch.matmul(xk, xk.T) / torch.matmul(xk.T, gk)
            term3 = rk * torch.matmul(vk, vk.T)

            HNext = HCurr + term1 + term2 + term3
            return HNext
        else:
            return None

    def __is_converged(self, gCurr):
        if torch.linalg.norm(gCurr) <= self.__epsilon:
            return True
        return False

    def __init_seed(self, seed):
        if seed is None:
            seed = torch.rand(2, 1, dtype=torch.float64)
            seed.requires_grad = True
            return seed
        return seed

    def __init_H(self, n):
        return torch.eye(n, dtype=torch.float64)

    def __init_path(self):
        self.__xPath.clear()
        self.__fPath.clear()

    def __save_path(self, xCurr, fCurr, gCurr):
        self.__xPath.append(xCurr.tolist())
        self.__fPath.append(fCurr.item())
        self.__gPath.append(gCurr.tolist())


if __name__ == "__main__":
    obj = BFGS()
    obj.solve()
    obj.show()
