import numpy
import torch
from matplotlib import pyplot as plt


# 目标函数0阶信息
def func(X):
    funcVal = 5 * X[0, 0] ** 2 + 2 * X[1, 0] ** 2 + 3 * X[0, 0] - 10 * X[1, 0] + 4
    return funcVal


# 目标函数1阶信息
def grad(X):
    grad_x1 = 10 * X[0, 0] + 3
    grad_x2 = 4 * X[1, 0] - 10
    gradVec = torch.tensor([[grad_x1], [grad_x2]])
    return gradVec


# 定义迭代起点
def seed(n=2):
    seedVec = torch.Tensor(n, 1).uniform_(-100, 100)
    return seedVec


class Adam(object):

    def __init__(self, _func, _grad, _seed):
        """
        :param _func: 待优化目标函数
        :param _grad: 待优化目标函数之梯度
        :param _seed: 迭代起始点
        """
        self.__func = _func
        self.__grad = _grad
        self.__seed = _seed

        self.__xPath = list()
        self.__JPath = list()

    def get_solu(self, alpha=0.001, beta1=0.9, beta2=0.999, epsilon=1.e-8, zeta=1.e-6, num_iter=2000):
        """
        获取数值解
        :param alpha: 步长参数
        :param beta1: 一阶矩指数衰减率
        :param beta2: 二阶矩指数衰减率
        :param epsilon: 足够小正数
        :param zeta: 收敛判据
        :param num_iter: 最大迭代次数
        :return:
        """
        self.__init_path()

        x = self.__init_x()
        JVal = self.__calc_JVal(x)
        self.__add_path(x, JVal)
        grad = self.__calc_grad(x)
        m, v = torch.zeros_like(x), torch.zeros_like(x)
        for k in range(1, num_iter + 1):
            if self.__converged1(grad, zeta):
                self.__print_MSG(x, JVal, k)
                return x, JVal, True

            m = beta1 * m + (1 - beta1) * grad
            v = beta2 * v + (1 - beta2) * grad ** 2
            m_ = m / (1 - beta1 ** k)
            v_ = v / (1 - beta2 ** k)

            alpha_ = alpha / (torch.sqrt(v_) + epsilon)
            d = -m_
            mul = alpha_ * d
            xNew = x + mul
            JNew = self.__calc_JVal(xNew)
            self.__add_path(xNew, JNew)
            if self.__converged2(xNew - x, JNew - JVal, zeta ** 2):
                self.__print_MSG(xNew, JNew, k + 1)
                return xNew, JNew, True

            gNew = self.__calc_grad(xNew)
            x, JVal, grad = xNew, JNew, gNew
        else:
            if self.__converged1(grad, zeta):
                self.__print_MSG(x, JVal, num_iter)
                return x, JVal, True

        print("Adam not converged after {} steps!".format(num_iter))
        return x, JVal, False

    def get_path(self):
        return self.__xPath, self.__JPath

    def __print_MSG(self, x, JVal, iterCnt):
        print("Iteration steps: {}".format(iterCnt))
        print("Solution:\n{}".format(x.flatten()))
        print("JVal: {}".format(JVal))

    def __converged1(self, grad, epsilon):
        if torch.norm(grad, p=float("inf")) < epsilon:
            return True
        return False

    def __converged2(self, xDelta, JDelta, epsilon):
        val1 = torch.norm(xDelta, p=float("inf"))
        val2 = torch.abs(JDelta)
        if val1 < epsilon or val2 < epsilon:
            return True
        return False

    def __init_x(self):
        return self.__seed

    def __init_path(self):
        self.__xPath.clear()
        self.__JPath.clear()

    def __calc_JVal(self, x):
        return self.__func(x)

    def __add_path(self, x, JVal):
        self.__xPath.append(x.tolist())
        self.__JPath.append(JVal.item())

    def __calc_grad(self, x):
        return self.__grad(x)


class AdamPlot(object):

    @staticmethod
    def plot_fig(adamObj):
        x, JVal, tab = adamObj.get_solu(0.1)
        xPath, JPath = adamObj.get_path()

        plt.plot(numpy.arange(len(JPath)), JPath, "k.", markersize=1)
        plt.plot(0, JPath[0], "go", label="starting point")
        plt.plot(len(JPath) - 1, JPath[-1], "r*", label="solution")

        plt.legend()
        plt.xlabel("$iterCnt$")
        plt.ylabel("$JVal$")
        plt.show()


if __name__ == "__main__":
    adamObj = Adam(func, grad, seed())

    AdamPlot.plot_fig(adamObj)
