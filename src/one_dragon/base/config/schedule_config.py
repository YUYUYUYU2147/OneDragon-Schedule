from one_dragon.base.config.yaml_config import YamlConfig

ON_CONFLICT_SKIP = 'skip'
ON_CONFLICT_STOP = 'stop'


class ScheduleConfig(YamlConfig):
    """定时计划配置：计划列表、运行冲突策略与自动启动开关。"""

    def __init__(self, instance_idx: int | None = None) -> None:
        YamlConfig.__init__(self, module_name='schedule', instance_idx=instance_idx)

    @property
    def plans(self) -> list[dict]:
        raw = self.get('plans', [])
        if not isinstance(raw, list):
            return []
        return [plan for plan in raw if isinstance(plan, dict)]

    @plans.setter
    def plans(self, new_value: list[dict]) -> None:
        self.update('plans', list(new_value))

    @property
    def on_conflict(self) -> str:
        value = str(self.get('on_conflict', ON_CONFLICT_SKIP) or ON_CONFLICT_SKIP).strip().lower()
        return ON_CONFLICT_STOP if value == ON_CONFLICT_STOP else ON_CONFLICT_SKIP

    @on_conflict.setter
    def on_conflict(self, new_value: str) -> None:
        self.update('on_conflict', ON_CONFLICT_STOP if new_value == ON_CONFLICT_STOP else ON_CONFLICT_SKIP)

    @property
    def chain_continue(self) -> bool:
        value = self.get('chain_continue', True)
        if isinstance(value, str):
            return value.strip().lower() not in ('false', '0', 'no', 'off', '')
        return bool(value)

    @chain_continue.setter
    def chain_continue(self, new_value: bool) -> None:
        self.update('chain_continue', bool(new_value))

    @property
    def auto_start(self) -> bool:
        """GUI 退出前是否拉起定时调度常驻进程。默认关闭，仅显式开启才起。"""
        value = self.get('auto_start', False)
        if isinstance(value, str):
            return value.strip().lower() not in ('false', '0', 'no', 'off', '')
        return bool(value)

    @auto_start.setter
    def auto_start(self, new_value: bool) -> None:
        self.update('auto_start', bool(new_value))

class ScheduleState(YamlConfig):
    """定时计划的运行状态：触发去重与最近结果。"""

    def __init__(self) -> None:
        YamlConfig.__init__(self, module_name='schedule_state')

    @property
    def last_triggered(self) -> dict[str, int]:
        raw = self.get('last_triggered', {})
        if not isinstance(raw, dict):
            return {}
        result: dict[str, int] = {}
        for key, value in raw.items():
            if isinstance(key, str) and isinstance(value, (int, float)) and not isinstance(value, bool):
                result[key] = int(value)
        return result

    def set_last_triggered(self, plan_id: str, slot: int) -> None:
        value = self.last_triggered
        value[plan_id] = int(slot)
        self.update('last_triggered', value)

    def prune_triggered(self, valid_ids: set[str]) -> None:
        """清理已删除计划留下的去重记录。"""
        value = self.last_triggered
        kept = {key: ts for key, ts in value.items() if key in valid_ids}
        if kept != value:
            self.update('last_triggered', kept)
