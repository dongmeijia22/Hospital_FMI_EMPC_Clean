#!/usr/bin/env python3
"""Generate SYNTHETIC hospital sensible gains and safely refactor the Modelica source.

Python >=3.10 and numpy. No measured occupancy or equipment gains are implied.
All powers are W; 672 interval-start records cover [16934400,17539200).
Only this script's source blocks are changed. Existing older backups are retained.
"""
from __future__ import annotations
import argparse
import csv
import datetime as dt
import difflib
import hashlib
import io
import json
import logging
from pathlib import Path
import re
import shutil
import sys
import numpy as np

ROOT=Path(__file__).resolve().parent
MODEL=ROOT/'Model3_ThreeChillersPumps_PID.mo'
CSV=ROOT/'hospital_internal_loads_7days.csv'
START_TIME=16934400
STOP_TIME=17539200
STEP_SIZE=900
FIELDS=['time_s','Q_occ_W','Q_light_W','Q_equip_W','Q_int_conv_W','Q_int_rad_W']
LOG=logging.getLogger('hospital_refactor')

SOLAR='''  // Simplified weather-driven irradiation weights; not geometric facade transposition.
  theZon.solRad = {
    0.7 * weaDat.weaBus.HDirNor + 0.3 * weaDat.weaBus.HDifHor,
    0.9 * weaDat.weaBus.HDirNor + 0.3 * weaDat.weaBus.HDifHor,
    0.7 * weaDat.weaBus.HDirNor + 0.3 * weaDat.weaBus.HDifHor,
    0.1 * weaDat.weaBus.HDirNor + 0.5 * weaDat.weaBus.HDifHor
  };'''
INPUTS='''
  input Modelica.Units.SI.HeatFlowRate u_Q_int_conv=250000
    "Convective internal gain from people/lights/equipment (W)";
  input Modelica.Units.SI.HeatFlowRate u_Q_int_rad=300000
    "Radiative internal gain from people/lights/equipment (W)";'''
SOURCES='''  // External sensible internal gains; defaults allow standalone execution.
  Modelica.Thermal.HeatTransfer.Sources.PrescribedHeatFlow heatSource_Conv
    "Controlled convective heat flow directly into room air"
    annotation (Placement(transformation(extent={{-260,110},{-240,130}})));

  Modelica.Thermal.HeatTransfer.Sources.PrescribedHeatFlow heatSource_Rad
    "Controlled radiative heat flow into walls and floor"
    annotation (Placement(transformation(origin={-260,230}, extent={{-10,-10},{10,10}})));'''
GAIN_EQUATIONS='''  // Positive gain sources inject heat; heatSink remains a separate cooling sink.
  heatSource_Conv.Q_flow = u_Q_int_conv;
  connect(heatSource_Conv.port, theZon.intGainsConv)
    annotation (Line(points={{-240,120},{-226,120},{-226,174},{-230,174}}, color={191,0,0}));
  heatSource_Rad.Q_flow = u_Q_int_rad;'''

def sha(data):return hashlib.sha256(data).hexdigest()

def half_sine(hours,start,end):
    inside=(hours>=start)&(hours<=end)
    return np.where(inside,np.sin(np.pi*np.clip((hours-start)/(end-start),0,1)),0)

def generate():
    timestamps=np.arange(START_TIME,STOP_TIME,STEP_SIZE,dtype=np.int64)
    origin=dt.datetime(2016,1,1)
    dates=[origin+dt.timedelta(seconds=int(t)) for t in timestamps]
    hours=np.array([d.hour+d.minute/60 for d in dates])
    weekend=np.array([d.weekday()>=5 for d in dates])
    # Local RandomState gives the exact np.random.seed(42)/normal sequence,
    # without modifying random state in a Python caller importing this module.
    rng=np.random.RandomState(42)
    fluct=np.clip(rng.normal(1.0,.12,len(timestamps)),.8,1.25)
    outpatient=np.maximum(half_sine(hours,8,11.5),half_sine(hours,14,17))
    # User did not specify the small visiting increment: choose 20 kW at 18:30.
    visiting=20000*half_sine(hours,17.5,19.5)
    occ=140000+visiting+180000*np.where(weekend,.45,1)*outpatient*fluct
    # Daytime plateau, with linear start/end ramps; weekend scales TOTAL peak,
    # retaining the same 40 kW hygiene/safety lighting base at night.
    lights_profile=np.interp(hours,[0,6,8,18,22,24],[0,0,1,1,0,0])
    light=40000+(250000*np.where(weekend,.65,1)-40000)*lights_profile
    # Exam schedule: two sessions and lunch reduction. Half-hour cyclic pulse
    # of 60%/100% represents an aggregate assumed duty cycle, not actual CT data.
    equipment_profile=np.interp(hours,[0,7,8,11.5,12,13.5,14,17,18,24],
                                [0,0,1,1,.25,.25,1,1,0,0])
    duty=np.where((np.arange(len(timestamps))%4)<2,1,.60)
    equip=180000+270000*np.where(weekend,.40,1)*equipment_profile*duty
    conv=.40*occ+.50*light+.70*equip
    rad=.60*occ+.50*light+.30*equip
    data=np.column_stack([timestamps,occ,light,equip,conv,rad])
    assert data.shape==(672,6) and np.isfinite(data).all()
    assert dates[0]==dt.datetime(2016,7,15) and dates[0].weekday()==4
    assert sorted({(d.date()-dates[0].date()).days for d,w in zip(dates,weekend) if w})==[1,2]
    assert np.allclose(conv+rad,occ+light+equip,rtol=0,atol=1e-8)
    stream=io.StringIO(newline='');writer=csv.writer(stream,lineterminator='\n')
    writer.writerow(FIELDS)
    writer.writerows([[int(row[0])]+[f'{v:.9f}' for v in row[1:]] for row in data])
    summary={name:{'min_W':float(data[:,i].min()),'max_W':float(data[:,i].max()),
                   'week_energy_kWh':float(data[:,i].sum()*STEP_SIZE/3.6e6)}
             for i,name in enumerate(FIELDS) if i}
    summary['daily']=[{'date':str(dates[day*96].date()),'weekend':bool(weekend[day*96]),
                       'internal_energy_kWh':float((conv+rad)[day*96:(day+1)*96].sum()*.25/1000)}
                      for day in range(7)]
    summary['total_range_W']=[float((conv+rad).min()),float((conv+rad).max())]
    return stream.getvalue().encode('utf-8'),summary

def statement_end(text,start):
    """Locate declaration/connect semicolon outside strings, comments and brackets."""
    depth=0;quoted=False;i=start
    while i<len(text):
        c=text[i]
        if quoted:
            if c=='\\':i+=2;continue
            if c=='"':quoted=False
        elif c=='"':quoted=True
        elif text.startswith('//',i):
            i=text.find('\n',i)
            if i<0:break
            continue
        elif text.startswith('/*',i):
            j=text.find('*/',i+2)
            if j<0:raise ValueError('Unterminated comment')
            i=j+2;continue
        elif c in '([{':depth+=1
        elif c in ')]}':
            depth-=1
            if depth<0:raise ValueError('Unbalanced statement')
        elif c==';' and depth==0:return i+1
        i+=1
    raise ValueError('No safe statement terminator')

def one_span(text,pattern):
    matches=list(re.finditer(pattern,text,re.M))
    if len(matches)!=1:raise ValueError(f'Expected one match ({pattern}), found {len(matches)}')
    m=matches[0];return m.start(),statement_end(text,m.start())

def validate_source(text):
    assert 'combiTimeTable' not in text
    assert '{150,350,150,50}' not in text
    eq=text.index('\nequation\n')
    declarations=text[:eq];equations=text[eq:]
    for name in ('u_Q_int_conv','u_Q_int_rad'):
        assert len(re.findall(r'input Modelica\.Units\.SI\.HeatFlowRate\s+'+name+r'\s*=',declarations))==1
    for name in ('heatSource_Conv','heatSource_Rad'):
        assert len(re.findall(r'PrescribedHeatFlow\s+'+name+r'\b',declarations))==1
    for s in ('heatSource_Conv.Q_flow = u_Q_int_conv;',
              'heatSource_Rad.Q_flow = u_Q_int_rad;'):
        assert equations.count(s)==1
    for source,port in [('heatSource_Conv','intGainsConv'),('heatSource_Rad','intGainsRad'),('heatSink','intGainsConv')]:
        assert len(re.findall(r'connect\(\s*'+source+r'\.port\s*,\s*theZon\.'+port+r'\s*\)',equations))==1
    assert equations.count('theZon.solRad =')==1
    assert SOLAR in equations
    assert 'StartTime=16934400' in text and 'StopTime=17539200' in text
    assert text.rstrip().endswith('end Model3_ThreeChillersPumps_PID;')

def refactor(original):
    bom=original.startswith(b'\xef\xbb\xbf')
    decoded=original.decode('utf-8-sig')
    newline='\r\n' if '\r\n' in decoded else '\n'
    text=decoded.replace('\r\n','\n')
    if 'u_Q_int_conv' in text or 'u_Q_int_rad' in text:
        validate_source(text)
        return original,''
    # Exact-boundary replacements fail before backup/source mutations if source differs.
    a,b=one_span(text,r'^  input Modelica\.Units\.SI\.Temperature\s+u_TRoomSet\s*=')
    text=text[:b]+INPUTS+text[b:]
    a,b=one_span(text,r'^  Modelica\.Blocks\.Sources\.CombiTimeTable\s+combiTimeTable\s*\(')
    text=text[:a]+text[b:]
    text=text.replace('  // 人员、照明与医疗设备内扰时刻表 (日间峰值 950 kW)\n','')
    a,b=one_span(text,r'^  Modelica\.Thermal\.HeatTransfer\.Sources\.PrescribedHeatFlow\s+heatSource_Rad\b')
    text=text[:a]+SOURCES+text[b:]
    a,b=one_span(text,r'^  connect\(combiTimeTable\.y\[1\],\s*heatSource_Rad\.Q_flow\)')
    text=text[:a]+GAIN_EQUATIONS+text[b:]
    text=text.replace('  // 室内人员与设备辐射得热连接','  // 外部人员、照明及设备显热的对流/辐射连接')
    text,n=re.subn(r'^  theZon\.solRad\s*=\s*\{150,350,150,50\};',lambda m:SOLAR,text,flags=re.M)
    if n!=1:raise ValueError(f'Expected exactly one static solar vector, found {n}')
    validate_source(text)
    encoded=(b'\xef\xbb\xbf' if bom else b'')+text.replace('\n',newline).encode('utf-8')
    diff=''.join(difflib.unified_diff(decoded.splitlines(True),encoded.decode('utf-8-sig').splitlines(True),
                                   fromfile='before/Model3_ThreeChillersPumps_PID.mo',tofile='after/Model3_ThreeChillersPumps_PID.mo'))
    return encoded,diff

def atomic(path,data):
    temp=path.with_name(path.name+'.tmp');temp.write_bytes(data);temp.replace(path)

def backup(path):
    dest=path.with_name(path.name+'.bak')
    if dest.exists():
        retained=dest.with_name(dest.name+'.previous_'+dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
        shutil.copy2(dest,retained)
        LOG.info('Retained earlier backup: %s',retained)
    shutil.copy2(path,dest)
    if dest.read_bytes()!=path.read_bytes():raise RuntimeError('Backup mismatch')
    LOG.info('Verified pre-edit backup: %s',dest)
    return dest

def verify_csv(path):
    with path.open(encoding='utf-8-sig',newline='') as stream:
        reader=csv.DictReader(stream)
        assert reader.fieldnames==FIELDS
        data=np.array([[float(r[k]) for k in FIELDS] for r in reader])
    assert data.shape==(672,6) and np.isfinite(data).all()
    assert np.array_equal(data[:,0],np.arange(START_TIME,STOP_TIME,STEP_SIZE))
    assert (data[:,1:]>=0).all()
    error=float(np.abs(data[:,4]+data[:,5]-data[:,1:4].sum(axis=1)).max())
    assert error<1e-7
    return error

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run',action='store_true',help='Validate and show diff without writing outputs/source')
    args=parser.parse_args()
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s',
                        handlers=[logging.StreamHandler()]+([] if args.dry_run else [logging.FileHandler(ROOT/'hospital_internal_loads_refactor.log',encoding='utf-8')]))
    try:
        original=MODEL.read_bytes()
        output,diff=refactor(original)
        csvbytes,summary=generate()
        LOG.info('Generated synthetic sensible gains: 672 records; Friday start; weekend days 1 and 2; seed 42')
        LOG.info('Schedules: .45 outpatient weekend; .65 lighting peak; .40 equipment increment; ward base 140 kW')
        LOG.info('Assumed unspecified shapes: session half-sines; 20 kW visiting hump; lighting ramps; equipment 60/100%% duty')
        print(diff or 'No Modelica changes: target refactor already present.',flush=True)
        LOG.info('Power summary: %s',json.dumps(summary,ensure_ascii=False))
        if args.dry_run:return 0
        report_path=ROOT/'hospital_internal_loads_7days_metadata.json'
        previous=json.loads(report_path.read_text(encoding='utf-8')) if report_path.exists() else {}
        source_backup=None
        if output!=original:
            source_backup=str(backup(MODEL))
        if CSV.exists() and CSV.read_bytes()!=csvbytes:
            backup(CSV)
        atomic(CSV,csvbytes)
        error=verify_csv(CSV)
        if output!=original:
            # Avoid losing concurrent user edits between inspection and commit.
            if MODEL.read_bytes()!=original:raise RuntimeError('Model changed concurrently; refusing overwrite')
            atomic(MODEL,output)
            atomic(ROOT/'hospital_internal_loads_model.diff',diff.encode('utf-8'))
        assert MODEL.read_bytes()==output
        metadata={
            'data_type':'synthetic scenario, not measured hospital internal gains',
            'area_m2':35000,'area_note':'Reference scenario scale; amplitudes are whole-building assumptions, not inferred measurements',
            'seed':42,'random_generator':'numpy RandomState(42), same draws as np.random.seed(42)',
            'start_s':START_TIME,'stop_exclusive_s':STOP_TIME,'last_row_s':STOP_TIME-STEP_SIZE,
            'step_s':STEP_SIZE,'rows':672,'units':'W','calendar':'2016-07-15 Friday to 2016-07-21 Thursday, local standard time',
            'weekend_days':[1,2],
            'profiles':{'outpatient':'180 kW nominal peak times half-sine sessions 08:00-11:30 and 14:00-17:00; weekend .45; clipped Gaussian multiplier [.8,1.25]',
                        'random_scope':'outpatient only; inpatient baseline remains exactly 140 kW',
                        'visiting':'20 kW half-sine 17:30-19:30 every day; amplitude selected as explicit extra assumption',
                        'lighting':'40 kW base, linear ramp 06:00-08:00, full 08:00-18:00, ramp down by22:00; weekday peak250 kW, weekend162.5 kW',
                        'equipment':'180 kW base plus270 kW increment; weekend increment108 kW; sessions with lunch25%; cyclic30min100% /30min60% assumed aggregate duty'},
            'split':{'occupant_conv':.4,'light_conv':.5,'equip_conv':.7},
            'csv_sha256':sha(csvbytes),'model_before_sha256':sha(original),'model_after_sha256':sha(output),
            'model_backup':source_backup,'summary':summary,'max_roundtrip_split_residual_W':error,
            'limits':['Sensible gains only; latent/internal moisture gains not modeled here',
                      'Solar vector is user-specified weighted DNI/DHI approximation, not actual facade geometry',
                      'CSV is not automatically read by Modelica: external FMI driver must write both new inputs each900s; standalone uses250/300kW defaults',
                      'Re-export FMU after successful MWORKS checking; existing FMU and Python driver are unchanged',
                      'Static source checks do not replace MWORKS compiler/runtime verification']}
        if output==original:
            metadata['last_refactor']=previous.get('last_refactor',{'model_backup':previous.get('model_backup'),'model_before_sha256':previous.get('model_before_sha256')})
        atomic(report_path,(json.dumps(metadata,ensure_ascii=False,indent=2)+'\n').encode('utf-8'))
        LOG.info('SUCCESS: CSV exists, 672 rows, no NaN/Inf, split residual %.3g W; source checks passed',error)
        return 0
    except Exception:
        LOG.exception('FAILED: inspect log; never accept partial/unknown source layout silently')
        return 1

if __name__=='__main__':
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr,'reconfigure'):sys.stderr.reconfigure(encoding='utf-8')
    raise SystemExit(main())
