import contextlib
import sys
import threading
import time

from one_dragon.base.operation.application import application_const
from one_dragon.base.operation.one_dragon_context import OneDragonContext
from one_dragon.base.operation.one_dragon_finalizer import (
    AfterDoneRequest,
    execute_after_done,
)
from one_dragon.launcher.launcher_base import LauncherBase
from one_dragon.utils.log_utils import log


class ApplicationLauncher(LauncherBase):
    """一条龙应用启动器基类"""

    def __init__(self):
        LauncherBase.__init__(self, "一条龙 应用启动器")
        self.ctx: OneDragonContext | None = None

    @staticmethod
    def parse_comma_separated_values(value: str, convert_func=None) -> list:
        """解析逗号分隔的值"""
        if not value:
            return []
        items = [item.strip() for item in value.split(',') if item.strip()]

        if convert_func is None:
            return items

        try:
            return [convert_func(item) for item in items]
        except ValueError:
            log.error(f"无效的参数值: {value}")
            return []

    def create_context(self) -> OneDragonContext:
        """创建上下文，子类实现"""
        pass

    def set_temp_instance_config(self, instance_indices: list[int]) -> bool:
        """设置临时实例配置"""
        if not instance_indices:
            return False

        self.ctx.one_dragon_config.set_temp_instance_indices(instance_indices)

        # 验证有效实例
        valid_instances = [idx for idx in instance_indices
                           if any(instance.idx == idx for instance in self.ctx.one_dragon_config.instance_list)]

        if valid_instances:
            log.info(f"指定运行实例: {valid_instances}")
            return True
        else:
            self.ctx.one_dragon_config.clear_temp_instance_indices()
            return False

    def init_context(self) -> None:
        """初始化上下文"""
        self.ctx = self.create_context()
        self.ctx.init_async()

    def process_arguments(self, args) -> None:
        """处理命令行参数"""
        if args.instance:
            instance_indices = self.parse_comma_separated_values(args.instance, int)
            if not self.set_temp_instance_config(instance_indices):
                log.error("未找到有效的实例")
                self.ctx.after_app_shutdown()
                sys.exit(1)

    def run_application(self, args) -> None:
        """运行应用"""
        try:
            # 执行一条龙应用
            run_result = self.ctx.run_context.run_application(
                app_id=application_const.ONE_DRAGON_APP_ID,
                instance_idx=self.ctx.current_instance_idx,
                group_id=application_const.DEFAULT_GROUP_ID,
            )
            execute_after_done(
                self.ctx,
                run_result,
                AfterDoneRequest(
                    close_game=args.close_game,
                    shutdown_seconds=args.shutdown,
                    hibernate=args.hibernate,
                    sleep=args.sleep,
                ),
            )
        finally:
            self.ctx.after_app_shutdown()

    def _warn_schedule_ignored(self, args) -> None:
        """调度模式下 -c / -s / --hibernate / --sleep / -i 由计划字段接管，忽略并提示。"""
        ignored = []
        if getattr(args, 'close_game', False):
            ignored.append('-c/--close-game')
        if getattr(args, 'shutdown', None) is not None:
            ignored.append('-s/--shutdown')
        if getattr(args, 'hibernate', False):
            ignored.append('--hibernate')
        if getattr(args, 'sleep', False):
            ignored.append('--sleep')
        if getattr(args, 'instance', None):
            ignored.append('-i/--instance')
        if ignored:
            log.info('调度模式下忽略一次性参数 %s（结束动作与账号由每条定时计划的 post_action / account 决定）', ', '.join(ignored))

    def run_schedule(self, args) -> None:
        """定时调度模式：常驻后台，按 config/schedule.yml 的计划到点触发。"""
        try:
            self._warn_schedule_ignored(args)
            if args.schedule_run:
                self._run_schedule_once(args.schedule_run, args)
                return
            self.ctx.schedule_service.start()
            log.info('定时调度模式已启动，等待到点触发（Ctrl+C 退出）')
            stop_event = threading.Event()
            with contextlib.suppress(KeyboardInterrupt):
                while not stop_event.wait(60.0):
                    pass
        finally:
            self.ctx.after_app_shutdown()

    def _run_schedule_once(self, plan_id: str, args) -> None:
        service = self.ctx.schedule_service
        run = service.run_plan_now(plan_id)
        if run is None:
            return
        while not service.is_run_settled(run):
            time.sleep(1.0)
        # --schedule-run 是一次性执行：显式 -c / -s / --hibernate / --sleep 与普通一条龙收尾一致。
        # 计划的 post_action 已由调度服务在运行结束时执行过，这里再执行会重复，所以只在
        # 没有计划 post_action 的情况下补做显式收尾动作。
        plan_post_action = (run.plan or {}).get('post_action') or 'none'
        explicit = bool(getattr(args, 'close_game', False)
                        or getattr(args, 'shutdown', None) is not None
                        or getattr(args, 'hibernate', False)
                        or getattr(args, 'sleep', False))
        if explicit and str(plan_post_action).strip().lower() in ('', 'none'):
            self._run_after_done(args)

    def _run_after_done(self, args) -> None:
        execute_after_done(
            self.ctx,
            self.ctx.run_context.last_run_result,
            AfterDoneRequest(
                close_game=getattr(args, 'close_game', False),
                shutdown_seconds=getattr(args, 'shutdown', None),
                hibernate=getattr(args, 'hibernate', False),
                sleep=getattr(args, 'sleep', False),
            ),
        )

    def main(self, args) -> None:
        """执行主要逻辑"""
        self.init_context()
        self.process_arguments(args)
        if getattr(args, 'schedule', False) or getattr(args, 'schedule_run', None):
            self.run_schedule(args)
        else:
            self.run_application(args)
