from pathlib import Path
import matplotlib.pyplot as plt
import numpy as np
import torch
from torch import nn
from tqdm import tqdm

from cooling_load_pred.RNN import RNNModel
from cooling_load_pred.utils import SeqDataLoader


def train(net, train_iter, lr, num_epochs, device):
    loss = nn.MSELoss()
    updater = torch.optim.Adam(net.parameters(), lr=lr)
    train_loss = []
    for epoch in tqdm(range(num_epochs)):
        batch_loss = []
        for X, Y in train_iter:
            # 如果是初始状态，那么要在batch开始的时候进行状态初始化
            state = net.begin_state(batch_size=X.shape[0], device=device)
            y = Y.T.reshape(-1)
            # X, y = X.to(device), y.to(device)
            y_hat, state = net(X, state)
            # y_hat = y_hat[:, -1, :]
            l = loss(y_hat.reshape(-1), y.float())
            batch_loss.append(l.item())
            updater.zero_grad()
            l.backward()
            updater.step()

        print('Epoch [{}/{}], Loss: {:.4f}'.format(epoch + 1, num_epochs, np.mean(batch_loss)))
        train_loss.append(np.mean(batch_loss))

    # fig, axes = plt.subplots(1, 1, figsize=(5, 5), constrained_layout=True)
    # axes.plot(np.arange(len(train_loss)), train_loss, "b-", linewidth=0.8)
    # axes.set_xlim(0, len(train_loss))
    # axes.set_title("Train loss")
    # plt.show()


def predict(X, num_pred, net, x_norm_scalar, y_norm_scalar, device):
    inputs = X.copy()
    # 如果是对单次输入进行预测，输出为1条预测值；若是多条输入进行预测，因为最后一个输入的预测值没有真实值对比，因此维度要减预测维度
    outputs = np.empty(inputs.shape[0] - num_pred)
    state = net.begin_state(batch_size=1, device=device)
    # 预热期
    prefix = torch.from_numpy(x_norm_scalar.transform(inputs[:10, :]))
    for k in range(prefix.shape[0]):
        _, state = net(prefix[k, :].reshape((1, 1, -1)), state)
    # 预测
    for i in range(outputs.shape[0]):
        multi_step = []
        y_hat = None
        for j in range(num_pred):
            if j > 0:
                multi_inputs = inputs[i + j, :].copy()
                multi_inputs[-1] = y_hat
                multi_inputs[-2] = inputs[i, -2].copy()
                multi_inputs = torch.from_numpy(x_norm_scalar.transform(multi_inputs.reshape(1, -1)))
            else:
                multi_inputs = torch.from_numpy(x_norm_scalar.transform(inputs[i, :].reshape(1, -1)))
            y_norm, state = net(multi_inputs.reshape((1, 1, -1)), state)
            y_hat = y_norm_scalar.inverse_transform(y_norm.detach().numpy().reshape(-1, 1)).reshape(-1)
            multi_step.append(y_hat)
        outputs[i] = multi_step[-1]
    return outputs


if __name__ == '__main__':
    torch.manual_seed(3407)  # torch.manual_seed(3407) is all you need!
    is_cl = True

    batch_size, num_steps = 1, 24
    path = str(Path(__file__).resolve().parents[1] / 'data/荣军医院/rongjun_cooling_data.csv')
    train_iter = SeqDataLoader(path, batch_size, num_steps, is_cl)

    lr, num_epochs = 0.005, 200
    input_size, num_hiddens, device = 8, 128, torch.device('cpu')
    gru_layer = nn.GRU(input_size, num_hiddens, num_layers=1, batch_first=True)
    lstm_layer = nn.LSTM(input_size, num_hiddens, num_layers=1, batch_first=True)
    model = RNNModel(lstm_layer)
    train(model, train_iter, lr, num_epochs, device)
    #
    model.save(filepath=str(Path(__file__).resolve().parent / 'model') + '/', is_cl=is_cl)
    # torch.save(train_iter.x_norm_scalar, str(Path(__file__).resolve().parent / 'scalar' / 'x_norm_scalar.pkl'))
    # torch.save(train_iter.y_norm_scalar, str(Path(__file__).resolve().parent / 'scalar' / 'y_norm_scalar.pkl'))
