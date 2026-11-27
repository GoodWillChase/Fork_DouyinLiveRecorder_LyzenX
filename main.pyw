# coding=utf-8
import sys

# 必须在导入任何 dylr 子模块之前校验 Python 版本：旧环境下依赖链会直接
# 崩溃，那时连错误提示都无法正常打印。此处只用到标准库。
from dylr import check_python_version

if not check_python_version():
    sys.exit(1)

import dylr.core.app as app


def main():
    # 自动识别以命令行还是GUI形式运行
    if sys.stdin and sys.stdin.isatty():
        run_cli()
    else:
        run_gui()
    # run_cli()


def run_cli():
    app.init(False)


def run_gui():
    app.init(True)
    ...


if __name__ == '__main__':
    main()
