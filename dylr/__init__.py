# coding=utf-8
"""包级轻量工具：Python 版本下限检查。

这里只允许使用标准库，且不能导入任何 dylr 子模块——在旧版 Python 环境下，
子模块的导入链会因第三方依赖不兼容而提前崩溃，连提示都无法正常打印。
"""

import sys

# 3.8 已弃用，依赖链与运行链路不再适配；推荐使用 3.13 / 3.14
MIN_PYTHON_VERSION = (3, 9)


def check_python_version():
    """ 校验 Python 版本，低于下限时打印迁移提示并返回 False。

    Python 3.8 已停止支持，旧的 conda py38 环境不再可用。
    """
    if sys.version_info >= MIN_PYTHON_VERSION:
        return True
    current = '.'.join(str(n) for n in sys.version_info[:3])
    minimum = '.'.join(str(n) for n in MIN_PYTHON_VERSION)
    for line in (
        f'当前 Python 版本为 {current}，本项目已不再支持 Python 3.8。',
        f'最低要求 Python {minimum}+（推荐 3.13 / 3.14）。',
        '请先退出旧环境（conda deactivate），改用新版 Python，然后执行：',
        '  python -m pip install -U -r requirements.txt',
        '  python main.pyw',
    ):
        print(line, file=sys.stderr)
    # Windows 双击 .pyw 时没有控制台，尽力补一个 GUI 提示
    if sys.platform == 'win32':
        try:
            import tkinter.messagebox
            tkinter.messagebox.showerror(
                'Python 版本过低',
                '本项目已不再支持 Python 3.8，请使用 Python 3.13 / 3.14。')
        except Exception:
            pass
    return False
