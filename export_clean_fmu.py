"""Run with MWORKS Python3.7; uses current project root, never old project paths."""
import json,os,shutil,sys,time,traceback,zipfile
import xml.etree.ElementTree as E
from pathlib import Path
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'.sysplorer_api/mworks_sysplorer-2.0.0'))
from mworks.sysplorer import (FindSysplorer,ConnectSysplorerForCmd,LoadLibrary,OpenModelFile,CheckModel,TranslateModel,ExportFMU,ChangeDirectory,SetCompileSolver64,MessageText,GetLastErrors)
from mworks.sysplorer.sysplorer_api import _MwConnect
def main():
 out=ROOT/'outputs/fmu_export';out.mkdir(parents=True,exist_ok=True);j={'success':False,'operations':[]}
 try:
  os.chdir(str(ROOT))
  for port in FindSysplorer():
   if ConnectSysplorerForCmd(port=port) and _MwConnect.get_is_connected():break
  if not _MwConnect.get_is_connected():raise RuntimeError('Open a connectable Sysplorer first; no original project is required.')
  library=os.environ.get('BUILDINGS_PACKAGE','D:/MWORKS/Buildings-v13.0.0/Buildings 13.0.0/package.mo')
  for name,fn in [('working directory',lambda:ChangeDirectory(str(ROOT))),('64bit',lambda:SetCompileSolver64(1)),('Modelica',lambda:LoadLibrary('Modelica','4.0')),('Buildings',lambda:OpenModelFile(library,True)),('model',lambda:OpenModelFile(str(ROOT/'Model3_ThreeChillersPumps_PID.mo'),True)),('check',lambda:CheckModel('Model3_ThreeChillersPumps_PID')),('translate',lambda:TranslateModel('Model3_ThreeChillersPumps_PID')),('export',lambda:ExportFMU('Model3_ThreeChillersPumps_PID','cs','2',str(out),'x64','Dassl',.002))]:
   print('BEGIN',name,flush=True);v=fn();item={'name':name,'result':v,'message':MessageText(),'errors':GetLastErrors()};j['operations'].append(item);print(item,flush=True)
   if v is False or v is None:raise RuntimeError(name+' failed')
  p=out/'Model3_ThreeChillersPumps_PID.fmu'
  with zipfile.ZipFile(p) as z:
   xml=E.fromstring(z.read('modelDescription.xml'));variables={v.get('name'):v for v in xml.find('ModelVariables')}
   for n in ['u_Q_int_conv','u_Q_int_rad']:assert variables[n].get('causality')=='input'
   assert variables['weaDat.filNam'][0].get('start')=='WeatherRoom/CHN_ZJ_Hangzhou.584570_2016.mos'
   assert not any(b'F:/MWORKSstudy' in z.read(n) or 'F:/MWORKSstudy'.encode('utf-16le') in z.read(n) for n in z.namelist())
  target=ROOT/'cosim_fmu/standard_interface'/p.name;target.parent.mkdir(parents=True,exist_ok=True)
  if target.exists():shutil.copy2(str(target),str(out/('previous_'+str(int(time.time()))+'.fmu')))
  shutil.copy2(str(p),str(target));j['success']=True;j['fmu']=str(target)
 except Exception:j['exception']=traceback.format_exc();print(j['exception'],flush=True)
 (out/'export_result.json').write_text(json.dumps(j,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
 return 0 if j['success'] else 1
if __name__=='__main__':sys.exit(main())
