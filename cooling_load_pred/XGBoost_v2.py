from pathlib import Path
import pickle

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import torch
from sklearn.metrics import r2_score, mean_absolute_error, mean_absolute_percentage_error, mean_squared_error
from sklearn.model_selection import cross_val_score, TimeSeriesSplit, GridSearchCV
from sklearn.preprocessing import MinMaxScaler
from xgboost import XGBRegressor
import xgboost


def normalize(train_x, train_y, test_x, test_y, val_x, val_y, is_cl):
    x_norm_scalar = MinMaxScaler()
    y_norm_scalar = MinMaxScaler()
    train_x_norm = x_norm_scalar.fit_transform(train_x)
    train_y_norm = y_norm_scalar.fit_transform(train_y.reshape(-1, 1))

    def norm(x, y, x_scalar, y_scalar):
        x_norm = x_scalar.transform(x)
        y_norm = y_scalar.transform(y.reshape(-1, 1))
        return x_norm, y_norm

    test_x_norm, test_y_norm = norm(test_x, test_y, x_norm_scalar, y_norm_scalar)
    val_x_norm, val_y_norm = norm(val_x, val_y, x_norm_scalar, y_norm_scalar)

    if is_cl:
        torch.save(x_norm_scalar, str(Path(__file__).resolve().parent / 'scalar' / 'x_norm_scalar_cl_ens.pkl'))
        torch.save(y_norm_scalar, str(Path(__file__).resolve().parent / 'scalar' / 'y_norm_scalar_cl_ens.pkl'))
    else:
        torch.save(x_norm_scalar, str(Path(__file__).resolve().parent / 'scalar' / 'x_norm_scalar_t_ens.pkl'))
        torch.save(y_norm_scalar, str(Path(__file__).resolve().parent / 'scalar' / 'y_norm_scalar_t_ens.pkl'))

    return train_x_norm, train_y_norm, test_x_norm, test_y_norm, val_x_norm, val_y_norm


def prepareData(data, lag_start, lag_end, is_cl):
    if is_cl:
        target = pd.DataFrame(data.copy()).loc[:, ['Total']]
        raw_features = data[['Week of month', 'Day of week', 'Hour', 'is_weekend', 'Ta', 'RH', 'Tchi']]
        for i in range(lag_start, lag_end):
            target["lag_{}".format(i)] = target.Total.shift(i)
        inputs = pd.concat((target, raw_features), axis=1)

        y = target.dropna().Total.to_numpy()
        X = inputs.dropna().drop(columns=['Total']).to_numpy()
    else:
        target = pd.DataFrame(data.copy()).loc[:, ['Tchi']]
        raw_features = data[['Week of month', 'Day of week', 'Hour', 'is_weekend', 'Ta', 'RH', 'Total']]
        for i in range(lag_start, lag_end):
            target["lag_{}".format(i)] = target.Tchi.shift(i)
        inputs = pd.concat((target, raw_features), axis=1)

        y = target.dropna().Tchi.to_numpy()
        X = inputs.dropna().drop(columns=['Tchi']).to_numpy()

    train_X = X[:int(len(X) * 0.6)]  # 前60%作为训练集
    train_y = y[:int(len(X) * 0.6)]
    test_X = X[int(len(X) * 0.6):int(len(X) * 0.8)]  # 20%作为测试集
    test_y = y[int(len(X) * 0.6):int(len(X) * 0.8)]
    val_X = X[int(len(X) * 0.8):len(X)]  # 最后剩下的20%作为校验集
    val_y = y[int(len(X) * 0.8):len(X)]

    return train_X, train_y, test_X, test_y, val_X, val_y


def display_results(model, x_norm_train, y_train, x_norm_test, y_test, y_norm_scalar, plot_intervals=True, scale=1.96):
    def sub_plot(x_norm, y, axis, title):
        pred = model.predict(x_norm)
        pred = y_norm_scalar.inverse_transform(pred.reshape(-1, 1))
        label = y

        axis.plot(np.arange(label.shape[0]), label, "b-", linewidth=0.8)
        axis.plot(np.arange(label.shape[0]), pred, "r-", linewidth=0.8)
        axis.set_xlim(0, label.shape[0])
        axis.legend(labels=('Ture values', 'Predict values'), loc='upper left')
        axis.set_title(title + ' set ' + '1-step prediction')

        print('R2 of rearranged ' + title + ' set: %.2f' % r2_score(label, pred))
        print('MSE of rearranged ' + title + ' set: %.2f' % mean_squared_error(label, pred))
        print('MAE of rearranged ' + title + ' set: %.2f' % mean_absolute_error(label, pred))
        print('MAPE of rearranged ' + title + ' set: %.2f' % mean_absolute_percentage_error(label, pred))

        if plot_intervals:
            cv = cross_val_score(model, x_norm, label, scoring="neg_mean_squared_error")
            deviation = np.sqrt(cv.std())

            lower = pred - (scale * deviation)
            upper = pred + (scale * deviation)

            axis.plot(lower, "r--", label="upper bond / lower bond", alpha=0.5, linewidth=0.8)
            axis.plot(upper, "r--", alpha=0.5, linewidth=0.8)

    fig, axes = plt.subplots(2, 1, figsize=(15, 6), constrained_layout=True)
    plot_iter = (('Train', x_norm_train, y_train, axes[0]), ('Test', x_norm_test, y_test, axes[1]))
    for title, x_norm, y, axis in plot_iter:
        sub_plot(x_norm, y, axis, title)

    plt.show()


def xgb_predict(model, X, num_pred, x_norm_scalar, y_norm_scalar, lag_start=1, lag_end=24):
    inputs = X.copy()
    outputs = np.empty(inputs.shape[0] - num_pred + 1)
    for i in range(outputs.shape[0]):
        multi_inputs = None
        multi_step = []
        y_hat = None
        for j in range(num_pred):
            if j > 0:
                multi_inputs[lag_start:lag_end - 1] = multi_inputs[:lag_end - 2]
                multi_inputs[0] = y_hat
                multi_inputs[lag_end - 1:-1] = inputs[i + j, lag_end - 1:-1]
            else:
                multi_inputs = inputs[i, :].copy()
            y_norm = model.predict(x_norm_scalar.transform(multi_inputs[np.newaxis, :]))
            y_hat = y_norm_scalar.inverse_transform(y_norm.reshape(-1, 1))
            multi_step.append(y_hat)
        outputs[i] = multi_step[-1]
    return outputs


if __name__ == '__main__':
    path = str(Path(__file__).resolve().parents[1] / 'data/荣军医院/rongjun_cooling_data.csv')
    data_set = pd.read_csv(path)
    tscv = TimeSeriesSplit(n_splits=5)
    train_x, train_y, test_x, test_y, val_x, val_y = prepareData(data=data_set, lag_start=1, lag_end=24, is_cl=True)

    train_x_norm, train_y_norm, test_x_norm, test_y_norm, val_x_norm, val_y_norm = (
        normalize(train_x, train_y, test_x, test_y, val_x, val_y, is_cl=True))

    xgb = XGBRegressor(learning_rate=0.05, max_depth=5, n_estimators=200)
    xgb.fit(train_x_norm, train_y_norm)
    xgboost.plot_importance(xgb)
    plt.show()

    # 保存模型
    # with open(str(Path(__file__).resolve().parent / 'model' / 'XGBoost.pickle'), 'wb') as f:
    #     pickle.dump(xgb, f)

    # x_norm_scalar = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'x_norm_scalar_xgb.pkl'))
    # y_norm_scalar = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'y_norm_scalar_xgb.pkl'))
    #
    # multi_pred = xgb_predict(xgb, test_x, 4, 1, 24, x_norm_scalar, y_norm_scalar)
    #
    # display_results(xgb, train_x_norm, train_y, test_x_norm, test_y, y_norm_scalar)
