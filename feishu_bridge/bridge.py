# coding=utf-8
"""飞书长连接守护进程入口。

独占一条 WebSocket 长连接接收 im.message.receive_v1 事件，把指令翻译成
录制主程序的启停动作，并以机器人身份回复状态。

运行：python -m feishu_bridge.bridge
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import time
from collections import OrderedDict
from logging.handlers import RotatingFileHandler
from pathlib import Path
from queue import Queue

import lark_oapi as lark

from .config import ConfigError, load as load_config
from .recorder import RecorderManager

log = logging.getLogger('feishu_bridge')

HELP_TEXT = (
    '可用指令：\n'
    '开始录制 / start — 启动 main.pyw 并开始监控开播\n'
    '停止录制 / stop — 优雅停止录制程序\n'
    '状态 / status — 查看录制进程状态\n'
    '日志 / log — 查看最近录制日志\n'
    '帮助 / help — 显示本说明'
)

_ALIASES = {
    '开始录制': 'start', '开始': 'start', '启动录制': 'start', 'start': 'start',
    '停止录制': 'stop', '停止': 'stop', '结束录制': 'stop', 'stop': 'stop',
    '状态': 'status', 'status': 'status',
    '日志': 'log', 'log': 'log',
    '帮助': 'help', 'help': 'help', '?': 'help',
}

_MENTION_RE = re.compile(r'@_user_\d+\s*')
MAX_COMMAND_TEXT = 200


def extract_text(message) -> str:
    """从事件消息里取出纯文本，兼容群聊 @ 占位符与畸形 content。"""
    raw = getattr(message, 'content', '') or ''
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            raw = parsed.get('text') or parsed.get('content') or raw
        elif isinstance(parsed, str):
            raw = parsed
    except (ValueError, TypeError):
        pass
    return _MENTION_RE.sub('', str(raw)).strip()


def parse_command(text: str):
    """把消息文本归一化成指令名，非指令返回 None。"""
    if len(text) > MAX_COMMAND_TEXT:
        return None
    normalized = re.sub(r'\s+', '', text).lower()
    return _ALIASES.get(normalized)


class _Deduper:
    """飞书可能重推同一事件，按 message_id 去重并限制内存占用。"""

    def __init__(self, max_size: int = 1000, ttl: float = 600):
        self._seen = OrderedDict()
        self._max_size = max_size
        self._ttl = ttl
        self._lock = threading.Lock()

    def seen(self, key) -> bool:
        if not key:
            return False
        # monotonic 不受系统时钟调整影响，避免去重窗口意外失效。
        now = time.monotonic()
        with self._lock:
            while self._seen and next(iter(self._seen.values())) < now - self._ttl:
                self._seen.popitem(last=False)
            if key in self._seen:
                return True
            self._seen[key] = now
            while len(self._seen) > self._max_size:
                self._seen.popitem(last=False)
            return False


class Bridge:
    def __init__(self, cfg):
        self.cfg = cfg
        self.deduper = _Deduper()
        self.tasks = Queue()
        self.last_chat_path = cfg.run_dir / 'last_chat.json'
        # SDK 的 INFO 日志会把带 access_key/ticket 的长连接 URL 原样写进
        # 日志文件，属于凭证外泄；只在告警及以上级别记录。
        self.client = (
            lark.Client.builder()
            .app_id(cfg.app_id)
            .app_secret(cfg.app_secret)
            .log_level(lark.LogLevel.WARNING)
            .build()
        )
        self.recorder = RecorderManager(
            cfg, on_unexpected_exit=self._notify, logger=log,
        )
        threading.Thread(target=self._worker, daemon=True, name='command-worker').start()

    def _remember_chat(self, chat_id):
        if not chat_id:
            return
        tmp = self.last_chat_path.with_suffix('.json.tmp')
        try:
            tmp.write_text(json.dumps({'chat_id': chat_id}), encoding='utf-8')
            os.replace(tmp, self.last_chat_path)
        except OSError:
            log.warning('记录会话 ID 失败')

    def _last_chat(self):
        try:
            data = json.loads(self.last_chat_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        return data.get('chat_id') if isinstance(data, dict) else None

    def _fallback_user(self):
        """优先取 union_id：它跨应用有效，旧应用带来的 open_id 会报 cross app。"""
        user_ids = sorted(self.cfg.allowed_user_ids)
        preferred = [x for x in user_ids if x.startswith('on_')] or user_ids
        return preferred[0] if preferred else None

    def _notify(self, message: str):
        """意外退出告警：优先发到最近一次对话，否则直接发给白名单用户。"""
        chat_id = self._last_chat()
        if chat_id and self.send(chat_id, message):
            return
        # 守护重启后可能还没有任何对话记录；用白名单用户兜底，
        # 保证告警不会只落在本地日志里。
        user_id = self._fallback_user()
        if user_id and self.send_to_user(user_id, message):
            return
        log.warning('告警未能送达飞书：%s', message)

    def on_message(self, data):
        """飞书要求事件 3 秒内处理完成，这里只做校验、解析与入队。"""
        try:
            event = getattr(data, 'event', None)
            message = getattr(event, 'message', None) if event else None
            sender = getattr(event, 'sender', None) if event else None
            if message is None or sender is None:
                return None
            # 只拒绝明确的机器人/应用消息；字段缺失时不做过度拦截。
            if getattr(sender, 'sender_type', None) not in (None, 'user'):
                return None

            sender_id = getattr(sender, 'sender_id', None)
            open_id = getattr(sender_id, 'open_id', None) if sender_id else None
            union_id = getattr(sender_id, 'union_id', None) if sender_id else None
            # open_id 按应用隔离，不同应用里同一个人的 open_id 不同；
            # union_id 在同一租户内跨应用一致，白名单以它为准。
            candidate_ids = {x for x in (open_id, union_id) if x}
            if not candidate_ids.intersection(self.cfg.allowed_user_ids):
                # 群里每条无关消息都打 INFO 会淹没日志，降为 DEBUG。
                log.debug('忽略非白名单用户消息：open_id=%s', open_id)
                return None

            chat_id = getattr(message, 'chat_id', None)
            if self.cfg.allowed_chat_ids and chat_id not in self.cfg.allowed_chat_ids:
                return None
            if getattr(message, 'message_type', '') != 'text':
                return None

            message_id = getattr(message, 'message_id', None)
            if self.deduper.seen(message_id):
                return None

            command = parse_command(extract_text(message))
            if command is None:
                return None

            self.tasks.put((command, message_id, chat_id))
            log.info('收到指令 %s（来自 %s）', command, union_id or open_id)
        except Exception:
            log.exception('处理消息事件时异常')
        return None

    def _worker(self):
        while True:
            command, message_id, chat_id = self.tasks.get()
            try:
                # 先记下会话，保证执行期间若发生意外也能找到告警目标。
                self._remember_chat(chat_id)
                result = self._execute(command)
                self._deliver(message_id, chat_id, result)
            except Exception:
                log.exception('执行指令 %s 失败', command)
                try:
                    self._deliver(message_id, chat_id, '指令执行失败，请查看守护进程日志')
                except Exception:
                    log.exception('失败回执也发送失败')
            finally:
                self.tasks.task_done()

    def _deliver(self, message_id, chat_id, text):
        """回复原消息 → 发到原会话 → 直接发给白名单用户，逐级降级。"""
        if self.reply(message_id, text):
            return
        if self.send(chat_id, text):
            return
        user_id = self._fallback_user()
        if user_id and self.send_to_user(user_id, text):
            return
        log.warning('回执未能送达飞书')

    def _execute(self, command: str) -> str:
        if command == 'start':
            return self.recorder.start()[1]
        if command == 'stop':
            return self.recorder.stop()[1]
        if command == 'status':
            return self.recorder.status()
        if command == 'log':
            return self.recorder.tail_log()
        return HELP_TEXT

    @staticmethod
    def _text_content(text: str) -> str:
        return json.dumps({'text': text}, ensure_ascii=False)

    def reply(self, message_id, text) -> bool:
        if not message_id:
            return False
        body = (
            lark.im.v1.ReplyMessageRequestBody.builder()
            .msg_type('text')
            .content(self._text_content(text))
            .build()
        )
        request = (
            lark.im.v1.ReplyMessageRequest.builder()
            .message_id(message_id)
            .request_body(body)
            .build()
        )
        try:
            response = self.client.im.v1.message.reply(request)
        except Exception:
            log.exception('回复指令时调用飞书接口异常')
            return False
        return self._report(response, '回复指令')

    def send(self, chat_id, text) -> bool:
        if not chat_id:
            return False
        return self._create_message(chat_id, 'chat_id', text)

    def send_to_user(self, user_id, text) -> bool:
        """按 ID 前缀选择接收类型：union_id 跨应用有效，open_id 只对当前应用有效。"""
        if not user_id:
            return False
        id_type = 'union_id' if user_id.startswith('on_') else 'open_id'
        return self._create_message(user_id, id_type, text)

    def _create_message(self, receive_id, receive_id_type, text) -> bool:
        body = (
            lark.im.v1.CreateMessageRequestBody.builder()
            .receive_id(receive_id)
            .msg_type('text')
            .content(self._text_content(text))
            .build()
        )
        request = (
            lark.im.v1.CreateMessageRequest.builder()
            .receive_id_type(receive_id_type)
            .request_body(body)
            .build()
        )
        try:
            response = self.client.im.v1.message.create(request)
        except Exception:
            log.exception('发送飞书消息时接口调用异常')
            return False
        return self._report(response, '发送消息')

    @staticmethod
    def _report(response, action) -> bool:
        if response is None:
            log.warning('%s：无响应', action)
            return False
        if not response.success():
            log.warning('%s失败：code=%s msg=%s', action, response.code, response.msg)
            return False
        return True

    def run(self):
        handler = (
            lark.EventDispatcherHandler.builder('', '')
            .register_p2_im_message_receive_v1(self.on_message)
            .build()
        )
        ws_client = lark.ws.Client(
            self.cfg.app_id,
            self.cfg.app_secret,
            event_handler=handler,
            # 与 HTTP client 同理：INFO 会输出含 access_key 的连接 URL。
            log_level=lark.LogLevel.WARNING,
            auto_reconnect=True,
        )
        log.info(
            '飞书长连接启动，app_id=%s，项目目录=%s',
            self.cfg.app_id, self.cfg.project_dir,
        )
        ws_client.start()


def _setup_logging(run_dir: Path):
    log.setLevel(logging.INFO)
    # 同一进程里重复调用（测试/重启）不应叠加 handler 导致日志重复。
    if log.handlers:
        return
    formatter = logging.Formatter('%(asctime)s [%(levelname)s] %(message)s')
    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(formatter)
    log.addHandler(stream)
    file_handler = RotatingFileHandler(
        run_dir / 'bridge.log', maxBytes=1024 * 1024,
        backupCount=3, encoding='utf-8',
    )
    file_handler.setFormatter(formatter)
    log.addHandler(file_handler)


def main():
    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f'配置错误：{exc}', file=sys.stderr)
        sys.exit(2)
    _setup_logging(cfg.run_dir)
    bridge = Bridge(cfg)
    try:
        bridge.run()
    except KeyboardInterrupt:
        log.info('守护进程退出（录制进程保持运行）')
    except Exception:
        log.exception('长连接异常退出')
        sys.exit(1)
    finally:
        bridge.recorder.close()


if __name__ == '__main__':
    main()
