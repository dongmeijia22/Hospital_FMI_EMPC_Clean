from pathlib import Path
import pandas as pd
import torch
from sklearn.ensemble import AdaBoostRegressor
from sklearn.model_selection import GridSearchCV, TimeSeriesSplit

from cooling_load_pred.XGBoost_v2 import prepareData, normalize, xgb_predict, display_results

if __name__ == '__main__':
    path = str(Path(__file__).resolve().parents[1] / 'data/荣军医院/rongjun_cooling_data.csv')
    data_set = pd.read_csv(path)
    tscv = TimeSeriesSplit(n_splits=5)
    train_x, train_y, test_x, test_y, val_x, val_y = prepareData(data=data_set, lag_start=1, lag_end=24, is_cl=False)
    is_cl = True
    train_x_norm, train_y_norm, test_x_norm, test_y_norm, val_x_norm, val_y_norm = (
        normalize(train_x, train_y, test_x, test_y, val_x, val_y, is_cl))

    ada = AdaBoostRegressor()

    n_estimators = range(50, 300, 50)
    max_depth = range(2, 10, 2)
    param_grid = dict(n_estimators=n_estimators, max_depth=max_depth)
    grid_search = GridSearchCV(ada, param_grid, scoring='neg_mean_squared_error', n_jobs=-1, cv=tscv)
    grid_result = grid_search.fit(train_x_norm, train_y_norm)

    print("Best: %f using %s" % (grid_result.best_score_, grid_result.best_params_))

    # x_norm_scalar = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'x_norm_scalar_xgb.pkl'))
    # y_norm_scalar = torch.load(str(Path(__file__).resolve().parent / 'scalar' / 'y_norm_scalar_xgb.pkl'))
    #
    # multi_pred = xgb_predict(ada, test_x, 4, x_norm_scalar, y_norm_scalar)
    #
    # display_results(ada, train_x_norm, train_y, test_x_norm, test_y, y_norm_scalar)
