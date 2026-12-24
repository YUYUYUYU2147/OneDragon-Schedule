"""定时计划调度服务：到点启动应用（含链式）与运行冲突处理。

所有真实动作（启动应用、停止当前运行、查询是否在运行、执行结束动作、
切换账号实例）都是构造时注入的回调，默认空实现，便于测试零副作用；
`OneDragonContext` 在本文件之外接好真实实现。

生命周期约定：
- `check_once(now)`：扫描到点的 time 计划，同分钟最多启动一个；已有任务在跑时按
  `on_conflict` 跳过，或停止当前任务并挂起，等空闲后的下一次 `check_once` 再启动。
- 应用结束后上下文调用 `notify_run_finished(result)`：驱动链式下一项与结束动作；
  `run_plan_now` 与后台线程共用同一套状态（`_active_run`）。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from one_dragon.base.config.schedule_config import (
    ON_CONFLICT_STOP,
    ScheduleConfig,
    ScheduleState,
)
from one_dragon.base.operation.schedule.schedule_rule import (
    TRIGGER_TIME,
    following_plans,
    plan_account,
    plan_enabled,
    slot_for,
    trigger_mode,
)
from one_dragon.utils.log_utils import log

# 运行结果里视为「失败、可依 chain_continue 决定是否继续后续链」的两种终态
FAILED_RESULTS = ('FAILED', 'NOT_STARTED')


@dataclass(slots=True)
class PlanRun:
    """一次计划触发的上下文：主计划快照、链式后续与去重槽位。"""

    plan: dict
    chain: list[dict] = field(default_factory=list)
    slot: int | None = None
    manual: bool = False
    failed: bool = False
    stopped: bool = False
    post_action_done: bool = False

    def current(self) -> dict:
        return self.chain[0] if self.chain else self.plan


def _find_index(plan: dict, plans: list[dict]) -> int:
    plan_id = plan.get('id')
    for index, candidate in enumerate(plans):
        if candidate is plan:
            return index
    if plan_id:
        for index, candidate in enumerate(plans):
            if isinstance(candidate, dict) and candidate.get('id') == plan_id:
                return index
    return -1


class ScheduleService:
    """定时计划调度器。"""

    def __init__(
        self,
        *,
        plans_provider: Callable[[], tuple[list[dict], str, bool]] | None = None,
        state: ScheduleState | None = None,
        start_application: Callable[[dict, list[dict]], bool | None] | None = None,
        stop_current: Callable[[], Any] | None = None,
        ctx_is_running: Callable[[], bool] | None = None,
        apply_post_action: Callable[[str, str], Any] | None = None,
        apply_account: Callable[[int], Any] | None = None,
        restore_account: Callable[[], Any] | None = None,
        clock: Callable[[], float] = time.time,
        wait: Callable[[float], None] | None = None,
    ) -> None:
        self._plans_provider = plans_provider
        self._state = state
        self._start_application = start_application
        self._stop_current = stop_current
        self._ctx_is_running = ctx_is_running
        self._apply_post_action = apply_post_action
        self._apply_account = apply_account
        self._restore_account_cb = restore_account
        self._clock = clock
        self._wait = wait

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._pending_stop: PlanRun | None = None
        self._pending_stop_attempts: int = 0
        self._active_run: PlanRun | None = None
        self._account_applied: bool = False

    # -------------------- 生命周期 -------------------- #

    def start(self) -> None:
        """启动后台检查线程；重复调用幂等。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, name='one_dragon_schedule', daemon=True)
            self._thread.start()
        log.info('定时计划调度已启动')

    def stop(self) -> None:
        """停止后台线程；幂等。"""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=5)
        self._thread = None
        log.info('定时计划调度已停止')

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self) -> None:
        wait = self._wait or self._sleep_until_next_minute
        while not self._stop_event.is_set():
            wait(self._seconds_to_next_minute())
            if self._stop_event.is_set():
                break
            try:
                self.check_once()
            except Exception:
                log.error('定时计划检查失败', exc_info=True)

    def _seconds_to_next_minute(self) -> float:
        seconds = self._clock()
        return max(0.0, 60.0 - (seconds % 60.0))

    def _sleep_until_next_minute(self, seconds: float) -> None:
        self._stop_event.wait(seconds)

    # -------------------- 配置与状态读取 -------------------- #

    def _read_config(self) -> tuple[list[dict], str, bool]:
        if self._plans_provider is not None:
            return self._plans_provider()
        config = ScheduleConfig()
        return config.plans, config.on_conflict, config.chain_continue

    def _get_state(self) -> ScheduleState | None:
        if self._state is None and self._plans_provider is None:
            self._state = ScheduleState()
        return self._state

    # -------------------- 单次检查 -------------------- #

    def check_once(self, now: datetime | None = None) -> list[PlanRun]:
        """检查一次到点计划，返回本轮新触发的运行（已启动或挂起待启动不算）。

        先恢复「冲突停止后挂起的待启动」，再扫描本分钟到点的 time 计划；
        同分钟多个命中只启动第一个。
        """
        with self._lock:
            now = now or datetime.fromtimestamp(self._clock())
            plans, on_conflict, _chain_continue = self._read_config()
            state = self._get_state()
            if state is not None:
                valid_ids = {str(plan.get('id')) for plan in plans if isinstance(plan, dict) and plan.get('id') is not None}
                if valid_ids:
                    state.prune_triggered(valid_ids)

            runs: list[PlanRun] = []

            resumed = self._try_resume_pending_stop(plans)
            if resumed is not None:
                runs.append(resumed)

            taken: dict | None = None
            for plan in plans:
                if not isinstance(plan, dict) or not plan_enabled(plan):
                    continue
                slot = slot_for(plan, now)
                if slot is None:
                    continue
                plan_id = str(plan.get('id') or '')
                if plan_id and state is not None and state.last_triggered.get(plan_id) == slot:
                    continue
                if plan_id and state is not None:
                    state.set_last_triggered(plan_id, slot)

                if taken is not None:
                    log.info(
                        "计划「%s」和「%s」时间相同，没有启动",
                        plan.get('name', '未命名'),
                        taken.get('name', '未命名'),
                    )
                    continue
                taken = plan

                log.info('定时计划触发：%s @ %s', plan.get('name', '未命名'), plan.get('time', '00:00'))
                if self._has_active_run():
                    if on_conflict == ON_CONFLICT_STOP:
                        self._schedule_pending_stop(plan, plans, slot)
                    else:
                        log.info('已有任务在运行，按配置跳过计划：%s', plan.get('name', '未命名'))
                    continue
                run = self._launch(plan, plans, slot)
                if run is not None:
                    runs.append(run)
            return runs

    def run_plan_now(self, plan_id: str) -> PlanRun | None:
        """立即运行指定计划（调试 / 手动触发），不写触发去重。"""
        with self._lock:
            plans, on_conflict, _chain_continue = self._read_config()
            for plan in plans:
                if not isinstance(plan, dict) or str(plan.get('id') or '') != str(plan_id):
                    continue
                if self._has_active_run():
                    if on_conflict == ON_CONFLICT_STOP:
                        self._schedule_pending_stop(plan, plans, None)
                    else:
                        log.info('已有任务在运行，跳过立即运行：%s', plan.get('name', '未命名'))
                    return None
                log.info('立即运行计划：%s', plan.get('name', '未命名'))
                return self._launch(plan, plans, None, manual=True)
            log.warning('未找到定时计划：%s', plan_id)
            return None

    # -------------------- 冲突：停止当前后启动 -------------------- #

    def _has_active_run(self) -> bool:
        if self._active_run is not None:
            return True
        if self._ctx_is_running is None:
            return False
        try:
            return bool(self._ctx_is_running())
        except Exception:
            log.error('检查运行状态失败', exc_info=True)
            return False

    def _schedule_pending_stop(self, plan: dict, plans: list[dict], slot: int | None) -> None:
        index = _find_index(plan, plans)
        ordered = plans[index:] if index >= 0 else [plan]
        chain = following_plans(plan, ordered)
        self._pending_stop = PlanRun(plan=dict(plan), chain=[dict(item) for item in chain], slot=slot)
        self._pending_stop_attempts = 0
        log.info('已有任务在运行，按配置停止当前任务并在其结束后启动：%s', plan.get('name', '未命名'))
        if self._stop_current is not None:
            try:
                self._stop_current()
            except Exception:
                log.error('停止当前任务失败', exc_info=True)
        if self._active_run is not None:
            self._active_run.stopped = True

    def _try_resume_pending_stop(self, plans: list[dict]) -> PlanRun | None:
        pending = self._pending_stop
        if pending is None:
            return None
        if self._has_active_run():
            self._pending_stop_attempts += 1
            if self._pending_stop_attempts > 5:
                log.warning('停止当前任务后仍长时间在运行，放弃本次计划：%s', pending.plan.get('name', '未命名'))
                self._pending_stop = None
            return None
        self._pending_stop = None
        return self._launch(pending.plan, plans, pending.slot)

    # -------------------- 启动与结束 -------------------- #

    def _launch(
        self,
        plan: dict,
        plans: list[dict],
        slot: int | None,
        *,
        manual: bool = False,
    ) -> PlanRun | None:
        if self._start_application is None:
            log.warning('未配置启动回调，跳过启动：%s', plan.get('name', '未命名'))
            return None
        index = _find_index(plan, plans)
        ordered = plans[index:] if index >= 0 else [plan]
        chain = following_plans(plan, ordered)
        run = PlanRun(plan=dict(plan), chain=[dict(item) for item in chain], slot=slot, manual=manual)
        self._active_run = run
        if not self._start_current(run, run.plan, run.chain):
            self._force_finish_failed(run)
            return None
        return run

    def _start_current(self, run: PlanRun, current: dict, chain: list[dict]) -> bool:
        """启动 ``current`` 这一项；返回 False 表示未发起或发起即失败。"""
        account = plan_account(current)
        if account is not None and self._apply_account is not None:
            try:
                self._apply_account(account)
                self._account_applied = True
            except Exception:
                log.error('临时切换账号实例失败', exc_info=True)
        try:
            result = self._start_application(current, chain) if self._start_application is not None else None
            if result is False:
                log.warning('计划启动失败：%s', current.get('name', '未命名'))
                return False
        except Exception:
            log.error('启动计划失败：%s', current.get('name', '未命名'), exc_info=True)
            return False
        return True

    def _force_finish_failed(self, run: PlanRun) -> None:
        """启动即失败：清掉活动运行、恢复账号，不执行结束动作。"""
        self._restore_account()
        if self._active_run is run:
            self._active_run = None
        log.warning('计划未能启动：%s', run.current().get('name', '未命名'))

    def _restore_account(self) -> None:
        """运行结束后清除临时账号实例；只在确实由调度临时切换过时执行。"""
        if not self._account_applied or self._restore_account_cb is None:
            return
        if self._active_run is not None and self._active_run.chain:
            return
        try:
            self._restore_account_cb()
        except Exception:
            log.error('恢复账号实例失败', exc_info=True)
        finally:
            self._account_applied = False

    def notify_run_finished(self, result: str | None = None) -> None:
        """本次应用运行结束后由上下文调用，驱动结束动作与链式下一项。"""
        with self._lock:
            run = self._active_run
            if run is None:
                return
            result_text = (result or '').upper()
            if result_text in FAILED_RESULTS:
                run.failed = True
            if run.stopped or result_text == 'STOPPED':
                # 用户手动停止（STOPPED）与被调度器停止（stopped）一样，不继续链式、不执行结束动作
                self._active_run = None
                self._restore_account()
                return
            if not run.chain:
                self._finish_post_action(run)
                self._restore_account()
                self._active_run = None
                return
            chain_continue = True
            if run.failed:
                _plans, _conflict, chain_continue = self._read_config()
                if not chain_continue:
                    log.info('链式任务失败后停止后续任务')
                    self._finish_post_action(run)
                    self._restore_account()
                    self._active_run = None
                    return
            next_plan = run.chain.pop(0)
            log.info('继续链式任务：%s', next_plan.get('name', '未命名'))
            ctx_running = False
            if self._ctx_is_running is not None:
                try:
                    ctx_running = bool(self._ctx_is_running())
                except Exception:
                    log.error('检查运行状态失败', exc_info=True)
            if ctx_running:
                log.warning('链式任务启动时已有任务在运行，放弃后续链')
                self._finish_post_action(run)
                self._restore_account()
                self._active_run = None
                return
            if not self._start_current(run, next_plan, run.chain):
                run.failed = True
                self._finish_post_action(run)
                self._restore_account()
                self._active_run = None
                log.warning('链式任务启动失败：%s', next_plan.get('name', '未命名'))

    def _finish_post_action(self, run: PlanRun) -> None:
        if run.post_action_done:
            return
        run.post_action_done = True
        if trigger_mode(run.plan) != TRIGGER_TIME:
            return
        action = run.plan.get('post_action')
        if not isinstance(action, str):
            return
        action = action.strip().lower()
        if action in ('', 'none'):
            return
        if self._apply_post_action is None:
            return
        log.info('执行结束后动作：%s（计划 %s）', action, run.plan.get('name', '未命名'))
        try:
            self._apply_post_action(action, str(run.plan.get('name') or '未命名'))
        except Exception:
            log.error('执行结束后动作失败', exc_info=True)

    @property
    def active_run(self) -> PlanRun | None:
        """当前调度器跟踪的活动运行（含链式剩余），无则 None。"""
        return self._active_run

    def is_run_settled(self, run: PlanRun) -> bool:
        """这次手动运行（含链式后续）是否已经收尾，供 --schedule-run 退出前等待。"""
        with self._lock:
            return self._active_run is not run
