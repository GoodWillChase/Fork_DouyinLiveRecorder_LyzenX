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
            抖音 web/enter 接口的真实字段是 room_view_stats.display_short，
            值为字符串(如 '1234'、'1.2万')；这里做多字段+多类型兜底。
        """
        if not self.room_json:
            return None
        # 数字型字段(可能直接是 int)，以及展示型字段(字符串，如 '1234'/'1.2万')
        number_keys = ('user_count', 'online_user_count', 'total_user_count')
        display_keys = ('display_short', 'display_long')
        candidates = [self.room_json.get('room_view_stats'), self.room_json.get('stats')]
        for stats in candidates:
            if not isinstance(stats, dict):
                continue
            # 优先数字字段
            for key in number_keys:
                value = stats.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    return value
                if isinstance(value, str) and value.strip().isdigit():
                    return int(value.strip())
            # 展示字段：可能是 '1234' 或 '1.2万'
            for key in display_keys:
                value = stats.get(key)
                if value is None:
                    continue
                result = self._parse_count(value)
                if result is not None:
                    return result
        return None

    @staticmethod
    def _parse_count(value):
        """ 把 '1234' / '1.2万' / '3.5w' 之类转成整数；无法解析返回 None """
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if not isinstance(value, str):
            return None
        text = value.strip().replace(',', '')
        if not text:
            return None
        try:
            if text[-1] in ('万', 'w', 'W'):
                return int(float(text[:-1]) * 10000)
            if text[-1] in ('亿',):
                return int(float(text[:-1]) * 100000000)
            if text.isdigit():
                return int(text)
            # 形如 '1.2' 的纯小数
            return int(float(text))
        except (ValueError, TypeError):
            return None
