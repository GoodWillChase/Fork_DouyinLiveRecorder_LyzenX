# coding=utf-8
import threading
import traceback

import requests

from dylr.core import dy_api
from dylr.util import logger
from dylr.plugin import plugin

cookie_cache = None
# 记录cookie访问失败的次数(多线程访问，全部经 _lock 保护)
cookie_failed = 0
max_cookie_failed = 5
_lock = threading.RLock()
_session = requests.Session()


def record_cookie_failed():
    """ 线程安全地累加失败次数；达到阈值触发插件钩子并自动刷新 cookie """
    global cookie_failed
    with _lock:
        cookie_failed += 1
        current = cookie_failed
        # 用 >= 而非 ==：计数一旦越过阈值(并发/多来源累加)仍必须能触发刷新
        need_refresh = (current >= max_cookie_failed)
        if need_refresh:
            # 触发刷新时立即清零。否则刷新失败(如网络不通)后计数停在阈值以上，
            # 之后每次调用都 need_refresh=True，会造成每次失败都刷新 cookie 的请求风暴。
            # 清零后下一轮需要再次累计 max_cookie_failed 次失败才会刷新，
            # 既保证网络恢复后能再次尝试刷新，又不会刷屏。
            cookie_failed = 0
    logger.debug('检测开播时返回系统繁忙')
    if need_refresh:
        logger.fatal_and_print('多次重试无法访问资源，可能是cookie失效')
        # 插件异常不得阻断自动刷新 cookie；否则一次插件报错就永久失去自愈能力
        try:
            plugin.on_cookie_invalid()
        except Exception:
            logger.error_and_print('插件钩子 on_cookie_invalid 执行异常，已忽略')
            logger.debug(traceback.format_exc())
        auto_get_cookie()


def reset_cookie_failed():
    """ 线程安全地将失败计数清零(请求成功时调用) """
    global cookie_failed
    with _lock:
        cookie_failed = 0


def str2cookies(s: str):
    secs = s.split(';')
    res = []
    for cookie in secs:
        # 抖音有时会在 cookie 时加一个没有等号的一项，跳过该项
        if '=' not in cookie:
            continue

        key, value = cookie.split('=', 1)
        cookie_dict = {
            'domain': '.douyin.com',
            'name': key.strip(),
            'value': value.strip(),
            "expires": value.strip(),
            'path': '/',
            'httpOnly': False,
            'HostOnly': False,
            'Secure': False
        }
        res.append(cookie_dict)
    return res


def cookies2str(cookies):
    res = ''
    for cookie in cookies:
        res += cookie['name'] + '=' + cookie['value'] + ';'
    res = res.strip(";")  # 去掉最后的分号(不一定有分号)
    return res


def auto_get_cookie():
    """ 自动刷新 cookie。用锁串行化，避免多线程同时刷新导致重复请求与状态竞争。 """
    global cookie_cache
    with _lock:
        _do_get_cookie()


def _do_get_cookie():
    global cookie_cache
    logger.info_and_print(f'获取cookie中...')

    # browser = Browser()
    # browser.open('https://www.douyin.com')
    # browser.driver.set_page_load_timeout(10)
    # time.sleep(1)
    # browser.driver.refresh()
    # browser.driver.set_page_load_timeout(10)
    # time.sleep(1)
    # cookie_cache = cookies2str(browser.driver.get_cookies())

    url = 'https://live.douyin.com'
    cookie = '__ac_nonce=0638733a400869171be51'
    header = {
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.9",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/100.0.4896.75 Safari/537.36",
        "cookie": cookie
    }
    try:
        resp = _session.get(url, headers=header, proxies=dy_api.get_proxies(), timeout=(5, 15))
    except requests.exceptions.RequestException as e:
        logger.error_and_print(f'cookie获取失败: {type(e).__name__}')
        return

    ttwid = None
    for c in resp.cookies:
        if c.name == 'ttwid':
            ttwid = c.value
            break

    if ttwid is not None:
        cookie += '; ttwid=' + ttwid
        cookie_cache = cookie
        logger.info_and_print(f'cookie获取完成')
        # cookie 刷新成功后清零失败计数
        reset_cookie_failed()
    else:
        logger.fatal_and_print(f'cookie获取失败')

    # browser.quit()


# def get_danmu_cookie():
#     cookie_only_used_for_danmu = config.get_cookie_only_used_for_danmu()
#     if cookie_only_used_for_danmu is not None and len(cookie_only_used_for_danmu) > 0:
#         return cookie_only_used_for_danmu
#     else:
#         return cookie_cache
