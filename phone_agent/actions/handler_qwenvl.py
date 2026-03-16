"""
Qwen-VL (Qwen2.5-VL / Qwen3-VL) 模型的 Action 处理器

将 Qwen-VL 的 action 格式转换为设备操作
"""

import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from phone_agent.actions.handler import ActionResult
from phone_agent.config.timing import TIMING_CONFIG
from phone_agent.device_factory import get_device_factory


@dataclass 
class QwenVLAction:
    """Qwen-VL 解析后的动作结构"""
    action_type: str
    params: dict[str, Any]
    thinking: str = ""


class QwenVLActionHandler:
    """
    处理 Qwen-VL 模型输出的 Action
    
    Qwen-VL 使用简洁的 action 格式：
    - tap(x, y)
    - long_press(x, y)
    - double_tap(x, y)
    - swipe(x1, y1, x2, y2)
    - type(text)
    - type_name(text)
    - open_app(app_name)
    - back()
    - home()
    - wait(seconds)
    - finish(message)
    
    坐标使用相对坐标（0-1000归一化）
    """
    
    def __init__(
        self,
        device_id: str | None = None,
        confirmation_callback: Callable[[str], bool] | None = None,
        takeover_callback: Callable[[str], None] | None = None,
    ):
        self.device_id = device_id
        self.confirmation_callback = confirmation_callback or self._default_confirmation
        self.takeover_callback = takeover_callback or self._default_takeover
    
    def parse_response(self, response: str) -> QwenVLAction:
        """
        解析 Qwen-VL 模型的响应
        
        响应格式:
        Thought: ...
        Action: action_name(params)
        
        Args:
            response: 模型原始响应
            
        Returns:
            解析后的 QwenVLAction 对象
        """
        thinking = ""
        action_str = ""
        
        # 提取 Thought 和 Action
        lines = response.strip().split('\n')
        for line in lines:
            line = line.strip()
            if line.startswith('Thought:'):
                thinking = line[8:].strip()
            elif line.startswith('Action:'):
                action_str = line[7:].strip()
        
        # 如果没有找到 Action: 前缀，尝试直接解析整个响应
        if not action_str:
            # 查找 action 函数调用模式
            action_patterns = [
                r'(tap|long_press|double_tap|swipe|type|type_name|open_app|back|home|wait|finish)\s*\(',
            ]
            for pattern in action_patterns:
                match = re.search(pattern, response, re.IGNORECASE)
                if match:
                    # 找到匹配的action，提取完整的调用
                    start = match.start()
                    action_str = response[start:]
                    # 截取到匹配的右括号
                    paren_count = 0
                    for i, c in enumerate(action_str):
                        if c == '(':
                            paren_count += 1
                        elif c == ')':
                            paren_count -= 1
                            if paren_count == 0:
                                action_str = action_str[:i+1]
                                break
                    break
        
        if not action_str:
            return QwenVLAction(
                action_type="unknown",
                params={"raw": response},
                thinking=thinking
            )
        
        # 解析 action 类型和参数
        action_type, params = self._parse_action_call(action_str)
        
        return QwenVLAction(
            action_type=action_type,
            params=params,
            thinking=thinking
        )
    
    def _parse_action_call(self, action_str: str) -> tuple[str, dict[str, Any]]:
        """
        解析 action 函数调用
        
        Args:
            action_str: 如 "tap(500, 300)" 或 "type('hello world')"
            
        Returns:
            (action_type, params) 元组
        """
        # 提取函数名
        match = re.match(r'(\w+)\s*\((.*)\)$', action_str, re.DOTALL)
        if not match:
            return "unknown", {"raw": action_str}
        
        action_type = match.group(1).lower()
        params_str = match.group(2).strip()
        
        params = {}
        
        if not params_str:
            return action_type, params
        
        # 根据 action 类型解析参数
        if action_type == "tap" or action_type == "long_press" or action_type == "double_tap":
            # 解析 tap(x, y)
            coords = re.findall(r'(\d+)', params_str)
            if len(coords) >= 2:
                params["x"] = int(coords[0])
                params["y"] = int(coords[1])
        
        elif action_type == "swipe":
            # 解析 swipe(x1, y1, x2, y2)
            coords = re.findall(r'(\d+)', params_str)
            if len(coords) >= 4:
                params["x1"] = int(coords[0])
                params["y1"] = int(coords[1])
                params["x2"] = int(coords[2])
                params["y2"] = int(coords[3])
        
        elif action_type in ("type", "type_name"):
            # 解析 type('text') 或 type("text")
            text_match = re.search(r'["\'](.+?)["\']', params_str, re.DOTALL)
            if text_match:
                params["text"] = text_match.group(1)
            else:
                # 尝试直接使用参数作为文本
                params["text"] = params_str.strip("'\"")
        
        elif action_type == "open_app":
            # 解析 open_app('app_name')
            app_match = re.search(r'["\'](.+?)["\']', params_str)
            if app_match:
                params["app_name"] = app_match.group(1)
            else:
                params["app_name"] = params_str.strip("'\"")
        
        elif action_type == "wait":
            # 解析 wait(seconds)
            seconds_match = re.search(r'(\d+)', params_str)
            if seconds_match:
                params["seconds"] = int(seconds_match.group(1))
            else:
                params["seconds"] = 2  # 默认等待2秒
        
        elif action_type == "finish":
            # 解析 finish('message')
            msg_match = re.search(r'["\'](.+?)["\']', params_str, re.DOTALL)
            if msg_match:
                params["message"] = msg_match.group(1)
            else:
                params["message"] = params_str.strip("'\"") or "任务完成"
        
        return action_type, params
    
    def _convert_relative_to_absolute(
        self, x: int, y: int, screen_width: int, screen_height: int
    ) -> tuple[int, int]:
        """
        Convert model output coordinates to absolute pixels with safe clamping.

        - Prefer 0-1000 relative coordinates (Qwen spec)
        - Support 0-1 normalized coordinates
        - Fallback to pixel coordinates if values are large
        """
        screen_width = max(1, screen_width)
        screen_height = max(1, screen_height)

        def clamp(val: float, low: float, high: float) -> float:
            return max(low, min(high, val))

        if x <= 1 and y <= 1:
            abs_x = int(clamp(x, 0, 1) * screen_width)
            abs_y = int(clamp(y, 0, 1) * screen_height)
        elif x <= 1000 and y <= 1000:
            abs_x = int(clamp(x, 0, 1000) / 1000 * screen_width)
            abs_y = int(clamp(y, 0, 1000) / 1000 * screen_height)
        else:
            abs_x = int(x)
            abs_y = int(y)

        abs_x = int(clamp(abs_x, 0, screen_width - 1))
        abs_y = int(clamp(abs_y, 0, screen_height - 1))
        return abs_x, abs_y

    def execute(
        self, 
        action: QwenVLAction, 
        screen_width: int, 
        screen_height: int
    ) -> ActionResult:
        """
        执行解析后的 action
        
        Args:
            action: 解析后的 QwenVLAction
            screen_width: 屏幕宽度
            screen_height: 屏幕高度
            
        Returns:
            ActionResult
        """
        action_type = action.action_type
        params = action.params
        
        handler_method = self._get_handler(action_type)
        
        if handler_method is None:
            return ActionResult(
                success=False,
                should_finish=False,
                message=f"Unknown Qwen-VL action: {action_type}"
            )
        
        try:
            return handler_method(params, screen_width, screen_height)
        except Exception as e:
            return ActionResult(
                success=False,
                should_finish=False,
                message=f"Action failed: {e}"
            )
    
    def _get_handler(self, action_type: str) -> Callable | None:
        """获取 action 处理器"""
        handlers = {
            "tap": self._handle_tap,
            "long_press": self._handle_long_press,
            "double_tap": self._handle_double_tap,
            "swipe": self._handle_swipe,
            "type": self._handle_type,
            "type_name": self._handle_type,
            "open_app": self._handle_open_app,
            "back": self._handle_back,
            "home": self._handle_home,
            "wait": self._handle_wait,
            "finish": self._handle_finish,
        }
        return handlers.get(action_type)
    
    def _handle_tap(self, params: dict, width: int, height: int) -> ActionResult:
        """处理点击操作"""
        x = params.get("x", 500)
        y = params.get("y", 500)
        abs_x, abs_y = self._convert_relative_to_absolute(x, y, width, height)
        
        device_factory = get_device_factory()
        device_factory.tap(abs_x, abs_y, self.device_id)
        return ActionResult(True, False)
    
    def _handle_long_press(self, params: dict, width: int, height: int) -> ActionResult:
        """处理长按操作"""
        x = params.get("x", 500)
        y = params.get("y", 500)
        abs_x, abs_y = self._convert_relative_to_absolute(x, y, width, height)
        
        device_factory = get_device_factory()
        device_factory.long_press(abs_x, abs_y, device_id=self.device_id)
        return ActionResult(True, False)
    
    def _handle_double_tap(self, params: dict, width: int, height: int) -> ActionResult:
        """处理双击操作"""
        x = params.get("x", 500)
        y = params.get("y", 500)
        abs_x, abs_y = self._convert_relative_to_absolute(x, y, width, height)
        
        device_factory = get_device_factory()
        device_factory.double_tap(abs_x, abs_y, self.device_id)
        return ActionResult(True, False)
    
    def _handle_swipe(self, params: dict, width: int, height: int) -> ActionResult:
        """处理滑动操作"""
        x1 = params.get("x1", 500)
        y1 = params.get("y1", 700)
        x2 = params.get("x2", 500)
        y2 = params.get("y2", 300)
        
        abs_x1, abs_y1 = self._convert_relative_to_absolute(x1, y1, width, height)
        abs_x2, abs_y2 = self._convert_relative_to_absolute(x2, y2, width, height)
        
        device_factory = get_device_factory()
        device_factory.swipe(abs_x1, abs_y1, abs_x2, abs_y2, device_id=self.device_id)
        return ActionResult(True, False)
    
    def _handle_type(self, params: dict, width: int, height: int) -> ActionResult:
        """处理文本输入"""
        text = params.get("text", "")
        
        # 处理转义字符
        text = text.replace("\\n", "\n")
        text = text.replace("\\'", "'")
        text = text.replace('\\"', '"')
        
        device_factory = get_device_factory()
        
        # 切换到 ADB 键盘
        original_ime = device_factory.detect_and_set_adb_keyboard(self.device_id)
        time.sleep(TIMING_CONFIG.action.keyboard_switch_delay)
        
        # 清除现有文本并输入新文本
        device_factory.clear_text(self.device_id)
        time.sleep(TIMING_CONFIG.action.text_clear_delay)
        
        device_factory.type_text(text, self.device_id)
        time.sleep(TIMING_CONFIG.action.text_input_delay)
        
        # 恢复原始键盘
        device_factory.restore_keyboard(original_ime, self.device_id)
        time.sleep(TIMING_CONFIG.action.keyboard_restore_delay)
        
        return ActionResult(True, False)
    
    def _handle_open_app(self, params: dict, width: int, height: int) -> ActionResult:
        """处理打开应用"""
        app_name = params.get("app_name", "")
        
        if not app_name:
            return ActionResult(False, False, "No app name specified")
        
        device_factory = get_device_factory()
        success = device_factory.launch_app(app_name, self.device_id)
        
        if success:
            return ActionResult(True, False)
        return ActionResult(False, False, f"App not found: {app_name}")
    
    def _handle_back(self, params: dict, width: int, height: int) -> ActionResult:
        """处理按返回键"""
        device_factory = get_device_factory()
        device_factory.back(self.device_id)
        return ActionResult(True, False)
    
    def _handle_home(self, params: dict, width: int, height: int) -> ActionResult:
        """处理按 Home 键"""
        device_factory = get_device_factory()
        device_factory.home(self.device_id)
        return ActionResult(True, False)
    
    def _handle_wait(self, params: dict, width: int, height: int) -> ActionResult:
        """处理等待操作"""
        seconds = params.get("seconds", 2)
        time.sleep(seconds)
        return ActionResult(True, False)
    
    def _handle_finish(self, params: dict, width: int, height: int) -> ActionResult:
        """处理任务完成"""
        message = params.get("message", "任务完成")
        return ActionResult(
            success=True,
            should_finish=True,
            message=message
        )
    
    @staticmethod
    def _default_confirmation(message: str) -> bool:
        """默认确认回调"""
        response = input(f"Sensitive operation: {message}\nConfirm? (Y/N): ")
        return response.upper() == "Y"
    
    @staticmethod
    def _default_takeover(message: str) -> None:
        """默认接管回调"""
        input(f"{message}\nPress Enter after completing manual operation...")


def convert_qwenvl_to_autoglm(qwenvl_action: QwenVLAction) -> dict[str, Any]:
    """
    将 Qwen-VL action 转换为 AutoGLM 格式
    
    用于兼容现有的 ActionHandler
    
    Args:
        qwenvl_action: Qwen-VL 格式的 action
        
    Returns:
        AutoGLM 格式的 action 字典
    """
    action_type = qwenvl_action.action_type
    params = qwenvl_action.params
    
    # 映射表
    type_mapping = {
        "tap": "Tap",
        "long_press": "Long Press",
        "double_tap": "Double Tap",
        "swipe": "Swipe",
        "type": "Type",
        "type_name": "Type_Name",
        "open_app": "Launch",
        "back": "Back",
        "home": "Home",
        "wait": "Wait",
        "finish": "finish",
    }
    
    autoglm_action = {
        "_metadata": "finish" if action_type == "finish" else "do",
    }
    
    if action_type == "finish":
        autoglm_action["message"] = params.get("message", "任务完成")
    else:
        autoglm_action["action"] = type_mapping.get(action_type, action_type)
        
        # 转换参数
        if action_type in ("tap", "long_press", "double_tap"):
            autoglm_action["element"] = [
                params.get("x", 500),
                params.get("y", 500)
            ]
        
        elif action_type in ("type", "type_name"):
            autoglm_action["text"] = params.get("text", "")
        
        elif action_type == "open_app":
            autoglm_action["app"] = params.get("app_name", "")
        
        elif action_type == "swipe":
            autoglm_action["start"] = [
                params.get("x1", 500),
                params.get("y1", 700)
            ]
            autoglm_action["end"] = [
                params.get("x2", 500),
                params.get("y2", 300)
            ]
        
        elif action_type == "wait":
            autoglm_action["duration"] = f"{params.get('seconds', 2)} seconds"
    
    return autoglm_action














