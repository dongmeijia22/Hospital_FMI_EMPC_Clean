import torch


def solve(capacity, constraint):
    dim = capacity.shape[0]
    seq = [0] * dim
    plr = [0] * dim
    i = dim - 1
    while constraint > torch.sum(capacity[i:dim]):
        i -= 1
        if i < 0:
            raise ValueError("约束不合法")

    seq[i:dim] = [1] * (dim - i)
    plr[i:dim] = [(constraint / torch.sum(capacity[i:dim])).tolist()] * (dim - i)

    return seq, plr
