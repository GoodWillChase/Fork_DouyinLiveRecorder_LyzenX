# coding=utf-8
""" 统一的重连退避策略：指数退避 + 抖动，成功后清零，区分网络抖动与主播下播。

供视频录制与弹幕录制共用，避免各处散落的 retry 计数只增不减、
失败后固定间隔重试导致的「重试 N 次后永久停录」问题。
"""

import random
import time


class RetryPolicy:
    """ 指数退避状态机。

    :param base_delay: 首次重试前的等待秒数
    :param max_delay: 退避上限秒数
    :param max_attempts: 最大连续失败次数；达到后 exhausted() 为真
    :param multiplier: 退避倍数
    :param jitter: 是否加入随机抖动(0~50%)，避免多房间同时重连
    """

    def __init__(self, base_delay=2, max_delay=60, max_attempts=10,
                 multiplier=2, jitter=True):
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.max_attempts = max_attempts
        self.multiplier = multiplier
        self.jitter = jitter
        self.attempts = 0

    def reset(self):
        """ 成功后清零计数，下次失败从最小退避重新开始 """
        self.attempts = 0

    def exhausted(self):
        """ 连续失败次数是否已达到上限 """
        return self.attempts >= self.max_attempts

    def next_delay(self):
        """ 计算本次失败后的等待秒数，并累加失败次数。

        返回 None 表示已达上限，调用方应放弃重连(或改走"下播"路径)。
        """
        if self.exhausted():
            return None
        delay = min(self.base_delay * (self.multiplier ** self.attempts), self.max_delay)
        if self.jitter:
            # 加入 0~50% 的正向抖动，避免多个房间同时重连形成请求尖峰
            delay += delay * random.random() * 0.5
        self.attempts += 1
        return delay

    def wait_and_retry(self, hook=None, abort_check=None):
        """ 执行退避等待；返回是否还可以继续重试。

        :param hook: 可选回调，签名 hook(delay, attempts)；在 sleep 前调用，可用于打印日志
        :param abort_check: 可选回调，无参数、返回 bool。分段 sleep 时周期性检查，
                            例如用户主动停止/全局退出；返回 True 则立即中止等待。
                            避免"停止录制后还要睡满最长 30 秒"以及"睡完又重连"的竞态。
        """
        delay = self.next_delay()
        if delay is None:
            return False
        if hook:
            hook(delay, self.attempts)
        if abort_check is None:
            time.sleep(delay)
            return True
        # 分段睡眠，让停止信号能及时打断退避
        remaining = delay
        while remaining > 0:
            if abort_check():
                return False
            step = min(0.5, remaining)
            time.sleep(step)
            remaining -= step
        return not abort_check()


def is_offline_error(exc):
    """ 粗略区分「主播真的下播 / 流不可用」与「网络抖动」。

    返回 True 表示该异常更像流本身已失效(应停止录制并检测下播)，
    False 表示更像临时网络错误(应退避重试)。
    """
    name = type(exc).__name__
    # 解析/完整性错误通常是拿到了错误的流(404 页面、下播占位流)
    if name in ('ChunkedEncodingError', 'ContentDecodingError', 'IncompleteRead'):
        return True
    status = getattr(exc, 'status_code', None)
    # 403 常常是 token/session 失效或风控拦截，不是主播下播——不能当作下播而放弃重试，
    # 应交给上层记 cookie_failed 走刷新链路。404/410 才是流真正不可用。
    if status in (404, 410):
        return True
    return False
