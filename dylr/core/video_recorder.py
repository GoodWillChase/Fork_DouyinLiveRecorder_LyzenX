# coding=utf-8
import os
import time
import traceback

import requests
from requests.adapters import HTTPAdapter

from dylr.plugin import plugin
from dylr.core import app, config, transcode_manager
from dylr.core.retry_policy import RetryPolicy, is_offline_error
from dylr.core.room import Room
from dylr.core.room_info import RoomInfo
from dylr.util import cookie_utils, logger


class VideoRecorder:
    def __init__(self, room: Room, room_info: RoomInfo, recording):
        self.room = room
        self.room_info = room_info
        self.stop_signal = False
        self.recording = recording

    def stop(self):
        self.stop_signal = True

    def start_recording(self, filename: str):
        stream_url = self.room_info.get_stream_url()
        if stream_url is None:
            logger.error_and_print(f'{self.room.room_name}({self.room.room_id}) 获取直播资源链接失败')
            cookie_utils.record_cookie_failed()
            return

        # 获取成功，清除 cookie failed 记录(线程安全)
        cookie_utils.reset_cookie_failed()
        # GUI
        if app.win_mode:
            app.win.set_state(self.room, '正在录制', color='#0000bb')

        s = requests.Session()
        s.mount(stream_url, HTTPAdapter(max_retries=3))
        # 统一重连状态机：指数退避 + 抖动，失败次数达到上限才放弃
        policy = RetryPolicy(base_delay=2, max_delay=30, max_attempts=5)
        downloading = None
        while True:
            try:
                downloading = s.get(
                    stream_url, timeout=(5, 10), verify=False, stream=True
                )
                policy.reset()  # 连接成功，清零失败计数
                break
            except requests.exceptions.RequestException as e:
                if is_offline_error(e):
                    logger.error_and_print(f'{self.room.room_name}({self.room.room_id})直播流不可用，判定为已结束')
                    break
                logger.error_and_print(f'{self.room.room_name}({self.room.room_id})直播获取超时，正在重试({policy.attempts + 1})')

                def abort_wait():
                    return self.stop_signal or app.stop_all_threads.is_set()

                if not policy.wait_and_retry(abort_check=abort_wait):
                    # 停止信号导致的中止：不再触发 refresh，避免停止后又拉起录制
                    if abort_wait():
                        self.stop()
                        return
                    logger.error_and_print(f'{self.room.room_name}({self.room.room_id})直播获取超时，重试次数已达上限')
                    self.stop()
                    self.recording.refresh_video_recorder()
                    return
        if downloading is None:
            self.stop()
            self.recording.refresh_video_recorder()
            return

        # 测试时发现，虽然判断了目录是否存在，但存在多个线程同时创建的可能性(极低)，固加上异常捕捉
        if not os.path.exists('download'):
            try:
                os.mkdir('download')
            except FileExistsError:  # 防止多个线程同时创建文件导致的错误
                pass
        if not os.path.exists(f'download/{self.room.room_name}'):
            try:
                os.mkdir(f'download/{self.room.room_name}')
            except FileExistsError:  # 防止多个线程同时创建文件导致的错误
                pass

        # 先写 .part 临时文件，正常结束后原子 rename，杜绝半截/损坏的 flv
        part_filename = filename + '.part'
        write_ok = False
        try:
            with open(part_filename, 'wb') as file:
                try:
                    for data in downloading.iter_content(chunk_size=1024):
                        if data:
                            file.write(data)
                            if self.stop_signal:  # 主动停止录制
                                logger.info_and_print(f'主动停止{self.room.room_name}({self.room.room_id})的录制')
                                write_ok = True  # 主动停止也保留已录制内容
                                break
                    else:
                        write_ok = True  # 正常读完流
                except (requests.exceptions.RequestException, OSError) as e:
                    # 统一捕获所有网络/读取异常：可能是下播、主播卡顿或网络抖动
                    if is_offline_error(e):
                        logger.info_and_print(f'{self.room.room_name}({self.room.room_id})直播流中断({type(e).__name__})，判定为已结束')
                    else:
                        logger.warning_and_print(f'{self.room.room_name}({self.room.room_id})直播流读取异常({type(e).__name__})，结束本段录制')
        finally:
            # 无论正常结束还是异常，都释放 HTTP 连接
            try:
                downloading.close()
            except Exception:
                pass

        # 校验内容：过滤 0 字节与 404 错误页，无效的丢弃
        if write_ok and os.path.exists(part_filename):
            file_size = os.stat(part_filename).st_size
            if file_size == 0:
                write_ok = False
            elif file_size < 1024:
                with open(part_filename, 'r', encoding='utf-8', errors='ignore') as f:
                    if '<head><title>404 Not Found</title></head>' in str(f.read()):
                        write_ok = False

        # 原子落盘：有效内容 rename 为正式文件；无效则删除 part
        if write_ok and os.path.exists(part_filename):
            try:
                os.replace(part_filename, filename)
            except OSError:
                logger.error_and_print(f'{self.room.room_name}({self.room.room_id})重命名录制文件失败')
        elif os.path.exists(part_filename):
            try:
                os.remove(part_filename)
            except OSError:
                pass

        # 结束录制
        logger.info_and_print(f'{self.room.room_name}({self.room.room_id}) 录制结束')
        # 插件异常不得阻断后续收尾(GUI 状态复位、再次检测直播、置停止标志)，
        # 否则会留下「录制已停但状态未清理」的僵尸录制
        try:
            plugin.on_live_end(self.room, filename)
        except Exception:
            logger.error_and_print('插件钩子 on_live_end 执行异常，已忽略')
            logger.debug(traceback.format_exc())

        # GUI
        if app.win_mode:
            app.win.set_state(self.room, '未开播', color='#000000')

        # 自动转码
        # if config.is_auto_transcode():
        #     transcode_manager.start_transcode(filename)

        # 再次检测是否在直播，防止因网络问题造成的提前停止录制
        # 如果是主动停止录制，则不立刻再次检查
        if not self.stop_signal:
            self.recording.refresh_video_recorder()
        self.stop()
