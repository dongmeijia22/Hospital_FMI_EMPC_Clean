"""Independent checks on original/FM U inputs, real trajectories, and proxy price alignment."""
from pathlib import Path
import hashlib
import json
import sys
import zipfile
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];OUT=ROOT/'experiment_20261116'
sys.path.insert(0,str(ROOT))
import run_cosim_audit_and_report as task
task.OUT=OUT

def main():
    results={}
    info=task.interface(task.FMU)
    assert not info['missing_inputs'] and info['matching_clock'] and info['co_simulation']
    results['fmu_latest_inputs']=True;results['FMU_sha256']=info['sha256']
    with zipfile.ZipFile(task.FMU) as z:
        variables={v.get('name'):v for v in ET.fromstring(z.read('modelDescription.xml')).find('ModelVariables')}
    expected={'E_tes_max':1.314e10,'S_ch_max':500000,'S_dis_max':700000,'eta_ch':.95,'eta_dis':.92}
    expected.update({f'mov_{group}{i}.riseTime':60 for group in ['chp','ctp'] for i in range(1,4)})
    for name,value in expected.items():assert np.isclose(float(variables[name][0].get('start')),value)
    results['physical_FMU_parameter_values']=expected
    prices=pd.read_csv(OUT/'inputs/price_proxy_replace_here.csv')
    first=pd.read_csv(task.PROJECT/'data/荣军医院/广东省_2026-03-08.csv')
    col=next(c for c in first if '实时' in c and '价格' in c)
    assert np.isclose(prices.price_cny_kwh.iloc[0],float(first[col].iloc[0])/1000)
    assert np.isclose(prices.price_cny_kwh.iloc[95],float(first[col].iloc[-1])/1000)
    results['price_interval_end_to_beginning']=True
    gains=pd.read_csv(task.INTERNAL)
    for name in ('enumerate','all_on','baseline'):
        p=OUT/name/'results.csv'
        if not p.exists():continue
        f=pd.read_csv(p)
        assert np.allclose(f.time_s,task.START+task.STEP*np.arange(len(f)),rtol=0,atol=1e-6)
        assert np.isfinite(f.select_dtypes('number')).all().all()
        assert f.fmi_status.isin([0,1]).all()
        assert np.allclose(f.u_Q_int_conv,gains.Q_int_conv_W.iloc[:len(f)])
        assert np.allclose(f.u_Q_int_rad,gains.Q_int_rad_W.iloc[:len(f)])
        error={}
        for c in [c for c in f if c.startswith('u_')]:
            if 'received__'+c in f:
                sent=f[c].astype(float)
                error[c]=float(abs(sent-f['received__'+c]).max())
                assert error[c]<1e-6
        psum=sum(f[f'y_{group}[{i}]'] for group in ['Pchi','Pchp','Pctp'] for i in range(1,4))
        assert abs(psum-f.y_Psys).max()<1e-3
        assert not ((f.u_S_ch>1e-5)&(f.u_S_dis>1e-5)).any()
        assert f.u_S_ch.between(0,500000+1e-5).all() and f.u_S_dis.between(0,700000+1e-5).all()
        assert f.y_SOC.between(.05-1e-5,1+1e-5).all()
        assert (f.energy_kwh>=0).all()
        assert np.allclose(f.cost_proxy_cny,f.price_cny_kwh*f.energy_kwh,atol=1e-7)
        actual_soc=f.before__y_SOC+(f.y_S_ch*.95-f.y_S_dis/.92)*900/(3650*3.6e6)
        ledger_err=float(abs(actual_soc-f.y_SOC).max())
        assert ledger_err<1e-5
        results[name]={'steps':len(f),'last_time':float(f.time_end_s.iloc[-1]),'readback_max':error,
                       'tes_soc_update_max_error':ledger_err,'complete672':len(f)==672,
                       'note':'checks remain valid for partial prefix; complete672 separate'}
        if name!='baseline':
            events=[json.loads(line) for line in (OUT/name/'decisions.jsonl').read_text(encoding='utf-8').splitlines()]
            assert len(events)==len(f)
            for k,e in enumerate(events):
                if e['mode']=='ICNN_DFS_PGD':
                    assert e['horizon']>=24
                    assert abs(e['soc_from_fmu']-f.before__y_SOC.iloc[k])<1e-8
                    assert abs(e['room_from_fmu_K']-f.before__y_TRoom.iloc[k])<1e-7
            results[name]['states_from_FMU']=True
    task.save_json(OUT/'verification.json',results)
    print(json.dumps(results,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
