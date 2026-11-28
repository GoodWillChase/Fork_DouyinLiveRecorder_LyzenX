# coding=utf-8
""" 输出文件命名规则（flv / xml / 弹幕 txt 共用）。

录制文件名格式：2026-10-11_09-08-09.flv / 2026-10-11_09-08-09.xml
按天归档的弹幕文本：log_2026-10-11.txt

时分秒用中横线分隔（不用冒号），使文件名在 Windows 等不允许冒号的
平台上同样合法，全平台格式统一，无需降级处理。
"""

import time

# 录制文件(flv/xml)时间戳格式，flv 与 xml 共用同一场开始时间，天然配对
RECORDING_TIME_FORMAT = '%Y-%m-%d_%H-%M-%S'
# 弹幕 txt 按天归档，文件名前缀
TEXT_FILE_PREFIX = 'log_'


def format_recording_time(t=None):
    """ 生成录制文件名中的时间戳部分。

    :param t: time.struct_time；为 None 时取当前时间
    """
    return time.strftime(RECORDING_TIME_FORMAT, t if t is not None else time.localtime())


def build_text_filename(date_str):
    """ 按日期(YYYY-MM-DD)生成弹幕 txt 文件名，不含目录部分。 """
    return f'{TEXT_FILE_PREFIX}{date_str}.txt'
