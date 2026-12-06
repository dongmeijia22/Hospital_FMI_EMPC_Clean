import json
import inspect
import websocket
import socket
from jsonrpcclient import request_json
from colorama import Fore
import subprocess
import threading
import time
import os
import sys
import psutil
import numpy as np
from .os_utils import get_os_name
if sys.platform == "win32":
    from .os_utils import get_registry_value
    import winreg
import ast

def find_available_port(ip:str, start_port:int, end_port:int) -> int:
    for port in range(start_port, end_port + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((ip, port))
                return port
            except socket.error:
                continue
# 单例装饰器
def singleton(cls):
    instances = {}
    def wrapper(*args, **kwargs):
        if cls not in instances:
            instances[cls] = cls(*args, **kwargs)
        return instances[cls]
    return wrapper

def vars_value_byte_to_double(byte_data:bytes):
    variables_byte = byte_data[9:17]
    variables_val = np.frombuffer(variables_byte, dtype=np.uint64)
    steps_byte = byte_data[22:30]
    steps_val = np.frombuffer(steps_byte, dtype=np.uint64)
    datasize_byte = byte_data[38:46]
    datasize_val = np.frombuffer(datasize_byte, dtype=np.uint64)
    res = []
    for i in range(variables_val[0]):
        offset = i*steps_val[0]*datasize_val[0]
        begin_index = int(64+offset)
        end_index = int(begin_index+steps_val[0]*datasize_val[0])
        doubles_byte = byte_data[begin_index:end_index]
        doubles_val = np.frombuffer(doubles_byte, dtype=np.double)
        res.append(doubles_val)
    return res

def parsing_data_type(SysOptions,key,value):
    if SysOptions[key] == 'int':
        real_val = int(value)
    elif SysOptions[key] == 'bool':
        if value == 'True':
            real_val = True
        else:
            real_val = False
    elif SysOptions[key] == 'list' and value != '':
        cur_val = value.replace("\\", "/")
        real_val = eval(cur_val)
    else:
        real_val = value
    return  real_val

@singleton
class MwConnect:
    def __init__(self) -> None:
        self.connected = False
        self.echoOn = False
        self.toReceive = True
        self.builtinFuncs = self._get_builtin_funcs()
    def _get_builtin_funcs(self):
        try:
            # PyInstall creates a temp folder and stores path in _MEIPASS
            base_path = sys._MEIPASS
            api_path = os.path.join(base_path, 'sysplorer_api.py')
        except Exception:
            cur_file_path = os.path.abspath(__file__)
            api_path = os.path.dirname(cur_file_path) + '/../sysplorer_api.py'
        if not os.path.exists(api_path):
            return []
        with open(api_path, "r", encoding="utf-8") as source_file:
            source_code = source_file.read()
        parsed_code = ast.parse(source_code)
        functions = []
        for node in ast.walk(parsed_code):
            if isinstance(node, ast.FunctionDef):
                # 函数名
                func_name = node.name
                if f"{func_name}".startswith('_'):
                    functions.append(f"{func_name}".lstrip('_'))
        return functions
    def get_is_connected(self)-> bool:
        return self.connected
    def get_to_receive(self)-> bool:
        return self.toReceive
    def get_echo_on(self)-> bool:
        return self.echoOn
    def set_echo_on(self, flag:bool)-> None:
        self.echoOn = flag
    def set_connect_mode(self, mode:str = "Defult"):
        self.connect_mode = mode
    def build_init(self, ip:str = None, port = None, processPath:str = None):
        self.connect_mode = "Defult"
        if sys.platform == "win32":
            regHKey = winreg.HKEY_CURRENT_USER
            regSubKey = r'Software\Tongyuan\MWORKS.Sysplorer 2025a'
            regName = "ExePath"
            self.processPath = os.path.abspath(processPath) if processPath else get_registry_value(regHKey, regSubKey, regName)
        else:
            self.processPath = os.path.abspath(processPath) if processPath else processPath
        self.className = "SysplorerScript"
        self.messageHead = "Content-Length:"
        self.messageText = ""
        self.sysplorerProcess = None
        self.sysplorerIP = ip if ip else "127.0.0.1"
        self.sysplorerPort = port if port else find_available_port(self.sysplorerIP, 49152, 65535)
        self.response = []
        self.eventKeyboardInterrupt = False

        # # 获取modules下的所有py文件
        # modelus_folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'modules')
        # sys.path.append(modelus_folder)
        # if os.path.exists(modelus_folder):
        #     files = os.listdir(modelus_folder)
        #     for file in files:
        #         if file.endswith('.py'):
        #             module_name = file[:-3]
        #             module = importlib.import_module(module_name)
        #             self.subModules[module_name] = module

    # def __getattr__(self, name):
    #     return lambda *args: self.process_call(name, *args)

    def __StartSysplorer__(self, ip = None, port = None, processPath = None, start_mode: str = '-gui', argsparam: list = None) -> int:
        self.build_init(ip = ip, port = port, processPath = processPath)
        if not self.processPath:
            print("processPath Error!")
            return
        self.processPath = os.path.abspath(self.processPath).replace("\\","/")            
        directory, _ = os.path.split(self.processPath)
        if start_mode == '-q': #无界面模式
            file_name = "mols.exe" if get_os_name() == "windows" else "mols.sh"
        else:#有界面和其他
            file_name = "mworks.exe" if get_os_name() == "windows" else "mworks.sh"
        self.processPath = os.path.join(directory, file_name)
        args = [self.processPath, '--script_addr', self.sysplorerIP + ':' + str(self.sysplorerPort)]
        if argsparam != None:
            if len(argsparam) != 0:
                for i in argsparam:
                    args.append(i)
        if sys.platform == "win32":
            self.sysplorerProcess = subprocess.Popen(args, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        else:
            self.sysplorerProcess = subprocess.Popen(args, start_new_session=True)
        if not self.__BuildConnect__():
            print("连接失败!")

    # 获取名为process_name 的后台进程号
    def __GetProcessPorts__(self, process_name:str) -> list:
        if sys.platform == "win32":
            process_name = process_name + '.exe'
        return [pid for pid in psutil.process_iter() if pid.name() == process_name]

    # 指定ip port 尝试成功
    def __EstablishConnection__(self, pid, ip, port) -> bool:
        if ip == '0.0.0.0':
            ip = '127.0.0.1'
        web_url = f"ws://{ip}:{port}"
        send_confirm_json = request_json(method = "WaitSysplorerLoad", params = {"isTryConnect":True})
        send_confirm_message = "Content-Length:" + str(len(send_confirm_json)) + "\r\n\r\n" + send_confirm_json
        for _ in range(60):
            try:
                #判断pid是否存在减少后续遍历
                if not self.__IsLive__(pid):
                    break
                ws = websocket.create_connection(web_url, skip_utf8_validation=True)
                res = ws.send(send_confirm_message)
                if res == 0:
                    break
                response = ws.recv()
                if not response.startswith("Content-Length:"):
                    break
                recv_data_list = response.split("\r\n\r\n")
                if len(recv_data_list) != 2:
                    break
                recv_json_data = json.loads(recv_data_list[1])
                result_keys = recv_json_data["result"]["keys"]
                if len(result_keys) > 1:
                    result = {}
                    for k in result_keys:
                        result[k] = recv_json_data["result"][k]
                elif len(result_keys) == 1:
                    result = recv_json_data["result"][result_keys[0]]
                if result != True:
                    break
                ws.close()
                return True
            except Exception as e:
                time.sleep(0.01)
        return False

    def __IsLive__(self,pid:int) -> bool:
        try:
            proc = psutil.Process(pid)
            return proc.is_running()
        except psutil.NoSuchProcess:
            return False


    # 查找可用的Sysplorer端口
    def __FindSysplorer__(self, process_name: str) -> list:
        process_ports = []
        process_pids = self.__GetProcessPorts__(process_name = process_name)
        process_alive = False
        for pid in process_pids:
            process_alive = True
            net_con = psutil.net_connections()
            for con_info in net_con:
                if not self.__IsLive__(pid.pid):
                    process_alive = False
                    break
                if con_info.pid != pid.pid:
                    continue
                # 判断pid是否存在减少后续遍历
                if not self.__IsLive__(pid.pid):
                   process_alive = False
                   break
                pro_ip = con_info.laddr.ip
                if pro_ip == '0.0.0.0' or pro_ip == '::':
                    pro_ip = '127.0.0.1'
                if(self.__EstablishConnection__(pid = pid.pid, ip = pro_ip, port = con_info.laddr.port)):
                    process_ports.append(con_info.laddr.port)
                    break

        if not process_alive:
            print("未找到端口，本地Sysplorer未打开或已关闭")
        elif process_ports == []:
            print("未找到端口，本地Sysplorer已打开无可连端口")
        return process_ports

    def __ConnectorSysplorer__(self, ip: str, port: int) -> int:
        self.build_init(ip = ip, port = port)
        if not self.__BuildConnect__():
            print("连接失败!")
            return False
        return True

    def __BuildConnect__(self):
        web_url = f"ws://{self.sysplorerIP}:{self.sysplorerPort}"
        send_confirm_json = request_json(method = "WaitSysplorerLoad", params = {"isTryConnect":False})
        first_build_connect = True
        send_confirm_message = self.messageHead + str(len(send_confirm_json)) + "\r\n\r\n" + send_confirm_json
        self.toReceive = True
        for i in range(20):
            try:
                if first_build_connect:
                    print("正在连接===》")
                    first_build_connect = False
                self.ws = websocket.create_connection(web_url, skip_utf8_validation=True)
                self.ws.send(send_confirm_message)
                response = self.ws.recv()
                if not response.startswith("Content-Length:"):
                    break
                recv_data_list = response.split("\r\n\r\n")
                if len(recv_data_list) != 2:
                    break
                recv_json_data = json.loads(recv_data_list[1])
                result_keys = recv_json_data["result"]["keys"]
                if len(result_keys) > 1:
                    result = {}
                    for k in result_keys:
                        result[k] = recv_json_data["result"][k]
                elif len(result_keys) == 1:
                    result = recv_json_data["result"][result_keys[0]]
                if result != True:
                    break
                # message = recv_json_data["result"]["message"]
                # if message == "false":
                    # print("该Sysplorer已被连接")
                    # self.ws.close()
                    # self.toReceive = False
                    # return False
                # else:
                    # print("连接成功!")
                    # self.toReceive = False
                    # return True
                print("连接成功!")
                self.toReceive = False
                self.connected = True
                return True
            except Exception as e:
                time.sleep(1)
        self.toReceive = False
        return False

    def __websocket_thread__(self):
        try:
            self.ws.send(self.sendJsonData)
        except:
            print("发送失败!")
            self.sendResult = False
        try:
            response = self.ws.recv()
            self.response.append(response)
            if (self.eventKeyboardInterrupt):
                # 取消一个命令时，取消的应答先返回，被取消的命令后返回。判断先返回的取消命令是否成功
                cancel_success = '"success":true' in response
                if not cancel_success:
                    print("无法终止该命令")
                response = self.ws.recv()
                if cancel_success:
                    print("已终止")
                self.response.append(response)
            self.sendResult = True
        except:
            print("接收失败!请检查服务是否已经停止")
            self.sendResult = False
            self.ws.close()
        return

    def __cancel_last_command__(self):
        send_json_data = request_json("CancelLastCommand", {})
        send_json_data = self.messageHead + str(len(send_json_data)) + "\r\n\r\n" + send_json_data
        send_json_data = send_json_data.encode("utf-8")
        try:
            self.ws.send(send_json_data)
        except:
            print("发送终止请求失败")
        return

    def __wait_for_cancel__(self, ws_thread: threading.Thread, flag: int):
        try:
            while ws_thread.is_alive():
                ws_thread.join(timeout=0.1)#每0.1s检测KeyboardInterrupt事件
        except KeyboardInterrupt:
            if (flag == 1):
                exit()
            else:
                print("操作中，请等待...")
                print("再试一次可强制终止并退出 Python")
                flag += 1
                self.__wait_for_cancel__(ws_thread, flag)

    def __websocket_communication__(self):
        self.sendResult = False
        self.response.clear()
        self.eventKeyboardInterrupt = False
        # 通信线程
        ws_thread = threading.Thread(target=self.__websocket_thread__)
        ws_thread.start()
        # 等待结束
        try:
            while ws_thread.is_alive():
                ws_thread.join(timeout=0.1)#每0.1s检测KeyboardInterrupt事件
        except KeyboardInterrupt:
            # Ctrl +C 取消上一条命令
            print("终止操作中...")
            self.eventKeyboardInterrupt = True
            cancel_thread = threading.Thread(target=self.__cancel_last_command__)
            cancel_thread.start()
            flag = 0
            self.__wait_for_cancel__(ws_thread, flag)
        return self.sendResult

    def __RunCurrentFunction__(self, func, args, kwargs, expected_types, get_response = True, plugin_mode = None):
        while True:
            if self.toReceive == True:
                time.sleep(1)
            else:
                break
        self.toReceive = True
        # 获取函数的参数名
        params = inspect.signature(func).parameters
        param_names = list(params.keys())
        func_name = func.__name__
        is_print_build_func = False
        if func_name == "GetVarTimes":#是否打印内置函数的结果
            is_print_build_func = True
        if func_name.startswith("_"):
            func_name = func_name[1:]

        # if func_name == "CreatePlot":
        #     param_names[param_names.index('subPlot')] = "subPlotRow"
        #     param_names.append("subPlotColumn")
        # # 判断参数个数
        # total_args = len(args) + len(kwargs)
        # if total_args != len(expected_types):
            # print(f"{func.__name__}需要{len(expected_types)}个参数，而输入了{total_args}参数")
            # self.toReceive = False
            # return
        param_dict = {}
        # 检查位置参数
        for i, (arg, expected_type) in enumerate(zip(args, expected_types)):
            if not isinstance(arg, expected_type):
                if func_name not in ["Echo"]:
                    print(f"第{i+1}个参数不一致，应该是{expected_type.__name__}，而不是{type(arg).__name__}")
                    self.toReceive = False
                    return False
            param_dict[param_names[i]] = arg
        # # 检查关键字参数
        # for key, value in kwargs.items():
            # if key in param_names:
                # expected_type = expected_types[param_names.index(key)]
                # if not isinstance(value, expected_type):
                    # print(f"关键字参数{key}不一致，应该是{expected_type.__name__}，而不是{type(value).__name__}")
                    # self.toReceive = False
                    # return
                # else:
                    # self.toReceive = False
                    # print(f"{key}: {value}")
            # else:
                # print(f"未知的关键字参数: {key}")
                # self.toReceive = False
                # return
        #构造json
        if plugin_mode:
            param_dict['moduleName'] = plugin_mode

        send_json_data = request_json(func_name, param_dict)
        self.sendJsonData = self.messageHead + str(len(send_json_data)) + "\r\n\r\n" + send_json_data
        self.sendJsonData = self.sendJsonData.encode("utf-8")
        #print(f"Send: {send_json_data}")
        result = self.__websocket_communication__()
        #连接失败
        if not get_response:
            self.toReceive = False
            return
        if not result:
            print("调用失败!")
            if(func_name == "SendHeart"):
                print(result)
                self.toReceive = False
                return False
            self.toReceive = False
            return  False
        if len(self.response) == 0:
            print("接受数据错误!")
            self.toReceive = False
            return False
        if func_name == "GetVarValues" or func_name == 'GetVarsValues':
            sub_byte = b'variables'
            index = self.response[-1].find(sub_byte)
            result_byte = self.response[-1][index:]
            var_result = vars_value_byte_to_double(result_byte)
            self.toReceive = False
            if self.echoOn:
                print(str(var_result))
            return var_result
        #返回结果格式不对
        if not self.response[-1].startswith(self.messageHead):
            # 取消一个命令时，取消的应答先返回，被取消的命令后返回。判断命令本身是否成功
            print("接受数据错误!")
            self.toReceive = False
            return False
        #response 包含 "Content-Length: \r\n\r\n {}"
        recv_data_list = self.response[-1].split("\r\n\r\n")
        if len(recv_data_list) != 2:
            print("接受数据错误!")
            self.toReceive = False
            return False
        try:
            recv_json_data = json.loads(recv_data_list[1])
            #print(f"Recv: {recv_json_data}")
            result_keys = recv_json_data["result"]["keys"]
            if len(result_keys) > 1:
                result = {}
                for k in result_keys:
                    result[k] = recv_json_data["result"][k]
            elif len(result_keys) == 1:
                result = recv_json_data["result"][result_keys[0]]
            if (func_name == 'GetCurrentSimTime' or func_name == 'GetLinearEsitmateCurrentSimTime') and  result >= 1.7976931348623157e+308:
                result = None
            if func_name not in self.builtinFuncs:
                if self.echoOn:
                    print(result)
            else:
                if self.echoOn & is_print_build_func:
                    print(result)
            if recv_json_data["result"]["message"] != "":
                self.messageText = str(recv_json_data["result"]["message"])
                if recv_json_data["result"]["messageType"] != "":
                    # print(recv_json_data["result"]["messageType"])
                    self.messageText = self.messageText.replace("Error", Fore.RED + "Error" + Fore.RESET)
                    self.messageText = self.messageText.replace("错误", Fore.RED + "错误" + Fore.RESET)
                    self.messageText = self.messageText.replace("Warning", Fore.YELLOW + "Warning" + Fore.RESET)
                    self.messageText = self.messageText.replace("警告", Fore.YELLOW + "警告" + Fore.RESET)
                    self.messageText = self.messageText.replace("Message", Fore.GREEN + "Message" + Fore.RESET)
                    self.messageText = self.messageText.replace("信息", Fore.GREEN + "信息" + Fore.RESET)
                    if recv_json_data["result"]["messageType"] == 1 or recv_json_data["result"]["messageType"] == 2:
                        print(self.messageText)
            self.toReceive = False
            
            if func_name == "Exit" and self.sysplorerProcess != None:
                self.sysplorerProcess.communicate()
                if self.sysplorerProcess.returncode is None:
                    print('The process is running.')
                else:
                    print("The process has exited, and the return code is: ", self.sysplorerProcess.returncode)
            return result
        except:
            print("抛出异常!")
            self.toReceive = False
            print(recv_data_list[1])