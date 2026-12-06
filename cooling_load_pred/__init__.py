"""Cooling load prediction models and helpers.

This package contains time-series and ensemble models for predicting cooling load
(\"Total\") and chilled water temperature (\"Tchi\").

A thin, stable integration layer for the optimization code lives in
`cooling_load_pred.predictor`.
"""

from .predictor import CoolingLoadPredictor
