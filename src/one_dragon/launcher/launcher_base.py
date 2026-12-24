import argparse


class LauncherBase:
    """基础启动器类"""

    def __init__(self, description: str = "应用启动器"):
        self.description = description
        self.parser = None
        self.args = None

    def setup_parser(self) -> None:
        """创建参数解析器"""
        self.parser = argparse.ArgumentParser(description=self.description, add_help=False)
        self.parser.add_argument("-h", "--help", action="help", help="显示帮助信息")
        self.add_custom_arguments(self.parser)
        self.add_common_arguments(self.parser)
        self.args = self.parser.parse_args()

    def add_custom_arguments(self, parser: argparse.ArgumentParser) -> None:
        """添加自定义参数，子类实现"""
        pass

    def add_common_arguments(self, parser: argparse.ArgumentParser) -> None:
        """添加通用参数"""
        parser.add_argument("-c", "--close-game", action="store_true", help="运行后关闭游戏")
        power_group = parser.add_mutually_exclusive_group()
        power_group.add_argument("-s", "--shutdown", type=int, nargs='?', const=60, help="运行后关机，可指定延迟秒数，默认60秒")
        power_group.add_argument("--hibernate", action="store_true", help="运行后休眠电脑")
        power_group.add_argument("--sleep", action="store_true", help="运行后让电脑进入睡眠状态")
        parser.add_argument("-i", "--instance", type=str, help="指定运行的账号实例，多个用英文逗号分隔，如：1,2")
        parser.add_argument(
            "--schedule",
            action="store_true",
            help="定时调度模式：常驻后台，按定时计划到点运行；与 -o 同时给出时仍按 -o 立即运行后退出",
        )
        parser.add_argument(
            "--schedule-run",
            type=str,
            metavar="PLAN_ID",
            help="立即执行指定的定时计划（含链式后续）后退出，用于调试或外部触发",
        )

    def run(self) -> None:
        """运行启动器"""
        self.setup_parser()
        self.main(self.args)

    def main(self, args) -> None:
        """执行主要逻辑，子类实现"""
        pass
