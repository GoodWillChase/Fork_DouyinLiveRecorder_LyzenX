# coding=utf-8
"""
:author: Lyzen
:date: 2023.02.10
:brief: 抖音api
"""
import json
import random
import time

import jsengine
import requests
from requests.adapters import HTTPAdapter

from dylr.core.abogus import ABogus
from dylr.core.retry_policy import RetryPolicy
from dylr.core.room_info import RoomInfo
from dylr.util import cookie_utils, logger, url_utils

# 统一 HTTP 会话与超时：连接 5s / 读取 15s，杜绝网络异常导致的永久挂起。
# 会话复用连接，降低频繁开播检测时的握手开销。
HTTP_TIMEOUT = (5, 15)
_session = requests.Session()
_session.mount('https://', HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=2))
_session.mount('http://', HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=2))


def get_api_url(room_id):
    ms_token = generate_random_str(188)

    url_base = 'https://live.douyin.com/webcast/room/web/enter/'
    url_params = 'aid=6383&app_name=douyin_web&live_id=1&device_platform=web&language=en&enter_from=web_live&cookie_enabled=true' \
                 '&screen_width=2195&screen_height=1235&browser_language=en&browser_platform=Win32&browser_name=Chrome&browser_version=140.0.0.0' \
                 f'&web_rid={room_id}&enter_source=&is_need_double_stream=false&insert_task_id=&live_reason=&msToken={ms_token}'

    abogus = ABogus(user_agent=get_request_headers()['user-agent'])
    signed_query_string, _, _, _ = abogus.generate_abogus(params=url_params, body='')

    api_url = url_base + '?' + signed_query_string
    logger.debug(f'api_url: {api_url}')

    return api_url


def find_stream_url(room):
    json_info = get_live_state_json(room.room_id)
    if json_info is None:
        return None
    stream_url = json_info['stream_url']['flv_pull_url']['FULL_HD1']
    return stream_url


def get_live_state_json(room_id, retry=True):
    """ 获取直播间状态 JSON。

    :param retry: 网络抖动/系统繁忙时是否做有限退避重试。monitor/录制链路调用时开启，
                  避免一次网络抖动就误判为 cookie 失效或下播。解析失败(响应结构异常)
                  仍记为 cookie 失败，因为那通常意味着 token/session 已失效。
    """
    policy = RetryPolicy(base_delay=1, max_delay=8, max_attempts=4) if retry else None
    while True:
        try:
            api_url = get_api_url(room_id)
        except Exception:
            # 签名生成偶发异常(js 引擎等)，同样按网络类失败退避重试
            if policy is not None and policy.wait_and_retry():
                continue
            logger.debug(f'failed to generate signature for {room_id}')
            return None
        try:
            req = _session.get(api_url, headers=get_request_headers(),
                               proxies=get_proxies(), timeout=HTTP_TIMEOUT)
        except requests.exceptions.RequestException as e:
            # 纯网络异常(超时/连接失败/代理错误)不代表 cookie 失效，不记 cookie_failed，
            # 否则网络不好会误触发 cookie 刷新风暴。改为退避重试后返回 None。
            if policy is not None and policy.wait_and_retry():
                logger.debug(f'network error when fetching live state of {room_id}, '
                             f'retrying({policy.attempts}): {type(e).__name__}')
                continue
            logger.debug(f'network error when fetching live state of {room_id}: {type(e).__name__}')
            return None
        res = req.text
        # "系统繁忙"是抖音风控/限流信号，退避重试；仍失败才记 cookie 失败
        if '系统繁忙，请稍后再试' in res:
            if policy is not None and policy.wait_and_retry():
                continue
            cookie_utils.record_cookie_failed()
            return None
        try:
            info_json = json.loads(res)
            info_json = info_json['data']['data'][0]
        except Exception:
            # 响应能拿到但结构异常，通常是 token/session 失效，记 cookie 失败
            logger.debug(f'failed to parse live state json of {room_id}, response: ' + res)
            cookie_utils.record_cookie_failed()
            return None
        # 请求与解析都成功，重置重试状态
        return info_json


def get_danmu_ws_url(room_id, live_room_real_id, retry=0):
    # 2024.6.20 接口更新，需要signature参数
    # 代码来源：https://github.com/biliup/biliup/blob/master/biliup/Danmaku/douyin_util/__init__.py
    user_unique_id = random.randint(7300000000000000000, 7999999999999999999)

    with open(r'dylr/util/webmssdk.js', 'r', encoding='utf-8') as f:
        js_enc = f.read()

    ua = get_request_headers()['user-agent']

    ctx = jsengine.jsengine()
    js_dom = f"""
document = {{}}
window = {{}}
navigator = {{
  'userAgent': '{ua}'
}}
""".strip()
    final_js = js_dom + js_enc
    ctx.eval(final_js)
    function_caller = f"get_sign('{url_utils.get_ms_stub(live_room_real_id, user_unique_id)}')"
    signature = ctx.eval(function_caller)

    webcast5_params = {
        "room_id": live_room_real_id,
        "compress": 'gzip',
        "version_code": 180800,
        "webcast_sdk_version": '1.0.14-beta.0',
        "live_id": "1",
        "did_rule": "3",
        "user_unique_id": user_unique_id,
        "identity": "audience",
        "signature": signature,
    }
    uri = url_utils.build_request_url(
        f"wss://webcast5-ws-web-lf.douyin.com/webcast/im/push/v2/?{'&'.join([f'{k}={v}' for k, v in webcast5_params.items()])}",
        ua)

    return uri
    # return f"wss://webcast3-ws-web-lf.douyin.com/webcast/im/push/v2/?app_name=douyin_web&version_code=180800&webcast_sdk_version=1.3.0&update_version_code=1.3.0&compress=gzip&internal_ext=internal_src:dim|wss_push_room_id:{live_room_real_id}|wss_push_did:7184667748424615439|dim_log_id:2023011316221327ACACF0E44A2C0E8200|fetch_time:${int(time.time())}123|seq:1|wss_info:0-1673598133900-0-0|wrds_kvs:WebcastRoomRankMessage-1673597852921055645_WebcastRoomStatsMessage-1673598128993068211&cursor=u-1_h-1_t-1672732684536_r-1_d-1&host=https://live.douyin.com&aid=6383&live_id=1&did_rule=3&debug=false&endpoint=live_pc&support_wrds=1&im_path=/webcast/im/fetch/&device_platform=web&cookie_enabled=true&screen_width=1228&screen_height=691&browser_language=zh-CN&browser_platform=Mozilla&browser_name=Mozilla&browser_version=5.0%20(Windows%20NT%2010.0;%20Win64;%20x64)%20AppleWebKit/537.36%20(KHTML,%20like%20Gecko)%20Chrome/100.0.4896.75%20Safari/537.36&browser_online=true&tz_name=Asia/Shanghai&identity=audience&room_id={live_room_real_id}&heartbeatDuration=0&signature=00000000"
    # return f"wss://webcast3-ws-web-lf.douyin.com/webcast/im/push/v2/?app_name=douyin_web&version_code=180800&webcast_sdk_version=1.3.0&update_version_code=1.3.0&compress=gzip&internal_ext=internal_src:dim|wss_push_room_id:{live_room_real_id}|wss_push_did:{user_unique_id}|dim_log_id:2023011316221327ACACF0E44A2C0E8200|fetch_time:${int(time.time())}123|seq:1|wss_info:0-1673598133900-0-0|wrds_kvs:WebcastRoomRankMessage-1673597852921055645_WebcastRoomStatsMessage-1673598128993068211&cursor=u-1_h-1_t-1672732684536_r-1_d-1&host=https://live.douyin.com&aid=6383&live_id=1&did_rule=3&debug=false&endpoint=live_pc&support_wrds=1&im_path=/webcast/im/fetch/&device_platform=web&cookie_enabled=true&screen_width=1228&screen_height=691&browser_language=zh-CN&browser_platform=Mozilla&browser_name=Mozilla&browser_version=5.0%20(Windows%20NT%2010.0;%20Win64;%20x64)%20AppleWebKit/537.36%20(KHTML,%20like%20Gecko)%20Chrome/100.0.4896.75%20Safari/537.36&browser_online=true&tz_name=Asia/Shanghai&identity=audience&room_id={live_room_real_id}&heartbeatDuration=0&signature=00000000"


def get_web_rid_from_short_url(url: str):
    resp = _session.head(url, headers=get_request_headers(), proxies=get_proxies(), timeout=HTTP_TIMEOUT, allow_redirects=False)
    full_uri = resp.headers.get('location')
    room_id = full_uri[full_uri.index('reflow/') + 7:full_uri.index('?')]
    api = f'https://webcast.amemv.com/webcast/room/reflow/info/?type_id=0&live_id=1&room_id={room_id}&app_id=1128'
    resp = _session.get(api, headers=get_request_headers(), proxies=get_proxies(), timeout=HTTP_TIMEOUT)
    json_root = json.loads(resp.text)
    return json_root['data']['room']['owner']['web_rid']


def get_api_user_url(sec_user_id):
    # 使用该接口获取只有用户主页链接时的开播状态，目前已失效
    return f'https://webcast.huoshan.com/webcast/room/info_by_user/?sec_user_id={sec_user_id}&aid=1112'


def get_user_info(sec_user_id):
    ms_token = generate_random_str(132)
    headers = {
        'User-Agent': "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/109.0.0.0 Safari/537.36",
        'referer': 'https://www.douyin.com/',
        'accept-encoding': None,
        'Cookie': cookie_utils.cookie_cache + '; msToken=' + ms_token + '; odin_tt=324fb4ea4a89c0c05827e18a1ed9cf9bf8a17f7705fcc793fec935b637867e2a5a9b8168c885554d029919117a18ba69; passport_csrf_token=f61602fc63757ae0e4fd9d6bdcee4810;'
    }
    prefix = 'https://www.douyin.com/aweme/v1/web/aweme/post/?'
    query = f'device_platform=webapp&aid=6383&channel=channel_pc_web&sec_user_id={sec_user_id}&max_cursor=0&locate_query=false&show_live_replay_strategy=1&count=1&publish_video_strategy_type=2&pc_client_type=1&version_code=170400&version_name=17.4.0&cookie_enabled=true&screen_width=2195&screen_height=1235&browser_language=zh-CN&browser_platform=Win32&browser_name=Chrome&browser_version=100.0.4896.75&browser_online=true&engine_name=Blink&engine_version=100.0.4896.75&os_name=Windows&os_version=10&cpu_core_num=12&device_memory=8&platform=PC&downlink=10&effective_type=4g&round_trip_time=0&webid=7201842352902161920&msToken={ms_token}'
    response = json.loads(_session.post(
        "http://47.115.208.101:9090/xb", data={"param": query}, headers=headers,
        timeout=HTTP_TIMEOUT).text)
    params = response["param"]
    resp = _session.get(prefix + params,
                        headers=headers, proxies=get_proxies(), timeout=HTTP_TIMEOUT)
    nickname_index = resp.text.find('nickname')
    if nickname_index == -1:
        return None, None
    nickname = resp.text[nickname_index + 11:]
    nickname = nickname[:nickname.find('"')]

    web_rid_index = resp.text.find('web_rid')
    if web_rid_index != -1:
        web_rid = resp.text[web_rid_index + 12:]
        web_rid = web_rid[:web_rid.find('\\"')]
        return nickname, web_rid
    else:
        return nickname, None


def get_request_headers():
    return {
        # ua需要和请求api的a_bogus所用ua保持一致，暂时先不用随机生成
        'user-agent': '"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
                      ' (KHTML, like Gecko) Chrome/78.0.3904.108 Safari/537.36"',
        # 'user-agent': get_random_ua(),
        'cookie': cookie_utils.cookie_cache
    }


def generate_random_str(randomlength):
    random_str = ''
    base_str = 'ABCDEFGHIGKLMNOPQRSTUVWXYZabcdefghigklmnopqrstuvwxyz0123456789='
    length = len(base_str) - 1
    for _ in range(randomlength):
        random_str += base_str[random.randint(0, length)]
    return random_str


def is_going_on_live(room):
    """ 是否正在直播。

    注意返回三态：True=在播，False=确认下播，None=查询失败(网络异常/接口被拦)。
    调用方(尤其弹幕重连判断)必须区分 False 与 None：
    网络查询失败不能当作下播，否则一次抖动就会永久放弃重连。
    """
    room_json = get_live_state_json(room.room_id)
    if room_json is None:
        return None
    room_info = RoomInfo(room, room_json)
    return room_info.is_going_on_live()


def get_proxies():
    return {"http": None, "https": None}


def get_random_ua():
    os_list = ['(Windows NT 10.0; WOW64)', '(Windows NT 10.0; WOW64)', '(Windows NT 10.0; Win64; x64)',
               '(Windows NT 6.3; WOW64)', '(Windows NT 6.3; Win64; x64)',
               '(Windows NT 6.1; Win64; x64)', '(Windows NT 6.1; WOW64)',
               '(X11; Linux x86_64)',
               '(Macintosh; Intel Mac OS X 10_12_6)']
    # chrome版本(均为真实存在的发布版本)
    chrome_version_list = ['110.0.5481.77', '110.0.5481.30', '109.0.5414.74', '108.0.5359.71', '108.0.5359.22',
                           '107.0.5304.62', '107.0.5304.18', '106.0.5249.61', '106.0.5249.21', '105.0.5195.52',
                           '105.0.5195.19', '104.0.5112.79', '104.0.5112.29', '104.0.5112.20', '103.0.5060.134',
                           '103.0.5060.53', '103.0.5060.24', '102.0.5005.61', '102.0.5005.27', '101.0.4951.41',
                           '101.0.4951.15', '100.0.4896.60', '100.0.4896.20', '99.0.4844.51', '99.0.4844.35',
                           '99.0.4844.17', '98.0.4758.102', '98.0.4758.80', '98.0.4758.48', '97.0.4692.71']
    return f'"Mozilla/5.0 {random.choice(os_list)} AppleWebKit/537.36 (KHTML, like Gecko) ' \
           f'Chrome/{random.choice(chrome_version_list)} Safari/537.36"'
