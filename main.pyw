# coding=utf-8
import sys

# 必须在导入任何 dylr 子模块之前校验 Python 版本：旧环境下依赖链会直接
# 崩溃，那时连错误提示都无法正常打印。此处只用到标准库。
from dylr import check_python_version

if not check_python_version():
    sys.exit(1)

import dylr.core.app as app


def main():
    # 支持显式指定运行模式：守护进程/后台任务启动时 stdin 通常不是 tty，
    # 仅靠 isatty() 判断会误进入 GUI 模式并尝试启动 tkinter。
    if '--cli' in sys.argv:
        run_cli()
        return
    if '--gui' in sys.argv:
        run_gui()
        return
    # 未显式指定时，自动识别以命令行还是GUI形式运行
    if sys.stdin and sys.stdin.isatty():
        run_cli()
    else:
        run_gui()


def run_cli():
    app.init(False)


def run_gui():
    app.init(True)


if __name__ == '__main__':
    main()
