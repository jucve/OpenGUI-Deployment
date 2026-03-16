"""
模型适配器模块

支持不同模型的 prompt 模板和响应解析
"""

from enum import Enum
from dataclasses import dataclass
from typing import Any


class ModelType(Enum):
    """支持的模型类型"""
    AUTOGLM = "autoglm"      # Open-AutoGLM 模型
    UITARS = "uitars"        # Doubao-1.5-UI-TARS 模型
    QWENVL = "qwenvl"        # Qwen2.5-VL / Qwen3-VL 模型
    GLM4V = "glm4v"          # GLM-4.6V-flash / GLM-4.1V-9B-thinking 模型
    MAIUI = "maiui"          # MAI-UI 模型 (阿里云通义)
    GUIOWL = "guiowl"        # GUI-Owl 模型 (mPLUG/GUI-Owl-7B/32B/1.5)


@dataclass
class ModelAdapter:
    """模型适配器基类"""
    model_type: ModelType
    model_name_pattern: str  # 用于自动检测模型类型的名称模式
    
    def get_system_prompt(self, task: str, lang: str = "cn") -> str:
        """获取系统提示"""
        raise NotImplementedError
    
    def parse_response(self, response: str) -> tuple[str, str]:
        """
        解析模型响应
        
        Returns:
            (thinking, action_str) 元组
        """
        raise NotImplementedError
    
    def build_messages(
        self, 
        task: str, 
        image_base64: str,
        current_app: str,
        context: list[dict],
        lang: str = "cn",
        screen_width: int = 0,
        screen_height: int = 0,
    ) -> list[dict]:
        """
        构建消息列表
        
        Args:
            task: 用户任务
            image_base64: 截图的 base64 编码
            current_app: 当前应用名称
            context: 上下文消息列表
            lang: 语言
            screen_width: 屏幕宽度（像素）
            screen_height: 屏幕高度（像素）
        """
        raise NotImplementedError


class AutoGLMAdapter(ModelAdapter):
    """AutoGLM 模型适配器"""
    
    def __init__(self):
        super().__init__(
            model_type=ModelType.AUTOGLM,
            model_name_pattern="autoglm"
        )
    
    def get_system_prompt(self, task: str, lang: str = "cn") -> str:
        from phone_agent.config import get_system_prompt
        return get_system_prompt(lang)
    
    def parse_response(self, response: str) -> tuple[str, str]:
        """解析 AutoGLM 响应"""
        if "finish(message=" in response:
            parts = response.split("finish(message=", 1)
            thinking = parts[0].strip()
            action = "finish(message=" + parts[1]
            return thinking, action
        
        if "do(action=" in response:
            parts = response.split("do(action=", 1)
            thinking = parts[0].strip()
            action = "do(action=" + parts[1]
            return thinking, action
        
        if "<answer>" in response:
            parts = response.split("<answer>", 1)
            thinking = parts[0].replace("<think>", "").replace("</think>", "").strip()
            action = parts[1].replace("</answer>", "").strip()
            return thinking, action
        
        return "", response
    
    def build_messages(
        self,
        task: str,
        image_base64: str,
        current_app: str,
        context: list[dict],
        lang: str = "cn",
        screen_width: int = 0,
        screen_height: int = 0,
    ) -> list[dict]:
        from phone_agent.model.client import MessageBuilder
        
        messages = context.copy()
        
        if not messages:
            # 第一轮：添加系统消息
            messages.append(
                MessageBuilder.create_system_message(self.get_system_prompt(task, lang))
            )
            screen_info = MessageBuilder.build_screen_info(current_app)
            text_content = f"{task}\n\n{screen_info}"
            messages.append(
                MessageBuilder.create_user_message(
                    text=text_content, image_base64=image_base64
                )
            )
        else:
            # 后续轮次
            screen_info = MessageBuilder.build_screen_info(current_app)
            text_content = f"** Screen Info **\n\n{screen_info}"
            messages.append(
                MessageBuilder.create_user_message(
                    text=text_content, image_base64=image_base64
                )
            )
        
        return messages


class UITarsAdapter(ModelAdapter):
    """Doubao-1.5-UI-TARS 模型适配器"""
    
    def __init__(self):
        super().__init__(
            model_type=ModelType.UITARS,
            model_name_pattern="ui-tars|uitars|tars"
        )
    
    def get_system_prompt(self, task: str, lang: str = "cn") -> str:
        from phone_agent.config.prompts_uitars import get_uitars_system_prompt
        language = "Chinese" if lang == "cn" else "English"
        return get_uitars_system_prompt(task, language, scene="phone")
    
    def parse_response(self, response: str) -> tuple[str, str]:
        """解析 UI-TARS 响应"""
        thinking = ""
        action = ""
        
        lines = response.strip().split('\n')
        for line in lines:
            line = line.strip()
            if line.startswith('Thought:'):
                thinking = line[8:].strip()
            elif line.startswith('Action:'):
                action = line[7:].strip()
        
        # 如果没找到 Action: 前缀，查找 action 函数
        if not action:
            import re
            action_patterns = [
                r'(click|long_press|type|scroll|open_app|drag|press_home|press_back|finished|wait)\s*\(',
            ]
            for pattern in action_patterns:
                match = re.search(pattern, response)
                if match:
                    start = match.start()
                    action = response[start:]
                    paren_count = 0
                    for i, c in enumerate(action):
                        if c == '(':
                            paren_count += 1
                        elif c == ')':
                            paren_count -= 1
                            if paren_count == 0:
                                action = action[:i+1]
                                break
                    break
        
        return thinking, action
    
    def build_messages(
        self,
        task: str,
        image_base64: str,
        current_app: str,
        context: list[dict],
        lang: str = "cn",
        screen_width: int = 0,
        screen_height: int = 0,
    ) -> list[dict]:
        """
        构建 UI-TARS 格式的消息
        
        UI-TARS 使用不同的消息格式：
        - 第一条消息包含系统提示（作为用户消息）
        - 图片单独作为一条用户消息
        - 后续轮次只传最近 5 张截图
        - 添加分辨率信息帮助模型准确定位（尤其是本地部署的小模型）
        """
        messages = context.copy()
        
        if not messages:
            # 第一轮：系统提示作为用户消息
            messages.append({
                "role": "user",
                "content": self.get_system_prompt(task, lang)
            })
        
        # 构建分辨率提示（对本地部署的小模型至关重要）
        resolution_hint = ""
        if screen_width > 0 and screen_height > 0:
            resolution_hint = f"\n\n[Screen Resolution: {screen_width}x{screen_height}px. Use normalized coordinates (0-1000) where (0,0) is top-left and (1000,1000) is bottom-right.]"
        
        # 添加截图（带分辨率信息）
        messages.append({
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/png;base64,{image_base64}"
                    }
                },
                {
                    "type": "text",
                    "text": f"Current app: {current_app}{resolution_hint}"
                }
            ]
        })
        
        return messages
    
    def limit_context(self, messages: list[dict], max_images: int = 5) -> list[dict]:
        """
        限制上下文中的图片数量
        
        UI-TARS 建议最多保留 5 张截图
        """
        # 找出所有包含图片的消息索引
        image_indices = []
        for i, msg in enumerate(messages):
            content = msg.get("content", "")
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "image_url":
                        image_indices.append(i)
                        break
        
        # 如果图片数量超过限制，删除早期的图片消息
        if len(image_indices) > max_images:
            indices_to_remove = image_indices[:-max_images]
            messages = [msg for i, msg in enumerate(messages) if i not in indices_to_remove]
        
        return messages


class QwenVLAdapter(ModelAdapter):
    """Qwen2.5-VL / Qwen3-VL 模型适配器"""
    
    def __init__(self):
        super().__init__(
            model_type=ModelType.QWENVL,
            model_name_pattern="qwen.*vl|qwen2.5-vl|qwen3-vl"
        )
    
    def get_system_prompt(self, task: str, lang: str = "cn") -> str:
        from phone_agent.config.prompts_qwenvl import get_qwenvl_system_prompt
        language = "Chinese" if lang == "cn" else "English"
        return get_qwenvl_system_prompt(task, language)
    
    def parse_response(self, response: str) -> tuple[str, str]:
        """解析 Qwen-VL 响应"""
        thinking = ""
        action = ""
        
        lines = response.strip().split('\n')
        for line in lines:
            line = line.strip()
            if line.startswith('Thought:'):
                thinking = line[8:].strip()
            elif line.startswith('Action:'):
                action = line[7:].strip()
        
        # 如果没找到 Action: 前缀，查找 action 函数
        if not action:
            import re
            action_patterns = [
                r'(tap|long_press|double_tap|swipe|type|type_name|open_app|back|home|wait|finish)\s*\(',
            ]
            for pattern in action_patterns:
                match = re.search(pattern, response, re.IGNORECASE)
                if match:
                    start = match.start()
                    action = response[start:]
                    paren_count = 0
                    for i, c in enumerate(action):
                        if c == '(':
                            paren_count += 1
                        elif c == ')':
                            paren_count -= 1
                            if paren_count == 0:
                                action = action[:i+1]
                                break
                    break
        
        return thinking, action
    
    def build_messages(
        self,
        task: str,
        image_base64: str,
        current_app: str,
        context: list[dict],
        lang: str = "cn",
        screen_width: int = 0,
        screen_height: int = 0,
    ) -> list[dict]:
        """
        构建 Qwen-VL 格式的消息
        
        Qwen-VL 使用标准的 OpenAI 多模态格式：
        - 第一条消息包含系统提示（作为 system message）
        - 图片和文本一起作为用户消息
        - 添加分辨率信息帮助模型准确定位（尤其是本地部署的小模型）
        """
        messages = context.copy()
        
        if not messages:
            # 第一轮：添加系统消息
            messages.append({
                "role": "system",
                "content": self.get_system_prompt(task, lang)
            })
        
        # 构建分辨率提示（对本地部署的小模型至关重要）
        resolution_info = ""
        if screen_width > 0 and screen_height > 0:
            resolution_info = f"\n屏幕分辨率: {screen_width}x{screen_height}像素\n重要: 请使用归一化坐标(0-1000)，其中(0,0)是左上角，(1000,1000)是右下角。"
        
        # 添加用户消息（包含截图和分辨率信息）
        user_content = [
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/png;base64,{image_base64}"
                }
            },
            {
                "type": "text",
                "text": f"当前应用: {current_app}{resolution_info}\n请分析屏幕并执行下一步操作。"
            }
        ]
        
        messages.append({
            "role": "user",
            "content": user_content
        })
        
        return messages
    
    def limit_context(self, messages: list[dict], max_images: int = 8) -> list[dict]:
        """
        限制上下文中的图片数量
        
        Qwen-VL 支持较长上下文，建议保留最近 8 张截图
        """
        # 找出所有包含图片的消息索引（跳过系统消息）
        image_indices = []
        for i, msg in enumerate(messages):
            if msg.get("role") == "system":
                continue
            content = msg.get("content", "")
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "image_url":
                        image_indices.append(i)
                        break
        
        # 如果图片数量超过限制，删除早期的图片消息
        if len(image_indices) > max_images:
            indices_to_remove = image_indices[:-max_images]
            messages = [msg for i, msg in enumerate(messages) if i not in indices_to_remove]
        
        return messages


class GLM4VAdapter(ModelAdapter):
    """GLM-4V 系列模型适配器 (GLM-4.6V-flash / GLM-4.1V-9B-thinking)"""
    
    def __init__(self):
        super().__init__(
            model_type=ModelType.GLM4V,
            model_name_pattern="glm.*4.*v|glm-4v|glm4v"
        )
        self._is_thinking_model = False  # 是否是 thinking 模式的模型
    
    def set_thinking_mode(self, model_name: str):
        """根据模型名称设置是否启用 thinking 模式"""
        self._is_thinking_model = "thinking" in model_name.lower()
    
    def get_system_prompt(self, task: str, lang: str = "cn") -> str:
        from phone_agent.config.prompts_glm4v import get_glm4v_system_prompt
        language = "Chinese" if lang == "cn" else "English"
        return get_glm4v_system_prompt(task, language, thinking_mode=self._is_thinking_model)
    
    def parse_response(self, response: str) -> tuple[str, str]:
        """
        解析 GLM-4V 响应
        
        支持两种格式：
        1. <think>...</think><answer>...</answer> 格式
        2. do(action=...) / finish(message=...) 直接输出格式
        """
        thinking = ""
        action = ""
        
        # 尝试解析 <think>...</think><answer>...</answer> 格式
        import re
        
        think_match = re.search(r'<think>(.*?)</think>', response, re.DOTALL)
        if think_match:
            thinking = think_match.group(1).strip()
        
        answer_match = re.search(r'<answer>(.*?)</answer>', response, re.DOTALL)
        if answer_match:
            action = answer_match.group(1).strip()
            return thinking, action
        
        # 尝试解析直接的 action 格式
        if "finish(message=" in response:
            parts = response.split("finish(message=", 1)
            if not thinking:
                thinking = parts[0].strip()
            action = "finish(message=" + parts[1]
            return thinking, action
        
        if "do(action=" in response:
            parts = response.split("do(action=", 1)
            if not thinking:
                thinking = parts[0].strip()
            action = "do(action=" + parts[1]
            # 确保提取完整的 do(...) 调用
            paren_count = 0
            for i, c in enumerate(action):
                if c == '(':
                    paren_count += 1
                elif c == ')':
                    paren_count -= 1
                    if paren_count == 0:
                        action = action[:i+1]
                        break
            return thinking, action
        
        return thinking, response
    
    def build_messages(
        self,
        task: str,
        image_base64: str,
        current_app: str,
        context: list[dict],
        lang: str = "cn",
        screen_width: int = 0,
        screen_height: int = 0,
    ) -> list[dict]:
        """
        构建 GLM-4V 格式的消息
        
        GLM-4V 使用标准的 OpenAI 多模态格式：
        - 第一条消息包含系统提示（作为 system message）
        - 图片和文本一起作为用户消息
        - 添加分辨率信息帮助模型准确定位
        """
        from phone_agent.model.client import MessageBuilder
        
        messages = context.copy()
        
        if not messages:
            # 第一轮：添加系统消息
            messages.append({
                "role": "system",
                "content": self.get_system_prompt(task, lang)
            })
            # 构建屏幕信息
            screen_info = MessageBuilder.build_screen_info(current_app)
            
            # 添加分辨率提示（对本地部署的模型至关重要）
            resolution_info = ""
            if screen_width > 0 and screen_height > 0:
                resolution_info = f"\n屏幕分辨率: {screen_width}x{screen_height}像素\n重要: 请使用归一化坐标(0-999)，其中(0,0)是左上角，(999,999)是右下角。"
            
            # 添加用户消息（包含截图）
            messages.append({
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{image_base64}"
                        }
                    },
                    {
                        "type": "text",
                        "text": f"{screen_info}{resolution_info}\n请分析屏幕并执行下一步操作。"
                    }
                ]
            })
        else:
            # 后续轮次
            screen_info = MessageBuilder.build_screen_info(current_app)
            
            resolution_info = ""
            if screen_width > 0 and screen_height > 0:
                resolution_info = f"\n屏幕分辨率: {screen_width}x{screen_height}像素"
            
            messages.append({
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{image_base64}"
                        }
                    },
                    {
                        "type": "text",
                        "text": f"{screen_info}{resolution_info}"
                    }
                ]
            })
        
        return messages
    
    def limit_context(self, messages: list[dict], max_images: int = 8) -> list[dict]:
        """
        限制上下文中的图片数量
        
        GLM-4V 支持较长上下文，建议保留最近 8 张截图
        """
        # 找出所有包含图片的消息索引（跳过系统消息）
        image_indices = []
        for i, msg in enumerate(messages):
            if msg.get("role") == "system":
                continue
            content = msg.get("content", "")
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "image_url":
                        image_indices.append(i)
                        break
        
        # 如果图片数量超过限制，删除早期的图片消息
        if len(image_indices) > max_images:
            indices_to_remove = image_indices[:-max_images]
            messages = [msg for i, msg in enumerate(messages) if i not in indices_to_remove]
        
        return messages


class MAIUIAdapter(ModelAdapter):
    """MAI-UI 模型适配器 (阿里云通义)
    
    基于: https://github.com/Tongyi-MAI/MAI-UI
    
    特点:
    - 使用 0-999 归一化坐标系统
    - 输出格式: <thinking>...</thinking><tool_call>...</tool_call>
    - 支持 click, long_press, type, swipe, open, drag, system_button, wait, terminate, answer 动作
    """
    
    def __init__(self):
        super().__init__(
            model_type=ModelType.MAIUI,
            model_name_pattern="mai[-_]?ui|mai[-_]?mobile"
        )
    
    def get_system_prompt(self, task: str, lang: str = "cn") -> str:
        from phone_agent.config.prompts_maiui import get_maiui_system_prompt
        language = "Chinese" if lang == "cn" else "English"
        return get_maiui_system_prompt(task, language)
    
    def parse_response(self, response: str) -> tuple[str, str]:
        """
        解析 MAI-UI 响应
        
        格式: <thinking>...</thinking><tool_call>{"name": "mobile_use", "arguments": {...}}</tool_call>
        """
        import re
        import json
        
        thinking = ""
        action_str = ""
        
        # 处理 thinking model 输出格式
        if "</think>" in response and "</thinking>" not in response:
            response = response.replace("</think>", "</thinking>")
            if "<thinking>" not in response:
                response = "<thinking>" + response
        
        # 提取 thinking
        thinking_match = re.search(r'<thinking>(.*?)</thinking>', response, re.DOTALL)
        if thinking_match:
            thinking = thinking_match.group(1).strip()
        
        # 提取 tool_call
        tool_call_match = re.search(r'<tool_call>(.*?)</tool_call>', response, re.DOTALL)
        if tool_call_match:
            action_str = tool_call_match.group(1).strip()
        else:
            # 尝试直接查找 JSON
            json_match = re.search(r'\{[^{}]*"action"\s*:\s*"[^"]+"\s*[^{}]*\}', response)
            if json_match:
                action_str = json_match.group()
        
        return thinking, action_str
    
    def build_messages(
        self,
        task: str,
        image_base64: str,
        current_app: str,
        context: list[dict],
        lang: str = "cn",
        screen_width: int = 0,
        screen_height: int = 0,
    ) -> list[dict]:
        """
        构建 MAI-UI 格式的消息
        
        MAI-UI 使用标准的 system/user/assistant 消息格式
        """
        messages = context.copy()
        
        if not messages:
            # 第一轮：添加系统提示
            messages.append({
                "role": "system",
                "content": [{"type": "text", "text": self.get_system_prompt(task, lang)}]
            })
            # 添加用户任务
            messages.append({
                "role": "user",
                "content": [{"type": "text", "text": task}]
            })
        
        # 构建分辨率提示
        resolution_hint = ""
        if screen_width > 0 and screen_height > 0:
            resolution_hint = f"\n[Screen: {screen_width}x{screen_height}px. Coordinates: 0-999 normalized.]"
        
        # 添加截图
        messages.append({
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/png;base64,{image_base64}"
                    }
                },
                {
                    "type": "text",
                    "text": f"Current app: {current_app}{resolution_hint}"
                }
            ]
        })
        
        return messages
    
    def limit_context(self, messages: list[dict], max_images: int = 3) -> list[dict]:
        """
        限制上下文中的图片数量
        
        MAI-UI 建议保留最近 3 张截图 (history_n)
        """
        image_indices = []
        for i, msg in enumerate(messages):
            if msg.get("role") == "system":
                continue
            content = msg.get("content", "")
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "image_url":
                        image_indices.append(i)
                        break
        
        if len(image_indices) > max_images:
            indices_to_remove = image_indices[:-max_images]
            messages = [msg for i, msg in enumerate(messages) if i not in indices_to_remove]
        
        return messages


class GUIOwlAdapter(ModelAdapter):
    """GUI-Owl 模型适配器 (mPLUG/GUI-Owl-7B/32B/1.5 系列)
    
    基于: https://github.com/X-PLUG/MobileAgent
    
    特点:
    - 默认使用绝对像素坐标（也可配置为 0-1000 归一化）
    - 输出格式: ### Thought ### ... ### Action ### {JSON} ### Description ### ...
    - 支持 click, long_press, swipe, type, system_button, open, wait, answer, terminate 动作
    - swipe 使用 coordinate + coordinate2（起点/终点坐标对）
    """
    
    def __init__(self):
        super().__init__(
            model_type=ModelType.GUIOWL,
            model_name_pattern="gui[-_]?owl|guiowl"
        )
    
    def get_system_prompt(self, task: str, lang: str = "cn") -> str:
        from phone_agent.config.prompts_guiowl import get_guiowl_system_prompt
        language = "Chinese" if lang == "cn" else "English"
        return get_guiowl_system_prompt(task, language)
    
    def parse_response(self, response: str) -> tuple[str, str]:
        """
        解析 GUI-Owl 响应
        
        格式: ### Thought ### ... ### Action ### {JSON} ### Description ### ...
        """
        import re
        
        thinking = ""
        action_str = ""
        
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
            action_str = action_str.replace("```", "").replace("json", "").strip()
        
        # 如果没找到结构化格式，尝试查找 JSON
        if not action_str:
            import json
            json_match = re.search(
                r'\{[^{}]*"action"\s*:\s*"[^"]+"\s*[^{}]*\}',
                response
            )
            if json_match:
                action_str = json_match.group()
        
        return thinking, action_str
    
    def build_messages(
        self,
        task: str,
        image_base64: str,
        current_app: str,
        context: list[dict],
        lang: str = "cn",
        screen_width: int = 0,
        screen_height: int = 0,
    ) -> list[dict]:
        """
        构建 GUI-Owl 格式的消息
        
        GUI-Owl 使用标准的 OpenAI 多模态格式，基于 Qwen2.5-VL。
        """
        messages = context.copy()
        
        if not messages:
            messages.append({
                "role": "system",
                "content": self.get_system_prompt(task, lang)
            })
        
        # 构建分辨率提示（GUI-Owl 使用绝对坐标时需要知道屏幕尺寸）
        resolution_info = ""
        if screen_width > 0 and screen_height > 0:
            resolution_info = f"\n屏幕分辨率: {screen_width}x{screen_height}px"
        
        user_content = [
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/png;base64,{image_base64}"
                }
            },
            {
                "type": "text",
                "text": f"当前应用: {current_app}{resolution_info}\n请分析屏幕并执行下一步操作。"
            }
        ]
        
        messages.append({
            "role": "user",
            "content": user_content
        })
        
        return messages
    
    def limit_context(self, messages: list[dict], max_images: int = 5) -> list[dict]:
        """
        限制上下文中的图片数量
        
        GUI-Owl 官方建议最多保留 5 张截图 (limit-mm-per-prompt image=5)
        """
        image_indices = []
        for i, msg in enumerate(messages):
            if msg.get("role") == "system":
                continue
            content = msg.get("content", "")
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "image_url":
                        image_indices.append(i)
                        break
        
        if len(image_indices) > max_images:
            indices_to_remove = image_indices[:-max_images]
            messages = [msg for i, msg in enumerate(messages) if i not in indices_to_remove]
        
        return messages


# 模型适配器注册表
_adapters: dict[ModelType, ModelAdapter] = {
    ModelType.AUTOGLM: AutoGLMAdapter(),
    ModelType.UITARS: UITarsAdapter(),
    ModelType.QWENVL: QwenVLAdapter(),
    ModelType.GLM4V: GLM4VAdapter(),
    ModelType.MAIUI: MAIUIAdapter(),
    ModelType.GUIOWL: GUIOwlAdapter(),
}


def get_adapter(model_type: ModelType) -> ModelAdapter:
    """获取模型适配器"""
    return _adapters[model_type]


def detect_model_type(model_name: str) -> ModelType:
    """
    根据模型名称自动检测模型类型
    
    Args:
        model_name: 模型名称
        
    Returns:
        检测到的模型类型
    """
    import re
    
    model_name_lower = model_name.lower()
    
    # GUI-Owl 检测 (GUI-Owl-7B, GUI-Owl-32B, GUI-Owl-1.5 等)
    if re.search(r'gui[-_]?owl|guiowl', model_name_lower):
        return ModelType.GUIOWL
    
    # UI-TARS 检测
    if re.search(r'ui[-_]?tars|tars|doubao.*ui', model_name_lower):
        return ModelType.UITARS
    
    # Qwen-VL 检测 (Qwen2.5-VL, Qwen3-VL, Qwen-VL 等)
    if re.search(r'qwen.*vl|qwen2\.?5.*vl|qwen3.*vl', model_name_lower):
        return ModelType.QWENVL
    
    # MAI-UI 检测 (MAI-UI, MAI-Mobile 等)
    if re.search(r'mai[-_]?ui|mai[-_]?mobile|mai[-_]?navigation', model_name_lower):
        return ModelType.MAIUI
    
    # GLM-4V 检测 (GLM-4.6V-flash, GLM-4.1V-9B-thinking 等)
    # 注意：不要匹配 autoglm，所以先检测 autoglm
    if re.search(r'autoglm', model_name_lower):
        return ModelType.AUTOGLM
    
    if re.search(r'glm[-_]?4\.?\d*v|glm4v|glm-4v', model_name_lower):
        return ModelType.GLM4V
    
    # 默认使用 AutoGLM
    return ModelType.AUTOGLM


def get_adapter_for_model(model_name: str) -> ModelAdapter:
    """
    根据模型名称获取适配器
    
    Args:
        model_name: 模型名称
        
    Returns:
        对应的模型适配器
    """
    model_type = detect_model_type(model_name)
    return get_adapter(model_type)





