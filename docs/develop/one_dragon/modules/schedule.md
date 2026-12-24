# 定时计划

> 在后台定时到点启动一条龙（或指定应用），支持按星期执行、链式紧跟上一项、运行冲突处理与结束后动作（关机 / 休眠 / 睡眠 / 关闭游戏）。
> 机制参考 March7thAssistant 的定时计划（`utils/schedule.py`、`app/common/schedule.py`、`app/run/run_controller.py`），按本项目「框架层定时能力 + 启动器入口」落位。

## 1. 数据模型

定时计划保存在工作目录 `config/schedule.yml`（`ScheduleConfig(YamlConfig)`，`module_name='schedule'`），根字段：

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `plans` | list[dict] | `[]` | 定时计划列表，见下表 |
| `on_conflict` | `skip` \| `stop` | `skip` | 到点时有任务正在运行：`skip` 跳过本次计划；`stop` 停止当前任务，待停止后启动计划 |
| `chain_continue` | bool | `True` | 链式计划中某项失败（`FAILED` / `NOT_STARTED`）后，是否继续执行后续链式项；用户手动停止（`STOPPED`）一律不继续 |

单条计划字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | str | 唯一标识（uuid4 hex），`last_triggered` 以它为键去重 |
| `name` | str | 显示名称，缺省用「未命名」 |
| `enabled` | bool | 默认 `True` |
| `time` | `HH:MM` | 触发时刻，24 小时制，精确到分钟 |
| `weekdays` | list[int] | ISO 星期 1..7；缺省 = 每天，显式 `[]` = 未选择（校验不通过） |
| `trigger_mode` | `time` \| `chain` | `time` 按 `time`/`weekdays` 触发；`chain` 不触发，只跟在上一个 `time` 计划之后顺序执行 |
| `app_id` | str | 要运行的应用，默认 `one_dragon`（一条龙）；标准应用的 `app_id` 也可以填 |
| `account` | `all` \| 实例下标 str | 默认 `all` = 按一条龙自身配置执行；填 `1` 这样的整数串则临时把一条龙实例范围限定为该账号，运行结束后清除临时范围 |
| `post_action` | `none` \| `close_game` \| `shutdown` \| `sleep` \| `hibernate` | 结束后动作，默认 `none`；只有本计划是 `time` 触发时生效，且只在本次运行 `COMPLETED` / `FAILED` 时执行（`STOPPED` / `NOT_STARTED` 不执行） |

`chain` 项的 `time` / `weekdays` 被忽略；它在 `plans` 中的位置决定它跟在哪个 `time` 计划后面：从该 `time` 项往后连续相邻的 `chain` 项都属于同一链，遇到下一个 `time` 项链结束（与 M7 `following_tasks` 一致）。

运行时状态单独存 `config/schedule_state.yml`（`ScheduleState(YamlConfig)`）：`last_triggered: {plan_id: 触发分钟时间戳}`（触发去重，防同一分钟重复启动；已删除计划的记录在下次检查时清理）。`--schedule-run` 的手动执行不写去重。

`account` 的运行语义：选定非 `all` 账号时，启动前调用 `one_dragon_config.set_temp_instance_indices([idx])`，使一条龙在临时实例范围内运行；整条链结束后调 `clear_temp_instance_indices()`（不切换激活账号，临时实例列表本身只影响「一条龙要跑哪些实例」）。`account=all` 时不做任何实例改动，一条龙按它原本的 `InstanceRun` 配置执行。

## 2. 触发规则（纯函数：`schedule_rule.py`）

- `parse_time(value) -> time \| None`：只接受 `HH:MM` 或 `HH:MM:SS`。
- `plan_weekdays(plan) -> tuple[int, ...]`：缺省回退为 `1..7`；显式空列表 / 非列表产物返回空元组（`validate_plan` 判为「未选择星期」）；过滤掉非法项后去重排序。
- `slot_for(plan, now) -> int \| None`：只有 `trigger_mode=time`、`enabled`、当天 ISO 星期在 `plan_weekdays` 内、且 `now` 与 `time` 的 `时:分` 完全相同时返回该分钟开始的时间戳（秒）；否则 `None`。「只匹配当前分钟内，不回看上一分钟」。
- `next_occurrence(plan, now) -> datetime \| None`：从 `now` 起在接下来 8 天内找最近一个「星期在集合内且时刻 > now」的时刻；本地时间语义（`datetime.combine`，夏令时空档按 `timestamp()` 自然落位）。
- `next_trigger(plans, now) -> (启用数, 最近时间, 最近计划)`：只在启用的 `time` 计划里取最近。
- `following_plans(plan, plans) -> list[dict]`：链式项，按 `id` / 对象身份 / 四字段（`name/time/app_id/account`）定位起点后向后收集相邻 `chain` 项，跳过禁用的。
- `validate_plan(plan, plans, editing=None) -> str`：校验 `time` 合法、至少选一个合法星期、非链式项不可与其它 `time` 计划在「同一星期、同一分钟」冲突；返回空串表示通过。
- 混合链（`time` 后面跟 `chain`，`chain` 后再跟 `chain`）由调度器自行处理，`following_plans` 只负责收集。

## 3. 调度器（`schedule_service.py`）

`ScheduleService`（位于 `one_dragon/base/operation/schedule/`）是框架层的定时触发器：

```python
class ScheduleService:
    def __init__(self, *, plans_provider=None, state=None,
                 start_application=None, stop_current=None,
                 ctx_is_running=None, apply_post_action=None,
                 apply_account=None, restore_account=None,
                 clock=time.time, wait=None): ...
    def start(self) -> None            # 启动后台线程
    def stop(self) -> None             # 停线程（幂等）
    def check_once(self, now=None) -> list[PlanRun]   # 单次检查，返回本轮新触发的计划
    def notify_run_finished(self, result: str | None) -> None
                                       # 上下文在运行 FINISHED 事件里调用，驱动链式下一项 / 结束动作
    def run_plan_now(self, plan_id: str) -> PlanRun | None
                                       # 立即执行（--schedule-run），不写去重
```

`plans_provider` 默认从 `ScheduleConfig` 读取计划与开关；`state` 默认 `ScheduleState`；其余回调由上下文接入（见 §4）。所有真实动作都是可注入回调，默认安全空实现，测试只注入假回调即可覆盖全链路（遵守「对外动作可注入」硬约束）。

**线程与节奏**：`start()` 启动守护线程，循环 `sleep(max(0, 下一分钟整点 - 现在))`（`wait` 可注入，测试里直接推进时钟 + `check_once`，不睡真实时间）。`check_once(now)` 每次重新读取计划列表，因此配置文件热改、GUI 增删计划后下一分钟即生效，无需重启。

**单轮流程**：

1. 遍历启用的 `time` 计划：`slot = slot_for(plan, now)`；`None` 跳过；`state.last_triggered.get(id) == slot` 跳过（去重）。
2. 同分钟多个 `time` 计划命中：只启动**第一个**，其余记日志「时间相同，没有启动」（M7 行为；`validate_plan` 已在编辑期拦住，这里兜底防并发启动）。
3. 命中后立刻写下 `last_triggered[id] = slot`（不管后面是启动还是跳过，同一分钟只处理一次）。
4. 如果 `ctx_is_running()` 为真：`on_conflict == skip` 直接跳过；`stop` 调用 `stop_current()`，并把 `(计划, 链, 槽位)` 记入 `_pending_stop`；之后每一轮 `check_once` 复查，已空闲则 `start_application`，连续 5 轮仍占用则放弃并记日志。这样无需阻塞等待长时间任务退出。
5. 空闲时调用 `start_application(plan, chain)` 启动；启动失败立即记日志。
6. `start_application(plan, chain)` 返回后，`PlanRun` 记录了本次的链；调度器不关心运行耗时，链式后续由 `ScheduleService` 在「本次运行结束事件」里接续。

**链式接续**：启动回调返回后调度器不等待完成；运行结束事件到达时若本次还有 `chain` 项且空闲（`ctx_is_running` 为假），就启动下一项；`chain_continue` 为假且上一项结果为 `FAILED` 或 `NOT_STARTED` 时丢弃剩余链；用户手动停止（`STOPPED`）不继续。结束动作来自「本次触发的那个 `time` 计划」的 `post_action`，在整条链全部结束且最后一次结果不是 `STOPPED` 时执行一次。启动失败（回调返回 `False` 或抛异常 / `submit_application` 拒绝）时清掉活动运行、恢复账号、不执行 `post_action`、不接续后续链。手动修改/删除正在执行的链中计划不影响当前链（链是触发时的快照）。

## 4. 与上下文 / 启动器的接入

- `OneDragonContext` 懒加载 `@cached_property schedule_config` / `schedule_service`：
  - 启动：`start_application` 调 `run_context.submit_application(app_id, instance_idx, 'one_dragon')`——在 `ApplicationRunContext._run_lock` 内判断「空闲 + 已注册」再提交到单跑道线程池，与 GUI / `run_application_async` 互斥；`ctx_is_running` 用 `not is_context_stop`；停止用 `stop_running()`。
  - 结束：监听 `ApplicationRunContextStateEventEnum.FINISHED`（线程真正收尾后派发），把 `finish_reason` 交给 `schedule_service.notify_run_finished`；`execute_after_done` 走同一条 `last_run_result`。
  - 账号：`apply_account` 调 `set_temp_instance_indices([idx])`，`restore_account` 调 `clear_temp_instance_indices()`。
  - `after_app_shutdown()` 里若 `schedule_service` 已创建则 `stop()`。
- 自动启动调度器的时机：`OneDragonContext.init()` 完成 `ready_for_application = True` 后，若 `ScheduleConfig.auto_start` 为真则 `schedule_service.start()`。`auto_start` 默认 `False`——只有明确用 `--schedule` 启动或配置打开时才起后台线程，避免普通 GUI / 一条龙使用被意外触发。
- 启动器入口：`LauncherBase`（`ExeLauncher` / `ApplicationLauncher` 共用）在 `add_common_arguments` 新增：
  - `--schedule`：进入定时调度模式，启动后常驻后台，每分钟检查计划，到点按 §3 触发；不立即运行一条龙。不带 `-o` 也允许；与 `-o` 同时给出时按 `-o` 立即运行后退出，不再常驻。
  - 调度模式下 `-c` / `-s` / `--hibernate` / `--sleep` / `-i` 无意义（结束动作由每条计划的 `post_action` 决定，账号由 `account` 决定），打印提示后忽略。
  - `--schedule-run <plan_id>`：立即手动执行指定计划（含其链），执行完退出，用于调试 / 外部触发。
  - `ExeLauncher.build_launch_args` 把 `--schedule` / `--schedule-run` 透传给应用启动器；`ExeLauncher.main` 放行这两个参数（不再要求必须带 `-o`）。
- `ApplicationLauncher.main` 分派：`args.schedule_run` / `args.schedule` → `run_schedule(args)`（内部区分「执行一次」与「常驻」，都复用 `init_context()` + `process_arguments()`，`finally` 中 `after_app_shutdown()`）；否则 `run_application(args)`。
- GUI 设置页：`one_dragon_qt/view/setting/setting_schedule_interface.py`（`SettingScheduleInterface`，`VerticalScrollInterface` 子类，挂在「设置」下的子页 `AppSettingInterface`）。页面直接读写 `ctx.schedule_config`：
  - 开关：`auto_start`（随一条龙常驻调度）、`on_conflict`（下拉：跳过本次 / 停止当前任务）、`chain_continue`（链式失败后继续）。
  - 计划列表：`QListWidget` 展示每条计划（`时间 · 名称 · 星期 · app_id · account`，链式项以 `[链]` 标头，无时间）；按钮「添加计划」（默认 `04:10` 每天一条龙，经 `validate_plan` 校验冲突不通过则弹窗）、「上移」「下移」（直接调整列表顺序 = 链式归属顺序）、「删除」（`MessageBox` 确认，并顺手清 `ScheduleState.last_triggered` 里已删 id）。
  - 新增 / 编辑表单（选时间、星期、应用、账号、结束动作）留作后续：目前列表项只读，高级字段可直接改 `config/schedule.yml`，引擎热读配置下一分钟生效。

## 5. 同类文件与生命周期

`ScheduleService` 线程只做「读配置 → 判时间 → 触发一次启动」，实际应用运行仍在 `ApplicationRunContext` 单跑道线程池内，不引入第二个运行入口；因此与 GUI、MCP backend 的运行互斥天然一致（`is_context_running` 为真时只按冲突策略处理）。计划触发、被跳过、启动、链式继续、执行 post_action 均写 `log.info`，便于从日志追溯。
