#!/usr/bin/env python3
"""Fetch actual-year Hangzhou weather, write Buildings MOS, and safely patch Modelica.

Python 3.10+, standard library only. Default: ERA5 reanalysis through Open-Meteo
when no validated 2016 EPW is available. This is NOT a station-observation EPW.
EPW has dewpoint/RH, not a native wet-bulb column; wet bulb is derived separately.
8784 MOS rows use the Buildings convention: t=0,3600,...,31618800. Including
31622400 as another hourly boundary would require 8785 rows.
"""
from __future__ import annotations

import argparse
import calendar
import csv
import datetime as dt
import hashlib
import io
import json
import logging
import math
import base64
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zipfile

YEAR = 2016
HOURS = 8784
MODEL = Path(__file__).resolve().parent/'Model3_ThreeChillersPumps_PID.mo'
DIRECTORY = Path(__file__).resolve().parent/'WeatherRoom'
STEM = 'CHN_ZJ_Hangzhou.584570_2016'
LOG = logging.getLogger('hangzhou_weather')
COLS = [
    'Time in seconds; year origin 2016-01-01 00:00 local standard time',
    'Dry bulb temperature (degC)', 'Dew point temperature (degC)',
    'Relative humidity (%)', 'Atmospheric station pressure (Pa)',
    'Extraterrestrial horizontal radiation (Wh/m2)',
    'Extraterrestrial direct normal radiation (Wh/m2)',
    'Horizontal infrared radiation (Wh/m2)', 'Global horizontal radiation (Wh/m2)',
    'Direct normal radiation (Wh/m2)', 'Diffuse horizontal radiation (Wh/m2)',
    'Global horizontal illuminance (lux)', 'Direct normal illuminance (lux)',
    'Diffuse horizontal illuminance (lux)', 'Zenith luminance (cd/m2)',
    'Wind direction (deg)', 'Wind speed (m/s)', 'Total sky cover (tenths)',
    'Opaque sky cover (tenths)', 'Visibility (km)', 'Ceiling height (m)',
    'Present weather observation', 'Present weather codes', 'Precipitable water (mm)',
    'Aerosol optical depth', 'Snow depth (cm)', 'Days since snowfall', 'Albedo',
    'Liquid precipitation depth (mm)', 'Liquid precipitation quantity (h)',
]

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def atomic_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_bytes(data)
    tmp.replace(path)

def http_bytes(url, timeout=45):
    last = None
    for attempt in range(2):
        try:
            LOG.info('HTTP GET attempt %s: %s', attempt + 1, url)
            if os.name == 'nt':
                # .NET honors the Windows system proxy used on this workstation;
                # urllib may otherwise try a blocked direct socket connection.
                escaped = url.replace("'", "''")
                command = ("$ErrorActionPreference='Stop'; "
                           "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; "
                           f"$r=Invoke-WebRequest -UseBasicParsing -Uri '{escaped}' -TimeoutSec {timeout}; "
                           "[Console]::Out.Write([Convert]::ToBase64String($r.RawContentStream.ToArray()))")
                proc = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',command],
                                      capture_output=True, timeout=timeout+15)
                if proc.returncode:
                    raise RuntimeError(proc.stderr.decode('utf-8',errors='replace')[-1200:])
                data = base64.b64decode(proc.stdout.strip(),validate=True)
                LOG.info('Downloaded %s bytes via Windows system-proxy HTTP transport',len(data))
                return data
            req = urllib.request.Request(url, headers={'User-Agent': 'Hangzhou2016Research/1.0'})
            with urllib.request.urlopen(req, timeout=timeout) as response:
                chunks = []
                size = 0
                while True:
                    block = response.read(131072)
                    if not block:
                        break
                    chunks.append(block)
                    size += len(block)
                LOG.info('Downloaded %s bytes, HTTP %s', size, response.status)
                return b''.join(chunks)
        except Exception as exc:
            last = exc
            LOG.warning('Request failed: %s', exc)
            if attempt == 0:
                time.sleep(1)
    raise RuntimeError(f'Cannot fetch {url}: {last}')

def parse_epw(path):
    text = Path(path).read_text(encoding='utf-8-sig')
    lines = text.splitlines()
    if len(lines) < 8 or not lines[0].startswith('LOCATION,'):
        raise ValueError('Not a standard EPW file')
    rows = list(csv.reader(lines[8:]))
    rows = [r for r in rows if r]
    if len(rows) != HOURS:
        raise ValueError(f'Require {HOURS} hourly records, received {len(rows)}')
    location = next(csv.reader([lines[0]]))
    if abs(float(location[6]) - 30.23) > .55 or abs(float(location[7]) - 120.17) > .55:
        raise ValueError('EPW location is not near Hangzhou target')
    if not math.isclose(float(location[8]), 8):
        raise ValueError('EPW time zone must be UTC+8')
    description = '\n'.join(lines[:8]).lower()
    if any(x in description for x in ('tmyx', 'cswd', 'typical meteorological year')):
        raise ValueError('Typical-year file cannot stand in for actual 2016')
    origin = dt.datetime(YEAR, 1, 1)
    for i, row in enumerate(rows):
        if len(row) != 35:
            raise ValueError(f'EPW row {i+9}: expected 35 fields, found {len(row)}')
        year, month, day, hour, minute = map(int, row[:5])
        if year != YEAR or hour not in range(1, 25) or minute not in (0, 60):
            raise ValueError(f'Invalid actual-year hourly stamp at row {i+9}')
        stamp = dt.datetime(year, month, day) + dt.timedelta(hours=hour)
        if stamp != origin + dt.timedelta(hours=i+1):
            raise ValueError(f'Duplicate/gap/leap-day error at EPW row {i+9}')
        values = [float(v) for v in row[6:]]
        if not all(math.isfinite(v) for v in values):
            raise ValueError(f'Nonfinite EPW weather at row {i+9}')
        t, dew, rh, pressure = values[:4]
        if not (-70 <= t <= 65 and -90 <= dew <= t+.6 and 0 < rh <= 100 and 80000 <= pressure <= 110000):
            raise ValueError(f'Missing/invalid temperature, humidity or pressure at row {i+9}')
        if any(not 0 <= float(row[j]) < 2000 for j in (12, 13, 14, 15)):
            raise ValueError(f'Missing/invalid IR/GHI/DNI/DHI at row {i+9}')
    return lines[:8], rows

def find_local(args):
    paths = []
    if args.epw:
        paths.append(Path(args.epw))
    else:
        for folder in (DIRECTORY, Path.home()/'Downloads'):
            if folder.exists():
                paths.extend(sorted(folder.glob('*.epw')))
        paths.sort(key=lambda p: p.name != STEM+'.epw')
    for path in paths:
        try:
            parse_epw(path)
            LOG.info('Validated local 2016 Hangzhou EPW; download skipped: %s', path)
            return path
        except Exception as exc:
            LOG.warning('Local EPW rejected: %s (%s)', path, exc)
            if args.epw:
                raise
    return None

def try_archive(args):
    index_url = 'https://climate.onebuilding.org/WMO_Region_2_Asia/CHN_China/ZJ_Zhejiang/index.html'
    try:
        page = http_bytes(index_url, timeout=25)
        atomic_bytes(DIRECTORY/(STEM+'_onebuilding_index.html'), page)
        links = re.findall(r'href=[\"\x27]([^\"\x27]+)', page.decode('utf-8', errors='replace'))
        candidates = [x for x in links if '584570' in x and '2016' in x and
                      not any(k in x.lower() for k in ('tmy', 'cswd')) and x.lower().endswith(('.zip','.epw'))]
        LOG.info('OneBuilding actual-year candidates: %s (TMY/CSWD excluded)', len(candidates))
        if candidates:
            return download_epw(urllib.parse.urljoin(index_url, candidates[0]))
    except Exception as exc:
        LOG.warning('No usable archived actual-year EPW: %s', exc)
    return None

def download_epw(url):
    raw = http_bytes(url)
    if raw.startswith(b'PK'):
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            files = [n for n in archive.namelist() if n.lower().endswith('.epw')]
            if len(files) != 1:
                raise ValueError('Archive must contain exactly one EPW')
            raw = archive.read(files[0])
    target = DIRECTORY/(STEM+'_download.epw')
    atomic_bytes(target, raw)
    parse_epw(target)
    return target

def saturation_pressure(t_c):
    """ASHRAE saturation pressure over ice/water, Pa."""
    t = t_c + 273.15
    if t_c <= .01:
        ln = (-5.6745359e3/t + 6.3925247 - 9.677843e-3*t + 6.2215701e-7*t*t
              + 2.0747825e-9*t**3 - 9.484024e-13*t**4 + 4.1635019*math.log(t))
    else:
        ln = (-5.8002206e3/t + 1.3914993 - 4.8640239e-2*t + 4.1764768e-5*t*t
              - 1.4452093e-8*t**3 + 6.5459673*math.log(t))
    return math.exp(ln)

def wet_bulb(t, rh, p):
    pv = rh*.01*saturation_pressure(t)
    humidity = .621945*pv/(p-pv)
    lo, hi = -100.0, t
    for _ in range(70):
        tw = .5*(lo+hi)
        ps = saturation_pressure(tw)
        ws = .621945*ps/(p-ps)
        if tw >= 0:
            w = ((2501-2.326*tw)*ws-1.006*(t-tw))/(2501+1.86*t-4.186*tw)
        else:
            w = ((2830-.24*tw)*ws-1.006*(t-tw))/(2830+1.86*t-2.1*tw)
        if w > humidity:
            hi = tw
        else:
            lo = tw
    return .5*(lo+hi)

def fetch_era5():
    fields = ['temperature_2m','dew_point_2m','relative_humidity_2m','surface_pressure',
              'direct_normal_irradiance','diffuse_radiation','shortwave_radiation',
              'wind_speed_10m','wind_direction_10m','cloud_cover','precipitation']
    params = dict(latitude=30.23, longitude=120.17, start_date='2016-01-01',
                  end_date='2017-01-01', hourly=','.join(fields), timezone='Asia/Shanghai',
                  models='era5', wind_speed_unit='ms')
    url = 'https://archive-api.open-meteo.com/v1/archive?'+urllib.parse.urlencode(params)
    cache = DIRECTORY/(STEM+'_era5_raw.json')
    if cache.exists():
        LOG.info('Using cached explicit-ERA5 response: %s', cache)
        response = json.loads(cache.read_text(encoding='utf-8'))
    else:
        raw = http_bytes(url, timeout=60)
        response = json.loads(raw)
        if 'hourly' not in response:
            raise ValueError(f'ERA5 API error: {response}')
        atomic_bytes(cache, raw)
    h = response['hourly']; units = response['hourly_units']
    if response.get('utc_offset_seconds') != 28800 or units['surface_pressure'] != 'hPa':
        raise ValueError('Unexpected API time zone or pressure unit')
    stamps = h['time']; lookup = {s:i for i,s in enumerate(stamps)}
    origin = dt.datetime(YEAR,1,1)
    rows = []
    for k in range(HOURS):
        end = origin + dt.timedelta(hours=k+1)
        index = lookup[end.isoformat(timespec='minutes')]
        values = {f:h[f][index] for f in fields}
        if any(v is None or not math.isfinite(v) for v in values.values()):
            raise ValueError(f'ERA5 missing data at {end}; no synthetic gap filling allowed')
        start = end-dt.timedelta(hours=1)
        t = values['temperature_2m']; dew = values['dew_point_2m']
        cloud = values['cloud_cover']/10
        # EPW IR is estimated using Clark-Allen sky emissivity, not observed IR.
        emissivity = (.787+.764*math.log((dew+273.15)/273.15))*(1+.0224*cloud-.0035*cloud**2+.00028*cloud**3)
        infrared = emissivity*5.6697e-8*(t+273.15)**4
        row = [YEAR,start.month,start.day,start.hour+1,60,'?9'*29,
               t,dew,values['relative_humidity_2m'],values['surface_pressure']*100,
               9999,9999,round(infrared,3),values['shortwave_radiation'],
               values['direct_normal_irradiance'],values['diffuse_radiation'],
               999999,999999,999999,9999,values['wind_direction_10m'],
               values['wind_speed_10m'],round(cloud,2),round(cloud,2),
               9999,99999,9,999999999,999,999,999,99,999,
               values['precipitation'],1]
        if len(row) != 35:
            raise AssertionError('EPW column count')
        rows.append(row)
    headers = [
        f'LOCATION,Hangzhou,Zhejiang,CHN,ERA5-grid-via-OpenMeteo,584570,30.23,120.17,8,{response["elevation"]}',
        'DESIGN CONDITIONS,0', 'TYPICAL/EXTREME PERIODS,0', 'GROUND TEMPERATURES,0',
        'HOLIDAYS/DAYLIGHT SAVINGS,Yes,0,0,0',
        'COMMENTS 1,Actual-year 2016 ERA5 reanalysis grid; reference WMO 584570 is NOT proof of station observations.',
        f'COMMENTS 2,Source grid {response["latitude"]} {response["longitude"]}; local UTC+8; irradiance is preceding-hour mean; IR estimated Clark-Allen; opaque sky proxied by total cloud; unavailable ancillary fields use EPW sentinels.',
        'DATA PERIODS,1,1,2016 actual-year reanalysis,Friday,1/1,12/31',
    ]
    target = DIRECTORY/(STEM+'.epw')
    stream = io.StringIO(newline=''); writer = csv.writer(stream,lineterminator='\n')
    for line in headers:
        stream.write(line+'\n')
    writer.writerows(rows)
    atomic_bytes(target, stream.getvalue().encode('utf-8'))
    parse_epw(target)
    provenance = {'source':'ERA5 reanalysis via Open-Meteo, explicit models=era5',
                  'station_observations':False,'reference_station':'584570',
                  'requested_coordinates':[30.23,120.17],
                  'source_grid':[response['latitude'],response['longitude']],
                  'elevation_m':response['elevation'],'request_url':url,
                  'attribution':'Contains modified Copernicus Climate Change Service information (2016); Open-Meteo historical API.',
                  'docs':'https://open-meteo.com/en/docs/historical-weather-api',
                  'raw_sha256':sha(cache),'raw_file':str(cache),
                  'derived_fields':['wet bulb from dry bulb/RH/pressure','IR: Clark-Allen'],
                  'approximated_fields':['opaque sky cover = total sky cover'],
                  'missing_ancillary':'extraterrestrial radiation, illuminance, visibility, ceiling, weather codes, precipitable water, aerosol, snow, albedo: EPW sentinels',
                  'time':'local standard UTC+8; EPW uses end-of-hour; radiation preceding-hour means retained',
                  'epw_rows':len(rows)}
    atomic_bytes(DIRECTORY/(STEM+'_source.json'),json.dumps(provenance,ensure_ascii=False,indent=2).encode('utf-8'))
    LOG.info('Generated verified ERA5 EPW: %s, %s rows, grid %s',target,len(rows),provenance['source_grid'])
    return target

def convert(epw, mos):
    headers, rows = parse_epw(epw)
    origin = dt.datetime(YEAR,1,1)
    # Buildings original convention: duplicate first record at zero, drop terminal record.
    times = [(dt.datetime(*map(int,r[:3]))+dt.timedelta(hours=int(r[3]))-origin).total_seconds() for r in rows]
    converted = [(0.0,rows[0][6:])] + list(zip(times, (r[6:] for r in rows)))[:-1]
    lines = ['#1',f'double tab1({len(converted)},30)']+['#'+h for h in headers]
    lines += [f'#C{i} {c}' for i,c in enumerate(COLS,1)]
    lines += ['#Leap-year-safe calendar conversion; standard Buildings leading-zero/trailing-record convention.',
              '#Wet bulb is not an extra MOS column; ReaderTMY3 computes it from dry bulb/RH/pressure.']
    previous = None
    for t, vals in converted:
        vals = list(vals)
        direction = float(vals[14])
        if previous is not None:
            direction = previous + (direction-previous+180)%360-180
        previous = direction; vals[14]=f'{direction:.6f}'
        lines.append(f'{t:.0f}\t'+'\t'.join(vals))
    atomic_bytes(mos, ('\n'.join(lines)+'\n').encode('utf-8'))
    matrix = [line.split() for line in mos.read_text(encoding='utf-8').splitlines()
              if line and not line.startswith(('#','double'))]
    assert len(matrix)==HOURS and all(len(r)==30 for r in matrix)
    assert [float(r[0]) for r in matrix]==list(range(0,366*86400,3600))
    assert times[-1]==31622400 and times[1440]==5187600  # March 1 hour 1, leap day retained
    diagnostics=io.StringIO(newline='');w=csv.writer(diagnostics,lineterminator='\n')
    w.writerow(['interval_start_s','observation_end_local','TDryBul_C','TWetBul_C','TDewPoi_C','RH_percent','p_Pa','DNI_W_m2','DHI_W_m2','GHI_W_m2'])
    wet=[]
    for k,r in enumerate(rows):
        t,dew,rh,p=map(float,r[6:10]);tw=wet_bulb(t,rh,p)
        assert tw<=t+.01 and tw>=dew-.5
        wet.append(tw)
        w.writerow([k*3600,(origin+dt.timedelta(hours=k+1)).isoformat(),t,round(tw,5),dew,rh,p,r[14],r[15],r[13]])
    atomic_bytes(DIRECTORY/(STEM+'_hourly_checks.csv'),diagnostics.getvalue().encode('utf-8-sig'))
    report={'epw_rows':len(rows),'mos_rows':len(matrix),'mos_columns':30,'first_s':0,
            'last_s':int(matrix[-1][0]),'hourly_interval_end_s':31622400,
            'feb29_records':sum(int(r[1])==2 and int(r[2])==29 for r in rows),
            'wet_bulb_range_C':[min(wet),max(wet)],'epw_sha256':sha(epw),'mos_sha256':sha(mos)}
    LOG.info('MOS validation passed: %s',report)
    return report

def patch_model(model,mos):
    original=model.read_bytes();bom=original.startswith(b'\xef\xbb\xbf')
    text=original.decode('utf-8-sig')
    pattern=r'(Buildings\.BoundaryConditions\.WeatherData\.ReaderTMY3\s+weaDat\s*\(\s*filNam\s*=\s*\")[^\"]+(\")'
    updated,n=re.subn(pattern,lambda m:m[1]+'WeatherRoom/'+mos.name+m[2],text)
    if n!=1:raise ValueError(f'Expected exactly one weaDat filNam, found {n}')
    exp=re.search(r'\bexperiment\s*\([^)]*\)',updated,re.S)
    if not exp:raise ValueError('Missing experiment annotation')
    origin=dt.datetime(YEAR,1,1)
    start=int((dt.datetime(YEAR,7,15)-origin).total_seconds())
    stop=int((dt.datetime(YEAR,7,22)-origin).total_seconds())
    assert (start,stop)==(16934400,17539200)
    replacement=exp[0]
    for name,val in [('StartTime',start),('StopTime',stop)]:
        replacement,count=re.subn(r'\b'+name+r'\s*=\s*[0-9.eE+\-]+',f'{name}={val}',replacement)
        if count!=1:raise ValueError(f'Expected exactly one {name}')
    for expression in [r'Interval\s*=\s*900\b',r'Tolerance\s*=\s*1e-6\b',r'Algorithm\s*=\s*Dassl\b']:
        if not re.search(expression,replacement):raise ValueError('Requested experiment settings not present')
    updated=updated[:exp.start()]+replacement+updated[exp.end():]
    if updated==text:
        LOG.info('Model already has requested weather and leap-year week; no rewrite')
        return {'changed':False,'model_sha256':sha(model),'start':start,'stop':stop}
    backup=model.with_suffix(model.suffix+'.bak')
    if backup.exists() and backup.read_bytes()!=original:
        stamp=dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        retained=model.with_name(model.name+'.bak.previous_'+stamp)
        shutil.copy2(backup,retained)
        LOG.info('Retained older .mo.bak at %s',retained)
    shutil.copy2(model,backup)
    assert backup.read_bytes()==original
    encoded=(b'\xef\xbb\xbf' if bom else b'')+updated.encode('utf-8')
    atomic_bytes(model,encoded)
    LOG.info('Backup verified: %s (SHA256 %s)',backup,sha(backup))
    LOG.info('Model updated: weather=%s, StartTime=%s, StopTime=%s, 672 decision intervals',mos,start,stop)
    return {'changed':True,'backup':str(backup),'before_sha256':sha(backup),
            'after_sha256':sha(model),'start':start,'stop':stop,'only_changes':'weaDat.filNam and experiment StartTime/StopTime'}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--epw',help='Explicit local EPW; invalid files fail without fallback')
    parser.add_argument('--epw-url',help='Optional verified actual-2016 EPW or ZIP URL')
    parser.add_argument('--offline',action='store_true',help='Require a local EPW; do not download')
    parser.add_argument('--weather-only',action='store_true',help='Generate weather without patching model')
    args=parser.parse_args()
    DIRECTORY.mkdir(parents=True,exist_ok=True)
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s',
        handlers=[logging.StreamHandler(),logging.FileHandler(DIRECTORY/(STEM+'_automation.log'),encoding='utf-8')])
    LOG.info('START: actual 2016, leap year=%s; target MOS=%s',calendar.isleap(YEAR),DIRECTORY/(STEM+'.mos'))
    LOG.info('8784 hourly records cannot include BOTH 0 and 31622400 boundaries; MOS ends at 31618800')
    try:
        epw=find_local(args)
        if epw is None and args.offline:raise FileNotFoundError('No validated local 2016 Hangzhou EPW')
        if epw is None and args.epw_url:epw=download_epw(args.epw_url)
        if epw is None:epw=try_archive(args)
        if epw is None:epw=fetch_era5()
        mos=DIRECTORY/(STEM+'.mos')
        validation=convert(epw,mos)
        model_result={} if args.weather_only else patch_model(MODEL,mos)
        previous_path=DIRECTORY/(STEM+'_validation.json')
        previous=json.loads(previous_path.read_text(encoding='utf-8')) if previous_path.exists() else {}
        result={'success':True,'epw':str(epw),'mos':str(mos),'validation':validation,'model':model_result,
                'limits':['ERA5 fallback is a historical reanalysis grid, not hourly station observations',
                          'Wet bulb is derived; standard EPW column 8 is dewpoint, not wet bulb',
                          'Full MWORKS compile/run and FMU re-export are not performed by this script',
                          'ReaderTMY3 solar geometry uses its library calendar approximation; leap-year file time is preserved',
                          'ReaderTMY3 pAtmSou defaults to constant pressure; current requested three-field model patch leaves it unchanged',
                          'Only weather path and experiment bounds changed; fixed room solRad and Python clock remain as before']}
        if not model_result.get('changed') and not args.weather_only:
            result['last_model_modification']=previous.get('last_model_modification',previous.get('model',{}))
        atomic_bytes(DIRECTORY/(STEM+'_validation.json'),json.dumps(result,ensure_ascii=False,indent=2).encode('utf-8'))
        LOG.info('SUCCESS: EPW -> MOS -> verified backup and precise Modelica edit completed')
    except Exception:
        LOG.exception('FAILED: Modelica is not patched until weather validation passes')
        return 1
    return 0

if __name__=='__main__':
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr,'reconfigure'):sys.stderr.reconfigure(encoding='utf-8')
    raise SystemExit(main())
