# coding=utf-8
"""
:author: Lyzen
:date: 2023.01.13
:brief: 录制管理
"""
import threading

from dylr.core.recording import Recording
from dylr.util import logger

rooms = []
recordings = []
# 共享状态锁：rooms/recordings 被监测线程、录制线程、GUI/CLI 并发读写，
# 所有访问(含返回的列表副本)都经此锁，避免迭代中列表被修改导致异常。
state_lock = threading.RLock()


def get_rooms() -> list:
    with state_lock:
        return list(rooms)


def get_auto_record_rooms() -> list:
    with state_lock:
        return [room for room in rooms if room.auto_record and '将会在开播时获取' not in str(room.room_id)]


def get_monitor_rooms() -> list:
    with state_lock:
        res = [room for room in rooms if room.auto_record and not room.important and '将会在开播时获取' not in str(room.room_id)]
        recording_rooms = {rec.room for rec in recordings}
        return [room for room in res if room not in recording_rooms]


def get_room_without_web_rid() -> list:
    with state_lock:
        return [room for room in rooms if room.auto_record and '将会在开播时获取' in str(room.room_id)]


def get_important_rooms() -> list:
    with state_lock:
        return [room for room in rooms if room.important and '将会在开播时获取' not in str(room.room_id)]


def get_recordings() -> list:
    with state_lock:
        return list(recordings)


def get_recording(room):
    with state_lock:
        for rec in recordings:
            if rec.room == room:
                return rec
    return None


def is_recording(room) -> bool:
    return get_recording(room) is not None


def start_recording(room, room_info):
    with state_lock:
        if any(rec.room == room for rec in recordings):
            logger.warning_and_print(f'{room.room_name}({room.room_id}) 已经在录制了')
            return
        recording = Recording(room, room_info)
        recordings.append(recording)
    # 启动放在锁外：start() 会起线程并可能回调插件，持锁容易死锁
    if not recording.start():
        with state_lock:
            if recording in recordings:
                recordings.remove(recording)


def stop_recording(room):
    """ 供 GUI 删除房间等场景调用：停止该房间正在进行的录制 """
    with state_lock:
        rec = next((r for r in recordings if r.room == room), None)
    if rec is not None:
        rec.stop()


def remove_recording(recording):
    """ 录制结束时从列表移除(线程安全) """
    with state_lock:
        if recording in recordings:
            recordings.remove(recording)


def get_room(room_id):
    with state_lock:
        for room in rooms:
            if room.room_id == room_id:
                return room
    return None


def remove_room(room):
    """ 删除房间(线程安全) """
    with state_lock:
        if room in rooms:
            rooms.remove(room)
