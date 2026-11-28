# coding=utf-8
import datetime
import threading
import time
import traceback
from typing import Optional

from dylr.plugin import plugin
from dylr.core import app, config, dy_api, record_manager
from dylr.core.danmu_recorder import DanmuRecorder
from dylr.core.flv_segment_manager import merge_segments
from dylr.core.room import Room
from dylr.core.room_info import RoomInfo
from dylr.core.video_recorder import VideoRecorder
from dylr.util import cookie_utils, file_naming, logger


class Recording:
    def __init__(self, room: Room, room_info: Optional[RoomInfo] = None):
        self.room = room
        self.room_info = room_info
        self.video_recorder = None
        self.danmu_recorder = None
        self.start_time = datetime.datetime.now()
        # 本场直播产生的所有 flv 片段(断流重连会生成多个)，用于结束时可选合并
        self.segments = []
        self._merge_lock = threading.Lock()

    def start(self):
        if self.room_info is None:
            try:
                room_json = dy_api.get_live_state_json(self.room.room_id)
            except Exception:
                logger.debug(traceback.format_exc())
                room_json = None
            if room_json is None:
                cookie_utils.record_cookie_failed()
                return False
            self.room_info = RoomInfo(self.room, room_json)
        if not self.room_info.is_going_on_live():
            return False

        now = time.localtime()
        now_str = file_naming.format_recording_time(now)
        video_filename = f"download/{self.room.room_name}/{now_str}.flv"

        try:
            plugin.on_live_start(self.room, video_filename)
        except:
            traceback.print_exc()
        self.start_recording_video(video_filename)
        if self.room.record_danmu:
            try:
                self.start_recording_danmu(now)
            except:
                traceback.print_exc()
        return True

    def refresh_video_recorder(self):
        """ 再次检查是否在直播，防止因为主播网络问题而造成断录。

        查询失败(None)不等于下播：网络抖动/风控拦截时保留录制并稍后重试，
        否则一次网络异常就会永久结束本场录制。
        """
        room_json = None
        # get_live_state_json 内部已做有限退避，这里再兜底捕获异常，
        # 保证任何异常都不会让刷新线程直接崩溃而留下「僵尸录制」。
        try:
            room_json = dy_api.get_live_state_json(self.room.room_id)
        except Exception:
            logger.debug(traceback.format_exc())

        if room_json is None:
            # 查询失败：保留录制状态，延迟重试，不判定为下播
            logger.warning_and_print(
                f'刷新 {self.room.room_name}({self.room.room_id}) 时直播状态查询失败，稍后重试')
            self._schedule_refresh_retry()
            return False

        self.room_info = RoomInfo(self.room, room_json)
        count = self.room_info.get_viewer_count()
        if count is not None:
            self.room.last_viewer_count = count
        if not self.room_info.is_going_on_live():
            record_manager.remove_recording(self)
            self._finish_segments()
            logger.debug(f'刷新 {self.room.room_name}({self.room.room_id}) 时检测到已下播，结束录制')
            return False
        now = time.localtime()
        now_str = file_naming.format_recording_time(now)
        video_filename = f"download/{self.room.room_name}/{now_str}.flv"
        self.video_recorder = None
        logger.info_and_print(f'检测到 {self.room.room_name}({self.room.room_id}) 未下播，继续录制')
        self.start_recording_video(video_filename)

    def _schedule_refresh_retry(self):
        """ 查询失败后的延迟重试：退避 10 秒再次检查，期间尊重停止信号。 """
        def retry():
            # 分段睡眠 10 秒，期间随时尊重全局停止信号
            for _ in range(20):
                if app.stop_all_threads.is_set():
                    return
                time.sleep(0.5)
            if app.stop_all_threads.is_set():
                return
            # 录制已被移除(用户删除房间/已下播)则放弃重试
            if record_manager.get_recording(self.room) is not self:
                return
            self.refresh_video_recorder()

        threading.Thread(target=retry, daemon=True).start()

    def start_recording_video(self, filename):
        if self.video_recorder is not None:
            return
        self.segments.append(filename)
        self.video_recorder = VideoRecorder(self.room, self.room_info, self)
        threading.Thread(target=self.video_recorder.start_recording, args=(filename,)).start()

    def _finish_segments(self):
        """ 本场真正结束时调用：按配置合并断流产生的多个 flv 片段。只执行一次。 """
        if not config.is_merge_flv_segments() or len(self.segments) < 2:
            return
        with self._merge_lock:
            if getattr(self, '_segments_merged', False):
                return
            self._segments_merged = True
        # 合并放到后台线程，避免 ffmpeg 耗时阻塞结束流程
        output = self.segments[0]
        threading.Thread(target=merge_segments,
                         args=(list(self.segments), output, True), daemon=True).start()

    def start_recording_danmu(self, start_time):
        if self.danmu_recorder is not None:
            return
        self.danmu_recorder = DanmuRecorder(self.room, self.room_info.get_real_room_id(), start_time)
        t = threading.Thread(target=self.danmu_recorder.start)
        t.setDaemon(True)
        t.start()

    def stop_recording_video(self):
        if self.video_recorder is None:
            return
        self.video_recorder.stop()

    def stop_recording_danmu(self):
        if self.danmu_recorder is None:
            return
        # 原来这里是空实现：主动停止时弹幕线程不会收到信号，会一直录制并触发重连
        self.danmu_recorder.stop()

    def stop(self):
        """ 完整停止本次录制(供 GUI 删除房间/外部调用)。

        置停止标志 → 关弹幕 WS → 从录制列表移除。视频/弹幕线程自行收尾，
        不再触发重连；on_live_end 插件钩子保持原有调用点，不动。
        """
        logger.info_and_print(f'停止 {self.room.room_name}({self.room.room_id}) 的录制')
        self.stop_recording_video()
        self.stop_recording_danmu()
        record_manager.remove_recording(self)
        self._finish_segments()
