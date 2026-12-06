#!/usr/bin/env python3
"""Audited FMI2 CS experiment with recoverable preflight, optimizer overlay and offline HTML.

Run with D:/python/python.exe (numpy, pandas, torch, scipy, fmpy required).
Reads the original project; fixes are isolated in this experiment, not written into it.
Guangdong prices are explicitly authorized PROXY prices for Zhejiang target dates.
No status is inferred from requested targets. Missing/failed evidence remains unavailable.
"""
from __future__ import annotations
import argparse
import ast
import base64
import contextlib
import datetime as dt
import hashlib
import html
import importlib
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import time
import traceback
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parent
PROJECT=ROOT
ALG=PROJECT/'numerical_experiment/chilled_water_optimization/All_ICNN_optim'
CASE=ALG/'case_study.py'
MODEL=ROOT/'Model3_ThreeChillersPumps_PID.mo'
FMU=ROOT/'cosim_fmu/standard_interface/Model3_ThreeChillersPumps_PID.fmu'
INTERNAL=ROOT/'hospital_internal_loads_7days.csv'
WEATHER=ROOT/'WeatherRoom/CHN_ZJ_Hangzhou.584570_2016.mos'
OUT=Path(os.environ.get('HOSPITAL_OUTPUT_DIR',str(ROOT/'outputs/current'))).resolve()
REPORT=OUT/'冷站FMI协同仿真实验及MPC闭环评估报告.html'
START,STOP,STEP=16934400.,17539200.,900.
TES=dict(enabled=True,capacity=3650.,charge_max=500.,discharge_max=700.,
         charge_eff=.95,discharge_eff=.92,soc_min_ratio=.05,soc_max_ratio=1.,
         terminal_soc_target=1095.,beta_terminal_soc=.1,beta_discharge_reward=0.)
LOG=logging.getLogger('cosim_audit')

def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def save_json(p,obj):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(obj,ensure_ascii=False,indent=2,default=str,allow_nan=False),encoding='utf-8')
def snap(p,folder):
    folder.mkdir(parents=True,exist_ok=True)
    target=folder/(p.name+'.'+digest(p)[:12])
    if not target.exists():shutil.copy2(p,target)
    return str(target)

def audit_algorithm():
    paths=[CASE,ALG/'IcnnBasedOptimizer.py',ALG/'optimizer_adapter.py',
           PROJECT/'numerical_experiment/chilled_water_optimization/optim/SGD_optim_torch.py',
           PROJECT/'cooling_load_pred/predictor.py',ROOT/'run_cosimulation_empc.py']
    evidence={p.name:{'path':str(p),'sha256':digest(p),'snapshot':snap(p,OUT/'source')} for p in paths}
    case=CASE.read_text(encoding='utf-8');core=paths[1].read_text(encoding='utf-8')
    findings=[
      ['原case_study性质','有多步经济调度/SOC耦合、首步执行；离线循环直接迭代负荷文件，并非本身就是FMU闭环'],
      ['预测时域','原默认24步=6小时；本实验强制至少24步。MPC没有24步这一普遍定义门槛'],
      ['室温反馈','原优化器没有房间热状态方程与舒适约束；本实验读取实际室温用于安全监督，不能称为建筑温度MPC'],
      ['储能反馈','原离线脚本按自身模型更新；本实验每步用FMU实际SOC初始化新预测窗'],
      ['已训练代理','原代码加载PICNN冷机和FICNN冷冻泵权重；实际加载及调用次数另记，不根据注释判定'],
      ['优化功率边界','代理目标是冷机＋冷冻泵；FMU统计还含冷却泵。塔风机等两侧均未完整纳入，不能称为完整全站电费最优'],
      ['代理模型工况匹配','沿用单组冷凝水温与总管压差作为代理特征；停机/异构支路及泵两端压差与训练测点可能不一致，尚未完成物理侧校准'],
      ['离散搜索','原search_SGD调用dfs生成设备子集；单个候选组合在窗内固定，不能声称完整跨时段启停MINLP'],
      ['连续求解','原SGD是自适应步长梯度法，结束后投影；不等于每步PGD。本实验临时覆盖为每次迭代投影的梯度下降'],
      ['电价','原case默认读取广东2026年3月RTP；本次以该数据作代理并显式映射到目标7月日期，非真实浙江电价'],
      ['未来信息','原预测失败退回真实未来负荷；本实验不调用该回退，使用当前冷量持续值预测'],
      ['目标函数','原价格×功率漏显式小时步长且有额外放冷奖励；本实验覆盖为0.25h电费与平衡残差罚（系数0.01），关闭放冷奖励。权重改变作为独立实现披露'],
      ['期末SOC','原默认目标5%可能鼓励透支。本实验窗口末端目标30%为软项；最终SOC不一致时不将费用差称为公平节省'],
      ['凸性与复现性','ICNN结构不保证包含热量平衡平方罚、组合搜索、温度乘积的全问题凸性；固定输入重解才有复现证据'],
      ['热工反馈边界','当前室温始终设26°C，内层PI闭环；外层未优化室温设定。6小时窗与当前冷量持续预测不能证明已充分利用跨日蓄冷价值'],
      ['PLR落地','FMU无PLR输入；优化PLR仅通过总管设定及设备使能间接作用，必须报告实际Q/P误差'],
      ['启停与功率限制','该临时闭环没有跨步最小启停时长或外部功率计划硬约束；频繁切换、功率跟踪达标不能由现有约束自动保证'],
      ['参数身份','3650/500/700及4000名义容量按用户场景配置；没有新增厂家或条文证据，不称强制国标选型'],
    ]
    return {'files':evidence,'findings':findings,'original_has_rolling': 'obj_func_rolling' in core,
            'original_has_dfs':'def dfs(' in core,'original_price_path':re.findall(r'广东省_[^"\s]+\.csv',case)[-4:],
            'runtime_overlay':'TES/time SI adapters; TSet5.56-7C; each-iteration projection; balance penalty coefficients0.01 rather than original1000; direct FMU states',
            'source_project_modified':False}

def load_gains():
    g=pd.read_csv(INTERNAL)
    required=['time_s','Q_occ_W','Q_light_W','Q_equip_W','Q_int_conv_W','Q_int_rad_W']
    if list(g.columns)!=required or len(g)!=672:raise ValueError('Internal gains require exact6 columns and672 records; refusing fabricate missing gains')
    if not np.isfinite(g.to_numpy(dtype=float)).all() or (g.iloc[:,1:]<0).any().any():raise ValueError('Invalid internal gains')
    g=g.sort_values('time_s').reset_index(drop=True)
    if g.time_s.duplicated().any():raise ValueError('Duplicate gains time stamps; cannot infer which measured/scenario value is authoritative')
    expected=START+STEP*np.arange(672)
    delta=g.time_s.to_numpy()-expected
    repaired=[]
    if not np.allclose(delta,0,rtol=0,atol=1e-6):
        if np.allclose(delta,delta[0],rtol=0,atol=1e-6):
            g.time_s=expected;repaired.append('uniform clock offset corrected '+str(delta[0]))
        else:raise ValueError('Gains have gaps/nonuniform offsets; unsafe to invent records')
    if not np.allclose(g.Q_int_conv_W+g.Q_int_rad_W,g.Q_occ_W+g.Q_light_W+g.Q_equip_W,atol=1e-5):raise ValueError('Gains energy allocation mismatch')
    target=OUT/'inputs/internal_gains_aligned.csv';target.parent.mkdir(parents=True,exist_ok=True)
    g.to_csv(target,index=False,encoding='utf-8-sig')
    return g,{'source':str(INTERNAL),'sha256':digest(INTERNAL),'aligned_copy':str(target),'repairs':repaired,'type':'synthetic sensible gains, not measured',
              'absolute_time':[START,STOP],'rows':672}

def load_prices(explicit=None):
    repairs=[];sources=[];rates=[]
    if explicit:
        p=Path(explicit);g=pd.read_csv(p)
        if not {'time_s','price_cny_kwh'}.issubset(g.columns):raise ValueError('Replacement price requires time_s,price_cny_kwh columns')
        g=g.sort_values('time_s')
        if len(g)!=672 or not np.allclose(g.time_s,START+STEP*np.arange(672),rtol=0,atol=1e-6):raise ValueError('Replacement price absolute clock mismatch')
        rates=g.price_cny_kwh.to_numpy(float);sources=[{'path':str(p),'sha256':digest(p)}]
        provenance='user supplied replacement; verify actual tariff contract separately'
    else:
        # User explicitly authorized existing Guangdong files as proxy. Never relabel as Zhejiang actual.
        for day in range(8,15):
            p=PROJECT/f'data/荣军医院/广东省_2026-03-{day:02d}.csv'
            d=pd.read_csv(p);col=next(c for c in d.columns if '实时' in c and '价格' in c)
            slot=[]
            for value in d.iloc[:,0].astype(str):
                hh,mm=map(int,value.strip().split(':')[:2]);slot.append(hh*60+mm)
            expected=np.arange(15,1441,15)
            series=pd.Series(pd.to_numeric(d[col],errors='coerce').to_numpy(),index=slot)
            if series.index.duplicated().any():raise ValueError('Duplicate price interval endpoints')
            aligned=series.reindex(expected)
            missing=aligned[aligned.isna()].index.tolist()
            if missing:
                if len(missing)>4:raise ValueError('Too many missing proxy price slots')
                repairs.append({'file':str(p),'missing_end_minutes':missing,'repair':'linear interpolation + nearest edge for proxy sensitivity ONLY'})
                aligned=aligned.interpolate(limit_direction='both')
            rates.extend((aligned/1000).tolist())
            sources.append({'path':str(p),'sha256':digest(p),'time_label':'interval ending 00:15..24:00 -> beginning00:00..23:45'})
        rates=np.array(rates);provenance='广东2026-03-08..14历史RTP代理映射到浙江目标2026-07-15..21；经用户授权，非浙江实际电价'
    rates=np.asarray(rates,float)
    if len(rates)!=672 or not np.isfinite(rates).all():raise ValueError('Invalid tariff')
    table=pd.DataFrame({'time_s':START+STEP*np.arange(672),'price_cny_kwh':rates})
    target=OUT/'inputs/price_proxy_replace_here.csv';target.parent.mkdir(parents=True,exist_ok=True);table.to_csv(target,index=False)
    return rates,{'provenance':provenance,'sources':sources,'repairs':repairs,'replacement':'--price-csv PATH (672 rows time_s,price_cny_kwh)','aligned_file':str(target)}

BRIDGE=r'''
import json,sys,traceback
from pathlib import Path
r=Path(sys.argv[2]);o=Path(sys.argv[1]);o.mkdir(parents=True,exist_ok=True)
sys.path.insert(0,str(r/'.sysplorer_api'/'mworks_sysplorer-2.0.0'))
from mworks.sysplorer import *
from mworks.sysplorer.sysplorer_api import _MwConnect
j={'success':False,'operations':[]}
try:
 for port in FindSysplorer():
  if ConnectSysplorerForCmd(port=port) and _MwConnect.get_is_connected():break
 if not _MwConnect.get_is_connected():raise RuntimeError('No running Sysplorer command connection; open Sysplorer and rerun this pipeline')
 for name,fn in [('dir',lambda:ChangeDirectory(str(o))),('64bit',lambda:SetCompileSolver64(1)),('Modelica',lambda:LoadLibrary('Modelica','4.0')),('Buildings',lambda:OpenModelFile('D:/MWORKS/Buildings-v13.0.0/Buildings 13.0.0/package.mo',True)),('source',lambda:OpenModelFile(str(r/'Model3_ThreeChillersPumps_PID.mo'),True)),('check',lambda:CheckModel('Model3_ThreeChillersPumps_PID')),('translate',lambda:TranslateModel('Model3_ThreeChillersPumps_PID')),('export',lambda:ExportFMU('Model3_ThreeChillersPumps_PID','cs','2',str(o),'x64','Dassl',.002))]:
  print(name,flush=True);v=fn();j['operations'].append({'name':name,'result':v,'message':MessageText(),'errors':GetLastErrors()});print(j['operations'][-1],flush=True)
  if v is False or v is None:raise RuntimeError(name+' failed')
 j['success']=(o/'Model3_ThreeChillersPumps_PID.fmu').exists()
except Exception:j['exception']=traceback.format_exc();print(j['exception'],flush=True)
(o/'bridge_result.json').write_text(json.dumps(j,ensure_ascii=False,indent=2,default=str),encoding='utf-8')
sys.exit(0 if j['success'] else 1)
'''

def interface(path):
    with zipfile.ZipFile(path) as z:
        x=ET.fromstring(z.read('modelDescription.xml'));names={v.get('name'):v for v in x.find('ModelVariables')}
        binaries=[n for n in z.namelist() if n.startswith('binaries/') and n.endswith('.dll')]
    req=['u_Q_int_conv','u_Q_int_rad','u_S_ch','u_S_dis','u_TRoomSet']+[f'{n}[{i}]' for n in ['u_chi_on','u_chi_TSet','u_chp_speed'] for i in range(1,4)]
    missing=[n for n in req if n not in names or names[n].get('causality')!='input']
    default=x.find('DefaultExperiment')
    return {'path':str(path),'sha256':digest(path),'generation':x.get('generationDateAndTime'),'missing_inputs':missing,
            'version':x.get('fmiVersion'),'co_simulation':x.find('CoSimulation') is not None,
            'binary_files':binaries,'default_experiment':default.attrib if default is not None else {},
            'matching_clock':default is not None and abs(float(default.get('startTime',0))-START)<.01 and abs(float(default.get('stopTime',0))-STOP)<.01}

def ensure_fmu(skip_export=False):
    old=interface(FMU)
    export=OUT/'export'/FMU.name
    valid=lambda q:not q['missing_inputs'] and q['matching_clock'] and q['version']=='2.0' and q['co_simulation']
    if valid(old):return old
    LOG.warning('Stale FMU: missing%s clock%s',old['missing_inputs'],old['matching_clock'])
    if export.exists() and valid(interface(export)):
        result=OUT/'export/bridge_result.json'
        if result.exists():LOG.info('Using existing validated fresh export')
    elif not skip_export:
        bridge=OUT/'export_bridge.py';bridge.write_text(BRIDGE,encoding='utf-8')
        with (OUT/'export_bridge.log').open('w',encoding='utf-8') as log:
            p=subprocess.Popen([r'D:\MWORKS\Sysplorer 2025a\External\python64\python.exe',str(bridge),str(export.parent),str(ROOT)],stdout=log,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            for attempt in range(120):
                if p.poll() is not None:break
                if attempt%6==0:LOG.info('MWORKS check/export still running, elapsed≈%ss',attempt*10)
                time.sleep(10)
            if p.poll() is None:p.terminate();raise RuntimeError('MWORKS export exceeded20min; details retained')
    if not export.exists() or not valid(interface(export)):
        raise RuntimeError('Latest FMU inputs unavailable. Old FMU is preserved; cannot inject gains into nonexistent ports.')
    snap(FMU,OUT/'backups')
    shutil.copy2(export,FMU)
    current=interface(FMU);current['healing']='fresh MWORKS export replaced stale FMU after validation';current['old']=old
    return current

def source_parameter_audit():
    text=MODEL.read_text(encoding='utf-8-sig')
    expectations={'E_tes_max':r'3650\s*\*\s*3\.6e6','S_ch_max':r'500000',
                  'S_dis_max':r'700000','eta_ch':r'0?\.95','eta_dis':r'0?\.92'}
    found={}
    for name,expected in expectations.items():
        match=re.search(r'\bparameter\b[^;]*\b'+name+r'\s*=\s*([^;\n]+)',text)
        expression=match.group(1).split('"',1)[0].strip() if match else None
        found[name]={'expression':expression,
                     'matches_requested_scenario':bool(expression is not None and re.fullmatch(expected,expression))}
    if not all(x['matches_requested_scenario'] for x in found.values()):
        # Never pretend a Python override changes the physics of an old FMU.
        raise RuntimeError('Physical source TES parameters differ; require verified source patch and fresh export. Details: '+str(found))
    found['mutual_exclusion_assert']=bool(re.search(r'assert\(not \(u_S_ch > 0 and u_S_dis > 0\)',text))
    found['six_pump_riseTime_60s']=len(re.findall(r'riseTime\s*=\s*60\.0',text))==6
    found['six_condenser_tau_15s']=len(re.findall(r'^\s*tau\s*=\s*15\.0',text,re.M))==6
    found['note']='Physical parameters verified; optimizer overlay enforces requested bounds in kW/kWh, FMI wrapper converts W/J.'
    return found

def configure_master():
    sys.path.insert(0,str(ROOT));import run_cosimulation_empc as master
    master.INPUTS.update({'u_Q_int_conv':('Real','W'),'u_Q_int_rad':('Real','W')})
    oldflatten=master.flatten_command
    def flatten(cmd):return {**oldflatten(cmd),'u_Q_int_conv':float(cmd['u_Q_int_conv']),'u_Q_int_rad':float(cmd['u_Q_int_rad'])}
    master.flatten_command=flatten
    master.RECEIVERS.pop('pidRoom.u_s',None)
    master.RECEIVERS.update({'filterTRoomSet.u':'u_TRoomSet','heatSource_Conv.Q_flow':'u_Q_int_conv','heatSource_Rad.Q_flow':'u_Q_int_rad'})
    master.INTERNAL_DIAGNOSTICS=tuple(set(master.INTERNAL_DIAGNOSTICS)|{'chi1.TConEnt','chi1.TConLvg','chi1.PLR1','chi2.PLR1','chi3.PLR1','filterTRoomSet.y','pidRoom.u_s','m_chw','Q_plant_net'}|{f'mov_{g}{i}.y_actual' for g in ['chp','ctp'] for i in range(1,4)})
    return master

class AuditedOptimizer:
    """Uses original DFS/search/config and trained weights with explicit temporary fixes."""
    def __init__(self,horizon,iterations):
        sys.path.insert(0,str(PROJECT));os.environ['CASE_STUDY_NO_PLOT']='1'
        import torch
        self.torch=torch;torch.set_num_threads(1);torch.manual_seed(42);np.random.seed(42)
        from numerical_experiment.chilled_water_optimization.All_ICNN_optim.optimizer_adapter import load_default_assets
        from numerical_experiment.chilled_water_optimization.All_ICNN_optim import IcnnBasedOptimizer as core
        self.ch,self.pu=load_default_assets();self.core=core;self.horizon=horizon;self.iterations=iterations
        self.calls=0;self.net_calls={'PICNN':0,'FICNN':0};self.solves=[]
        for kind,networks in [('PICNN',self.ch),('FICNN',self.pu)]:
            for n in {id(n):n for n in networks}.values():
                original=n.forward
                def wrapped(*a,_fn=original,_kind=kind,**kw):
                    self.net_calls[_kind]+=1;return _fn(*a,**kw)
                n.forward=wrapped
                for p in n.parameters():p.requires_grad_(False)
        # Same bounds as FMU. Override both bound selection entry points.
        core.Config._tcho_bounds_by_price=staticmethod(lambda p:(5.56,7.0))
        def set_bounds(s,p):s.min_Tcho=5.56;s.max_Tcho=7.0
        core.SysConfig._set_temperature_bounds_by_price=set_bounds
        original_create=core.ICNN_Optim._create_config
        def create(s,sub):
            obj=original_create(s,sub);obj.beta1=.01;obj.beta2=.01
            return obj
        core.ICNN_Optim._create_config=create
        # Correct physical cost units, leave balance penalties explicit and audited.
        original_objective=core.Config.obj_func_rolling
        def objective(obj,x):
            old=original_objective(obj,x)
            xs=x.flatten().reshape(obj.horizon,obj.step_dim)
            pk=obj._get_chiller_power_batch(xs[:,:obj.dim1+1])+obj._get_pump_power_batch(xs[:,obj.dim1+1:obj.dim1+1+obj.dim2])
            price=torch.tensor(obj._horizon_prices(),dtype=torch.float64)
            return old-.75*torch.sum(price*pk)
        core.Config.obj_func_rolling=objective
        # Bounds and sequential TES projection at EVERY gradient iteration.
        outer=self
        class ProjectedGradient:
            def __init__(s,func,grad,seed,**kw):s.func=func;s.grad=grad;s.seed=seed;s.path=[]
            def solve(s):
                obj=s.func.project_config
                lb=obj.lower_bound.detach().clone();ub=obj.upper_bound.detach().clone()
                for k in range(obj.horizon):
                    lb[k*obj.step_dim]=0;ub[k*obj.step_dim]=1
                    if obj.use_tes:lb[(k+1)*obj.step_dim-1]=0;ub[(k+1)*obj.step_dim-1]=1
                def projection(x):
                    z=torch.maximum(lb,torch.minimum(ub,x.flatten().detach()))
                    return obj.project_tes_schedule_std(z).reshape(-1,1)
                x=projection(s.seed).requires_grad_(True);value=s.func(x);step=.2
                for j in range(outer.iterations):
                    # A rejected line-search trial leaves x unchanged; rebuild its
                    # graph before a second autograd.grad, rather than reusing freed buffers.
                    value=s.func(x)
                    grad=torch.autograd.grad(value,x)[0];norm=torch.linalg.norm(grad)
                    if not torch.isfinite(norm) or norm<1e-12:break
                    candidate=projection(x-step*grad/norm).requires_grad_(True);v=s.func(candidate)
                    if not torch.isfinite(v):step*=.5;continue
                    s.path.append(float(value.detach()))
                    if v<value:
                        improvement=abs(float((value-v).detach()));x=candidate;value=v;step=min(.4,step*1.05)
                        if improvement<1e-5:break
                    else:step*=.5
                    if step<1e-6:break
                return x,value
        core.SGD_optim_torch.SGD=ProjectedGradient
        old_get=core.ICNN_Optim._get_obj_func
        def get(s,obj):
            fn,grad=old_get(s,obj);fn.project_config=obj;return fn,grad
        core.ICNN_Optim._get_obj_func=get
        self.capacity=torch.tensor([1758.,1758.,717.],dtype=torch.float64)
        self.flow=torch.tensor([330.,330.,136.],dtype=torch.float64)

    def decide(self,feedback,prices,previous,all_on=False):
        torch=self.torch;self.calls+=1;t=time.perf_counter()
        load=max(1.,feedback['y_Q_cool']/1000)
        # Direct use of FMI state; no unobserved future synthetic noise is accessed.
        ambient=[feedback.get('chi1.TConLvg',305.15)-273.15,
                 feedback.get('chi1.TConEnt',300.15)-273.15,feedback['y_TReturn']-273.15,feedback.get('y_dpCHW',60000)/1000]
        opt=self.core.ICNN_Optim(num_chiller=3,num_pump=3,unctrl_var=torch.tensor(ambient,dtype=torch.float64),
             constraint=load,optim='SGD',price=float(prices[0]),future_prices=list(prices[1:]),
             future_constraints=[load]*(self.horizon-1),horizon=self.horizon,use_rolling=True,
             prev_power=feedback['y_Psys']/1000,tes_soc=feedback['y_SOC']*3650,tes_config=dict(TES),tes_dt_hours=.25)
        # DFS still runs; all_on mode is an explicitly safety-restricted candidate set.
        original_dfs=self.core.dfs
        candidates=[]
        def dfs(*a,**kw):
            ch,pu=original_dfs(*a,**kw)
            candidates.append({'ch':ch.tolist() if ch is not None else [],'pu':pu.tolist() if pu is not None else []})
            if all_on:
                return torch.ones((1,3),dtype=torch.int64),torch.ones((1,3),dtype=torch.int64)
            return ch,pu
        self.core.dfs=dfs
        console=io.StringIO()
        try:
            with contextlib.redirect_stdout(console):seq1,seq2,sol,val=opt.search_SGD(self.capacity,self.ch,self.flow,self.pu)
        finally:self.core.dfs=original_dfs
        raw={'chiller_on':seq1,'pump_on':seq2,'solution':sol,'objective':float(val),
             'solve_seconds':time.perf_counter()-t,'candidate_sequences':candidates,'log':console.getvalue()[-3000:],
             'soc_from_fmu':feedback['y_SOC'],'room_from_fmu_K':feedback['y_TRoom'],
             'load_forecast':'persistence of current terminal cooling; not trained LSTM',
             'horizon':self.horizon,'PICNN_calls':self.net_calls['PICNN'],'FICNN_calls':self.net_calls['FICNN']}
        n=sum(seq1);m=sum(seq2);speeds=[];p=0
        for on in seq2:
            speeds.append(float(sol[1+n+p]) if on else .2);p+=int(bool(on))
        signed=float(sol[1+n+m])
        cmd={'u_chi_on':list(map(bool,seq1)),'u_chi_TSet':[float(sol[0])+273.15]*3,
             'u_chp_speed':speeds,'u_S_ch':max(0,signed)*1000,'u_S_dis':max(0,-signed)*1000,'u_TRoomSet':299.15}
        raw['requested_plr']=sol[1:1+n]
        return cmd,raw

def initial(g):
    return {'u_chi_on':[True]*3,'u_chi_TSet':[280.15]*3,'u_chp_speed':[.85]*3,
            'u_S_ch':0.,'u_S_dis':0.,'u_TRoomSet':299.15,
            'u_Q_int_conv':float(g.Q_int_conv_W),'u_Q_int_rad':float(g.Q_int_rad_W)}

def sanitize(master,command,feedback,cfg):
    q=max(0.,feedback['y_Q_cool'])
    command['u_chi_TSet']=[float(np.clip(v,278.71,280.15)) for v in command['u_chi_TSet']]
    command['u_chp_speed']=[float(np.clip(v,.2,1)) for v in command['u_chp_speed']]
    # Forbid wasting TES cold, based on latest observed terminal load (not guaranteed next interval).
    command['u_S_dis']=min(command['u_S_dis'],q)
    validated=master.validate_command(command,feedback['y_SOC'],cfg)
    validated.update({k:command[k] for k in ['u_Q_int_conv','u_Q_int_rad']})
    return validated

def simulate(master,gains,prices,args,optimizer,scenario):
    folder=OUT/scenario
    if folder.exists() and (folder/'results.csv').exists():
        retained=OUT/('attempt_'+dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'_'+scenario)
        folder.rename(retained);LOG.info('Preserved prior attempt at%s',retained)
    folder.mkdir(parents=True,exist_ok=True)
    cfg=master.Config(start_time=START,stop_time=STOP,step_size=STEP,sample_step=STEP,horizon=args.horizon)
    rows=[];events=[];session=master.FmuSession(FMU,'auto');current=START
    success=False;t0=time.perf_counter();previous=None;timing=[];supervised=0
    try:
        session.initialize(cfg,initial(gains.iloc[0]));first=session.read()
        save_json(folder/'initial.json',first)
        for k in range(args.steps):
            current=START+k*STEP;feedback=session.read();start=time.perf_counter();event={}
            if scenario=='baseline':
                cmd=initial(gains.iloc[k]);event={'mode':'all_on noTES26C baseline','solve_seconds':0.}
            else:
                future=prices[np.minimum(np.arange(k,k+args.horizon),671)]
                try:
                    cmd,event=optimizer.decide(feedback,future,previous,all_on=args.chiller_policy=='all_on')
                    event['mode']='ICNN_DFS_PGD'
                except Exception as exc:
                    cmd=initial(gains.iloc[k]);event={'mode':'safety_fallback','exception':str(exc),'solve_seconds':time.perf_counter()-start}
                    LOG.warning('Solver fallback step%s: %s',k,exc)
                cmd['u_Q_int_conv']=float(gains.iloc[k].Q_int_conv_W);cmd['u_Q_int_rad']=float(gains.iloc[k].Q_int_rad_W)
                requested={n:list(v) if isinstance(v,list) else v for n,v in cmd.items()}
                # Supply/room thermal emergency: explicit supervisory action, never recorded as optimizer execution.
                if feedback['y_TRoom']>299.65 or feedback['y_TSupCHW']>283.15:
                    cmd['u_chi_on']=[True]*3;cmd['u_chp_speed']=[1.]*3;cmd['u_chi_TSet']=[279.15]*3
                    supervised+=1;event['thermal_supervision']=True
                event['requested_command']=requested
            cmd=sanitize(master,cmd,feedback,cfg);session.set_command(cmd)
            applied=session.read();received=session.read_commands()
            flat=master.flatten_command(cmd)
            for name,v in flat.items():
                if name.startswith('u_chi_on['):continue  # Exporter refreshes Boolean event inputs during doStep.
                if not math.isclose(float(v),received['received__'+name],abs_tol=1e-7):raise RuntimeError('Input readback mismatch '+name)
            for receiver,src in master.RECEIVERS.items():
                if receiver.endswith('.on'):continue
                if 'received__'+receiver in received and not math.isclose(received['received__'+receiver],float(flat[src]),abs_tol=1e-7):
                    raise RuntimeError('Actuator receiver mismatch '+receiver)
            tick=time.perf_counter();status=session.do_step(current,STEP,new_step=True);physical_seconds=time.perf_counter()-tick
            after=session.read();readback=session.read_commands()
            for name,v in flat.items():
                if not math.isclose(float(v),readback['received__'+name],abs_tol=1e-7):raise RuntimeError('Post-step input readback mismatch '+name)
            for receiver,src in master.RECEIVERS.items():
                if 'received__'+receiver in readback and not math.isclose(readback['received__'+receiver],float(flat[src]),abs_tol=1e-7):
                    raise RuntimeError('Post-step actuator mismatch '+receiver)
            energy=(after['y_Eelectric']-feedback['y_Eelectric'])/3.6e6
            if energy<-.001:raise RuntimeError('Negative electric integral')
            row={'step':k,'time_s':current,'time_end_s':current+STEP,'scenario':scenario,
                 'date':(dt.datetime(2016,1,1)+dt.timedelta(seconds=current)).isoformat(),
                 'price_cny_kwh':float(prices[k]),'energy_kwh':energy,'cost_proxy_cny':energy*prices[k],
                 'fmi_status':status,'solve_seconds':event.get('solve_seconds',0),
                 'physical_seconds':physical_seconds,'controller_mode':event['mode'],
                 'supervised':bool(event.get('thermal_supervision',False)),**after,**flat,**readback}
            row.update({'before__'+n:v for n,v in feedback.items()})
            row['tes_ledger_error_J']=after['y_E_tes']-feedback['y_E_tes']-STEP*(.95*after.get('y_S_ch',cmd['u_S_ch'])-after.get('y_S_dis',cmd['u_S_dis'])/.92)
            rows.append(row);events.append({'step':k,**event,'applied_command':cmd});previous=cmd
            pd.DataFrame(rows).to_csv(folder/'results.csv',index=False,encoding='utf-8-sig')
            with (folder/'decisions.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps(events[-1],ensure_ascii=False,default=str)+'\n')
            if k%8==0 or k+1==args.steps:LOG.info('%s %s/%s T=%.3fC SOC=%.4f P=%.1fkW solver=%.2fs mode=%s',scenario,k+1,args.steps,after['y_TRoom']-273.15,after['y_SOC'],after['y_Psys']/1000,event.get('solve_seconds',0),event['mode'])
        success=len(rows)==672
    except Exception:
        error=traceback.format_exc();save_json(folder/'failure.json',{'step':len(rows),'time':current,'traceback':error});LOG.error('Scenario%s stopped: %s',scenario,error)
    finally:
        session.close()
        save_json(folder/'status.json',{'complete_672':success,'completed_steps':len(rows),'expected_steps':672,'requested_steps':args.steps,
                  'wall_seconds':time.perf_counter()-t0,'thermal_supervised_steps':supervised,'sampling':'900s endpoints only; within-step peaks cannot be certified'})
    return pd.DataFrame(rows)

def metrics(frame):
    if frame.empty:return {'completed_steps':0}
    temps=frame.y_TRoom-273.15
    m={'completed_steps':len(frame),'complete_672':len(frame)==672,'room_range_C':[float(temps.min()),float(temps.max())],
       'room_above26_endpoints':int((temps>26).sum()),'room_below20_endpoints':int((temps<20).sum()),
       'max_heat_residual_W':float(frame.y_Q_balance_error.abs().max()),'energy_kwh':float(frame.energy_kwh.sum()),
       'cost_proxy_cny':float(frame.cost_proxy_cny.sum()),'power_peak_sampled_kw':float(frame.y_Psys.max()/1000),
       'soc_range':[float(frame.y_SOC.min()),float(frame.y_SOC.max())],'final_soc':float(frame.y_SOC.iloc[-1]),
       'solver_seconds_mean':float(frame.solve_seconds.mean()),'solver_seconds_max':float(frame.solve_seconds.max()),
       'solver_seconds_median':float(frame.solve_seconds.median()),'solver_seconds_p95':float(frame.solve_seconds.quantile(.95)),
       'timing_note':'wall-clock timing includes scheduling/suspension/other processes; retain outliers, no claim of isolated CPU benchmark',
       'physical_seconds':float(frame.physical_seconds.sum()),'fallback_steps':int((frame.controller_mode=='safety_fallback').sum()),
       'supervised_steps':int(frame.supervised.sum()),'max_tes_ledger_J':float(frame.tes_ledger_error_J.abs().max()),
       'spill_sampled_max_kw':float(frame.get('y_Q_tes_spill',pd.Series([0])).max()/1000),
       'simultaneous_charge_discharge':int(((frame.u_S_ch>1e-6)&(frame.u_S_dis>1e-6)).sum()),
       'charged_input_cooling_kwh':float(frame.y_S_ch.sum()*.25/1000),
       'discharged_delivered_cooling_kwh':float(frame.y_S_dis.sum()*.25/1000),
       'peak_actual_charge_kw':float(frame.y_S_ch.max()/1000),
       'peak_actual_discharge_kw':float(frame.y_S_dis.max()/1000),
       'pump_spike_suppression_percent':None,'daily':[],
       'cooling_persistence_forecast_MAE_kw':float(abs(frame.y_Q_cool-frame.before__y_Q_cool).mean()/1000),
       'room_abs_error26_mean_K':float(abs(temps-26).mean()),
       'power_total_variation_kw':float(frame.y_Psys.diff().abs().sum()/1000),
       'max_endpoint_power_change_kw':float(frame.y_Psys.diff().abs().max()/1000) if len(frame)>1 else 0.,
       'chiller_switches':sum(int(frame[f'u_chi_on[{i}]'].astype(int).diff().abs().sum()) for i in range(1,4)),
       'initial_soc':float(frame.before__y_SOC.iloc[0]),
       'warmest_endpoint_time_s':float(frame.loc[frame.y_TRoom.idxmax(),'time_end_s']),
       'solver_over900_count':int((frame.solve_seconds>900).sum()),
       'daily_ledger_note':'SOC targets are observations, not enforced daily obligations; state starts30%, terminal30% soft target',
       'storage_withdrawal_from_initial_kwh':float((frame.before__y_SOC.iloc[0]-frame.y_SOC.iloc[-1])*3650),
       'supply_temperature_range_C':[float(frame.y_TSupCHW.min()-273.15),float(frame.y_TSupCHW.max()-273.15)],
       'header_dp_range_kpa':[float(frame.y_dpCHW.min()/1000),float(frame.y_dpCHW.max()/1000)],
       'supply_between556_and7_fraction':float(frame.y_TSupCHW.between(278.71-1e-4,280.15+1e-4).mean()),
       'limits':'900s endpoints do not resolve60s ramps or brief temperature excursions; no matched no-ramp counterfactual'}
    for date,g in frame.groupby(frame.time_s.map(lambda t:(dt.datetime(2016,1,1)+dt.timedelta(seconds=t)).date())):
        hours=(g.time_s%86400)/3600;morning=g.loc[hours<8,'y_SOC'];evening=g.loc[hours>=18,'y_SOC']
        m['daily'].append({'date':str(date),'morning_max_soc':float(morning.max()) if len(morning) else None,
                           'evening_min_soc':float(evening.min()) if len(evening) else None,
                           'depth_percentage_points':float((g.y_SOC.max()-g.y_SOC.min())*100),
                           'charge_kwh':float(g.y_S_ch.sum()*.25/1000),
                           'discharge_kwh':float(g.y_S_dis.sum()*.25/1000)})
    m['pump_endpoint_smoothness']={}
    for group in ['Pchp','Pctp']:
        for i in range(1,4):
            values=frame[f'y_{group}[{i}]']/1000
            m['pump_endpoint_smoothness'][f'{group}{i}']={'peak_sampled_kw':float(values.max()),
                'max_900s_endpoint_change_kw':float(values.diff().abs().max()) if len(values)>1 else 0.,
                'total_variation_kw':float(values.diff().abs().sum())}
    return m

def chart_library():
    target=OUT/'chart.umd.js'
    if not target.exists() and (ROOT/'assets/chart.umd.js').exists():
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(ROOT/'assets/chart.umd.js',target)
    if not target.exists():
        url='https://cdn.jsdelivr.net/npm/chart.js@4.4.8/dist/chart.umd.js'
        try:
            if os.name=='nt':
                command=f"$ErrorActionPreference='Stop'; $r=Invoke-WebRequest -UseBasicParsing -Uri '{url}' -TimeoutSec 25; [Console]::Out.Write([Convert]::ToBase64String($r.RawContentStream.ToArray()))"
                p=subprocess.run(['powershell.exe','-NoProfile','-Command',command],capture_output=True,timeout=35)
                if p.returncode:raise RuntimeError(p.stderr[-300:])
                data=base64.b64decode(p.stdout)
            else:data=urllib.request.urlopen(url,timeout=25).read()
            if len(data)<100000 or b'Chart.js' not in data:raise ValueError('Unexpected chart library')
            target.write_bytes(data)
        except Exception as exc:LOG.warning('Chart library unavailable; fallback interactive canvas: %s',exc)
    return target.read_text(encoding='utf-8') if target.exists() else ''

def generate_report(state,frame,baseline):
    m=metrics(frame);b=metrics(baseline);state['metrics']=m;state['baseline_metrics']=b
    oldpath=ROOT/'experiment_20261030/results/analysis_metrics.json'
    old=json.loads(oldpath.read_text(encoding='utf-8')) if oldpath.exists() else {}
    state['historical_metrics']=old
    state['supplementary_evidence']={}
    for name in ['solver_repeat_audit.json','verification.json','input_probe.json']:
        p=OUT/name
        if p.exists():state['supplementary_evidence'][name]=json.loads(p.read_text(encoding='utf-8'))
    bridge=OUT/'export/bridge_result.json'
    if bridge.exists():
        state['mworks_export_evidence']=json.loads(bridge.read_text(encoding='utf-8'))
        check=next((op for op in state['mworks_export_evidence'].get('operations',[]) if op['name']=='check'),{})
        message=re.sub(r'\x1b\[[0-9;]*m','',str(check.get('message','')))
        counts=re.search(r'模型有\s*(\d+)\s*个错误和\s*(\d+)\s*个警告',message)
        if counts:state['mworks_check_summary']={'errors':int(counts[1]),'warnings':int(counts[2])}
    if len(frame) and len(baseline):
        state['comparison']={'cost_proxy_difference_cny':m['cost_proxy_cny']-b['cost_proxy_cny'],
             'energy_difference_kwh':m['energy_kwh']-b['energy_kwh'],
             'observed_cost_reduction_percent':100*(1-m['cost_proxy_cny']/b['cost_proxy_cny']),
             'observed_energy_reduction_percent':100*(1-m['energy_kwh']/b['energy_kwh']),
             'sampled_peak_change_kw':m['power_peak_sampled_kw']-b['power_peak_sampled_kw'],
             'both_672':len(frame)==len(baseline)==672,
             'terminal_soc_difference':m['final_soc']-b['final_soc'],
             'fair_savings_proven':False,
             'reason':'Different final storage/thermal states and dispatch; report observed policy difference, not isolated TES efficiency or global optimality'}
    decisions=OUT/state.get('policy','enumerate')/'decisions.jsonl'
    if decisions.exists():
        events=[json.loads(line) for line in decisions.read_text(encoding='utf-8').splitlines() if line.strip()]
        actual=[e for e in events if e.get('mode')=='ICNN_DFS_PGD']
        state['runtime_decision_audit']={'records':len(events),'successful_optimizer_calls':len(actual),
            'horizon_steps':sorted(set(e['horizon'] for e in actual)),
            'network_calls_last':{n:actual[-1].get(n) if actual else None for n in ['PICNN_calls','FICNN_calls']},
            'nominal_step_h':.25,'forecast_type':'current observed load persistence',
            'notes':'Original trained networks called by originalConfig; continuous solver changed to explicit temporaryPGD; no trained LSTM invoked.'}
        residuals=[];differences=0
        for e in actual:
            if e['step']>=len(frame):continue
            cmd=e['requested_command'];active=[q for q,on in zip([1758.,1758.,717.],e['chiller_on']) if on]
            planned=sum(q*plr for q,plr in zip(active,e['requested_plr']))
            requested=float(frame.before__y_Q_cool.iloc[e['step']])/1000+(cmd['u_S_ch']-cmd['u_S_dis'])/1000
            residuals.append(abs(planned-requested))
            differences+=int(any(cmd.get(n)!=e['applied_command'].get(n) for n in cmd if n in e['applied_command']))
        state['runtime_decision_audit'].update(
            max_first_step_proxy_balance_residual_kw=max(residuals) if residuals else None,
            mean_first_step_proxy_balance_residual_kw=float(np.mean(residuals)) if residuals else None,
            requested_vs_applied_different_steps=differences,
            note_no_PLR_pin='requested proxy PLR is not a directly actuated FMU input; actual PLR diagnostic is read separately')
    state['completion_vs_acceptance']={'FMI_run_complete':bool(m.get('complete_672')),
        'baseline_complete':bool(b.get('complete_672')),'engineering_acceptance_passed':False,
        'reason':'Supply temperature, header pressure, switching constraints and optimization balance require correction; no full comfort/peak-shaving/global-optimum claim.'}
    save_json(OUT/'audit_results.json',state)
    status='完成672步' if m.get('complete_672') else f'未完成：{len(frame)}/672步'
    def number(v,suffix='',digits=2):
        if v is None:return '未验证'
        return (f'{v:.2e}' if 0<abs(v)<1e-4 else f'{v:,.{digits}f}')+suffix
    findings=''.join('<tr><th>'+html.escape(a)+'</th><td>'+html.escape(b)+'</td></tr>' for a,b in state['algorithm_audit']['findings'])
    rows=[]
    full=m.get('complete_672',False)
    switch_status=('完全解决（本次轨迹）' if full and state.get('policy')=='enumerate' and not m.get('fallback_steps') and not m.get('supervised_steps') else '显著改善（含安全监督）') if full and m.get('room_range_C',[0,100])[1]<40 else '仍存缺陷 / 未验证'
    rows.append(['切机崩溃/57.41°C','原动态策略578步附近失败',switch_status,'完成周仿真也不证明全部切机工况安全；安全限制与回退次数见记录'])
    rows.append(['室温20—26°C','旧完成场景最高26.36°C','完全解决（采样点）' if full and m['room_range_C'][0]>=20 and m['room_range_C'][1]<=26 else '仍存缺陷/未验证','900s观测不能证明步内始终≤26°C'])
    cycle_ok=full and len(m['daily'])==7 and all(d['morning_max_soc'] is not None and d['morning_max_soc']>=.95-1e-6 and d['evening_min_soc'] is not None and d['evening_min_soc']<=.10+1e-6 for d in m['daily'])
    rows.append(['冰槽日循环','旧SOC约5%—95%，非95%深度','完全解决（目标循环）' if cycle_ok else '仍存缺陷 / 未达到循环目标','表后列出清晨/傍晚SOC；从95%到5%是90个百分点；模型没有强制日满充要求'])
    rows.append(['水泵尖峰','旧60s采样发现功率峰值','未验证','900s端点无法解析60s升速，且没有同工况禁用限速对照，压制率不编造'])
    rows.append(['水力及供水达标','旧供回压差远低于180kPa','仍存缺陷 / 需校准','动态泵速及停机混合可能造成低压差和供水偏高，极值见完整指标'])
    balance_audit=state.get('runtime_decision_audit',{})
    rows.append(['优化解可行性','旧有软罚与PLR执行映射问题','仍存缺陷',
        '首步代理冷量平衡最大残差'+number(balance_audit.get('max_first_step_proxy_balance_residual_kw'),'kW')+'；返回解不等于满足硬约束'])
    repeat=state.get('supplementary_evidence',{}).get('solver_repeat_audit.json',{})
    rows.append(['确定性与PSO比较','历史无充分重复对照','显著改善（单工况重复）' if repeat.get('exact_repeat') else '未验证','两次同输入重解一致；未运行PSO及完整周重复，不宣称优于PSO或全局凸'])
    def badge(v):
        label=html.escape(str(v));color='#65d9c6' if str(v).startswith('完全解决') else '#eab35f' if str(v).startswith('显著改善') else '#fa939a'
        return '<span style="color:'+color+';border:1px solid currentColor;border-radius:6px;padding:3px 6px">'+label+'</span>'
    checks=''.join('<tr>'+''.join('<td>'+(badge(v) if i==2 else html.escape(str(v)))+'</td>' for i,v in enumerate(row))+'</tr>' for row in rows)
    daily=''.join('<tr><td>'+html.escape(row['date'])+'</td><td>'+number(row['morning_max_soc'],'',4)+'</td><td>'+number(row['evening_min_soc'],'',4)+'</td></tr>' for row in m.get('daily',[]))
    if len(frame):
        data={'day':((frame.time_end_s-START)/86400).tolist(),'room':(frame.y_TRoom-273.15).tolist(),
              'outdoor':(frame.y_TOutdoor-273.15).tolist(),'soc':frame.y_SOC.tolist(),
              'charge':(frame.y_S_ch/1000).tolist(),'discharge':(frame.y_S_dis/1000).tolist(),
              'power':(frame.y_Psys/1000).tolist(),'price':frame.price_cny_kwh.tolist(),
              'chp':(sum(frame[f'y_Pchp[{i}]'] for i in range(1,4))/1000).tolist(),
              'ctp':(sum(frame[f'y_Pctp[{i}]'] for i in range(1,4))/1000).tolist()}
    else:data={'day':[],'room':[],'outdoor':[],'soc':[],'charge':[],'discharge':[],'power':[],'price':[],'chp':[],'ctp':[]}
    if len(frame):
        for group in ['chp','ctp']:
            for i in range(1,4):data[f'{group}{i}']=(frame[f'y_P{group}[{i}]']/1000).tolist()
        data['baselinePower']=[float(baseline.y_Psys.iloc[i]/1000) if i<len(baseline) else None for i in range(len(frame))]
    library=chart_library();escaped_state=html.escape(json.dumps(state,ensure_ascii=False,indent=2,default=str))
    cards=[('推进进度',status),('室温极值',('未验证' if not len(frame) else '～'.join(number(v,'°C') for v in m['room_range_C']))),
           ('热量残差',number(m.get('max_heat_residual_W'),' W',6)),('代理电价运行费',number(m.get('cost_proxy_cny'),' 元')),
           ('总电量',number(m.get('energy_kwh'),' kWh')),('水泵尖峰压制率','未验证'),
           ('求解平均/最大',number(m.get('solver_seconds_mean'),' s')+' / '+number(m.get('solver_seconds_max'),' s')),
           ('回退/监督步数',str(m.get('fallback_steps',0))+' / '+str(m.get('supervised_steps',0)))]
    cards_html=''.join('<div class="card"><small>'+a+'</small><strong>'+v+'</strong></div>' for a,v in cards)
    css='''*{box-sizing:border-box}body{margin:0;background:#0d1423;color:#dce7f5;font:15px/1.7 system-ui,"Microsoft YaHei",sans-serif}aside{position:fixed;width:225px;padding:30px 24px;height:100vh;background:#111e32;border-right:1px solid #25344b}a{color:#74d5d0}aside a{display:block;margin:18px 0;text-decoration:none}main{margin-left:225px;padding:35px clamp(18px,4vw,65px);max-width:1600px}h1{font-size:30px;line-height:1.35}h2{margin-top:45px;color:#fff}p{max-width:1050px}.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}.card{background:#17253a;padding:18px;border:1px solid #2b3c53;border-radius:12px}.card small{display:block;color:#a9bdd5}.card strong{display:block;font-size:21px;margin-top:6px}.notice{border-left:4px solid #e4b15b;padding:12px 18px;background:#293041;border-radius:4px}.table{overflow:auto}table{border-collapse:collapse;width:100%;background:#142036}th,td{text-align:left;padding:12px 15px;border-bottom:1px solid #2a3c53;vertical-align:top}th{color:#94ddd5;min-width:160px}td{min-width:180px}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}.charts{display:grid;grid-template-columns:1fr 1fr;gap:20px}.plot{height:355px;background:#17253a;padding:16px;border-radius:12px;min-width:0}.plot canvas{width:100%!important;max-height:300px}select,button{padding:9px;background:#21354d;color:#fff;border:1px solid #45627e;border-radius:6px}body.light{background:#f2f6fa;color:#26354a}body.light aside,body.light .card,body.light table,body.light .plot{background:#fff}body.light h1,body.light h2{color:#17253a}body.light .notice{background:#fff4df}footer{margin-top:35px;color:#91a5bf}@media(max-width:1000px){.grid{grid-template-columns:1fr 1fr}.charts{grid-template-columns:1fr}}@media(max-width:650px){aside{position:static;width:auto;height:auto;padding:14px}aside a{display:inline-block;margin:4px 10px}main{margin:0;padding:20px 14px}h1{font-size:24px}.card strong{font-size:17px}.plot{height:310px}.notice{overflow-wrap:anywhere}}'''
    script='''const D=DATA;const chartObjects=[];let view=0;function series(label,key,color,axis='y'){return {label,data:D.day.map((x,i)=>({x,y:D[key][i]})),borderColor:color,backgroundColor:color,pointRadius:0,borderWidth:1.6,yAxisID:axis}}const specs=[['c1','室温 / 室外温度',[series('室温°C','room','#65d9c6'),series('室外°C','outdoor','#eab35f'),{label:'26°C上限',data:D.day.map(x=>({x,y:26})),borderColor:'#fa737b',borderDash:[5,5],pointRadius:0}],false],['c2','SOC与充放冷热功率',[series('充冷kW','charge','#6ca8ed'),series('放冷kW','discharge','#eab35f'),series('SOC','soc','#65d9c6','y1')],true],['c3','冷冻泵 / 冷却泵电功率',[series('冷冻泵合计kW','chp','#65d9c6'),series('冷却泵合计kW','ctp','#ae9af2')],false],['c4','总电功率与代理电价',[series('Psys kW（9台设备）','power','#6ca8ed'),series('广东代理RTP 元/kWh','price','#eab35f','y1')],true]];if(window.Chart){Chart.defaults.color='#aebed2';specs.forEach(s=>{let scales={x:{type:'linear',title:{display:true,text:'距起点 / 天'},grid:{color:'#2a3a50'}},y:{grid:{color:'#2a3a50'}}};if(s[3])scales.y1={position:'right',grid:{drawOnChartArea:false}};chartObjects.push(new Chart(document.getElementById(s[0]),{type:'line',data:{datasets:s[2]},options:{animation:false,responsive:true,maintainAspectRatio:false,interaction:{mode:'nearest',intersect:false},plugins:{title:{display:true,text:s[1]},legend:{labels:{boxWidth:14}}},scales}}))})}else{specs.forEach(s=>{const c=document.getElementById(s[0]);c.width=900;c.height=400;const ctx=c.getContext('2d');ctx.fillStyle='#aebed2';ctx.font='18px sans-serif';ctx.fillText(s[1]+'（离线基础绘制）',20,30);s[2].forEach(z=>{let v=z.data;let max=Math.max(...v.map(p=>p.y),1);ctx.strokeStyle=z.borderColor;ctx.beginPath();v.forEach((p,i)=>{let x=30+830*p.x/7,y=365-290*p.y/max;i?ctx.lineTo(x,y):ctx.moveTo(x,y)});ctx.stroke()})})}document.getElementById('range').onchange=e=>{let day=+e.target.value;chartObjects.forEach(c=>{c.options.scales.x.min=day<0?0:day;c.options.scales.x.max=day<0?7:day+1;c.update()})};document.getElementById('theme').onclick=()=>document.body.classList.toggle('light');document.documentElement.dataset.ready='true';document.documentElement.dataset.chartCount=specs.length;'''.replace('DATA',json.dumps(data,allow_nan=False))
    pump_series=','.join("series('"+label+"','"+key+"','"+color+"')" for label,key,color in [
        ('冷冻泵1 kW','chp1','#52c7b4'),('冷冻泵2 kW','chp2','#68a5ec'),('冷冻泵3 kW','chp3','#b19af0'),
        ('冷却泵1 kW','ctp1','#eab35f'),('冷却泵2 kW','ctp2','#e47f91'),('冷却泵3 kW','ctp3','#9cbd65')])
    if len(frame):
        script=script.replace("[series('冷冻泵合计kW','chp','#65d9c6'),series('冷却泵合计kW','ctp','#ae9af2')]",'['+pump_series+']')
        if len(baseline):script=script.replace("[series('Psys kW（9台设备）','power','#6ca8ed'),", "[series('Psys kW（9台设备）','power','#6ca8ed'),series('无TES全部在线基准kW','baselinePower','#a3b2c8'),")
    script=script.replace("document.getElementById('theme').onclick=()=>document.body.classList.toggle('light');", "document.getElementById('theme').onclick=()=>{let light=document.body.classList.toggle('light');chartObjects.forEach(c=>{let color=light?'#3f5269':'#b6c7dc';c.options.plugins.title.color=color;c.options.plugins.legend.labels.color=color;Object.values(c.options.scales).forEach(s=>{s.ticks.color=color;if(s.title)s.title.color=color;s.grid.color=light?'#dce4ed':'#2a3a50'});c.update()})};")
    script=script.replace("['c1','室温 / 室外温度'","['c1','室温（左轴）/ 室外温度（右轴）'")
    script=script.replace("series('室外°C','outdoor','#eab35f')","series('室外°C','outdoor','#eab35f','y1')")
    script=script.replace("pointRadius:0}],false],['c2'","pointRadius:0}],true],['c2'")
    script=script.replace("if(s[3])scales.y1={position:'right',grid:{drawOnChartArea:false}};", "if(s[3])scales.y1={position:'right',grid:{drawOnChartArea:false}};if(s[0]==='c1'){scales.y={min:25.5,max:26.8,title:{display:true,text:'室温 °C'},grid:{color:'#2a3a50'}};scales.y1.title={display:true,text:'室外 °C'}};")
    status_error=html.escape(state.get('failure',''))
    body=f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>冷站FMI协同仿真实验及MPC闭环评估报告</title><style>{css}</style></head><body><aside><strong>冷站 · FMI 审计</strong><a href="#overview">01 指标总览</a><a href="#algorithm">02 算法证据</a><a href="#acceptance">03 历史缺陷验收</a><a href="#curves">04 交互曲线</a><a href="#method">05 边界与方法</a><a href="#evidence">06 完整诊断</a><button id="theme">深色 / 浅色</button></aside><main><section id="overview"><p>2016浙江历史ERA5天气 × 合成医院内扰 × 广东代理电价</p><h1>冷站FMI协同仿真实验<br>及MPC闭环评估报告</h1><p>汇报口径：学生向导师报告实际执行与证据。目标时域16934400—17539200秒，900秒通信，672步。本页不把预期验收条件当成已实现结果。</p><p class="notice">{html.escape(state.get('price',{}).get('provenance','电价待检查'))}。内扰为合成显热；3650/500/700为用户场景参数。{status_error}</p><div class="grid">{cards_html}</div></section><section id="algorithm"><h2>算法机理与实际调用审计</h2><div class="table"><table>{findings}</table></div><p>运行引擎：原ICNN_Config与search_SGD/DFS、已训练权重＋显式临时PGD/边界覆盖。原始项目文件保持不变。室温参与安全监督，SOC参与储能状态重置；没有建筑温度预测约束，因此不宣称完整建筑舒适度EMPC。</p></section><section id="acceptance"><h2>历史问题逐项验收</h2><div class="table"><table><tr><th>项目</th><th>历史证据</th><th>本次判断</th><th>证据限制</th></tr>{checks}</table></div><h3>日循环核算</h3><div class="table"><table><tr><th>日期</th><th>00—08时最高SOC</th><th>18—24时最低SOC</th></tr>{daily or '<tr><td colspan="3">无有效完整轨迹，未验证</td></tr>'}</table></div></section><section id="curves"><h2>四组交互曲线</h2><p><label>查看区间 <select id="range"><option value="-1">完整7天</option>{''.join(f'<option value="{i}">第{i+1}天</option>' for i in range(7))}</select></label> 点击图例可隐藏曲线，悬停查看数据。仅900秒端点；空图表示没有可用仿真证据。</p><div class="charts">{''.join(f'<div class="plot"><canvas id="c{i}"></canvas></div>' for i in range(1,5))}</div></section><section id="method"><h2>研究边界与公平性</h2><p>总电功率仍采用源码定义：三台冷机＋六台泵，未包含塔风机、末端风机和蓄冷辅机。新旧实验天气、内扰及控制器不同，不能直接由跨实验费用差计算节省率。若基准完成，费用仅称代理电价下的整套策略比较；SOC与建筑期末状态不等时存在储能透支影响。</p><p>基准完成步数：{b.get('completed_steps',0)}；基准电量：{number(b.get('energy_kwh'),'kWh')}；基准代理费用：{number(b.get('cost_proxy_cny'),'元')}。没有匹配禁用泵限速对照，不计算尖峰压制百分比。没有重复PSO试验，不比较随机算法优劣。</p><p>价格替换入口：<code>--price-csv PATH</code>，文件包含672条绝对time_s与price_cny_kwh。目标预测窗末端价格采用末值保持，不视为真实跨周电价。7天总费用为累计电能差乘区间价格。</p></section><section id="evidence"><h2>完整诊断与可追溯记录</h2><details><summary>展开输入哈希、参数覆盖、算法调用、错误及指标</summary><pre>{escaped_state}</pre></details></section><footer>自动化脚本：run_cosim_audit_and_report.py · 状态和曲线由真实落盘记录生成 · 不保证全局最优或临床适用性</footer></main><script>{library.replace('</script','<\\/script')}</script><script>{script}</script></body></html>'''
    dimension_rows=[
      ['电量与费用',number(m.get('energy_kwh'),'kWh')+'；'+number(m.get('cost_proxy_cny'),'元'),'基准费用'+number(b.get('cost_proxy_cny'),'元')+'；仅代理电价及九设备统计口径'],
      ['计算时间',number(m.get('solver_seconds_mean'),'s均值')+' / '+number(m.get('solver_seconds_max'),'s最大'),'物理推进累计'+number(m.get('physical_seconds'),'s')+'；超900s求解次数'+str(m.get('solver_over900_count','未统计'))],
      ['出力平滑',str(m.get('chiller_switches','未统计'))+'次冷机使能变化','总功率端点最大变化'+number(m.get('max_endpoint_power_change_kw'),'kW')+'；不等于步内爬坡速率'],
      ['稳定与复现','同工况重复解一致' if repeat.get('exact_repeat') else '未验证','完整轨迹、随机PSO及鲁棒性优越性未证明'],
      ['供水与水力',('～'.join(number(x,'°C') for x in m.get('supply_temperature_range_C',[])) or '未验证'),('总管压差'+'～'.join(number(x,'kPa') for x in m.get('header_dp_range_kpa',[])) or '未验证')],
      ['预测与状态','当前冷量持续值预测；SOC实际状态重置','一步持续预测MAE'+number(m.get('cooling_persistence_forecast_MAE_kw'),'kW')+'；不是LSTM精度'],
      ['期末储能',number(m.get('final_soc'),'',4),'相对期初提取储能'+number(m.get('storage_withdrawal_from_initial_kwh'),'kWh')+'；负值表示余留更多冷量'],
      ['储能实际利用','充冷'+number(m.get('charged_input_cooling_kwh'),'kWh')+' / 放冷'+number(m.get('discharged_delivered_cooling_kwh'),'kWh'),'实际峰值充/放'+number(m.get('peak_actual_charge_kw'),'kW')+' / '+number(m.get('peak_actual_discharge_kw'),'kW')],
    ]
    dimension='<h3>四维评价与物理边界</h3><div class="table"><table><tr><th>维度</th><th>实际指标</th><th>解释</th></tr>'+''.join('<tr>'+''.join('<td>'+html.escape(str(v))+'</td>' for v in row)+'</tr>' for row in dimension_rows)+'</table></div>'
    body=body.replace('<section id="method"><h2>研究边界与公平性</h2>','<section id="method"><h2>研究边界与公平性</h2>'+dimension)
    if full:
        takeaway=f'本次完成672步：采样室温{m["room_range_C"][0]:.2f}—{m["room_range_C"][1]:.2f}°C，SOC{m["soc_range"][0]*100:.2f}%—{m["soc_range"][1]*100:.2f}%，求解器回退{m["fallback_steps"]}次、安全监督{m["supervised_steps"]}次。联动运行完成，但26°C上限、95%日满充和全厂经济最优均未由此证明。'
        body=body.replace('<div class="grid">'+cards_html+'</div>','<div class="grid">'+cards_html+'</div><p>'+takeaway+'</p>')
        critical='<p class="notice"><strong>工程与算法验收尚未通过。</strong>供水采样最高'+number(m['supply_temperature_range_C'][1],'°C')+'，冷机使能变化'+str(m['chiller_switches'])+'次；首步代理冷量平衡最大残差'+number(balance_audit.get('max_first_step_proxy_balance_residual_kw'),'kW')+'。这组轨迹可证明联动执行及能量账一致，不能作为已满足供水、启停寿命和优化可行性要求的调度方案。</p>'
        body=body.replace('<section id="algorithm">',critical+'<section id="algorithm">')
    if len(frame) and len(baseline):
        raw=f'<h3>同场景策略比较</h3><div class="table"><table><tr><th>指标</th><th>滚动调度＋TES＋监督</th><th>全部在线、泵85%、无TES</th></tr><tr><td>累计电量</td><td>{m["energy_kwh"]:,.2f} kWh</td><td>{b["energy_kwh"]:,.2f} kWh</td></tr><tr><td>广东代理电费</td><td>{m["cost_proxy_cny"]:,.2f} 元</td><td>{b["cost_proxy_cny"]:,.2f} 元</td></tr><tr><td>采样功率峰值</td><td>{m["power_peak_sampled_kw"]:,.2f} kW</td><td>{b["power_peak_sampled_kw"]:,.2f} kW</td></tr><tr><td>最高室温</td><td>{m["room_range_C"][1]:.3f}°C</td><td>{b["room_range_C"][1]:.3f}°C</td></tr><tr><td>期末SOC</td><td>{m["final_soc"]*100:.3f}%</td><td>{b["final_soc"]*100:.3f}%</td></tr></table></div><p>观察到费用低{100*(1-m["cost_proxy_cny"]/b["cost_proxy_cny"]):.2f}%，同时改变了机组组合与泵速，并存在供水品质差异和期末状态差异；这不是冰蓄冷独立收益。采样全周功率峰值反而比基准高{m["power_peak_sampled_kw"]-b["power_peak_sampled_kw"]:.2f} kW，不能宣称已实现全周峰值削减。</p>'
        body=body.replace('<h3>四维评价与物理边界</h3>',raw+'<h3>四维评价与物理边界</h3>')
    followup='<h3>建议的下一轮修正顺序</h3><ol><li>先统一代理与FMU的冷量、流量、支路测点及PLR执行关系，增加硬可行性验收；当前软罚残差不可忽略。</li><li>完善停机支路隔离、泵台数与最小启停时间，保留本次失败或监督证据。</li><li>在满足供水和舒适约束后，再扩大跨夜—峰段预测时域，并验证末端SOC价值与储能能力。</li><li>加入相同设备调度下的无TES消融、限速开关匹配对照与更细诊断采样，再讨论冰槽独立收益及尖峰压制率。</li><li>取得浙江电价后替换代理文件，补齐全站辅机电耗；若比较PSO，应采用相同约束、预算和多次重复试验。</li></ol>'
    body=body.replace('<section id="evidence">',followup+'<section id="evidence">')
    body=body.replace('</style>','body.light th{color:#24586a}body.light aside a{color:#147b82}body.light .card small{color:#526780}body.light td span{filter:brightness(.62)}</style>')
    REPORT.write_text(body,encoding='utf-8');LOG.info('REPORT %s',REPORT.as_uri());print(REPORT.as_uri(),flush=True)

def main():
    os.chdir(ROOT)  # Relative weather path in relocated FMU resolves here.
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--steps',type=int,default=672);parser.add_argument('--horizon',type=int,default=24)
    parser.add_argument('--iterations',type=int,default=30);parser.add_argument('--skip-export',action='store_true')
    parser.add_argument('--price-csv');parser.add_argument('--chiller-policy',choices=['enumerate','all_on'],default='enumerate')
    parser.add_argument('--baseline',action='store_true');parser.add_argument('--report-only',action='store_true')
    args=parser.parse_args();OUT.mkdir(parents=True,exist_ok=True)
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s',handlers=[logging.StreamHandler(),logging.FileHandler(OUT/'execution.log',encoding='utf-8')])
    state={'phase':'preflight','success':False,'policy':args.chiller_policy,'python':sys.version,'python_bits':struct.calcsize('P')*8,
           'config':vars(args),'scenario_TES':TES,'nominal_tank_kwh':4000,'actual_time':[START,STOP,STEP],
           'original_case_clock_note':'case_study is offline index-based; no blindly replacing every zero. FMI driver absolute clock forced by overlay.'}
    frame=pd.DataFrame();base=pd.DataFrame();report_written=False
    try:
        state['algorithm_audit']=audit_algorithm();LOG.info('PHASE1 static algorithm audit completed')
        if args.report_only:
            existing=OUT/'audit_results.json'
            if existing.exists():state=json.loads(existing.read_text(encoding='utf-8'))
            state['algorithm_audit']=audit_algorithm()
            state['parameter_alignment']=source_parameter_audit()
            for folder in [args.chiller_policy,'baseline']:
                p=OUT/folder/'results.csv'
                if p.exists():
                    if folder=='baseline':base=pd.read_csv(p)
                    else:frame=pd.read_csv(p)
            generate_report(state,frame,base);report_written=True;return 0
        if not 1<=args.steps<=672 or args.horizon<24:raise ValueError('steps1..672 and horizon>=24 required')
        gains,state['gains']=load_gains();prices,state['price']=load_prices(args.price_csv)
        state['parameter_alignment']=source_parameter_audit()
        state['source']={'model':digest(MODEL),'weather':digest(WEATHER),'snapshot':snap(MODEL,OUT/'source')}
        state['fmu']=ensure_fmu(args.skip_export)
        master=configure_master();state['phase']='load_trained_optimizers'
        optimizer=AuditedOptimizer(args.horizon,args.iterations)
        LOG.info('Loaded trained PICNN/FICNN; runtime overlay now active')
        state['phase']='simulation'
        frame=simulate(master,gains,prices,args,optimizer,args.chiller_policy)
        state['runtime']={'optimizer_calls':optimizer.calls,'network_forward_calls':optimizer.net_calls,
                          'load_forecast':'persistence, not learned forecast','iterations_limit':args.iterations,
                          'temperature_state':'read every step; supervision only, not optimizer state equation'}
        if args.baseline:base=simulate(master,gains,prices,args,None,'baseline')
        state['success']=len(frame)==672;state['phase']='report'
    except Exception:
        state['failure']=traceback.format_exc();LOG.error(state['failure'])
        state['recovery_guidance']=['FMU lacks new inputs: re-export saved source with MWORKS FMI2 CS win64.',
            'Architecture/DLL error: use64bit Python andwin64 FMU; install matching Microsoft VC++ runtime or re-export with available dependencies; never copy unknown DLLs.',
            'API unavailable: open Sysplorer with saved model; retain old FMU and retry after a successful check/export.',
            'Missing gains/ambiguous timestamps: preserve originals; do not fabricate missing clinical/scenario records.',
            'No false-success fallback: report and partial trajectories are still generated when prerequisites cannot be repaired safely.']
        if 'algorithm_audit' not in state:state['algorithm_audit']={'findings':[['审计失败',state['failure']]]}
    finally:
        if not report_written:generate_report(state,frame,base)
    return 0 if state['success'] else 2

if __name__=='__main__':
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr,'reconfigure'):sys.stderr.reconfigure(encoding='utf-8')
    raise SystemExit(main())
