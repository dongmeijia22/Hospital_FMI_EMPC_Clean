from pathlib import Path
import random
import torch
import numpy as np
import pandas as pd

from sklearn.preprocessing import MinMaxScaler


def seq_data_iter_random(inputs, batch_size, num_steps):
    inputs = inputs[random.randint(0, num_steps - 1):, :]
    num_subseqs = (inputs.shape[0] - 1) // num_steps
    initial_indices = list(range(0, num_subseqs * num_steps, num_steps))
    random.shuffle(initial_indices)

    def data(pos):
        return inputs[pos:pos + num_steps, :]

    num_batches = num_subseqs // batch_size
    for i in range(0, batch_size * num_batches, batch_size):
        initial_indices_per_batch = initial_indices[i:i + batch_size]
        X = [data(j) for j in initial_indices_per_batch]
        # Y = [inputs[j + 1, -1] for j in initial_indices_per_batch]
        Y = [data(j + 1)[:, -1] for j in initial_indices_per_batch]
        yield torch.from_numpy(np.array(X)), torch.from_numpy(np.array(Y))


class SeqDataLoader:
    def __init__(self, path, batch_size, num_steps, is_cl=True, is_save=True):
        self.is_cl = is_cl
        self.train_set, self.val_set, self.test_set = self.load_data(path)
        self.train_norm, _, self.x_norm_scalar, self.y_norm_scalar = self.normalize(self.train_set, is_save)
        self.batch_size, self.num_steps = batch_size, num_steps

    def __iter__(self):
        return seq_data_iter_random(self.train_norm, self.batch_size, self.num_steps)

    def load_data(self, path):
        data_set = pd.read_csv(path)
        inputs = data_set[
            ['Week of month', 'Day of week', 'Hour', 'is_weekend', 'Ta', 'RH', 'Tchi', 'Total']]
        if not self.is_cl:
            # 将Tchi列换到最后一列
            target = inputs[['Tchi']]
            inputs = inputs.drop(['Tchi'], axis=1)
            inputs = pd.concat((inputs, target), axis=1)
        inputs = inputs.values
        train_set = inputs[:int(len(inputs) * 0.6)]  # 前60%作为线下训练集
        test_set = inputs[int(len(inputs) * 0.6):int(len(inputs) * 0.8)]  # 20%作为线下验证集
        val_set = inputs[int(len(inputs) * 0.8):len(inputs)]  # 最后剩下的20%作为测试集
        return train_set, val_set, test_set

    def normalize(self, train_set, is_save):
        x_norm_scalar = MinMaxScaler()
        y_norm_scalar = MinMaxScaler()
        x_train_numpy = x_norm_scalar.fit_transform(train_set)
        y_train_numpy = y_norm_scalar.fit_transform(train_set[:, -1].reshape(-1, 1))
        if is_save:
            if self.is_cl:
                torch.save(x_norm_scalar, str(Path(__file__).resolve().parent / 'scalar' / 'x_norm_scalar_cl_rnn.pkl'))
                torch.save(y_norm_scalar, str(Path(__file__).resolve().parent / 'scalar' / 'y_norm_scalar_cl_rnn.pkl'))
            else:
                torch.save(x_norm_scalar, str(Path(__file__).resolve().parent / 'scalar' / 'x_norm_scalar_t_rnn.pkl'))
                torch.save(y_norm_scalar, str(Path(__file__).resolve().parent / 'scalar' / 'y_norm_scalar_t_rnn.pkl'))

        return x_train_numpy, y_train_numpy, x_norm_scalar, y_norm_scalar
