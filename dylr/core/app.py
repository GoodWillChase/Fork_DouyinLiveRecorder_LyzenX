# coding=utf-8
"""
:author: Lyzen
:date: 2023.04.03
:brief: app主文件
"""

import os
import signal
import sys
import logging
import platform
import threading
import traceback

from dylr import check_python_version
from dylr.core import version, config, record_manager, monitor, cli_state_manager
from dylr.util import logger
from dylr.plugin import plugin

win_mode = False
win = None
# 全局停止信号：threading.Event 保证多线程读写安全(原布尔标志存在线程安全与可见性问题)
stop_all_threads = threading.Event()


def request_stop():
    """ 统一发起全局停止：置位停止事件(供 SIGINT/GUI 关闭/CLI 使用) """
    stop_all_threads.set()


def _call_plugin(name, *args, **kwargs):
    """ 调用插件钩子并隔离其异常。

    插件是用户自定义扩展，任何异常都不应中断软件启动、录制或退出流程。
    钩子本身的签名与默认行为不变；这里只包一层异常捕获并记录堆栈。
    """
    try:
        getattr(plugin, name)(*args, **kwargs)
    except Exception:
        logger.error_and_print(f'插件钩子 {name} 执行异常，已忽略')
        logger.debug(traceback.format_exc())


def init(gui_mode: bool):
    global win_mode
    win_mode = gui_mode
    # 处理 ctrl+c
    signal.signal(signal.SIGINT, sigint_handler)
    signal.signal(signal.SIGTERM, sigint_handler)

    if not check_dependencies():
        return

    _call_plugin('on_open', gui_mode)

    logger.info(f'software started. version: {version}. gui: {gui_mode}.')
    logger.info(f'platform: {platform.platform()}')
    logger.info(f'python version: {platform.python_version()}')
    if not gui_mode:
        if sys.platform == 'win32':
            os.system('chcp 65001')
        print('=' * 80)
        print(f'Douyin Live Recorder v.{version} by Lyzen')
        print(f'软件仅供科研数据挖掘与学习交流，因错误使用而造成的危害由使用者负责。')
        print('=' * 80)

    config.read_configs()
    if config.debug():
        logger.instance.setLevel(logging.DEBUG)
    record_manager.rooms = config.read_rooms()

    # 后台启动时 stdin 不是 tty，按键监听会立刻报错或阻塞进程退出；
    # 该线程必须设为 daemon，否则开启 cli_key_l 会让主程序无法退出。
    if config.is_cli_key_l_enable() and sys.stdin and sys.stdin.isatty():
        t = threading.Thread(target=cli_state_manager.run, daemon=True)
        t.start()

    _call_plugin('on_loaded', gui_mode)

    if gui_mode:
        t = threading.Thread(target=monitor.init)
        t.start()
        start_gui()
    else:
        monitor.init()


def start_gui():
    from dylr.gui import app_win
    app_win.ApplicationWin()
    # GUI被关闭时，继续往下运行
    request_stop()
    logger.info_and_print('GUI closed')
    _call_plugin('on_close')


def sigint_handler(signum, frame):
    request_stop()
    try:
        signal_name = signal.Signals(signum).name
    except ValueError:
        signal_name = f'信号 {signum}'
    # 正常停止不是致命错误，且 SIGTERM 不应显示成 Ctrl+C。
    logger.warning_and_print(f'收到 {signal_name}，正在停止录制')
    _call_plugin('on_close')


def check_dependencies():
    if not check_python_version():
        return False

    lack_dependencies = []
    try:
        import requests
    except:
        lack_dependencies.append('requests')
    try:
        import websocket
    except:
        lack_dependencies.append('websocket-client')
    try:
        import google.protobuf
    except:
        lack_dependencies.append('protobuf')
    try:
        import gmssl
    except:
        lack_dependencies.append('gmssl')
    try:
        import jsengine
    except:
        lack_dependencies.append('jsengine')
    try:
        import quickjs
    except:
        lack_dependencies.append('quickjs')

    if len(lack_dependencies) == 0:
        return True

    if win_mode:
        if sys.platform == 'win32':
            os.system(f'start cmd /C "chcp 65001 & '
                      f'echo 缺少依赖{lack_dependencies}，请运行(安装依赖.bat)或运行命令(python -m pip install -r requirements.txt) & '
                      f'pause"')
        else:
            print(f'echo 缺少依赖{lack_dependencies}，请运行(安装依赖.bat)或运行命令(python -m pip install -r requirements.txt)')
    return False
