from sklearn.ensemble import IsolationForest


def IF_pred(data_set):
    IF = IsolationForest(n_estimators=100, max_samples=256, random_state=0)
    IF.fit(data_set)
    is_outliers = IF.predict(data_set)
    # idx = np.arange(data_set.shape[0])[y_pred == -1]
    return is_outliers


def IF_drop(is_outliers, data_set):
    data_set.drop(data_set[is_outliers == -1].index, inplace=True)
    return data_set
