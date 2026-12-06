"""Tests for ambiguous clock repair and safe failure, using temporary copies only."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
import numpy as np
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_cosim_audit_and_report as a

class PipelineBoundaries(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.old=(a.INTERNAL,a.OUT);self.original=pd.read_csv(a.INTERNAL)
        a.INTERNAL=self.root/'input.csv';a.OUT=self.root/'out';a.OUT.mkdir()
    def tearDown(self):
        a.INTERNAL,a.OUT=self.old;self.tmp.cleanup()
    def test_uniform_relative_clock_and_sort(self):
        d=self.original.copy();d.time_s-=a.START
        d=d.iloc[::-1];d.to_csv(a.INTERNAL,index=False)
        g,meta=a.load_gains()
        np.testing.assert_array_equal(g.time_s,a.START+a.STEP*np.arange(672))
        self.assertTrue(meta['repairs']);self.assertEqual(g.Q_occ_W.iloc[0],self.original.Q_occ_W.iloc[0])
        self.assertEqual(pd.read_csv(a.INTERNAL).time_s.iloc[0],671*900)
    def test_nonuniform_gap_not_fabricated(self):
        d=self.original.copy();d.loc[5,'time_s']+=1;d.to_csv(a.INTERNAL,index=False)
        with self.assertRaises(ValueError):a.load_gains()
    def test_duplicate_not_averaged(self):
        d=self.original.copy();d.loc[5,'time_s']=d.loc[4,'time_s'];d.to_csv(a.INTERNAL,index=False)
        with self.assertRaises(ValueError):a.load_gains()
    def test_new_tariff_requires_explicit_units_column(self):
        p=self.root/'price.csv';pd.DataFrame({'time_s':a.START+a.STEP*np.arange(672),'price_cny_kwh':np.full(672,.75)}).to_csv(p,index=False)
        rates,meta=a.load_prices(p);self.assertTrue(np.all(rates==.75));self.assertFalse(meta['repairs'])
        bad=pd.read_csv(p);bad.loc[5,'time_s']+=1;bad.to_csv(p,index=False)
        with self.assertRaises(ValueError):a.load_prices(p)

if __name__=='__main__':unittest.main(verbosity=2)
