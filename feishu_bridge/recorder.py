# coding=utf-8
"""录制主程序 main.pyw 的进程管理。

录制进程用 start_new_session=True 脱离守护进程，因此守护进程重启或退出不会中断录制。
状态记录在 logs/feishu_bridge/state.json，守护进程重启后可以恢复对已有录制进程的监控。
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from collections import deque
from datetime import datetime

from .config import Config


def _is_recorder_process(pid) -> bool:
    """守护进程重启后校验 pid 确实属于录制进程，避免 pid 复用造成误判。"""
    try:
        result = subprocess.run(
            ['ps', '-p', str(pid), '-o', 'command='],
            capture_output=True, text=True, timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    # ps 不可用或查不到时保持宽容，避免因环境限制误杀对已有录制的监控。
    if result.returncode != 0 or not result.stdout.strip():
        return True
    return 'main.pyw' in result.stdout and '--cli' in result.stdout


def _format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f'{hours}小时{minutes}分'
    if minutes:
        return f'{minutes}分{secs}秒'
    return f'{secs}秒'


class RecorderManager:
    """负责启动、优雅停止、状态查询与意外退出告警。"""

    def __init__(self, cfg: Config, on_unexpected_exit=None, logger=None):
        self.cfg = cfg
        self.run_dir = cfg.run_dir
        self.state_path = self.run_dir / 'state.json'
        self.log_path = self.run_dir / 'recorder.log'
        self._on_unexpected_exit = on_unexpected_exit
        self._log = logger
        self._lock = threading.RLock()
        self._stopping = False
        self._stop_event = threading.Event()
        # 本进程直接启动的录制子进程；Popen.poll() 会回收已退出的子进程，
        # 否则子进程变僵尸后 os.kill(pid, 0) 仍会返回成功，导致误判“仍在运行”。
        self._process = None

        state = self._read_state()
        if state and self._alive(state.get('pid')) and _is_recorder_process(state.get('pid')):
            self._info(f'恢复对已有录制进程 PID {state.get("pid")} 的监控')
        elif state:
            self._clear_state()

        threading.Thread(target=self._watch_loop, daemon=True, name='recorder-watch').start()

    def _alive(self, pid) -> bool:
        """判断录制进程是否仍在运行，并顺手回收本进程启动的已退出子进程。"""
        if not isinstance(pid, int) or pid <= 0:
            return False
        process = self._process
        if process is not None and process.pid == pid:
            return process.poll() is None
        # 守护进程重启后录制进程已被系统收养，无法 wait，只能探测 PID。
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def _info(self, message: str):
        if self._log:
            self._log.info(message)

    def _warning(self, message: str):
        if self._log:
            self._log.warning(message)

    def _read_state(self):
        try:
            data = json.loads(self.state_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _write_state(self, state: dict):
        tmp = self.run_dir / 'state.json.tmp'
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, self.state_path)

    def _clear_state(self):
        try:
            self.state_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            self._warning(f'清除状态文件失败：{self.state_path}')
        self._process = None

    def _rotate_log(self):
        """录制日志是子进程 stdout 的重定向目标，超过阈值就滚动一次。"""
        try:
            if self.log_path.stat().st_size > 2 * 1024 * 1024:
                backup = self.log_path.with_suffix('.log.1')
                backup.unlink(missing_ok=True)
                self.log_path.replace(backup)
        except OSError:
            pass

    @staticmethod
    def _reap(process):
        """回收子进程，避免退出后变僵尸干扰后续判断。"""
        if process is None:
            return
        try:
            process.wait(timeout=3)
        except (subprocess.TimeoutExpired, OSError, ValueError):
            pass

    def _force_kill(self, pid, process):
        """优雅退出超时：录制进程独立成组，整组清理并回收主进程。"""
        try:
            if process is not None and process.pid == pid:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        except OSError:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        self._reap(process)

    def _watch_loop(self):
        """每 2 秒检查录制进程是否仍在；意外退出时主动告警。"""
        while not self._stop_event.wait(2.0):
            message = None
            with self._lock:
                state = self._read_state()
                if state:
                    pid = state.get('pid')
                    if not self._alive(pid):
                        self._clear_state()
                        if not self._stopping:
                            message = (
                                f'注意：录制进程（PID {pid}）已意外退出，'
                                f'最后日志见 {self.log_path}'
                            )
            # 飞书告警是网络调用，放到锁外，避免阻塞 start/stop。
            if message:
                self._warning(message)
                if self._on_unexpected_exit:
                    try:
                        self._on_unexpected_exit(message)
                    except Exception:
                        self._warning('意外退出告警发送失败')

    def start(self):
        """启动录制，返回 (是否新启动, 回执文本)。"""
        with self._lock:
            state = self._read_state()
            if state and self._alive(state.get('pid')):
                started = state.get('started_at', time.time())
                return False, (
                    f'录制已在运行（PID {state.get("pid")}，'
                    f'已运行 {_format_duration(time.time() - started)}），无需重复启动'
                )
            self._clear_state()

            self._rotate_log()
            try:
                log_file = open(self.log_path, 'a', encoding='utf-8')
            except OSError as exc:
                return False, f'无法打开录制日志：{exc}'
            try:
                process = subprocess.Popen(
                    [self.cfg.python, 'main.pyw', '--cli'],
                    cwd=str(self.cfg.project_dir),
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            except OSError as exc:
                return False, f'启动录制失败：{exc}'
            finally:
                log_file.close()

            self._process = process
            # 最多等 1 秒确认没有立即崩溃；早退则立刻返回，不必干等。
            deadline = time.monotonic() + 1.0
            while process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            if process.poll() is not None:
                self._process = None
                return False, (
                    f'录制进程启动后立即退出（退出码 {process.returncode}），'
                    f'请检查 {self.log_path}'
                )

            started_at = time.time()
            try:
                self._write_state({'pid': process.pid, 'started_at': started_at})
            except OSError:
                # 没有 state 会让守护重启后失去监控，宁可回滚这次启动。
                self._process = None
                self._force_kill(process.pid, process)
                return False, '启动录制失败：无法写入状态文件（请检查 logs/ 权限）'

            self._info(f'录制已启动，PID {process.pid}')
            return True, (
                f'已启动录制（PID {process.pid}）。'
                f'程序会按 rooms.json 轮询开播，主播开播后才开始写入文件。'
            )

    def stop(self):
        """SIGTERM 优雅停止，超时才兜底 SIGKILL，返回 (是否执行了停止, 回执文本)。"""
        with self._lock:
            state = self._read_state()
            pid = state.get('pid') if state else None
            if not self._alive(pid):
                self._clear_state()
                return False, '当前没有运行中的录制'

            process = self._process
            # state 可能是上次守护进程留下的；PID 被复用时绝不能误杀无关进程。
            if process is None and not _is_recorder_process(pid):
                self._clear_state()
                self._warning(f'PID {pid} 已不属于录制进程，清除过期状态且未发送信号')
                return False, '状态文件已过期（PID 不属于录制进程），未执行停止'

            started = state.get('started_at', time.time()) if state else time.time()
            self._stopping = True
            try:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    self._reap(process)
                    self._clear_state()
                    return True, f'录制进程（PID {pid}）已不在运行'

                deadline = time.monotonic() + self.cfg.stop_timeout
                while time.monotonic() < deadline:
                    if not self._alive(pid):
                        break
                    time.sleep(0.3)
                else:
                    self._force_kill(pid, process)
                    self._clear_state()
                    self._warning(f'录制进程 PID {pid} 优雅退出超时，已强制结束')
                    return True, (
                        f'已强制结束录制（PID {pid}）。'
                        f'优雅退出等待 {self.cfg.stop_timeout:g} 秒超时，正在录制的片段可能未完整收尾。'
                    )

                self._reap(process)
                self._clear_state()
                self._info(f'录制已停止，PID {pid}')
                return True, (
                    f'已停止录制（PID {pid}，本次运行 {_format_duration(time.time() - started)}）'
                )
            finally:
                self._stopping = False

    def status(self) -> str:
        with self._lock:
            state = self._read_state()
            pid = state.get('pid') if state else None
            if not self._alive(pid):
                if state:
                    self._clear_state()
                return '录制未运行'
            started = state.get('started_at', time.time())
            when = datetime.fromtimestamp(started).strftime('%Y-%m-%d %H:%M:%S')
            return (
                f'录制运行中：PID {pid}，已运行 {_format_duration(time.time() - started)}，'
                f'启动于 {when}'
            )

    def tail_log(self, lines: int = 12) -> str:
        """流式读取末尾若干行，避免把长期运行的大日志整个读进内存。"""
        try:
            with self.log_path.open('r', encoding='utf-8', errors='replace') as handle:
                tail = deque(
                    (line.rstrip('\r\n')[:200] for line in handle),
                    maxlen=max(1, lines),
                )
        except OSError:
            return '暂无录制日志'
        return '最近录制日志：\n' + '\n'.join(tail) if tail else '录制日志为空'

    def close(self):
        self._stop_event.set()
