from numerical_experiment.chilled_water_optimization.optim.PSO_optim_torch import PSO


class PSO_MIP(PSO):
    def __init__(self, obj):
        super().__init__(obj)

    def x_update(self, x, v):

        x = x + v

        x[:, 0][x[:, 0] < self.obj.min_Tcho] = self.obj.min_Tcho
        x[:, 0][x[:, 0] > self.obj.max_Tcho] = self.obj.max_Tcho

        x[:, 1:self.obj.dim1][x[:, 1:self.obj.dim1] < self.obj.min_PLR] = 0
        x[:, 1:self.obj.dim1][x[:, 1:self.obj.dim1] > self.obj.max_PLR] = self.obj.max_PLR

        # self.x[:, self.obj.dim1:] = reset_omega(self.obj.param, self.x[:, self.obj.dim1:], self.obj.H)
        x[:, self.obj.dim1:][x[:, self.obj.dim1:] < self.obj.min_omega] = 0
        x[:, self.obj.dim1:][x[:, self.obj.dim1:] > self.obj.max_omega] = self.obj.max_omega

        return x
