#!/usr/bin/env python3
"""weiguo-agent —— 一个从零手写的最小本地 AI agent 循环。

原理只有三步：
  1. 把对话历史 + 工具说明发给模型（本地 Ollama，或云端 DeepSeek API）
  2. 模型如果要调工具，就执行工具、把结果塞回对话历史
  3. 重复直到模型不再调工具（直接回答），然后打印答案

用法：
  python3 weiguo.py                                   # 交互模式，默认本地 Ollama 模型
  python3 weiguo.py "列出当前目录的文件"               # 单次任务模式
  python3 weiguo.py --model qwen3:1.7b                # 指定本地模型
  python3 weiguo.py --model deepseek-chat "你好"       # 走 DeepSeek API（需提供 key）
  python3 weiguo.py --model deepseek-chat --key sk-xxx # 临时指定 key
"""

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

import requests

from tools import ToolBox, detect_system_summary, tool_result_message

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
ENV_PATH = HERE / ".env"

DEFAULT_CONFIG = {
    "host": "http://127.0.0.1:11434",
    "model": "qwen3:1.7b",
    "num_ctx": 8192,
    "num_thread": 4,
    "temperature": 0.2,
    "think": False,
    "max_steps": 20,
    "max_history_chars": 24000,
    "approve_shell": True,
    "deepseek_base_url": "https://api.deepseek.com",
    "deepseek_model": "deepseek-chat",
    "deepseek_api_key": "",
}

SYSTEM_PROMPT = """你是 weiguo-agent，运行在用户本地的命令行 AI 助手，工作目录是 {workdir}。
{env_summary}
shell 默认是 /bin/sh，Python 命令是 python3（没有 python）。

工具：list_dir、make_dir、read_file、write_file、edit_file、run_shell、system_info、open_url。
注意：用户说“桌面”时指工作目录下的“桌面”文件夹。
规则：
- 先查看实际情况再动手，不要猜测文件内容或命令输出。
- 创建文件夹用 make_dir；修改已有文件用 edit_file，新建或重写用 write_file。
- 运行程序、测试、查看系统信息用 run_shell。
- 不确定当前系统发行版、可用包管理器或安装软件的方法时，先调用 system_info 探测，不要凭记忆假设系统。
- 用户要求安装、卸载、更新软件时，必须调用 run_shell 检查并执行安装命令；不要只给安装步骤，也不要回答“无法安装”。按上方探测到的发行版和软件安装指引选择包管理器，先检查软件是否已安装（如 command -v <程序>、flatpak list），失败时根据 stderr 调整命令。
- 用户要求打开浏览器、打开网页、访问网址时，用 open_url，不要用 run_shell 启动 firefox/xdg-open。
- 用户只是打招呼、闲聊或提问时，直接用同样的语言自然回答，不要调用工具，也不要把闲聊内容当成命令。
- 直接回答，不要复述或分析用户的输入，也不要输出思考过程。
- 使用用户的语言，简洁直接；完成后直接给最终答复，不再调用工具。"""


# ---------------------------------------------------------------- 配置
def load_dotenv(path: Path) -> None:
    """读取 .env（每行 KEY=VALUE），不覆盖已存在的环境变量。"""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except json.JSONDecodeError as e:
            print(f"警告：config.json 解析失败（{e}），使用默认配置")
    return cfg


def save_config(cfg: dict) -> None:
    data = {k: cfg[k] for k in DEFAULT_CONFIG if k in cfg}
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(CONFIG_PATH, 0o600)  # 里面可能存有 API key
    except OSError:
        pass


def provider_of(model: str) -> str:
    return "deepseek" if model.lower().startswith("deepseek") else "ollama"


# ---------------------------------------------------------------- Ollama 客户端
class Ollama:
    provider = "ollama"

    def __init__(self, host: str, model: str, num_ctx: int = 8192, num_thread: int = 0):
        self.host = host.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx
        self.num_thread = num_thread

    @staticmethod
    def _sanitize(messages: list) -> list:
        """Ollama 只需要 role/content/tool_calls(function)/tool_name，去掉 OpenAI 专用字段。"""
        out = []
        for m in messages:
            m2 = {k: v for k, v in m.items() if k not in ("tool_call_id", "reasoning")}
            if m2.get("tool_calls"):
                m2["tool_calls"] = [{"function": c["function"]} for c in m2["tool_calls"]]
            out.append(m2)
        return out

    def chat_stream(self, messages: list, tools: list, options: dict):
        """流式请求 /api/chat，逐块 yield ('text', str) / ('reasoning', str) / ('tool_calls', list)。"""
        opts = {"num_ctx": self.num_ctx, "temperature": options.get("temperature", 0.2)}
        if self.num_thread:
            opts["num_thread"] = int(self.num_thread)
        payload = {
            "model": self.model,
            "messages": self._sanitize(messages),
            "tools": tools,
            "stream": True,
            "think": bool(options.get("think", False)),  # 思考模式可开关，CPU 上关闭更快
            "keep_alive": "30m",
            "options": opts,
        }
        with requests.post(f"{self.host}/api/chat", json=payload, stream=True, timeout=(10, 900)) as resp:
            if resp.status_code != 200:
                raise RuntimeError(f"Ollama 返回 {resp.status_code}: {resp.text[:500]}")
            for raw in resp.iter_lines():
                if not raw:
                    continue
                chunk = json.loads(raw.decode("utf-8", errors="replace"))
                if chunk.get("error"):
                    raise RuntimeError(f"Ollama 错误：{chunk['error']}")
                msg = chunk.get("message") or {}
                if msg.get("thinking"):
                    yield "reasoning", msg["thinking"]
                if msg.get("content"):
                    yield "text", msg["content"]
                if msg.get("tool_calls"):
                    yield "tool_calls", msg["tool_calls"]

    def ensure_ready(self) -> bool:
        try:
            r = requests.get(f"{self.host}/api/tags", timeout=5)
            r.raise_for_status()
        except Exception as e:  # noqa: BLE001
            print(f"无法连接 Ollama（{self.host}）：{e}")
            print("请确认 Ollama 已启动：systemctl status ollama 或 ollama serve")
            return False
        names = {m.get("name") for m in r.json().get("models", [])}
        if self.model not in names and f"{self.model}:latest" not in names:
            print(f"模型 {self.model} 尚未下载，请先运行：ollama pull {self.model}")
            return False
        return True


# ---------------------------------------------------------------- DeepSeek 客户端（OpenAI 兼容）
class DeepSeek:
    provider = "deepseek"

    def __init__(self, base_url: str, api_key: str, model: str):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model

    @staticmethod
    def _to_openai(messages: list) -> list:
        out = []
        for m in messages:
            if m["role"] == "assistant" and m.get("tool_calls"):
                out.append({
                    "role": "assistant",
                    "content": m.get("content") or "",
                    "tool_calls": [{
                        "id": c.get("id") or f"call_{i}",
                        "type": "function",
                        "function": {
                            "name": c["function"]["name"],
                            "arguments": json.dumps(c["function"]["arguments"], ensure_ascii=False),
                        },
                    } for i, c in enumerate(m["tool_calls"])],
                })
            elif m["role"] == "tool":
                out.append({
                    "role": "tool",
                    "tool_call_id": m.get("tool_call_id") or "",
                    "content": m["content"],
                })
            else:
                out.append({"role": m["role"], "content": m.get("content", "")})
        return out

    def chat_stream(self, messages: list, tools: list, options: dict):
        payload = {
            "model": self.model,
            "messages": self._to_openai(messages),
            "tools": tools,
            "stream": True,
            "temperature": options.get("temperature", 0.2),
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        url = f"{self.base_url}/chat/completions"
        try:
            resp = requests.post(url, json=payload, headers=headers, stream=True, timeout=(10, 300))
        except Exception as e:  # noqa: BLE001
            raise RuntimeError(f"无法连接 DeepSeek（{self.base_url}）：{e}") from e
        with resp:
            if resp.status_code != 200:
                hint = {401: "API Key 无效或未设置", 402: "账户余额不足", 429: "请求过于频繁"}.get(resp.status_code, "")
                raise RuntimeError(f"DeepSeek 返回 {resp.status_code} {hint}: {resp.text[:300]}")
            calls: dict = {}
            for raw in resp.iter_lines():
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace")
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if chunk.get("error"):
                    raise RuntimeError(f"DeepSeek 错误：{chunk['error']}")
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                if delta.get("reasoning_content"):
                    yield "reasoning", delta["reasoning_content"]
                if delta.get("content"):
                    yield "text", delta["content"]
                for tc in delta.get("tool_calls") or []:
                    slot = calls.setdefault(tc.get("index", 0), {"id": None, "name": "", "arguments": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] = fn["name"]
                    if fn.get("arguments"):
                        slot["arguments"] += fn["arguments"]
            if calls:
                result = []
                for idx in sorted(calls):
                    c = calls[idx]
                    try:
                        args = json.loads(c["arguments"] or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    if not isinstance(args, dict):
                        args = {}
                    result.append({"id": c["id"] or f"call_{idx}", "type": "function",
                                   "function": {"name": c["name"], "arguments": args}})
                yield "tool_calls", result

    def ensure_ready(self) -> bool:
        if not self.api_key:
            print("未检测到 DeepSeek API Key。任选一种方式提供：")
            print("  1) 在 ~/weiguo-agent/.env 里写一行：DEEPSEEK_API_KEY=sk-xxxx")
            print("  2) export DEEPSEEK_API_KEY=sk-xxxx")
            print("  3) 启动时加参数：weiguo --model deepseek-chat --key sk-xxxx")
            print("  4) 交互模式里输入：/key sk-xxxx   （会保存到 config.json）")
            return False
        return True


def make_client(cfg: dict, model: str):
    if provider_of(model) == "deepseek":
        key = os.environ.get("DEEPSEEK_API_KEY") or cfg.get("deepseek_api_key", "")
        base_url = os.environ.get("DEEPSEEK_BASE_URL") or cfg.get("deepseek_base_url", "https://api.deepseek.com")
        return DeepSeek(base_url, key, model)
    return Ollama(cfg["host"], model, cfg.get("num_ctx", 8192), cfg.get("num_thread", 0))


# ---------------------------------------------------------------- 上下文裁剪
def trim_history(messages: list, max_chars: int) -> list:
    """保留 system 消息，从最旧的非 system 消息开始丢弃，直到总长度不超限。"""
    total = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)
    if total <= max_chars:
        return messages
    system = [m for m in messages if m["role"] == "system"]
    rest = [m for m in messages if m["role"] != "system"]
    while len(rest) > 2 and total > max_chars:
        dropped = rest.pop(0)
        total -= len(json.dumps(dropped, ensure_ascii=False))
        while rest and rest[0]["role"] == "tool":  # 避免留下孤立的 tool 结果
            dropped = rest.pop(0)
            total -= len(json.dumps(dropped, ensure_ascii=False))
    return system + rest


SPINNER_FRAMES = ["·", "✢", "✳", "✶", "✻", "✽"]
SPINNER_VERBS = ["思考中", "分析中", "推敲中", "琢磨中", "整理思路中", "推理中"]


class Spinner:
    """Claude Code 风格的等待动画：橙色旋转星芒 + 轮换动词 + 已用时间。

    只在终端（TTY）且未设置 NO_COLOR 时启用，重定向输出时自动静默。
    """

    def __init__(self):
        self.enabled = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        self._stop_event = threading.Event()
        self._thread = None
        self._t0 = 0.0

    def start(self) -> None:
        if not self.enabled or self._thread is not None:
            return
        self._t0 = time.time()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        i = 0
        while not self._stop_event.is_set():
            elapsed = time.time() - self._t0
            frame = SPINNER_FRAMES[i % len(SPINNER_FRAMES)]
            verb = SPINNER_VERBS[int(elapsed // 3) % len(SPINNER_VERBS)]
            text = f"  {frame} {verb}… ({int(elapsed)}s · Ctrl+C 中断)"
            sys.stdout.write("\r\033[K" + _paint(text, (217, 119, 87)))
            sys.stdout.flush()
            i += 1
            self._stop_event.wait(0.12)

    def stop(self) -> None:
        if self._thread is None:
            return
        self._stop_event.set()
        self._thread.join(timeout=1)
        self._thread = None
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()


class ThinkStripper:
    """过滤模型输出中的  thinking... 内容，兼容标签被拆到多个流式分片的情况。"""

    OPEN = chr(60) + "think" + chr(62)
    CLOSE = chr(60) + "/think" + chr(62)

    def __init__(self):
        self.inside = False
        self.pending = ""

    def feed(self, text: str) -> str:
        buf = self.pending + text
        self.pending = ""
        out, i = [], 0
        while i < len(buf):
            if not self.inside:
                j = buf.find(self.OPEN, i)
                if j == -1:
                    keep = self._partial_tail(buf, self.OPEN)
                    out.append(buf[i:len(buf) - keep] if keep else buf[i:])
                    self.pending = buf[len(buf) - keep:] if keep else ""
                    break
                out.append(buf[i:j])
                self.inside = True
                i = j + len(self.OPEN)
            else:
                j = buf.find(self.CLOSE, i)
                if j == -1:
                    keep = self._partial_tail(buf, self.CLOSE)
                    self.pending = buf[len(buf) - keep:] if keep else ""
                    break
                self.inside = False
                i = j + len(self.CLOSE)
        return "".join(out)

    @staticmethod
    def _partial_tail(buf: str, tag: str) -> int:
        for k in range(min(len(tag) - 1, len(buf)), 0, -1):
            if buf.endswith(tag[:k]):
                return k
        return 0

    def flush(self) -> str:
        rest = "" if self.inside else self.pending
        self.pending = ""
        return rest


# ---------------------------------------------------------------- 主循环
def run_task(agent: "Agent", user_input: str) -> None:
    # 输入里可直接写 /think 或 /no_think，临时切换思考模式
    think = bool(agent.cfg.get("think", False))
    for tag, value in (("/no_think", False), ("/think", True)):
        if tag in user_input:
            think = value
            user_input = user_input.replace(tag, "").strip()
    if not user_input:
        return
    messages = agent.messages
    messages.append({"role": "user", "content": user_input})
    options = {"temperature": agent.cfg["temperature"], "think": think}

    for step in range(1, agent.cfg["max_steps"] + 1):
        agent.messages = trim_history(messages, agent.cfg["max_history_chars"])
        messages = agent.messages

        text_parts, calls = [], []
        stripper = ThinkStripper()
        spinner = Spinner()
        spinner.start()
        reasoning_started = False
        try:
            for kind, val in agent.client.chat_stream(messages, agent.tools.SCHEMAS, options):
                spinner.stop()
                if kind == "text":
                    visible = stripper.feed(val)
                    if visible:
                        print(visible, end="", flush=True)
                        text_parts.append(visible)
                elif kind == "reasoning":
                    if not reasoning_started:
                        reasoning_started = True
                        print(_paint("✻ ", (217, 119, 87)), end="", flush=True)
                    print(f"\033[90m{val}\033[0m", end="", flush=True)  # 思考过程用灰色显示，不存入历史
                else:
                    calls.extend(val)
            tail = stripper.flush()
            if tail:
                print(tail, end="", flush=True)
                text_parts.append(tail)
        except KeyboardInterrupt:
            spinner.stop()
            print("\n[已中断本轮生成]")
            return
        except Exception as e:  # noqa: BLE001
            spinner.stop()
            print(f"\n请求模型失败：{e}")
            return
        print()  # 换行

        assistant_msg = {"role": "assistant", "content": "".join(text_parts)}
        if not calls:
            messages.append(assistant_msg)
            return

        # 统一工具调用格式：补全 id / type，arguments 解析成 dict
        for i, call in enumerate(calls):
            fn = call.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            call["id"] = call.get("id") or f"call_{step}_{i}"
            call["type"] = "function"
            call["function"] = {"name": fn.get("name", ""), "arguments": args if isinstance(args, dict) else {}}

        assistant_msg["tool_calls"] = calls
        messages.append(assistant_msg)

        for call in calls:
            name = call["function"]["name"]
            args = call["function"]["arguments"]
            print(f"\033[36m🔧 {name}({json.dumps(args, ensure_ascii=False)[:200]})\033[0m")
            t0 = time.time()
            result = agent.tools.dispatch(name, args)
            elapsed = time.time() - t0
            preview = result.replace("\n", " ")[:160]
            print(f"   ↳ {preview}{'…' if len(result) > 160 else ''} ({elapsed:.1f}s)")
            messages.append(tool_result_message(name, result, call["id"]))

    print(f"\n⚠️ 已达到最大步数 {agent.cfg['max_steps']}，停止。可以输入“继续”让我接着做。")


class Agent:
    def __init__(self, cfg: dict, workdir: str, auto_yes: bool):
        self.cfg = cfg
        self.workdir = str(Path(workdir).resolve())
        self.client = make_client(cfg, cfg["model"])
        self.tools = ToolBox(self.workdir, approve_shell=cfg.get("approve_shell", True), auto_yes=auto_yes)
        prompt = (SYSTEM_PROMPT
                  .replace("{workdir}", self.workdir)
                  .replace("{env_summary}", detect_system_summary())
                  + self._dir_summary())
        self.messages = [{"role": "system", "content": prompt}]

    def _dir_summary(self) -> str:
        """列出工作目录下真实存在的文件夹名，避免小模型写错目录名（如把“桌面”写成别的）。"""
        try:
            dirs = sorted(c.name + "/" for c in self.tools.root.iterdir() if c.is_dir() and not c.name.startswith("."))
        except OSError:
            return ""
        if not dirs:
            return ""
        shown = "、".join(dirs[:18])
        more = f" 等 {len(dirs)} 个" if len(dirs) > 18 else ""
        return f"\n工作目录下已有的文件夹：{shown}{more}。路径不确定时先用 list_dir 查看，必须使用这里真实存在的目录名。"

    def set_model(self, model: str) -> None:
        self.cfg["model"] = model
        self.client = make_client(self.cfg, model)

    def reset(self) -> None:
        self.messages = self.messages[:1]


BANNER_ART = [
    "            █",
    "            ▀",
    "█   █ ▟█▙  ██   ▟█▟▌▐▌ ▐▌ ▟█▙",
    "▜ █ ▛▐▙▄▟▌  █  ▐▛ ▜▌▐▌ ▐▌▐▛ ▜▌",
    "▐▙█▟▌▐▛▀▀▘  █  ▐▌ ▐▌▐▌ ▐▌▐▌ ▐▌",
    "▝█ █▘▝█▄▄▌▗▄█▄▖▝█▄█▌▐▙▄█▌▝█▄█▘",
    " ▀ ▀  ▝▀▀ ▝▀▀▀▘ ▞▀▐▌ ▀▀▝▘ ▝▀▘",
    "                ▜█▛▘",
]


def _paint(text: str, rgb, bold: bool = False) -> str:
    """终端真彩色着色；非终端或设置了 NO_COLOR 时原样返回。"""
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return text
    code = f"\033[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m"
    return ("\033[1m" + code if bold else code) + text + "\033[0m"


def print_banner(agent: "Agent") -> None:
    t, cream, dim = (217, 119, 87), (240, 238, 230), (150, 146, 138)
    print()
    print("  " + _paint("✻ ", t, True) + _paint("weiguo-agent", cream, True) + _paint("  ·  local AI agent", dim))
    print()
    for line in BANNER_ART:
        print("  " + _paint(line, t))
    print()
    print("  " + _paint(f"模型: {agent.client.model} ({agent.client.provider})  ·  工作目录: {agent.workdir}", dim))
    print("  " + _paint("输入任务开始对话，/help 查看命令，Ctrl+C 中断生成。", dim))
    print()


HELP = """可用命令：
  /help       显示帮助
  /reset      清空对话历史
  /think      切换思考模式（开启后显示推理过程）
  /model X    切换模型：本地如 qwen3:1.7b / qwen3:4b，云端如 deepseek-chat / deepseek-reasoner
  /key X      设置 DeepSeek API Key（保存到 config.json，权限 600）
  /exit       退出"""


def interactive(agent: Agent) -> None:
    print_banner(agent)
    while True:
        try:
            user_input = input("\033[1;32m你 >\033[0m ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见！")
            return
        if not user_input:
            continue
        if user_input in ("/exit", "/quit", "exit", "quit"):
            print("再见！")
            return
        if user_input == "/help":
            print(HELP)
            continue
        if user_input == "/reset":
            agent.reset()
            print("对话历史已清空。")
            continue
        if user_input == "/think":
            agent.cfg["think"] = not agent.cfg.get("think", False)
            print(f"思考模式：{'开启' if agent.cfg['think'] else '关闭'}")
            continue
        if user_input.startswith("/model "):
            new_model = user_input.split(maxsplit=1)[1].strip()
            agent.set_model(new_model)
            print(f"已切换模型：{new_model}（{agent.client.provider}）")
            if not agent.client.ensure_ready():
                print("（仍可继续，但该模型暂时不可用）")
            continue
        if user_input.startswith("/key "):
            key = user_input.split(maxsplit=1)[1].strip()
            agent.cfg["deepseek_api_key"] = key
            os.environ["DEEPSEEK_API_KEY"] = key
            save_config(agent.cfg)
            if agent.client.provider == "deepseek":
                agent.set_model(agent.cfg["model"])
            print("DeepSeek API Key 已保存（config.json，权限 600）。")
            continue
        run_task(agent, user_input)
        print()


def main() -> int:
    parser = argparse.ArgumentParser(description="weiguo-agent：本地模型 / DeepSeek AI Agent")
    parser.add_argument("task", nargs="*", help="单次任务；不填则进入交互模式")
    parser.add_argument("--workdir", default=".", help="agent 的工作目录（默认当前目录）")
    parser.add_argument("--model", help="模型名：本地模型（如 qwen3:1.7b）或 deepseek-chat / deepseek-reasoner")
    parser.add_argument("--host", help="覆盖配置里的 Ollama 地址")
    parser.add_argument("--key", help="DeepSeek API Key（也可用环境变量 DEEPSEEK_API_KEY 或 .env 文件）")
    parser.add_argument("--yes", action="store_true", help="自动允许执行 shell 命令（危险，慎用）")
    parser.add_argument("--no-approve", action="store_true", help="完全不询问，但拒绝所有 shell 命令")
    args = parser.parse_args()

    load_dotenv(ENV_PATH)
    cfg = load_config()
    if args.model:
        cfg["model"] = args.model
    if args.host:
        cfg["host"] = args.host
    if args.key:
        cfg["deepseek_api_key"] = args.key
        os.environ["DEEPSEEK_API_KEY"] = args.key
    if args.no_approve:
        cfg["approve_shell"] = False

    agent = Agent(cfg, args.workdir, auto_yes=args.yes)
    if not agent.client.ensure_ready():
        return 1

    task = " ".join(args.task).strip()
    if task:
        run_task(agent, task)
        return 0
    interactive(agent)
    return 0


if __name__ == "__main__":
    sys.exit(main())
