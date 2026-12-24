"""定时计划的纯规则：时间解析、星期展开、到点匹配、下次触发与链条收集。

本模块不读写配置、不触碰线程，供调度服务、启动器与 GUI 共用。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

DEFAULT_TIME = '04:10'
TRIGGER_TIME = 'time'
TRIGGER_CHAIN = 'chain'


def parse_time(value: object) -> time | None:
    """解析 ``HH:MM`` 或 ``HH:MM:SS``；非法返回 None。"""
    if not isinstance(value, str):
        return None
    parts = value.strip().split(':')
    if len(parts) not in (2, 3):
        return None
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    hour, minute = numbers[0], numbers[1]
    second = numbers[2] if len(numbers) == 3 else 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        return None
    return time(hour, minute, second)


def format_time(value: object) -> str:
    """把计划时间规整成 ``HH:MM``；非法时回退默认值，供展示与比较。"""
    clock = parse_time(value)
    if clock is None:
        return DEFAULT_TIME
    return f'{clock.hour:02d}:{clock.minute:02d}'


def trigger_mode(plan: dict) -> str:
    """计划触发模式：只认 ``chain``，其余都按 ``time`` 处理。"""
    mode = str((plan or {}).get('trigger_mode', TRIGGER_TIME)).strip().lower()
    return TRIGGER_CHAIN if mode == TRIGGER_CHAIN else TRIGGER_TIME


def plan_weekdays(plan: dict) -> tuple[int, ...]:
    """计划执行的 ISO 星期 1..7；缺省或为空表示每天，非法项被丢弃。"""
    raw = plan.get('weekdays')
    if raw is None:
        return (1, 2, 3, 4, 5, 6, 7)
    if isinstance(raw, (str, bytes)):
        return ()
    try:
        items = list(raw)
    except TypeError:
        return ()
    days = {day for day in items if isinstance(day, int) and not isinstance(day, bool) and 1 <= day <= 7}
    return tuple(sorted(days))


def plan_enabled(plan: dict) -> bool:
    """计划是否启用；缺省启用。"""
    value = plan.get('enabled', True)
    if isinstance(value, str):
        return value.strip().lower() not in ('false', '0', 'no', 'off', '')
    return bool(value)


def plan_account(plan: dict) -> int | None:
    """计划指定的账号实例下标；``all``、缺省或非法时返回 None。"""
    value = plan.get('account')
    if value is None or value == '' or str(value).strip().lower() == 'all':
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    try:
        idx = int(str(value).strip())
    except ValueError:
        return None
    return idx if idx >= 0 else None


def plan_app_id(plan: dict) -> str:
    """计划要运行的应用 ID；缺省为一条龙。"""
    app_id = (plan or {}).get('app_id')
    if isinstance(app_id, str) and app_id.strip():
        return app_id.strip()
    return 'one_dragon'


def slot_for(plan: dict, now: datetime) -> int | None:
    """当前分钟是否命中计划：命中返回该分钟的时间戳（秒），否则 None。

    只匹配当前分钟内已经到达的整分点，不回看上一分钟；调用方用返回值去重。
    """
    if not plan_enabled(plan) or trigger_mode(plan) != TRIGGER_TIME:
        return None
    clock = parse_time(plan.get('time'))
    if clock is None:
        return None
    if now.isoweekday() not in plan_weekdays(plan):
        return None
    if (now.hour, now.minute) != (clock.hour, clock.minute):
        return None
    scheduled_at = now.replace(hour=clock.hour, minute=clock.minute, second=clock.second, microsecond=0)
    if scheduled_at > now:
        return None
    return int(scheduled_at.timestamp())


def next_occurrence(plan: dict, now: datetime) -> datetime | None:
    """``now`` 之后最近一次触发时刻；8 天内找不到（如星期为空）返回 None。"""
    clock = parse_time((plan or {}).get('time'))
    weekdays = plan_weekdays(plan or {})
    if clock is None or not weekdays:
        return None
    for offset in range(8):
        day = now.date() + timedelta(days=offset)
        if day.isoweekday() not in weekdays:
            continue
        candidate = datetime.combine(day, clock, tzinfo=now.tzinfo)
        if candidate.timestamp() > now.timestamp():
            return candidate
    return None


def next_trigger(plans: list[dict], now: datetime) -> tuple[int, datetime | None, dict | None]:
    """返回（启用的 time 计划数, 最近触发时间, 最近触发的计划）。"""
    enabled = [
        plan for plan in plans
        if isinstance(plan, dict) and plan_enabled(plan) and trigger_mode(plan) == TRIGGER_TIME
    ]
    selected: dict | None = None
    at: datetime | None = None
    for plan in enabled:
        candidate = next_occurrence(plan, now)
        if candidate is not None and (at is None or candidate < at):
            selected, at = plan, candidate
    return len(enabled), at, selected


def find_plan_index(plan: dict, plans: list[dict]) -> int:
    """在列表里定位计划：先按 id，再按对象身份，最后按 name/time/app_id/account 四字段。"""
    if not isinstance(plan, dict):
        return -1
    plan_id = plan.get('id')
    if plan_id:
        for index, candidate in enumerate(plans):
            if isinstance(candidate, dict) and candidate.get('id') == plan_id:
                return index
    for index, candidate in enumerate(plans):
        if candidate is plan:
            return index
    fields = ('name', 'time', 'app_id', 'account')
    for index, candidate in enumerate(plans):
        if isinstance(candidate, dict) and all(candidate.get(field) == plan.get(field) for field in fields):
            return index
    return -1


def following_plans(plan: dict, plans: list[dict]) -> list[dict]:
    """收集 ``plan`` 之后连续相邻的启用中的链式计划（遇到下一个 time 计划即断）。"""
    start = find_plan_index(plan, plans)
    if start < 0:
        return []
    result: list[dict] = []
    for candidate in plans[start + 1:]:
        if not isinstance(candidate, dict) or trigger_mode(candidate) != TRIGGER_CHAIN:
            break
        if plan_enabled(candidate):
            result.append(candidate)
    return result


def format_weekdays(plan: dict) -> str:
    """星期展示文案：每天 / 周一、周三 / 未选择。"""
    days = plan_weekdays(plan)
    if len(days) == 7:
        return '每天'
    if not days:
        return '未选择'
    labels = ('周一', '周二', '周三', '周四', '周五', '周六', '周日')
    return '、'.join(labels[day - 1] for day in days)


def validate_plan(plan: dict, plans: list[dict], editing: dict | None = None) -> str:
    """校验单条计划，返回空串表示通过。"""
    if not isinstance(plan, dict):
        return '计划内容非法'
    if trigger_mode(plan) == TRIGGER_CHAIN:
        return ''
    clock = parse_time(plan.get('time'))
    if clock is None:
        return '请选择有效的运行时间（HH:MM）'
    if not plan_weekdays(plan):
        return '请至少选择一个执行星期'
    for other in plans:
        if not isinstance(other, dict) or other is editing:
            continue
        if editing is not None and editing.get('id') and other.get('id') == editing.get('id'):
            continue
        if trigger_mode(other) != TRIGGER_TIME or not plan_enabled(other):
            continue
        if parse_time(other.get('time')) != clock:
            continue
        overlap = set(plan_weekdays(plan)) & set(plan_weekdays(other))
        if overlap:
            return (
                f"计划「{other.get('name') or '未命名'}」已占用"
                f"{format_weekdays({'weekdays': sorted(overlap)})} {clock.strftime('%H:%M')}"
            )
    return ''


def new_plan(
    name: str,
    clock: str = DEFAULT_TIME,
    weekdays: list[int] | None = None,
    app_id: str = 'one_dragon',
    account: str = 'all',
    post_action: str = 'none',
    trigger: str = TRIGGER_TIME,
) -> dict:
    """生成一条带 id 的新计划，供 GUI / 命令 / 测试构造用。"""
    from uuid import uuid4

    return {
        'id': uuid4().hex,
        'name': name or '未命名',
        'enabled': True,
        'trigger_mode': TRIGGER_TIME if trigger != TRIGGER_CHAIN else TRIGGER_CHAIN,
        'time': format_time(clock),
        'weekdays': list(range(1, 8)) if weekdays is None else sorted(set(weekdays)),
        'app_id': app_id or 'one_dragon',
        'account': account if account not in (None, '') else 'all',
        'post_action': post_action or 'none',
        'timeout': 0,
    }
