from pathlib import Path
import torch
from torch import nn


class RNNModel(nn.Module):
    def __init__(self, rnn_layer, **kwargs):
        super(RNNModel, self).__init__(**kwargs)
        self.rnn = rnn_layer
        self.num_inputs = self.rnn.input_size
        self.num_hiddens = self.rnn.hidden_size
        self.num_outputs = 1
        # # 输入层归一化、隐藏层归一化
        # self.input_norm = nn.LayerNorm(self.num_inputs)
        # self.hidden_norm = nn.LayerNorm(self.num_hiddens)
        # pytorch的rnn_layer不包含输出层，只到隐藏层的输出
        if not self.rnn.bidirectional:
            self.num_directions = 1
            self.linear = nn.Linear(self.num_hiddens, self.num_outputs)
        else:
            self.num_directions = 2
            self.linear = nn.Linear(self.num_hiddens, self.num_outputs)

    def forward(self, X, state):
        X = X.to(torch.float32)
        # X = self.input_norm(X)
        Y, state = self.rnn(X, state)
        # state = self.hidden_norm(state)
        output = self.linear(Y)
        return output, state

    def begin_state(self, device, batch_size=1):
        if not isinstance(self.rnn, nn.LSTM):
            # nn.GRU以张量作为隐状态
            return torch.zeros((self.num_directions * self.rnn.num_layers, batch_size, self.num_hiddens),
                               device=device)
        else:
            # nn.LSTM以元组作为隐状态
            return (torch.zeros((self.num_directions * self.rnn.num_layers, batch_size, self.num_hiddens),
                                device=device),
                    torch.zeros((self.num_directions * self.rnn.num_layers, batch_size, self.num_hiddens),
                                device=device))

    def save(self, filepath=str(Path(__file__).resolve().parent / 'model') + '/', is_cl=True):
        if isinstance(self.rnn, nn.GRU):
            if is_cl:
                torch.save(self, filepath + 'GRU_CL.pkl')
            else:
                torch.save(self, filepath + 'GRU_T.pkl')
        elif isinstance(self.rnn, nn.LSTM):
            if is_cl:
                torch.save(self, filepath + 'LSTM_CL.pkl')
            else:
                torch.save(self, filepath + 'LSTM_T.pkl')
