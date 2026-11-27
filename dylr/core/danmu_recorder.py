# coding=utf-8
import _thread
import gzip
import os
import time
import traceback
import unicodedata

import websocket
from google.protobuf import json_format

from dylr.core import dy_api, app, record_manager, config
from dylr.core.dy_pb2 import PushFrame, Response, ChatMessage
from dylr.core.room_info import RoomInfo
from dylr.util import logger, cookie_utils

# 纯文本弹幕文件中，用户名所占的显示宽度(全角字符按 2 个宽度计算)
# 用户名显示宽度达到该值时不再补齐，仅用一个空格分隔(即放弃对齐)，避免挤占弹幕内容
NAME_DISPLAY_WIDTH = 20


def display_width(text: str) -> int:
    """ 计算字符串的显示宽度，全角(中日韩)字符按 2 个宽度计，其余按 1 个计 """
    return sum(2 if unicodedata.east_asian_width(ch) in ('W', 'F') else 1 for ch in text)


def align_name(name: str) -> str:
    """ 把用户名补齐到固定的显示宽度，让弹幕内容尽可能对齐 """
    width = display_width(name)
    # 用户名过长则放弃对齐，只保留一个空格
    if width >= NAME_DISPLAY_WIDTH:
        return name + ' '
    return name + ' ' * (NAME_DISPLAY_WIDTH - width + 2)


class DanmuRecorder:
    def __init__(self, room, room_real_id, start_time=None):
        self.room = room
        self.room_id = room.room_id
        self.room_name = room.room_name
        self.room_real_id = room_real_id
        self.start_time = start_time
        self.ws = None
        self.stop_signal = False
        self.danmu_amount = 0
        self.last_danmu_time = 0
        self.retry = 0
        # 纯文本弹幕文件(按弹幕时间归档到当天)，记录当前写入的日期与文件名
        self.text_date = None
        self.text_filename = None
        # 本场录制是否已向纯文本文件写入过内容
        # 用于区分「新一次开播」和「同一场直播断线重连」(重连时复用本实例，不应插入空行)
        self.text_started = False
        # 上一次写入弹幕 txt 的人数(用于只在变化时写，避免刷屏)
        self._last_written_viewer = None
        # 上一次主动刷新人数的时间戳(录制中 monitor 不再轮询该房间，改由心跳线程定期拉取)
        self._last_viewer_refresh = 0

    def start(self):
        if self.start_time is None:
            self.start_time = time.localtime()
        self.start_time_t = int(time.mktime(self.start_time))
        logger.info_and_print(f'开始录制 {self.room_name}({self.room_id}) 的弹幕')

        if not os.path.exists("download"):
            os.mkdir("download")
        if not os.path.exists("download/" + self.room_name):
            os.mkdir("download/" + self.room_name)

        start_time_str = time.strftime('%Y%m%d_%H%M%S', self.start_time)
        self.filename = f"download/{self.room_name}/{start_time_str}.xml"
        # 写入文件头部数据
        with open(self.filename, 'w', encoding='UTF-8') as file:
            file.write("<?xml version=\"1.0\" encoding=\"utf-8\"?>\n"
                       "<?xml-stylesheet type=\"text/xsl\" href=\"#s\"?>\n"
                       "<i>\n")
        self.ws = websocket.WebSocketApp(
            url=dy_api.get_danmu_ws_url(self.room_id, self.room_real_id),
            header=dy_api.get_request_headers(), cookie=cookie_utils.cookie_cache,
            on_message=self._onMessage, on_error=self._onError, on_close=self._onClose,
            on_open=self._onOpen,
        )
        # 录制开始时，先把当前人数写入弹幕 txt 并打日志(若有)
        count = getattr(self.room, 'last_viewer_count', None)
        if count is not None:
            self._write_viewer_count_line(count, time.time())
            logger.info_and_print(f'{self.room_name} 直播间在线人数: {count}')
        # 从当前时刻开始计时，避免心跳刚启动就立刻重复拉取人数
        self._last_viewer_refresh = time.time()

        self.ws.run_forever()

    def stop(self):
        self.stop_signal = True

    def _begin_text_line(self, now):
        """ 写入任意一行(人数行/弹幕行)前的统一准备：切换当天文件 + 本场首次插入场次分隔空行。
            返回格式化后的时间字符串。人数行与弹幕行共用 text_started 标记，
            保证同一天再次开播时只隔一次空行，且人数行不会被挤到上一场。 """
        time_str = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(now))
        date_str = time_str[:10]
        # 跨天或首次写入时，切换到对应日期的文件
        if date_str != self.text_date:
            self.text_date = date_str
            os.makedirs(f'download/{self.room_name}', exist_ok=True)
            self.text_filename = f'download/{self.room_name}/{date_str}.txt'

        # 本场第一次向当天文件写入内容时，若文件已有内容(同一天再次开播)，先空两行隔开
        if not self.text_started:
            self.text_started = True
            if (os.path.exists(self.text_filename)
                    and os.path.getsize(self.text_filename) > 0):
                with open(self.text_filename, 'a', encoding='UTF-8') as file:
                    file.write('\n\n')
        return time_str

    def write_danmu_text(self, user, content, now):
        """ 以『时间 用户名 > 弹幕内容』的纯文本格式，按弹幕时间写入当天的文件(同一天追加写，不每次开播都新建) """
        time_str = self._begin_text_line(now)

        # 保证一条弹幕只占一行
        user = str(user).replace('\r', ' ').replace('\n', ' ')
        content = str(content).replace('\r', ' ').replace('\n', ' ')

        # 纯数字弹幕：偶数前加 2 个空格，奇数不加(仅作用于 txt 文件，XML/log 不变)
        stripped = content.strip()
        if stripped.isdigit() and int(stripped) % 2 == 0:
            content = '  ' + content

        line = f'{time_str}  {align_name(user)}> {content}'
        with open(self.text_filename, 'a', encoding='UTF-8') as file:
            file.write(line + '\n')

    def _onOpen(self, ws):
        _thread.start_new_thread(self._heartbeat, (ws,))

    def _refresh_viewer_count(self):
        """ 录制期间主动拉取开播接口刷新人数(monitor 此时已不再轮询该房间)。
            接口失败时静默跳过，不影响弹幕录制。 """
        try:
            room_json = dy_api.get_live_state_json(self.room_id)
            if not room_json:
                return
            count = RoomInfo(self.room, room_json).get_viewer_count()
            if count is not None:
                self.room.last_viewer_count = count
            else:
                # 人数取不到时打印接口实际返回的统计字段，便于排查字段名变更
                logger.debug(f'{self.room_name} 人数字段未取到，'
                             f'room_view_stats={room_json.get("room_view_stats")}')
        except Exception:
            logger.debug(traceback.format_exc())

    def _maybe_write_viewer_count(self, now):
        """ 人数发生变化时才写入弹幕 txt，避免刷屏；同时打印到控制台 """
        count = getattr(self.room, 'last_viewer_count', None)
        if count is None or count == self._last_written_viewer:
            return
        self._write_viewer_count_line(count, now)
        logger.info_and_print(f'{self.room_name} 直播间在线人数: {count}')

    def _write_viewer_count_line(self, count, now):
        """ 把人数作为单独的状态行，写入当天的弹幕 txt(与弹幕行区分，便于辨认) """
        time_str = self._begin_text_line(now)
        self._last_written_viewer = count
        with open(self.text_filename, 'a', encoding='UTF-8') as file:
            file.write(f'{time_str}  【人数】{count}\n')

    def _onMessage(self, ws: websocket.WebSocketApp, message: bytes):
        wssPackage = PushFrame()
        wssPackage.ParseFromString(message)
        logid = wssPackage.logid
        decompressed = gzip.decompress(wssPackage.payload)
        payloadPackage = Response()
        payloadPackage.ParseFromString(decompressed)

        # 发送ack包
        if payloadPackage.needAck:
            obj = PushFrame()
            obj.payloadType = 'ack'
            obj.logid = logid
            obj.payloadType = payloadPackage.internalExt
            data = obj.SerializeToString()
            ws.send(data, websocket.ABNF.OPCODE_BINARY)
        # 处理消息
        for msg in payloadPackage.messagesList:
            if msg.method == 'WebcastChatMessage':
                chatMessage = ChatMessage()
                chatMessage.ParseFromString(msg.payload)
                data = json_format.MessageToDict(chatMessage, preserving_proto_field_name=True)
                now = time.time()
                second = now - self.start_time_t
                self.danmu_amount += 1
                self.last_danmu_time = now
                user_info = data['user']
                user = user_info['nickName']
                content = data['content']
                # 抖音号(抖音主页可见的ID)，便于拿去抖音搜索该用户
                display_id = str(user_info.get('displayId') or '').strip()
                # 数字 uid(用户内部ID)
                uid = str(user_info.get('id') or '').strip()
                # 构建属性，顺序固定为: displayId, uid, user(昵称放最后)
                # 注意: 抖音号未设置时接口会返回 '0'，需要排除
                uid_attrs = ''
                if display_id and display_id != '0':
                    uid_attrs += f' displayId="{display_id}"'
                if uid:
                    uid_attrs += f' uid="{uid}"'
                # 写入单条数据
                with open(self.filename, 'a', encoding='UTF-8') as file:
                    file.write(f"  <d p=\"{round(second, 2)},1,25,16777215,"
                               f"{int(now * 1000)},0,1602022773,0\"{uid_attrs} user=\"{user}\">{content}</d>\n")
                # 同时以纯文本形式写入当天的弹幕文件(不带 id，内容前加 "> ")
                self.write_danmu_text(user, content, now)
                # print(data['user']['nickName'] + ': ' + data['content'])

    def _heartbeat(self, ws: websocket.WebSocketApp):
        t = 9
        while True:
            if app.stop_all_threads or self.stop_signal:
                ws.close()
                break
            if not ws.keep_running:
                break
            now_ts = time.time()
            # 录制期间按配置间隔主动刷新人数(monitor 此时已不再轮询该房间)
            period = config.get_viewer_count_period()
            if period > 0 and now_ts - self._last_viewer_refresh >= period:
                self._last_viewer_refresh = now_ts
                self._refresh_viewer_count()
            self._maybe_write_viewer_count(now_ts)
            if t % 10 == 0:
                obj = PushFrame()
                obj.payloadType = 'hb'
                data = obj.SerializeToString()
                ws.send(data, websocket.ABNF.OPCODE_BINARY)
                # 没弹幕，重新连接
                if self.retry < 3 and self.danmu_amount == 0 and t > 30:
                    ws.close()
                    logger.warning_and_print(f'{self.room_name}({self.room_id}) 无法获取弹幕，正在重试({self.retry+1})')
                    # time.sleep(5)
                    # if dy_api.is_going_on_live(self.room):
                    #     self.start_time = None  # 防止同名覆盖
                    #     self.start()
                    #     self.retry += 1
                    #     break
                now = time.time()
                # 太长时间没弹幕，检测是否是下播了，可能下播后并没有断开 websocket
                if t > 30 and now - self.last_danmu_time > 60:
                    if not dy_api.is_going_on_live(self.room):
                        ws.close()
            t += 1
            time.sleep(1)

    def _onError(self, ws, error):
        logger.error_and_print(f'[onError] {self.room_name}({self.room_id})弹幕录制抛出一个异常')
        logger.error_and_print(traceback.format_exc())


    def _onClose(self, ws, a, b):
        # 写入文件尾
        with open(self.filename, 'a', encoding='UTF-8') as file:
            file.write('</i>')
        logger.info_and_print(f'{self.room_name}({self.room_id}) 弹幕录制结束')
        if app.stop_all_threads:
            return
        if self.retry < 10 and dy_api.is_going_on_live(self.room):
            self.retry += 1
            logger.info_and_print(f'{self.room_name}({self.room_id})弹幕录制重试({self.retry})')
            self.start_time = None
            time.sleep(1)
            self.start()
