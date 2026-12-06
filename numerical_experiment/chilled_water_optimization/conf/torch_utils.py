import torch


def get_flow(b, omega, H):
    delta = torch.square(b[1] * omega) - 4 * b[0] * (b[2] * torch.square(omega) - H)
    flow = 0 if delta < 0 else (-b[0] * omega - torch.sqrt(delta)) / (2 * b[0])
    return flow, delta


def get_eta(b, omega, H):
    flow, delta = get_flow(b, omega, H)
    return b[3] * torch.square(flow / omega) + b[4] * (flow / omega) + b[5], flow, delta


def pump_power_calc(param, omega, H):
    rho = 1000
    g = 9.8
    item_power = torch.empty(param.shape[0])
    for i in range(param.shape[0]):
        eta, flow, delta = get_eta(param[i], omega[i], H)
        power = 0 if delta < 0 else rho * g * H * flow / (1000 * 3600 * eta)
        item_power[i] = power
    return torch.sum(item_power)
