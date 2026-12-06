import torch
import time


class SGD(object):
    def __init__(self, func, grad, seed, precision=1E-5, max_iter=2000):
        self.seed = seed
        self.func = func
        self.grad = grad
        self.prec = precision
        self.max_iter = max_iter

        self.path = None
        self.time = time.time()
        # self.solve()

    def solve(self):
        x_curr = self.seed.detach().clone().requires_grad_(True)
        val_curr = self.func(x_curr)
        self.path = [float(val_curr.detach().cpu())]

        omega = 1
        for _ in range(self.max_iter):
            if omega <= self.prec:
                self.time = time.time() - self.time
                return x_curr, val_curr

            x_delta = omega * self.grad(x_curr)
            if not torch.isfinite(x_delta).all():
                self.time = time.time() - self.time
                return x_curr, val_curr

            x_next = (x_curr - x_delta).detach().clone().requires_grad_(True)
            val_next = self.func(x_next)
            if not torch.isfinite(val_next).all():
                self.time = time.time() - self.time
                return x_curr, val_curr

            if torch.abs(val_next - val_curr) < self.prec:
                # print("Solution:\n{}".format(x_curr.flatten()))
                # print("JVal: {}".format(val_curr))
                self.time = time.time() - self.time
                return x_curr, val_curr

            if val_next < val_curr:
                x_curr = x_next
                val_curr = val_next
                omega *= 1.2
            else:
                omega *= 0.5

            self.path.append(float(val_curr.detach().cpu()))

        # print("Solution:\n{}".format(x_curr.flatten()))
        # print("JVal: {}".format(val_curr))
        self.time = time.time() - self.time
        return x_curr, val_curr
