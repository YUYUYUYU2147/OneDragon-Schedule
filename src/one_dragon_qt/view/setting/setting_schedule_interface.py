"""定时计划设置页：基本开关与计划列表（新增 / 启用 / 删除 / 上移下移）。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QListWidget, QListWidgetItem, QWidget
from qfluentwidgets import (
    CaptionLabel,
    FluentIcon,
    MessageBox,
    PushButton,
    SettingCardGroup,
    SubtitleLabel,
)

from one_dragon.base.config.config_item import ConfigItem
from one_dragon.base.config.schedule_config import (
    ScheduleConfig,
    ScheduleState,
)
from one_dragon.base.operation.one_dragon_context import OneDragonContext
from one_dragon.base.operation.schedule.schedule_rule import (
    DEFAULT_TIME,
    format_weekdays,
    new_plan,
    trigger_mode,
    validate_plan,
)
from one_dragon.utils.i18_utils import gt
from one_dragon_qt.widgets.column import Column
from one_dragon_qt.widgets.setting_card.combo_box_setting_card import (
    ComboBoxSettingCard,
)
from one_dragon_qt.widgets.setting_card.help_card import HelpCard
from one_dragon_qt.widgets.setting_card.switch_setting_card import SwitchSettingCard
from one_dragon_qt.widgets.vertical_scroll_interface import VerticalScrollInterface

# 运行冲突策略（ScheduleConfig.on_conflict 的两档）
CONFLICT_OPTIONS = ('skip', 'stop')
CONFLICT_LABELS = {'skip': '跳过本次计划', 'stop': '停止当前任务后启动'}


class SettingScheduleInterface(VerticalScrollInterface):
    """定时计划设置页。"""

    def __init__(self, ctx: OneDragonContext, parent=None):
        self.ctx: OneDragonContext = ctx
        self._plan_widgets: list[QListWidgetItem] = []
        self.config: ScheduleConfig = ctx.schedule_config
        VerticalScrollInterface.__init__(
            self,
            content_widget=None,
            object_name='setting_schedule_interface',
            nav_text_cn='定时计划',
            nav_icon=FluentIcon.CALENDAR,
            parent=parent,
        )

    def get_content_widget(self) -> QWidget:
        content = Column(self)

        content.add_widget(self._init_group())
        content.add_widget(self._init_plan_group())

        content.add_stretch(1)
        self._refresh_plans()
        return content

    def _init_group(self) -> SettingCardGroup:
        group = SettingCardGroup(gt('定时计划'))

        self.auto_start_opt = SwitchSettingCard(
            icon=FluentIcon.PLAY,
            title='随一条龙常驻调度',
            content='启动上下文后自动启动定时调度；默认关闭，也可用启动器 --schedule 进入调度模式',
        )
        self.auto_start_opt.setValue(self.config.auto_start, emit_signal=False)
        self.auto_start_opt.value_changed.connect(self._on_auto_start_changed)
        group.addSettingCard(self.auto_start_opt)

        self.on_conflict_opt = ComboBoxSettingCard(
            icon=FluentIcon.SYNC,
            title='已有任务在运行时',
            content='到点触发但已有任务正在运行时的处理方式',
            options_list=[
                ConfigItem(CONFLICT_LABELS[key], value=key) for key in CONFLICT_OPTIONS
            ],
        )
        self.on_conflict_opt.setValue(self.config.on_conflict, emit_signal=False)
        self.on_conflict_opt.value_changed.connect(self._on_on_conflict_changed)
        group.addSettingCard(self.on_conflict_opt)

        self.chain_continue_opt = SwitchSettingCard(
            icon=FluentIcon.ROBOT,
            title='链式任务失败后继续后续',
            content='链式计划中某项失败（FAILED / NOT_STARTED）时继续执行后续链式项；手动停止不继续',
        )
        self.chain_continue_opt.setValue(self.config.chain_continue, emit_signal=False)
        self.chain_continue_opt.value_changed.connect(self._on_chain_continue_changed)
        group.addSettingCard(self.chain_continue_opt)

        return group

    def _init_plan_group(self) -> Column:
        group = Column(self)
        group.v_layout.setSpacing(8)
        group.add_widget(HelpCard(title='计划说明', content='到点自动运行一条龙或指定应用；链式项排在主计划之后顺序执行。修改后下一分钟检查生效。'))

        header = QWidget(self)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.addWidget(SubtitleLabel(gt('计划列表'), header))
        header_layout.addStretch(1)
        self.add_btn = PushButton(FluentIcon.ADD, gt('添加计划'))
        self.add_btn.clicked.connect(self._on_add_plan)
        self.up_btn = PushButton(FluentIcon.UP, gt('上移'))
        self.up_btn.clicked.connect(lambda: self._move_selected(-1))
        self.down_btn = PushButton(FluentIcon.DOWN, gt('下移'))
        self.down_btn.clicked.connect(lambda: self._move_selected(1))
        self.delete_btn = PushButton(FluentIcon.DELETE, gt('删除'))
        self.delete_btn.clicked.connect(self._on_delete_plan)
        for btn in (self.add_btn, self.up_btn, self.down_btn, self.delete_btn):
            header_layout.addWidget(btn)
        group.add_widget(header)

        self.plan_list = QListWidget(self)
        self.plan_list.setMinimumHeight(180)
        group.add_widget(self.plan_list)
        self.empty_hint = CaptionLabel(gt('还没有定时计划，点击「添加计划」新建。'), self)
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        group.add_widget(self.empty_hint)
        return group

    # -------------------- 事件 -------------------- #

    def _on_auto_start_changed(self, value: bool) -> None:
        self.config.auto_start = bool(value)

    def _on_on_conflict_changed(self, _index: int, value: str) -> None:
        self.config.on_conflict = str(value)

    def _on_chain_continue_changed(self, value: bool) -> None:
        self.config.chain_continue = bool(value)

    def _on_add_plan(self) -> None:
        """新增一条默认计划：每天 DEFAULT_TIME 运行一条龙，结束时动作为无。"""
        plans = self.config.plans
        plan = new_plan('未命名', DEFAULT_TIME)
        error = validate_plan(plan, plans)
        if error:
            box = MessageBox(gt('无法添加计划'), gt(error), self)
            box.exec()
            return
        plans.append(plan)
        self.config.plans = plans
        self._refresh_plans()

    def _on_delete_plan(self) -> None:
        row = self.plan_list.currentRow()
        plans = self.config.plans
        if row < 0 or row >= len(plans):
            return
        plan = plans[row]
        box = MessageBox(
            gt('删除定时计划'),
            gt('确定删除「{name}」吗？').format(name=plan.get('name') or '未命名'),
            self,
        )
        if not box.exec():
            return
        removed = plans.pop(row)
        self.config.plans = plans
        if removed.get('id'):
            state = ScheduleState()
            state.prune_triggered({str(p.get('id')) for p in plans if p.get('id')})
        self._refresh_plans()

    def _move_selected(self, offset: int) -> None:
        row = self.plan_list.currentRow()
        plans = self.config.plans
        target = row + offset
        if row < 0 or target < 0 or target >= len(plans):
            return
        plans[row], plans[target] = plans[target], plans[row]
        self.config.plans = plans
        self._refresh_plans()
        self.plan_list.setCurrentRow(target)

    def _refresh_plans(self) -> None:
        self.plan_list.clear()
        self._plan_widgets.clear()
        for plan in self.config.plans:
            item = QListWidgetItem(_plan_text(plan))
            item.setData(Qt.ItemDataRole.UserRole, plan.get('id'))
            self.plan_list.addItem(item)
            self._plan_widgets.append(item)
        self.empty_hint.setVisible(not self.config.plans)


def _plan_text(plan: dict) -> str:
    """计划列表的展示文案。"""
    name = plan.get('name') or '未命名'
    enabled = '' if plan.get('enabled', True) else '（已停用）'
    if trigger_mode(plan) == 'chain':
        return f'[链] {name}{enabled}'
    clock = plan.get('time') or '--:--'
    action = plan.get('post_action') or 'none'
    action_text = '' if action == 'none' else f' · 结束:{action}'
    return (
        f'{clock} · {name}{enabled} · {format_weekdays(plan)}'
        f' · {plan.get("app_id") or "one_dragon"} · {plan.get("account") or "all"}{action_text}'
    )
