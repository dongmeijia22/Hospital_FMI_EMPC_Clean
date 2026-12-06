from __future__ import annotations

import pickle
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional

import importlib
import sys

import numpy as np
import torch

# baobao
ModelKind = Literal["LSTM", "GRU", "XGB", "ADA"]


@dataclass(frozen=True)
class CoolingLoadPredictorPaths:
    base_dir: Path

    @property
    def model_dir(self) -> Path:
        return self.base_dir / "model"

    @property
    def scalar_dir(self) -> Path:
        return self.base_dir / "scalar"


class CoolingLoadPredictor:
    """A small wrapper to forecast cooling load for MPC/rolling optimization.

    Expected input row format (8 columns, same as `SeqDataLoader`):
      [Week of month, Day of week, Hour, is_weekend, Ta, RH, Tchi, Total]

    Notes on multi-step forecasting (matches `train_pipeline.predict` logic):
    - 1-step ahead: feed row at time k (with observed Total_k) -> predict Total_{k+1}
    - multi-step: for j>1, feed row at time k+j-1 but replace Total_{k+j-1} with
      the previously predicted value.
    - To avoid requiring a separate Tchi forecaster when predicting cooling load,
      we keep future Tchi fixed at the current step's Tchi.
    """

    def __init__(
        self,
        *,
        kind: ModelKind = "LSTM",
        base_dir: Optional[Path] = None,
        device: str | torch.device = "cpu",
        num_steps_warmup: int = 24,
        warmup_points: int = 10,
    ):
        self.kind: ModelKind = kind
        self.paths = CoolingLoadPredictorPaths(
            base_dir=Path(base_dir) if base_dir is not None else Path(__file__).resolve().parent
        )
        self.device = torch.device(device)
        self.num_steps_warmup = int(num_steps_warmup)
        self.warmup_points = int(warmup_points)

        self._model = None
        self._x_scalar = None
        self._y_scalar = None

        self._load_assets()

    def _load_assets(self) -> None:
        self._install_legacy_import_aliases()
        if self.kind in ("LSTM", "GRU"):
            x_path = self.paths.scalar_dir / "x_norm_scalar_cl_rnn.pkl"
            y_path = self.paths.scalar_dir / "y_norm_scalar_cl_rnn.pkl"
            model_path = self.paths.model_dir / (f"{self.kind}_CL.pkl")

            if not x_path.exists() or not y_path.exists() or not model_path.exists():
                raise FileNotFoundError(
                    f"Missing RNN assets for {self.kind}. Expected: {x_path}, {y_path}, {model_path}"
                )

            self._x_scalar = self._load_verified_legacy_asset(x_path)
            self._y_scalar = self._load_verified_legacy_asset(y_path)
            self._model = self._load_verified_legacy_asset(model_path, map_location=self.device)
            self._model.eval()
            return

        if self.kind in ("XGB", "ADA"):
            x_path = self.paths.scalar_dir / "x_norm_scalar_cl_ens.pkl"
            y_path = self.paths.scalar_dir / "y_norm_scalar_cl_ens.pkl"
            model_path = self.paths.model_dir / ("XGB_CL.pickle" if self.kind == "XGB" else "ADA_CL.pickle")

            if not x_path.exists() or not y_path.exists() or not model_path.exists():
                raise FileNotFoundError(
                    f"Missing ensemble assets for {self.kind}. Expected: {x_path}, {y_path}, {model_path}"
                )

            self._x_scalar = self._load_verified_legacy_asset(x_path)
            self._y_scalar = self._load_verified_legacy_asset(y_path)
            with model_path.open("rb") as f:
                self._model = pickle.load(f)
            return

        raise ValueError(f"Unsupported model kind: {self.kind}")

    @staticmethod
    def _load_verified_legacy_asset(path: Path, **kwargs):
        """Compatibility for copied, hash-verified legacy sklearn/RNN pickles only.

        PyTorch>=2.6 defaults weights_only=True and cannot deserialize these
        historical whole objects. Do not relax this globally or load new/unknown
        checkpoints. Migration hashes establish which local legacy assets were
        explicitly preserved; forecasts still need separate scientific validation.
        """
        root = Path(__file__).resolve().parents[1]
        path = Path(path).resolve()
        relative = path.relative_to(root).as_posix()
        manifest = json.loads((root / 'migration_manifest.json').read_text(encoding='utf-8'))
        entry = next((r for r in manifest['copied_files'] if r['target'] == relative), None)
        if entry is None or hashlib.sha256(path.read_bytes()).hexdigest() != entry['original_sha256']:
            raise ValueError(f'Unrecognized or modified legacy checkpoint; refusing pickle load: {path}')
        return torch.load(path, weights_only=False, **kwargs)

    @staticmethod
    def _install_legacy_import_aliases() -> None:
        """Install module aliases so old pickled artifacts can still be loaded.

        Some trained assets in this repo were saved when the package lived under
        `numerical_experiment.cooling_load_pred`. Python's pickle stores fully
        qualified module paths, so loading those assets requires the old module
        path to be importable.
        """
        try:
            import cooling_load_pred as _new_pkg
        except Exception:
            return

        sys.modules.setdefault("numerical_experiment.cooling_load_pred", _new_pkg)

        # Common submodules referenced by saved models.
        for sub in ("RNN", "utils", "train_pipeline", "XGBoost_v2", "predictor"):
            legacy = f"numerical_experiment.cooling_load_pred.{sub}"
            if legacy in sys.modules:
                continue
            try:
                mod = importlib.import_module(f"cooling_load_pred.{sub}")
            except Exception:
                continue
            sys.modules.setdefault(legacy, mod)

    @staticmethod
    def _ensure_inputs(inputs: np.ndarray) -> np.ndarray:
        arr = np.asarray(inputs)
        if arr.ndim != 2 or arr.shape[1] != 8:
            raise ValueError(f"inputs must be a 2D array with 8 columns, got shape={arr.shape}")
        return arr

    def forecast_future_constraints(self, inputs: np.ndarray, k: int, horizon: int) -> list[float]:
        """Return future load forecast list for MPC.

        Returns:
            list[float] with length (horizon-1): [load_{k+1}, ..., load_{k+horizon-1}]
        """
        inputs = self._ensure_inputs(inputs)
        k = int(k)
        horizon = int(horizon)
        if horizon <= 1:
            return []
        if k < 0 or k >= inputs.shape[0]:
            raise IndexError(f"k out of range: k={k}, N={inputs.shape[0]}")

        if self.kind in ("LSTM", "GRU"):
            return self._forecast_rnn(inputs, k, horizon)
        if self.kind in ("XGB", "ADA"):
            return self._forecast_ensemble(inputs, k, horizon)

        raise ValueError(f"Unsupported model kind: {self.kind}")

    def _forecast_rnn(self, inputs: np.ndarray, k: int, horizon: int) -> list[float]:
        model = self._model
        x_scalar = self._x_scalar
        y_scalar = self._y_scalar

        # Warm-up state using a short history window ending at k.
        state = model.begin_state(batch_size=1, device=self.device)

        hist_start = max(0, k - self.num_steps_warmup + 1)
        hist = inputs[hist_start : k + 1]
        if hist.shape[0] < max(1, self.warmup_points):
            # If history is too short, still run what we have.
            warm = hist
        else:
            warm = hist[-self.warmup_points :]

        warm_norm = x_scalar.transform(warm)
        for row in warm_norm:
            row_t = torch.from_numpy(row).reshape((1, 1, -1))
            with torch.no_grad():
                _, state = model(row_t, state)

        # Multi-step forecast.
        forecasts: list[float] = []
        last_pred: Optional[float] = None
        tchi_fixed = float(inputs[k, -2])  # keep Tchi fixed during rollout

        for step_ahead in range(1, horizon):
            idx = k + step_ahead - 1  # input time index
            if idx >= inputs.shape[0]:
                # No future feature rows; persist the last available row.
                row = inputs[-1].copy()
            else:
                row = inputs[idx].copy()

            if last_pred is not None:
                row[-1] = last_pred
            # Fix future Tchi to avoid requiring a Tchi predictor.
            row[-2] = tchi_fixed

            row_norm = x_scalar.transform(row.reshape(1, -1))
            row_t = torch.from_numpy(row_norm).reshape((1, 1, -1))
            with torch.no_grad():
                y_norm, state = model(row_t, state)

            y_hat = y_scalar.inverse_transform(y_norm.detach().cpu().numpy().reshape(-1, 1)).reshape(-1)
            last_pred = float(y_hat[-1])
            forecasts.append(last_pred)

        return forecasts

    def _forecast_ensemble(self, inputs: np.ndarray, k: int, horizon: int) -> list[float]:
        """Forecast using the saved XGB/AdaBoost model.

        The ensemble models in this repo are trained on lag features, so for online MPC
        we build the feature vector on the fly from the observed history up to k.

        This implementation is intentionally conservative and falls back to RNN if you
        need richer dynamics.
        """
        model = self._model
        x_scalar = self._x_scalar
        y_scalar = self._y_scalar

        # Lag feature length in the training code: lag_start=1..23 (i=1..23) => 23 lags.
        lag_start, lag_end = 1, 24
        n_lags = lag_end - lag_start

        def build_feature(idx: int, lag_values: np.ndarray) -> np.ndarray:
            # inputs columns: ... , Tchi, Total
            raw = inputs[idx, :-1]  # exclude Total
            # feature order in XGBoost_v2.prepareData (is_cl=True): lag_1..lag_23 + raw_features(7)
            # and it drops Total.
            return np.concatenate([lag_values, raw], axis=0)

        # Initialize lag buffer from observed history.
        history_total = inputs[: k + 1, -1].astype(float)
        if history_total.shape[0] < n_lags + 1:
            # Not enough history: pad with the first observed value.
            pad = np.full((n_lags + 1 - history_total.shape[0],), float(history_total[0]))
            history_total = np.concatenate([pad, history_total], axis=0)

        # lag_1 is t-1, lag_23 is t-23
        lag_buf = history_total[-(n_lags + 1) : -1][::-1].copy()  # newest to oldest
        # reverse to match lag_1..lag_23
        lag_buf = lag_buf[::-1]

        forecasts: list[float] = []
        last_pred: Optional[float] = None
        tchi_fixed = float(inputs[k, -2])

        for step_ahead in range(1, horizon):
            idx = min(k + step_ahead, inputs.shape[0] - 1)

            if last_pred is not None:
                # roll lag window and append previous prediction as the newest observed total
                lag_buf[1:] = lag_buf[:-1]
                lag_buf[0] = last_pred

            row = inputs[idx].copy()
            row[-2] = tchi_fixed
            feat = build_feature(idx, lag_buf)

            y_norm = model.predict(x_scalar.transform(feat.reshape(1, -1)))
            y_hat = y_scalar.inverse_transform(np.asarray(y_norm).reshape(-1, 1)).reshape(-1)
            last_pred = float(y_hat[-1])
            forecasts.append(last_pred)

        return forecasts
