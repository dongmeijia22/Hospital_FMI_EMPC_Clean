"""Small independent completeness/inference/FMU test. Writes only outputs/smoke_test."""
import ast,importlib,os,json,sys,time,zipfile,hashlib,struct
from pathlib import Path
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT));os.environ['CASE_STUDY_NO_PLOT']='1'
os.environ['HOSPITAL_OUTPUT_DIR']=str(ROOT/'outputs/smoke_test')
def main():
 report={'success':False,'project':str(ROOT),'python':sys.executable,'python_bits':struct.calcsize('P')*8,'checks':{}}
 out=ROOT/'outputs/smoke_test';out.mkdir(parents=True,exist_ok=True);t=time.perf_counter()
 try:
  import numpy as np
  import pandas as pd
  for p in ROOT.rglob('*.py'):
   if '.sysplorer_api' in p.parts or 'outputs' in p.parts:continue
   ast.parse(p.read_text(encoding='utf-8-sig'),filename=str(p))
  report['checks']['python_syntax']=True
  manifest=json.loads((ROOT/'migration_manifest.json').read_text(encoding='utf-8'))
  missing=[r['target'] for r in manifest['copied_files'] if not (ROOT/r['target']).is_file()]
  assert not missing,missing
  report['checks']['manifest_files_exist']=len(manifest['copied_files'])
  for module in ['numpy','pandas','torch','scipy','matplotlib','sklearn','fmpy','tqdm','openpyxl']:importlib.import_module(module)
  report['checks']['optional_xgboost_available']=importlib.util.find_spec('xgboost') is not None
  report['checks']['imports']=True
  import run_cosim_audit_and_report as a
  assert a.ROOT==ROOT and a.PROJECT==ROOT and a.OUT.is_relative_to(ROOT/'outputs')
  g,_=a.load_gains();prices,_=a.load_prices(None);assert len(g)==len(prices)==672
  a.source_parameter_audit();report['checks']['gains_prices_model']=True
  from numerical_experiment.chilled_water_optimization.All_ICNN_optim.optimizer_adapter import load_default_assets
  ch,pu=load_default_assets();import torch
  with torch.no_grad():
   cp=[float(n(torch.tensor([[30.,28.,12.]],dtype=torch.float64),torch.tensor([[500.,7.]],dtype=torch.float64)).item()) for n in ch]
   pp=[float(n(torch.tensor([[.8,60.]],dtype=torch.float64)).item()) for n in pu]
  assert all(np.isfinite(cp+pp));report['checks']['trained_inference']={'chiller_kw':cp,'pump_kw':pp}
  # Import offline case only: do not execute its long experiment or legacy perfect-future fallback.
  importlib.import_module('numerical_experiment.chilled_water_optimization.All_ICNN_optim.case_study')
  report['checks']['offline_case_import']=True
  from cooling_load_pred import CoolingLoadPredictor
  predictor=CoolingLoadPredictor(kind='LSTM',base_dir=ROOT/'cooling_load_pred')
  d=pd.read_csv(ROOT/'data/荣军医院/rongjun_cooling_data.csv')
  x=d[['Week of month','Day of week','Hour','is_weekend','Ta','RH','Tchi','Total']].to_numpy(dtype=float)
  forecast=predictor.forecast_future_constraints(x,24,4)
  assert len(forecast)==3 and np.isfinite(forecast).all()
  report['checks']['legacy_LSTM_inference']={'predictions_kw':forecast,'note':'asset completeness only; sklearn1.3 checkpoint loaded in1.7.2 warns; accuracy not validated'}
  # Exact source values and FMI exports; stale archive is deliberately not accepted.
  info=a.interface(a.FMU);assert not info['missing_inputs'] and info['matching_clock']
  with zipfile.ZipFile(a.FMU) as z:
   for n in z.namelist():
    raw=z.read(n)
    assert b'F:/MWORKSstudy' not in raw and 'F:/MWORKSstudy'.encode('utf-16le') not in raw,'FMU still requires old source directory'
  report['checks']['fmu_no_old_weather_path']=True
  m=a.configure_master();session=m.FmuSession(a.FMU,'fmpy')
  cfg=m.Config(start_time=a.START,stop_time=a.STOP,step_size=900,sample_step=900,horizon=24)
  # Start from outside project, so successful loading does not rely on caller CWD.
  os.chdir(str(out))
  try:
   cmd=a.initial(g.iloc[0]);session.initialize(cfg,cmd);before=session.read()
   tick=time.perf_counter();status=session.do_step(a.START,900,True);after=session.read();readback=session.read_commands()
   assert status==0
   assert all(abs(readback['received__'+k]-float(v))<1e-6 for k,v in m.flatten_command(cmd).items())
   assert abs(after['y_Q_balance_error'])<1e-3
   report['checks']['fmu_900s']={'status':status,'time_end':a.START+900,'room_C':after['y_TRoom']-273.15,
       'SOC':after['y_SOC'],'heat_residual_W':after['y_Q_balance_error'],'seconds':time.perf_counter()-tick}
  finally:session.close()
  report['success']=True
 except Exception:
  import traceback;report['exception']=traceback.format_exc();print(report['exception'])
 finally:
  report['seconds']=time.perf_counter()-t
  (out/'test_result.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
 print(json.dumps(report,ensure_ascii=False,indent=2));return 0 if report['success'] else 1
if __name__=='__main__':sys.exit(main())
