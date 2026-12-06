import time

import torch
from tqdm import trange


class PSO(object):
    def __init__(self, obj, popSize=200, maxIter=100):
        self.time = time.time()

        self.obj = obj
        self.fitnessFunc = self.get_func
        self.maxIter = maxIter

        self.w = None
        self.c1 = self.c2 = 0.8
        self.maxVel = 2
        self.popSize = popSize

        self.gBest = None
        self.pBest = None
        self.gFitness = None
        self.pFitness = None
        self.fitnessList = torch.zeros(self.maxIter)
        self.gBestList = torch.zeros((self.maxIter, self.obj.dim))
        self.coolingConsList = torch.zeros(self.maxIter)
        self.flowConsList = torch.zeros(self.maxIter)

    def init_swarm(self):
        x0 = torch.empty((self.popSize, 1)).uniform_() * (self.obj.max_Tcho - self.obj.min_Tcho) + self.obj.min_Tcho
        x1 = torch.empty((self.popSize, self.obj.dim1)).uniform_() * (
                self.obj.max_PLR - self.obj.min_PLR) + self.obj.min_PLR
        x2 = torch.empty((self.popSize, self.obj.dim2)).uniform_() * (
                self.obj.max_omega - self.obj.min_omega) + self.obj.min_omega

        x = torch.cat(tensors=(x0, x1, x2), dim=1)
        v = torch.empty((self.popSize, self.obj.dim)).uniform_() * 2 * self.maxVel - self.maxVel

        self.pFitness = self.fitnessFunc(x)
        self.gFitness = torch.min(self.pFitness)
        self.fitnessList[0] = self.gFitness
        self.pBest = x
        self.gBest = x[torch.argmin(self.pFitness)]
        self.gBestList[0] = self.gBest

        return x, v

    def solve(self):
        x, v = self.init_swarm()

        for epoch in trange(self.maxIter):
            self.w = 1.2 - (1.2 - 0.1) * epoch / self.maxIter
            v = self.v_update(x, v)
            x = self.x_update(x, v)
            pFitnessUpdate = self.fitnessFunc(x)
            gFitnessUpdate = torch.min(pFitnessUpdate)

            for i in range(self.popSize):
                if self.pFitness[i] > pFitnessUpdate[i]:
                    self.pBest[i] = x[i]
                    self.pFitness[i] = pFitnessUpdate[i]

            if self.gFitness > gFitnessUpdate:
                self.gBest = x[torch.argmin(pFitnessUpdate)]
                self.gFitness = gFitnessUpdate

            self.fitnessList[epoch] = self.gFitness

        else:
            print("Solution:\n{}".format(self.gBest))
            print("JVal: {}".format(self.gFitness))
            # plt.plot(self.fitnessList.detach().numpy())
            # plt.title("cooling load: {}".format(self.gFitness))
            # plt.show()
            self.time = time.time() - self.time

            return self.gBest, self.gFitness

    def v_update(self, x, v):
        r1 = torch.rand(size=(x.shape[0], 1))
        r2 = torch.rand(size=(x.shape[0], 1))
        v = self.w * v + self.c1 * r1 * (self.pBest - x) + self.c2 * r2 * (self.gBest - x)

        v[v < -self.maxVel] = -self.maxVel
        v[v > self.maxVel] = self.maxVel

        return v

    def x_update(self, x, v):

        x = x + v

        x[:, 0][x[:, 0] < self.obj.min_Tcho] = self.obj.min_Tcho
        x[:, 0][x[:, 0] > self.obj.max_Tcho] = self.obj.max_Tcho

        x[:, 1:self.obj.dim1][x[:, 1:self.obj.dim1] < self.obj.min_PLR] = self.obj.min_PLR
        x[:, 1:self.obj.dim1][x[:, 1:self.obj.dim1] > self.obj.max_PLR] = self.obj.max_PLR

        # self.x[:, self.obj.dim1:] = reset_omega(self.obj.param, self.x[:, self.obj.dim1:], self.obj.H)
        x[:, self.obj.dim1:][x[:, self.obj.dim1:] < self.obj.min_omega] = self.obj.min_omega
        x[:, self.obj.dim1:][x[:, self.obj.dim1:] > self.obj.max_omega] = self.obj.max_omega

        return x

    def get_func(self, x):
        fitness = torch.empty(x.shape[0])
        for i in range(x.shape[0]):
            fitness[i] = self.obj.obj_func(x[i, :])
        return fitness
