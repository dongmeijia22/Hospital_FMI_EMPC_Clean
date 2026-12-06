from pathlib import Path
import pickle
from datetime import datetime

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import torch
from sklearn.ensemble import AdaBoostRegressor
from sklearn.metrics import r2_score, mean_absolute_error, mean_absolute_percentage_error, mean_squared_error
from xgboost import XGBRegressor

from cooling_load_pred.XGBoost_v2 import xgb_predict, prepareData
from src.utils import load_ttf
from cooling_load_pred.train_pipeline import predict
from cooling_load_pred.utils import SeqDataLoader


def dual_plot(axis, label, pred, title, num_pred):
    axis.plot(np.arange(label.shape[0]), label, "b-", linewidth=0.8)
    axis.plot(np.arange(label.shape[0]), pred, "r-", linewidth=0.8)
    axis.set_xlim(0, label.shape[0])
    axis.legend(labels=('Ture values', 'Predict values'), loc='upper left')
    axis.set_title(title + ' set ' + str(num_pred) + '-step prediction')

    print('R2 of rearranged ' + title + ' set: %.2f' % r2_score(label, pred))
    print('MSE of rearranged ' + title + ' set: %.2f' % mean_squared_error(label, pred))
    print('MAE of rearranged ' + title + ' set: %.2f' % mean_absolute_error(label, pred))
    print('MAPE of rearranged ' + title + ' set: %.2f' % mean_absolute_percentage_error(label, pred))


def display_rnn(title, real_data, axis, model, x_norm_scalar, y_norm_scalar, num_pred, device):
    pred = predict(real_data, num_pred, model, x_norm_scalar, y_norm_scalar, device)
    label = real_data[:, -1].reshape(-1)[num_pred:]

    dual_plot(axis, label, pred, title, num_pred)

    return np.vstack((label, pred))


def display_xgb(title, y_pred, y, num_pred, axis):
    pred = y_pred
    label = y[num_pred - 1:]
    dual_plot(axis, label, pred, title, num_pred)

    return np.vstack((label, pred))


def rnn_prediction(train_set, test_set, model, x_norm_scalar, y_norm_scalar, num_pred, device, is_cl):
    """
    多步预测
    :param train_set: 训练集 ndarray
    :param test_set: 测试集 ndarray
    :param model: 时序模型
    :param x_norm_scalar: 输入数据归一化规则
    :param y_norm_scalar: 输出数据归一化规则
    :param num_pred: 预测步长
    :param device: cpu
    :return:
    """
    train_norm, test_norm = x_norm_scalar.transform(train_set), x_norm_scalar.transform(test_set)

    if isinstance(model.rnn, torch.nn.GRU):
        NN = 'GRU'
    elif isinstance(model.rnn, torch.nn.LSTM):
        NN = 'LSTM'
    else:
        raise NotImplementedError

    print('\n' + NN + ' ' + str(num_pred) + '-step prediction:')
    fig, axes = plt.subplots(2, 1, figsize=(15, 6), constrained_layout=True)
    plot_iter = ((NN + '-Train', train_set, axes[0]), (NN + '-Test', test_set, axes[1]))
    for title, real, axis in plot_iter:
        results = display_rnn(title, real, axis, model, x_norm_scalar, y_norm_scalar, num_pred, device)
        if is_cl:
            np.save(str(Path(__file__).resolve().parent / 'results') + '/' + title + '-' + 'CL' + '-' + str(num_pred) + '.npy', results)
        else:
            np.save(str(Path(__file__).resolve().parent / 'results') + '/' + title + '-' + 'T' + '-' + str(num_pred) + '.npy', results)

    plt.show()


def ens_prediction(model, train_X, test_X, train_y, test_y, lag_start, lag_end, x_norm_scalar, y_norm_scalar, num_pred,
                   is_cl):
    predict = lambda X: xgb_predict(model, X, num_pred, x_norm_scalar, y_norm_scalar, lag_start, lag_end)

    if isinstance(model, XGBRegressor):
        title = 'XGBoost'
    elif isinstance(model, AdaBoostRegressor):
        title = 'AdaBoost'
    else:
        raise NotImplementedError

    print(f'\n{title} ' + str(num_pred) + '-step prediction:')
    fig, axes = plt.subplots(2, 1, figsize=(15, 6), constrained_layout=True)
    train_y_pred = predict(train_X)
    test_y_pred = predict(test_X)
    plot_iter = (
        (title + '-Train', train_y_pred, train_y, axes[0]), (title + '-Test', test_y_pred, test_y, axes[1]))
    for title, y_pred, y, axis in plot_iter:
        results = display_xgb(title, y_pred, y, num_pred, axis)
        if is_cl:
            np.save(str(Path(__file__).resolve().parent / 'results') + '/' + title + '-' + 'CL' + '-' + str(num_pred) + '.npy', results)
        else:
            np.save(str(Path(__file__).resolve().parent / 'results') + '/' + title + '-' + 'T' + '-' + str(num_pred) + '.npy', results)

    plt.show()


def meta_load(path, model, is_cl):
    """载入数据集、模型、归一化规则"""
    if model == 'GRU' or model == 'LSTM':
        data_iter = SeqDataLoader(path, 1, 24, is_cl)
        train_set, val_set, test_set = data_iter.train_set, data_iter.val_set, data_iter.test_set

        if is_cl:
            x_scalar_rnn = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'x_norm_scalar_cl_rnn.pkl'))
            y_scalar_rnn = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'y_norm_scalar_cl_rnn.pkl'))
            if model == 'GRU':
                rnn = torch.load(str(Path(__file__).resolve().parent / 'model' / 'GRU_CL.pkl'))
            else:
                rnn = torch.load(str(Path(__file__).resolve().parent / 'model' / 'LSTM_CL.pkl'))
        else:
            x_scalar_rnn = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'x_norm_scalar_t_rnn.pkl'))
            y_scalar_rnn = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'y_norm_scalar_t_rnn.pkl'))
            if model == 'GRU':
                rnn = torch.load(str(Path(__file__).resolve().parent / 'model' / 'GRU_T.pkl'))
            else:
                rnn = torch.load(str(Path(__file__).resolve().parent / 'model' / 'LSTM_T.pkl'))

        return train_set, test_set, rnn, x_scalar_rnn, y_scalar_rnn
    else:
        data_set = pd.read_csv(path)
        train_x, train_y, test_x, test_y, val_x, val_y = prepareData(data=data_set, lag_start=1, lag_end=24,
                                                                     is_cl=is_cl)
        if is_cl:
            x_scalar_ens = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'x_norm_scalar_cl_ens.pkl'))
            y_scalar_ens = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'y_norm_scalar_cl_ens.pkl'))
            if model == 'XGB':
                with open(str(Path(__file__).resolve().parent / 'model' / 'XGB_CL.pickle'), 'rb') as f:
                    ens = pickle.load(f)
            else:
                with open(str(Path(__file__).resolve().parent / 'model' / 'ADA_CL.pickle'), 'rb') as f:
                    ens = pickle.load(f)
        else:
            x_scalar_ens = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'x_norm_scalar_t_ens.pkl'))
            y_scalar_ens = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'y_norm_scalar_t_ens.pkl'))
            if model == 'XGB':
                with open(str(Path(__file__).resolve().parent / 'model' / 'XGB_T.pickle'), 'rb') as f:
                    ens = pickle.load(f)
            else:
                with open(str(Path(__file__).resolve().parent / 'model' / 'ADA_T.pickle'), 'rb') as f:
                    ens = pickle.load(f)

        return train_x, train_y, test_x, test_y, ens, x_scalar_ens, y_scalar_ens


def get_timeline(path):
    timeline = []
    pd_timeline = pd.read_excel(path + 'prediction_results.xlsx', sheet_name='1-step(CL)')['时间'].values
    for np_time in pd_timeline:
        py_time = datetime.utcfromtimestamp(int(np_time.astype(datetime) / 1000000000))
        time_tick = f'{py_time.month}.{py_time.day} {py_time.hour}:{py_time.minute}' if py_time.minute != 0 \
            else f'{py_time.month}.{py_time.day} {py_time.hour}:{py_time.minute}0'

        timeline.append(time_tick)

    two_step_timeline = timeline[1:]
    four_step_timeline = timeline[3:]
    eight_step_timeline = timeline[7:]

    return timeline, two_step_timeline, four_step_timeline, eight_step_timeline


def nozeros_eval(data, title):
    indices = np.where(data < 50)[1]
    data = np.delete(data, indices, axis=1)
    print('------------------- GRU -------------------')
    print('R2 of rearranged ' + title + ': %.2f' % r2_score(data[0, :], data[1, :]))
    print('RMSE of rearranged ' + title + ': %.2f' % np.sqrt(mean_squared_error(data[0, :], data[1, :])))
    print('MAE of rearranged ' + title + ': %.2f' % mean_absolute_error(data[0, :], data[1, :]))
    print('MAPE of rearranged ' + title + ': %.2f' % mean_absolute_percentage_error(data[0, :], data[1, :]))
    print('------------------- LSTM -------------------')
    print('R2 of rearranged ' + title + ': %.2f' % r2_score(data[0, :], data[2, :]))
    print('RMSE of rearranged ' + title + ': %.2f' % np.sqrt(mean_squared_error(data[0, :], data[2, :])))
    print('MAE of rearranged ' + title + ': %.2f' % mean_absolute_error(data[0, :], data[2, :]))
    print('MAPE of rearranged ' + title + ': %.2f' % mean_absolute_percentage_error(data[0, :], data[2, :]))
    print('------------------- XGBoost -------------------')
    print('R2 of rearranged ' + title + ': %.2f' % r2_score(data[0, :], data[3, :]))
    print('RMSE of rearranged ' + title + ': %.2f' % np.sqrt(mean_squared_error(data[0, :], data[3, :])))
    print('MAE of rearranged ' + title + ': %.2f' % mean_absolute_error(data[0, :], data[3, :]))
    print('MAPE of rearranged ' + title + ': %.2f' % mean_absolute_percentage_error(data[0, :], data[3, :]))
    print('------------------- AdaBoost -------------------')
    print('R2 of rearranged ' + title + ': %.2f' % r2_score(data[0, :], data[4, :]))
    print('RMSE of rearranged ' + title + ': %.2f' % np.sqrt(mean_squared_error(data[0, :], data[4, :])))
    print('MAE of rearranged ' + title + ': %.2f' % mean_absolute_error(data[0, :], data[4, :]))
    print('MAPE of rearranged ' + title + ': %.2f' % mean_absolute_percentage_error(data[0, :], data[4, :]))


class PredictTest:
    def __init__(self, is_cl, path=str(Path(__file__).resolve().parent / 'results') + '/'):
        self.is_cl = is_cl
        mk = 'CL' if self.is_cl else 'T'
        # self.GRU_1, self.GRU_2, self.GRU_4, self.GRU_8 = \
        #     [np.load(path + 'GRU-Test-' + mk + '-' + str(2 ** i) + '.npy')[:, 9:] for i in range(4)]
        # self.LSTM_1, self.LSTM_2, self.LSTM_4, self.LSTM_8 = \
        #     [np.load(path + 'LSTM-Test-' + mk + '-' + str(2 ** i) + '.npy')[:, 9:] for i in range(4)]
        # self.XGB_1, self.XGB_2, self.XGB_4, self.XGB_8 = \
        #     [np.load(path + 'XGBoost-Test-' + mk + '-' + str(2 ** i) + '.npy')[:, :-5] for i in range(4)]
        # self.ADA_1, self.ADA_2, self.ADA_4, self.ADA_8 = \
        #     [np.load(path + 'AdaBoost-Test-' + mk + '-' + str(2 ** i) + '.npy')[:, :-5] for i in range(4)]
        self.GRU_1, self.GRU_2, self.GRU_3, self.GRU_4 = \
            [np.load(path + 'GRU-Test-' + mk + '-' + str(i + 1) + '.npy')[:, 9:] for i in range(4)]
        self.LSTM_1, self.LSTM_2, self.LSTM_3, self.LSTM_4 = \
            [np.load(path + 'LSTM-Test-' + mk + '-' + str(i + 1) + '.npy')[:, 9:] for i in range(4)]
        self.XGB_1, self.XGB_2, self.XGB_3, self.XGB_4 = \
            [np.load(path + 'XGBoost-Test-' + mk + '-' + str(i + 1) + '.npy')[:, :-5] for i in range(4)]
        self.ADA_1, self.ADA_2, self.ADA_3, self.ADA_4 = \
            [np.load(path + 'AdaBoost-Test-' + mk + '-' + str(i + 1) + '.npy')[:, :-5] for i in range(4)]
        # self.one_step = np.vstack((self.GRU_1, self.LSTM_1[1, :], self.XGB_1[1, :], self.ADA_1[1, :]))
        # self.two_step = np.vstack((self.GRU_2, self.LSTM_2[1, :], self.XGB_2[1, :], self.ADA_2[1, :]))
        # self.four_step = np.vstack((self.GRU_4, self.LSTM_4[1, :], self.XGB_4[1, :], self.ADA_4[1, :]))
        # self.eight_step = np.vstack((self.GRU_8, self.LSTM_8[1, :], self.XGB_8[1, :], self.ADA_8[1, :]))
        self.one_step = np.vstack((self.GRU_1, self.LSTM_1[1, :], self.XGB_1[1, :], self.ADA_1[1, :]))
        self.two_step = np.vstack((self.GRU_2, self.LSTM_2[1, :], self.XGB_2[1, :], self.ADA_2[1, :]))
        self.four_step = np.vstack((self.GRU_3, self.LSTM_3[1, :], self.XGB_3[1, :], self.ADA_3[1, :]))
        self.eight_step = np.vstack((self.GRU_4, self.LSTM_4[1, :], self.XGB_4[1, :], self.ADA_4[1, :]))
        self.one_step_time, self.two_step_time, self.four_step_time, self.eight_step_time = get_timeline(path)

        # nozeros_eval(self.one_step, '1-step')
        # nozeros_eval(self.two_step, '2-step')
        # nozeros_eval(self.four_step, '3-step')
        # nozeros_eval(self.eight_step, '4-step')

    def quad_plot_for_multi_step_pred(self):
        fig, axes = plt.subplots(4, 1, figsize=(10, 8), layout="constrained")

        def pin_statistics(ax, data_set):
            if self.is_cl:
                # 去掉0值
                indices = np.where(data_set < 50)[1]
                data_set = np.delete(data_set, indices, axis=1)
            GRU = '%.2f' % r2_score(data_set[0, :], data_set[1, :])
            LSTM = '%.2f' % r2_score(data_set[0, :], data_set[2, :])
            XGB = '%.2f' % r2_score(data_set[0, :], data_set[3, :])
            ADA = '%.2f' % r2_score(data_set[0, :], data_set[4, :])

            label = r'$R^2$: GRU/LSTM/XGBoost/AdaBoost - ' + GRU + '/' + LSTM + '/' + XGB + '/' + ADA
            ax.text(0.02, 0.80, label, transform=ax.transAxes, fontweight='bold',
                    bbox=dict(boxstyle='round', facecolor='white', alpha=0.8))

        def curve_plot(axis, multi_step, time, title):
            axis.tick_params(axis='x', which='both', direction='in')  # x轴刻度线向内
            axis.tick_params(axis='y', which='both', direction='in')  # y轴刻度线向内
            horizon = np.arange(multi_step.shape[1])
            cmap = plt.get_cmap('GnBu').reversed() if self.is_cl else plt.get_cmap('Oranges').reversed()
            alpha = 0.6 if is_cl else 1
            axis.imshow(horizon.reshape(-1, 1), origin='lower', aspect='auto', cmap=cmap, alpha=alpha,
                        extent=[np.min(horizon), np.max(horizon), 0, np.max(multi_step[0, :])])
            axis.fill_between(horizon, multi_step[0, :], np.max(multi_step[0, :]), color='white')
            axis.plot(horizon, multi_step[0, :], color='black', linestyle='-', linewidth=1.0, label='Real')
            axis.plot(horizon, multi_step[1, :], color='darkred', linestyle='-', linewidth=1.0, label='GRU')
            axis.plot(horizon, multi_step[2, :], color='deeppink', linestyle='--', linewidth=1.0, label='LSTM')
            axis.plot(horizon, multi_step[3, :], color='royalblue', linestyle='-', linewidth=1.0, label='XGBoost')
            axis.plot(horizon, multi_step[4, :], color='darkblue', linestyle='--', linewidth=1.0, label='AdaBoost')

            axis.set_xlim(0, multi_step.shape[1])
            axis.set_ylim(np.min(multi_step[0, :]) * 0.9, np.max(multi_step[0, :]) * 1.2)
            axis.set_xlabel('Time')
            axis.set_ylabel('Cooling load(kW)') if self.is_cl else axis.set_ylabel(r'$t_{chi}$' + " (°C)")
            # axis.set_title(f'{2 ** title * 15} min', fontsize=10, loc='right')  # 15, 30, 60, 120
            axis.set_title(f'Prediction horizon: {(title + 1) * 15} min', fontsize=10, loc='right')  # 15, 30, 45, 60
            axis.legend(ncols=1, bbox_to_anchor=(1.0, 1))
            time_horizon = [0, 100, 200, 300, 400]
            xticks = []
            for tick in time_horizon:
                xticks.append(time[tick])
            axis.set_xticks(time_horizon, xticks)

            pin_statistics(axis, multi_step)

        index = 0
        data = [self.one_step, self.two_step, self.four_step, self.eight_step]
        date_time = [self.one_step_time, self.two_step_time, self.four_step_time, self.eight_step_time]
        for ax in axes:
            curve_plot(ax, data[index], date_time[index], index)
            index += 1

        plt.show()


if __name__ == '__main__':
    load_ttf()

    path = str(Path(__file__).resolve().parents[1] / 'data/荣军医院/rongjun_cooling_data.csv')

    # GRU model
    is_cl = False
    # device = torch.device('cpu')
    # train_set, test_set, rnn, x_scalar_rnn, y_scalar_rnn = meta_load(path, 'GRU', is_cl)
    # rnn_prediction(train_set, test_set, rnn, x_scalar_rnn, y_scalar_rnn, 1, device, is_cl)  # 15min
    # rnn_prediction(train_set, test_set, rnn, x_scalar_rnn, y_scalar_rnn, 2, device, is_cl)  # 30min
    # rnn_prediction(train_set, test_set, rnn, x_scalar_rnn, y_scalar_rnn, 3, device, is_cl)  # 60min
    # rnn_prediction(train_set, test_set, rnn, x_scalar_rnn, y_scalar_rnn, 4, device, is_cl)  # 120min
    #
    # # LSTM model
    # train_set, test_set, rnn, x_scalar_rnn, y_scalar_rnn = meta_load(path, 'LSTM', is_cl)
    # rnn_prediction(train_set, test_set, rnn, x_scalar_rnn, y_scalar_rnn, 1, device, is_cl)  # 15min
    # rnn_prediction(train_set, test_set, rnn, x_scalar_rnn, y_scalar_rnn, 2, device, is_cl)  # 30min
    # rnn_prediction(train_set, test_set, rnn, x_scalar_rnn, y_scalar_rnn, 3, device, is_cl)  # 60min
    # rnn_prediction(train_set, test_set, rnn, x_scalar_rnn, y_scalar_rnn, 4, device, is_cl)  # 120min
    #
    # # XGBoost model
    # train_x, train_y, test_x, test_y, ens, x_scalar_ens, y_scalar_ens = meta_load(path, 'XGB', is_cl)
    # ens_prediction(ens, train_x, test_x, train_y, test_y, 1, 24, x_scalar_ens, y_scalar_ens, 1, is_cl)  # 15min
    # ens_prediction(ens, train_x, test_x, train_y, test_y, 1, 24, x_scalar_ens, y_scalar_ens, 2, is_cl)  # 30min
    # ens_prediction(ens, train_x, test_x, train_y, test_y, 1, 24, x_scalar_ens, y_scalar_ens, 3, is_cl)  # 60min
    # ens_prediction(ens, train_x, test_x, train_y, test_y, 1, 24, x_scalar_ens, y_scalar_ens, 4, is_cl)  # 120min
    #
    # # AdaBoost model
    # train_x, train_y, test_x, test_y, ens, x_scalar_ens, y_scalar_ens = meta_load(path, 'ADA', is_cl)
    # ens_prediction(ens, train_x, test_x, train_y, test_y, 1, 24, x_scalar_ens, y_scalar_ens, 1, is_cl)  # 15min
    # ens_prediction(ens, train_x, test_x, train_y, test_y, 1, 24, x_scalar_ens, y_scalar_ens, 2, is_cl)  # 30min
    # ens_prediction(ens, train_x, test_x, train_y, test_y, 1, 24, x_scalar_ens, y_scalar_ens, 3, is_cl)  # 60min
    # ens_prediction(ens, train_x, test_x, train_y, test_y, 1, 24, x_scalar_ens, y_scalar_ens, 4, is_cl)  # 120min

    test_plot = PredictTest(is_cl)
    test_plot.quad_plot_for_multi_step_pred()
