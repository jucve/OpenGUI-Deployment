"""
GUI-Owl 模型的 Action Handler

基于 mPLUG/GUI-Owl: https://github.com/X-PLUG/MobileAgent

GUI-Owl 使用以下 action space (Mobile):
- {"action": "click", "coordinate": [x, y]}
- {"action": "long_press", "coordinate": [x, y]}
- {"action": "swipe", "coordinate": [x1, y1], "coordinate2": [x2, y2]}
- {"action": "type", "text": ""}
- {"action": "system_button", "button": "Back|Home|Menu|Enter"}
- {"action": "open", "text": "app_name"}
- {"action": "wait", "seconds": N}
- {"action": "answer", "text": "xxx"}
- {"action": "terminate", "status": "success|fail"}

GUI-Owl 默认使用绝对像素坐标，也支持 0-1000 归一化坐标（取决于部署方式）。
输出格式：### Thought ### ... ### Action ### {JSON} ### Description ### ...
"""

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from phone_agent.actions.handler import ActionResult
from phone_agent.config.timing import TIMING_CONFIG
from phone_agent.device_factory import get_device_factory


@dataclass
class GUIOwlAction:
    """解析后的 GUI-Owl 动作"""
    action_type: str
    params: dict[str, Any]
    thinking: str = ""
    description: str = ""


class GUIOwlActionHandler:
    """
    处理 GUI-Owl 模型输出的 Action

    GUI-Owl 使用 JSON 格式的动作，输出格式为：
    ### Thought ###
    <推理过程>
    ### Action ###
    {"action": "click", "coordinate": [x, y]}
    ### Description ###
    <动作描述>

    坐标模式：
    - 默认使用绝对像素坐标
    - 可通过 use_normalized_coords=True 切换到 0-1000 归一化坐标
    """

    def __init__(
        self,
        device_id: str | None = None,
        confirmation_callback: Callable[[str], bool] | None = None,
        takeover_callback: Callable[[str], None] | None = None,
        use_normalized_coords: bool = False,
    ):
        self.device_id = device_id
        self.confirmation_callback = confirmation_callback or self._default_confirmation
        self.takeover_callback = takeover_callback or self._default_takeover
        self.use_normalized_coords = use_normalized_coords

    def parse_response(self, response: str) -> GUIOwlAction:
        """
        解析 GUI-Owl 模型的响应

        响应格式:
        ### Thought ###
        详细推理...
        ### Action ###
        {"action": "click", "coordinate": [540, 960]}
        ### Description ###
        点击搜索栏

        Args:
            response: 模型原始响应

        Returns:
            GUIOwlAction 对象
        """
        response = response.strip()

        thinking = ""
        action_str = ""
        description = ""

        # 提取 ### Thought ### 部分
        thought_match = re.search(
            r'###\s*Thought\s*###\s*(.*?)(?=###\s*Action\s*###|$)',
            response, re.DOTALL
        )
        if thought_match:
            thinking = thought_match.group(1).strip()

        # 提取 ### Action ### 部分
        action_match = re.search(
            r'###\s*Action\s*###\s*(.*?)(?=###\s*Description\s*###|$)',
            response, re.DOTALL
        )
        if action_match:
            action_str = action_match.group(1).strip()

        # 提取 ### Description ### 部分
        desc_match = re.search(
            r'###\s*Description\s*###\s*(.*?)$',
            response, re.DOTALL
        )
        if desc_match:
            description = desc_match.group(1).strip()

        # 解析 action JSON
        if action_str:
            action_str = action_str.replace("```", "").replace("json", "").strip()
            try:
                action_json = json.loads(action_str)
                return GUIOwlAction(
                    action_type=action_json.get("action", ""),
                    params=action_json,
                    thinking=thinking,
                    description=description,
                )
            except json.JSONDecodeError:
                pass

        # 回退：尝试在整个响应中查找 JSON
        json_match = re.search(
            r'\{[^{}]*"action"\s*:\s*"[^"]+"\s*[^{}]*\}',
            response
        )
        if json_match:
            try:
                action_json = json.loads(json_match.group())
                return GUIOwlAction(
                    action_type=action_json.get("action", ""),
                    params=action_json,
                    thinking=thinking,
                    description=description,
                )
            except json.JSONDecodeError:
                pass

        # 回退：尝试匹配嵌套 JSON（coordinate2 等）
        nested_json_match = re.search(
            r'\{[^{}]*"action"\s*:\s*"[^"]*".*?\}',
            response, re.DOTALL
        )
        if nested_json_match:
            candidate = nested_json_match.group()
            # 确保括号平衡
            brace_count = 0
            end_idx = 0
            for i, c in enumerate(candidate):
                if c == '{':
                    brace_count += 1
                elif c == '}':
                    brace_count -= 1
                    if brace_count == 0:
                        end_idx = i + 1
                        break
            if end_idx > 0:
                try:
                    action_json = json.loads(candidate[:end_idx])
                    return GUIOwlAction(
                        action_type=action_json.get("action", ""),
                        params=action_json,
                        thinking=thinking,
                        description=description,
                    )
                except json.JSONDecodeError:
                    pass

        return GUIOwlAction(
            action_type="unknown",
            params={"raw": response},
            thinking=thinking,
            description=description,
        )

    def _convert_to_absolute(
        self, x: float, y: float, screen_width: int, screen_height: int
    ) -> tuple[int, int]:
        """
        将坐标转换为绝对像素坐标

        GUI-Owl 默认输出绝对像素坐标，但也支持 0-1000 归一化坐标。
        通过 self.use_normalized_coords 控制模式。

        也支持自动检测：
        - 如果两个坐标都 <= 1 → 视为 0-1 归一化
        - 如果两个坐标都 <= 1000 且 use_normalized_coords=True → 视为 0-1000 归一化
        - 否则 → 视为绝对像素坐标
        """
        screen_width = max(1, screen_width)
        screen_height = max(1, screen_height)

        def clamp(val: float, low: float, high: float) -> float:
            return max(low, min(high, val))

        if x <= 1.0 and y <= 1.0 and x >= 0 and y >= 0:
            abs_x = int(clamp(x, 0, 1) * screen_width)
            abs_y = int(clamp(y, 0, 1) * screen_height)
        elif self.use_normalized_coords and x <= 1000 and y <= 1000:
            abs_x = int(clamp(x, 0, 1000) / 1000 * screen_width)
            abs_y = int(clamp(y, 0, 1000) / 1000 * screen_height)
        else:
            abs_x = int(x)
            abs_y = int(y)

        abs_x = int(clamp(abs_x, 0, screen_width - 1))
        abs_y = int(clamp(abs_y, 0, screen_height - 1))
        return abs_x, abs_y

    def _extract_coordinate(
        self, params: dict, key: str, screen_width: int, screen_height: int
    ) -> tuple[int, int]:
        """从参数中提取并转换坐标"""
        coord = params.get(key, [screen_width // 2, screen_height // 2])
        if not coord or len(coord) < 2:
            return screen_width // 2, screen_height // 2

        x, y = float(coord[0]), float(coord[1])
        return self._convert_to_absolute(x, y, screen_width, screen_height)

    def execute(
        self,
        action: GUIOwlAction,
        screen_width: int,
        screen_height: int,
    ) -> ActionResult:
        """
        执行解析后的 GUI-Owl 动作

        Args:
            action: 解析后的 GUIOwlAction
            screen_width: 屏幕宽度
            screen_height: 屏幕高度

        Returns:
            ActionResult
        """
        handler_method = self._get_handler(action.action_type)

        if handler_method is None:
            return ActionResult(
                success=False,
                should_finish=False,
                message=f"Unknown GUI-Owl action: {action.action_type}",
            )

        try:
            return handler_method(action.params, screen_width, screen_height)
        except Exception as e:
            return ActionResult(
                success=False,
                should_finish=False,
                message=f"Action failed: {e}",
            )

    def _get_handler(self, action_type: str) -> Callable | None:
        """获取动作处理方法"""
        handlers = {
            "click": self._handle_click,
            "long_press": self._handle_long_press,
            "swipe": self._handle_swipe,
            "type": self._handle_type,
            "system_button": self._handle_system_button,
            "open": self._handle_open,
            "wait": self._handle_wait,
            "answer": self._handle_answer,
            "terminate": self._handle_terminate,
            "key": self._handle_key,
        }
        return handlers.get(action_type)

    def _handle_click(self, params: dict, width: int, height: int) -> ActionResult:
        abs_x, abs_y = self._extract_coordinate(params, "coordinate", width, height)

        device_factory = get_device_factory()
        device_factory.tap(abs_x, abs_y, self.device_id)

        return ActionResult(True, False, f"点击 ({abs_x},{abs_y})")

    def _handle_long_press(self, params: dict, width: int, height: int) -> ActionResult:
        abs_x, abs_y = self._extract_coordinate(params, "coordinate", width, height)

        device_factory = get_device_factory()
        device_factory.long_press(abs_x, abs_y, device_id=self.device_id)

        return ActionResult(True, False, f"长按 ({abs_x},{abs_y})")

    def _handle_swipe(self, params: dict, width: int, height: int) -> ActionResult:
        """GUI-Owl 的 swipe 使用 coordinate + coordinate2"""
        start_x, start_y = self._extract_coordinate(params, "coordinate", width, height)
        end_x, end_y = self._extract_coordinate(params, "coordinate2", width, height)

        device_factory = get_device_factory()
        device_factory.swipe(start_x, start_y, end_x, end_y, device_id=self.device_id)

        return ActionResult(True, False, f"滑动 ({start_x},{start_y}) → ({end_x},{end_y})")

    def _handle_type(self, params: dict, width: int, height: int) -> ActionResult:
        text = params.get("text", "")

        text = text.replace("\\n", "\n")
        text = text.replace("\\'", "'")
        text = text.replace('\\"', '"')

        device_factory = get_device_factory()

        original_ime = device_factory.detect_and_set_adb_keyboard(self.device_id)
        time.sleep(TIMING_CONFIG.action.keyboard_switch_delay)

        device_factory.clear_text(self.device_id)
        time.sleep(TIMING_CONFIG.action.text_clear_delay)

        device_factory.type_text(text, self.device_id)
        time.sleep(TIMING_CONFIG.action.text_input_delay)

        device_factory.restore_keyboard(original_ime, self.device_id)
        time.sleep(TIMING_CONFIG.action.keyboard_restore_delay)

        return ActionResult(True, False, f"输入文本: {text[:50]}")

    def _handle_system_button(self, params: dict, width: int, height: int) -> ActionResult:
        button = params.get("button", "").lower()

        device_factory = get_device_factory()

        if button == "back":
            device_factory.back(self.device_id)
            return ActionResult(True, False, "按下返回键")
        elif button == "home":
            device_factory.home(self.device_id)
            return ActionResult(True, False, "按下 Home 键")
        elif button == "menu":
            device_factory.recent_apps(self.device_id)
            return ActionResult(True, False, "按下菜单键")
        elif button == "enter":
            device_factory.press_enter(self.device_id)
            return ActionResult(True, False, "按下回车键")
        else:
            return ActionResult(False, False, f"未知系统按钮: {button}")

    def _handle_open(self, params: dict, width: int, height: int) -> ActionResult:
        app_name = params.get("text", "")

        if not app_name:
            return ActionResult(False, False, "未指定应用名称")

        device_factory = get_device_factory()
        success = device_factory.launch_app(app_name, self.device_id)

        if success:
            return ActionResult(True, False, f"打开应用: {app_name}")
        return ActionResult(False, False, f"无法打开应用: {app_name}")

    def _handle_wait(self, params: dict, width: int, height: int) -> ActionResult:
        seconds = params.get("seconds", 2)
        time.sleep(int(seconds))
        return ActionResult(True, False, f"等待 {seconds} 秒")

    def _handle_answer(self, params: dict, width: int, height: int) -> ActionResult:
        text = params.get("text", "")
        return ActionResult(True, True, f"回答: {text}")

    def _handle_terminate(self, params: dict, width: int, height: int) -> ActionResult:
        status = params.get("status", "success")
        if status == "success":
            return ActionResult(True, True, "任务成功完成")
        else:
            return ActionResult(True, True, "任务失败终止")

    def _handle_key(self, params: dict, width: int, height: int) -> ActionResult:
        """处理 ADB keyevent"""
        keycode = params.get("keycode", "")
        if not keycode:
            return ActionResult(False, False, "未指定 keycode")

        device_factory = get_device_factory()
        device_factory.press_key(keycode, self.device_id)
        return ActionResult(True, False, f"按键: {keycode}")

    @staticmethod
    def _default_confirmation(message: str) -> bool:
        response = input(f"{message} (Y/n): ")
        return response.upper() == "Y"

    @staticmethod
    def _default_takeover(message: str) -> None:
        input(f"{message}\n完成人工操作后按 Enter 继续...")


def convert_guiowl_to_autoglm(action: GUIOwlAction, screen_width: int, screen_height: int) -> dict:
    """
    将 GUI-Owl 动作转换为 AutoGLM 格式

    用于统一日志显示和调试
    """
    action_type = action.action_type
    params = action.params

    type_mapping = {
        "click": "Tap",
        "long_press": "Long Press",
        "swipe": "Swipe",
        "type": "Type",
        "system_button": "System",
        "open": "Launch",
        "wait": "Wait",
        "answer": "finish",
        "terminate": "finish",
        "key": "Key",
    }

    autoglm_action = {
        "_metadata": "finish" if action_type in ["answer", "terminate"] else "do",
    }

    if action_type in ["answer", "terminate"]:
        text = params.get("text", "") or params.get("status", "completed")
        autoglm_action["message"] = text
    else:
        autoglm_action["action"] = type_mapping.get(action_type, action_type)

        if action_type in ["click", "long_press"]:
            coord = params.get("coordinate", [0, 0])
            autoglm_action["element"] = coord
        elif action_type == "type":
            autoglm_action["text"] = params.get("text", "")
        elif action_type == "swipe":
            autoglm_action["start"] = params.get("coordinate", [0, 0])
            autoglm_action["end"] = params.get("coordinate2", [0, 0])
        elif action_type == "open":
            autoglm_action["app"] = params.get("text", "")
        elif action_type == "system_button":
            button = params.get("button", "").lower()
            if button == "back":
                autoglm_action["action"] = "Back"
            elif button == "home":
                autoglm_action["action"] = "Home"
        elif action_type == "wait":
            autoglm_action["duration"] = f"{params.get('seconds', 2)} seconds"

    return autoglm_action
