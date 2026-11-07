# coding=utf-8
"""
:author: Lyzen
:date: 2023.02.10
:brief: 检测的房间信息，包含是否开播、流地址等
"""
from dylr.util import cookie_utils


class RoomInfo:
    def __init__(self, room, room_json):
        self.room = room
        self.room_json = room_json

    def get_real_room_id(self):
        """ 获取 id_str , 不是 web_rid """
        return self.room_json['id_str']

    def is_going_on_live(self) -> bool:
        """ 是否在直播 """
        if not self.room_json or 'status' not in self.room_json:
            cookie_utils.record_cookie_failed()
            return False
        return self.room_json['status'] == 2

    def get_stream_url(self):
        """ 直播流地址 """
        if not self.room_json or 'stream_url' not in self.room_json:
            return None
        return self.room_json['stream_url']['flv_pull_url']['FULL_HD1']

    def get_nick_name(self):
        """ 主播名 """
        if not self.room_json or 'owner' not in self.room_json:
            return None
        return self.room_json['owner']['nickname']

    def get_viewer_count(self):
        """ 当前直播间在线人数；接口未返回或字段缺失时返回 None
            抖音该字段名可能有多种写法，逐个尝试：
            room_view_stats.user_count / online_user_count / total_user_count
        """
        if not self.room_json:
            return None
        candidates = [self.room_json.get('room_view_stats'), self.room_json.get('stats')]
        for stats in candidates:
            if not isinstance(stats, dict):
                continue
            for key in ('user_count', 'online_user_count', 'total_user_count'):
                value = stats.get(key)
                if isinstance(value, int):
                    return value
        return None
