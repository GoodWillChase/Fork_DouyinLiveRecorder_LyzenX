# coding=utf-8
""" FLV 片段治理：一场直播因断流重连会生成多个带时间戳的 flv 碎片，
本模块提供「合并为单个文件」的能力(ffmpeg concat，无损 copy)。

合并默认关闭，由配置项 merge_flv_segments 显式开启；开启后仅在
录制真正结束(下播/主动停止)时触发一次，不影响录制过程。
"""

import os
import subprocess

from dylr.util import logger


def merge_segments(segments, output, delete_origin=True):
    """ 把 segments(flv 路径列表)无损合并到 output。

    :param segments: 按时间顺序排列的 flv 片段路径
    :param output: 输出文件路径(单个片段时直接 rename，不调用 ffmpeg)
    :param delete_origin: 合并成功后是否删除原片段
    :return: 成功返回 True
    """
    # 只保留仍存在且非空的片段
    valid = [p for p in segments if os.path.exists(p) and os.path.getsize(p) > 0]
    if not valid:
        logger.debug('没有可合并的 flv 片段')
        return False

    if len(valid) == 1:
        # 单片段：若文件名不同则移动，无需 ffmpeg
        if os.path.abspath(valid[0]) != os.path.abspath(output):
            try:
                os.replace(valid[0], output)
            except OSError as e:
                logger.error_and_print(f'移动片段失败: {type(e).__name__}')
                return False
        return True

    try:
        # 生成 ffmpeg concat 清单(UTF-8，路径用 file 指令逐行列出)
        list_file = output + '.concat.txt'
        with open(list_file, 'w', encoding='utf-8') as f:
            for path in valid:
                safe = path.replace('\\', '/').replace("'", "'\\''")
                f.write(f"file '{safe}'\n")

        cmd = ['ffmpeg', '-y', '-f', 'concat', '-safe', '0', '-i', list_file,
               '-c', 'copy', output]
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if r.returncode != 0:
            logger.error_and_print(f'合并 flv 片段失败(ffmpeg 返回 {r.returncode})')
            try:
                os.remove(list_file)
            except OSError:
                pass
            return False

        if delete_origin:
            for path in valid:
                try:
                    os.remove(path)
                except OSError:
                    pass
        try:
            os.remove(list_file)
        except OSError:
            pass
        logger.info_and_print(f'已合并 {len(valid)} 个 flv 片段 -> {output}')
        return True
    except FileNotFoundError:
        logger.error_and_print('未找到 ffmpeg，无法合并 flv 片段(可直接单独观看各片段)')
        return False
    except Exception as e:
        logger.error_and_print(f'合并 flv 片段异常: {type(e).__name__}')
        return False
