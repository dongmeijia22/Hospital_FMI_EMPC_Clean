"""Verify standalone HTML in isolated headless Edge; no user browser manipulation."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import time
import urllib.request
import websocket
OUT=Path(__file__).resolve().parent
PROFILE=OUT/('.qa_edge_'+str(int(time.time())))
PROFILE.mkdir()
REPORT=OUT/'冷站FMI协同仿真实验及MPC闭环评估报告.html'
p=subprocess.Popen([r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe','--headless',
    '--disable-gpu','--no-first-run','--remote-debugging-port=0','--user-data-dir='+str(PROFILE),'about:blank'],
    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
ws=None;seq=0;events=[]
def cmd(method,params=None):
    global seq
    seq+=1;ident=seq;ws.send(json.dumps({'id':ident,'method':method,'params':params or {}}))
    while True:
        r=json.loads(ws.recv())
        if r.get('id')==ident:
            if 'error' in r:raise RuntimeError(r['error'])
            return r.get('result',{})
        events.append(r)
def ev(s):
    r=cmd('Runtime.evaluate',{'expression':s,'returnByValue':True,'awaitPromise':True})
    if 'exceptionDetails' in r:raise RuntimeError(r['exceptionDetails'])
    return r['result'].get('value')
try:
    active=PROFILE/'DevToolsActivePort'
    for _ in range(100):
        if active.exists():break
        time.sleep(.2)
    port=active.read_text().splitlines()[0]
    tabs=json.load(urllib.request.urlopen('http://127.0.0.1:'+port+'/json/list'))
    ws=websocket.create_connection(next(t for t in tabs if t['type']=='page')['webSocketDebuggerUrl'],timeout=20,suppress_origin=True)
    cmd('Page.enable');cmd('Runtime.enable')
    cmd('Emulation.setDeviceMetricsOverride',{'width':1480,'height':1100,'deviceScaleFactor':1,'mobile':False})
    cmd('Page.navigate',{'url':REPORT.as_uri()})
    for _ in range(60):
        if ev('document.documentElement.dataset.ready==="true"'):break
        time.sleep(.2)
    ev('document.fonts.ready.then(()=>true)')
    q=ev('''(()=>({chartCount:document.querySelectorAll('canvas').length,chartLibrary:typeof Chart,
      ready:document.documentElement.dataset.ready==='true',hasExternalScripts:[...document.scripts].some(s=>!!s.src),
      textComplete:document.body.innerText.includes('广东代理')&&document.body.innerText.includes('未验证'),
      charts:chartObjects.length,exceptionCount:0}))()''')
    q['dataLengths']=ev('chartObjects.map(c=>c.data.datasets.map(d=>d.data.length))')
    q['sixPumpSeries']=ev('chartObjects[2].data.datasets.length===6')
    q['baselineOverlay']=ev("chartObjects[3].data.datasets.some(d=>d.label.includes('基准'))")
    q['allChartPointsFinite']=ev('chartObjects.every(c=>c.data.datasets.every(d=>d.data.length===672&&d.data.every(p=>Number.isFinite(p.x)&&Number.isFinite(p.y))))')
    q['report_sha256']=hashlib.sha256(REPORT.read_bytes()).hexdigest()
    q['rangeControl']=ev("(()=>{let s=document.getElementById('range');s.value='2';s.dispatchEvent(new Event('change'));return chartObjects[0].options.scales.x.min===2&&chartObjects[0].options.scales.x.max===3})()")
    q['themeControl']=ev("(()=>{document.getElementById('theme').click();return document.body.classList.contains('light')})()")
    ev("document.getElementById('range').value='-1';document.getElementById('range').dispatchEvent(new Event('change'))")
    ev("document.getElementById('curves').scrollIntoView()")
    (OUT/'report_desktop.png').write_bytes(base64.b64decode(cmd('Page.captureScreenshot',{'format':'png'})['data']))
    cmd('Emulation.setDeviceMetricsOverride',{'width':430,'height':1000,'deviceScaleFactor':1,'mobile':True})
    ev('scrollTo(0,0)');time.sleep(.3)
    q['mobileNoOverflow']=ev('document.body.scrollWidth<=innerWidth+1')
    (OUT/'report_mobile.png').write_bytes(base64.b64decode(cmd('Page.captureScreenshot',{'format':'png'})['data']))
    q['exceptions']=[e['params'] for e in events if e.get('method')=='Runtime.exceptionThrown']
    assert q['chartCount']==4 and q['charts']==4 and q['ready'] and not q['hasExternalScripts']
    assert q['rangeControl'] and q['themeControl'] and q['mobileNoOverflow'] and not q['exceptions']
    assert q['sixPumpSeries'] and q['baselineOverlay'] and q['allChartPointsFinite']
    (OUT/'browser_qa.json').write_text(json.dumps(q,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(q,ensure_ascii=False,indent=2))
finally:
    if ws:
        try:cmd('Browser.close')
        except Exception:pass
        ws.close()
    try:p.wait(timeout=8)
    except subprocess.TimeoutExpired:p.terminate()
