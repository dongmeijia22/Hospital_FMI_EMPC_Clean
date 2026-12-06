import inspect
import os
from mworks.sysplorer.Utils import MwConnect, mw_connect_decorator
from colorama import init, Fore
import multiprocessing
init(autoreset = True)

_num_cores = multiprocessing.cpu_count()
#按照Test仿写自己需要的函数即可
# 此处为C++接口名
_name = "HILExport"
_MwConnect = MwConnect()

@mw_connect_decorator
def RunFMU(ModelAbsPath:str, SavePath:str, Platform:str='Linux', Bit:str='x86', 
    StopTime:str='1',  StepSize:str='0.001', Algorithm:str='Euler', CompilerPath:str='',
    FmuRename:str='', FMIVersion:str="V2",FMUType: str="CS"):
    params = inspect.signature(RunFMU).parameters        
    args = tuple(v for k, v in locals().items() if k not in ('self', 'params'))
    expected_types = [v.annotation for k, v in params.items() if k != 'self']
    return _MwConnect.__RunCurrentFunction__(RunFMU, args, {}, expected_types, plugin_mode = _name)

@mw_connect_decorator
def RunSCL(ModelAbsPath:str, SavePath:str, Platform:str='Linux', Bit:str='x86',
    StopTime:str='1', StepSize:str='0.001', Algorithm:str='Euler', MainPath:str='', 
    ExtraList:str='', NeedBit:bool=False):
    params = inspect.signature(RunSCL).parameters
    args = tuple(v for k, v in locals().items() if k not in ('self', 'params'))
    expected_types = [v.annotation for k, v in params.items() if k != 'self']
    return _MwConnect.__RunCurrentFunction__(RunSCL, args, {}, expected_types, plugin_mode = _name)
    
@mw_connect_decorator
def RunRTP(ModelAbsPath:str, SavePath:str, Bit:str='x86',StopTime:str='1', StepSize:str='0.001', Algorithm:str='Euler', 
    VSTPath:str=''):
    params = inspect.signature(RunRTP).parameters
    args = tuple(v for k, v in locals().items() if k not in ('self', 'params'))
    expected_types = [v.annotation for k, v in params.items() if k != 'self']
    return _MwConnect.__RunCurrentFunction__(RunRTP, args, {}, expected_types, plugin_mode = _name)
   
   
    
