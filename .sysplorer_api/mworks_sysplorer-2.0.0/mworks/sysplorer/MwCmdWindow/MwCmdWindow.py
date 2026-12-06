import inspect
import os
from colorama import init
from mworks.sysplorer.Utils import MwConnect, mw_connect_decorator
init(autoreset = True)
_name = "MwCmdWindow"
_MwConnect = MwConnect()

@mw_connect_decorator
def ClearScreen():
    """
    清空命令行输出

    语法
        >>> ClearScreen()
    说明
        ClearScreen() 用于清空命令行输出
    示例
        >>> ClearScreen()
    输入参数
        None
    返回值
        操作是否成功
    另请参阅
        无
    """
    params = inspect.signature(ClearScreen).parameters
    args = tuple(v for k, v in locals().items() if k not in ('params'))
    expected_types = [v.annotation for k, v in params.items()]
    return _MwConnect.__RunCurrentFunction__(ClearScreen, args=args, kwargs={}, expected_types = expected_types, get_response = False)

cls=ClearScreen

@mw_connect_decorator
def SaveScreen(fileName:str):
    """
    清空命令行输出

    语法
        >>> SaveScreen()
    说明
        SaveScreen() 用于清空命令行输出
    示例
        >>> SaveScreen()
    输入参数
        path
    返回值
        操作是否成功
    另请参阅
        无
    """
    params = inspect.signature(SaveScreen).parameters
    args = tuple(v for k, v in locals().items() if k not in ('params'))
    expected_types = [v.annotation for k, v in params.items()]
    return _MwConnect.__RunCurrentFunction__(SaveScreen, args=args, kwargs={}, expected_types = expected_types)


"""
Author: [Wang Run]
Date: [2025/02/08]
Description:
    This module is only intended for Sysplorer cmd window，which cannot call by external entities.
"""