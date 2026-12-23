"""Agent 可调用的本地工具。

每个工具 = 一个 Python 函数 + 一份 JSON Schema（给模型看）。
所有文件路径都被限制在工作目录（workdir）内，防止模型乱跑。
"""

import json
import os
import platform
import pwd
import re
import shutil
import subprocess
import time
from pathlib import Path

MAX_OUTPUT = 4000  # 单次工具返回给模型的最大字符数

# 支持的浏览器可执行文件（按优先级）
BROWSERS = (
    "firefox-esr", "firefox", "google-chrome", "google-chrome-stable",
    "chromium", "chromium-browser", "microsoft-edge", "brave-browser",
)


def _desktop_user():
    """找到当前图形桌面所属的用户 (user, home, runtime_dir)；找不到返回 None。"""
    auth = os.environ.get("XAUTHORITY", "")
    m = re.search(r"/run/user/(\d+)/", auth)
    candidates = [int(m.group(1))] if m else []
    run_root = Path("/run/user")
    if run_root.is_dir():
        candidates += [int(p.name) for p in sorted(run_root.iterdir()) if p.name.isdigit()]
    seen = set()
    for uid in candidates:
        if uid == 0 or uid in seen:
            continue
        seen.add(uid)
        runtime = run_root / str(uid)
        if not (runtime / "bus").exists() and not list(runtime.glob("wayland-*")):
            continue
        try:
            pw = pwd.getpwuid(uid)
        except KeyError:
            continue
        return pw.pw_name, pw.pw_dir, runtime
    return None


def _truncate(text: str, limit: int = MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    head = text[: int(limit * 0.7)]
    tail = text[-int(limit * 0.2):]
    return f"{head}\n\n... [中间省略 {len(text) - len(head) - len(tail)} 字符] ...\n\n{tail}"


# ---------------------------------------------------------------- Linux 发行版探测
DISTRO_FAMILIES = {
    "ubuntu": "debian", "debian": "debian", "linuxmint": "debian", "pop": "debian",
    "kali": "debian", "raspbian": "debian", "elementary": "debian", "zorin": "debian",
    "deepin": "debian", "devuan": "debian", "mx": "debian",
    "fedora": "rhel", "rhel": "rhel", "centos": "rhel", "rocky": "rhel",
    "almalinux": "rhel", "ol": "rhel", "amzn": "rhel", "scientific": "rhel",
    "arch": "arch", "manjaro": "arch", "endeavouros": "arch", "garuda": "arch",
    "artix": "arch", "cachyos": "arch",
    "opensuse": "suse", "opensuse-leap": "suse", "opensuse-tumbleweed": "suse", "sles": "suse", "suse": "suse",
    "alpine": "alpine", "gentoo": "gentoo", "void": "void", "nixos": "nixos",
    "solus": "solus", "clear-linux-os": "clear", "clear": "clear",
}

ALL_NATIVE_PM = ("apt", "apt-get", "dnf", "yum", "pacman", "zypper", "apk",
                 "emerge", "xbps-install", "nix-env", "eopkg", "swupd")
FAMILY_PREFERRED_PM = {
    "debian": ("apt", "apt-get"),
    "rhel": ("dnf", "yum"),
    "arch": ("pacman",),
    "suse": ("zypper",),
    "alpine": ("apk",),
    "gentoo": ("emerge",),
    "void": ("xbps-install",),
    "nixos": ("nix-env",),
    "solus": ("eopkg",),
    "clear": ("swupd",),
}

FAMILY_INSTALL_HINT = {
    "debian": "apt（先 apt-cache policy <包名> 确认候选版本；chromium-browser 等在 Ubuntu 可能只是 snap 过渡包）",
    "rhel": "dnf（或 yum）",
    "arch": "pacman（先 pacman -Ss <关键词>，再用 pacman -S <包名>）",
    "suse": "zypper（zypper search / zypper install <包名>）",
    "alpine": "apk（apk add <包名>）",
    "gentoo": "emerge <包名>",
    "void": "xbps-install -S <包名>",
    "nixos": "nix-env -iA nixos.<包名>（或修改 configuration.nix）",
    "solus": "eopkg install <包名>",
    "clear": "swupd bundle-add <包名>",
}


def _parse_os_release() -> dict:
    """读取 /etc/os-release（或 /usr/lib/os-release），返回字段字典。"""
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        if not os.path.isfile(path):
            continue
        data = {}
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            data[key.strip()] = value.replace('\\"', '"').replace("\\'", "'")
        if data:
            return data
    # 极老系统没有 os-release 时的兜底
    if os.path.isfile("/etc/debian_version"):
        return {"ID": "debian", "NAME": "Debian"}
    if os.path.isfile("/etc/redhat-release"):
        try:
            return {"ID": "rhel", "NAME": Path("/etc/redhat-release").read_text(encoding="utf-8", errors="replace").strip()}
        except OSError:
            pass
    return {}


def _distro_family(osr: dict) -> str:
    id_ = osr.get("ID", "").lower()
    like = osr.get("ID_LIKE", "").lower().split()
    for token in [id_] + like:
        if token in DISTRO_FAMILIES:
            return DISTRO_FAMILIES[token]
    for token in [id_] + like:
        for key, family in (("debian", "debian"), ("ubuntu", "debian"), ("rhel", "rhel"),
                            ("fedora", "rhel"), ("centos", "rhel"), ("suse", "suse"),
                            ("arch", "arch"), ("alpine", "alpine"), ("gentoo", "gentoo"),
                            ("nixos", "nixos"), ("void", "void")):
            if key in token:
                return family
    return "unknown"


def _flatpak_has_flathub() -> bool:
    if not shutil.which("flatpak"):
        return False
    try:
        proc = subprocess.run(["flatpak", "remotes", "--columns=name"],
                              stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=3, errors="replace")
        return "flathub" in (proc.stdout + proc.stderr).lower()
    except Exception:  # noqa: BLE001
        return False


def _sudo_state() -> str:
    if os.geteuid() == 0:
        return "root"
    if not shutil.which("sudo"):
        return "no_sudo"
    try:
        proc = subprocess.run(["sudo", "-n", "true"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        return "passwordless" if proc.returncode == 0 else "needs_password"
    except Exception:  # noqa: BLE001
        return "needs_password"


def _install_guidance(info: dict) -> str:
    family = info["distro"]["family"]
    pms = info["package_managers"]
    native = pms.get("native_preferred") or pms.get("native_all") or []
    universal = pms["universal"]
    parts = []
    if family in FAMILY_INSTALL_HINT:
        parts.append("系统原生方式：" + FAMILY_INSTALL_HINT[family])
    elif native:
        parts.append("可用系统包管理器：" + "、".join(native))
    else:
        parts.append("未检测到常见系统包管理器")
    if "flatpak" in universal:
        if info.get("flathub"):
            parts.append("通用方式：flatpak（flatpak search <关键词> / flatpak list --app，安装用 flatpak install -y flathub <应用ID>，普通用户可加 --user）")
        else:
            parts.append("通用方式：flatpak（尚未配置 flathub 源，需先 flatpak remote-add --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo）")
    if "snap" in universal:
        parts.append("也可用 snap（snap find / snap install）")
    privilege = info["privilege"]
    if privilege == "root":
        parts.append("当前以 root 运行，可直接执行安装命令（不需要 sudo）")
    elif privilege == "passwordless":
        parts.append("当前用户可使用免密 sudo")
    elif privilege == "needs_password" or privilege == "no_sudo":
        parts.append("当前是普通用户且 sudo 需要密码/不可用：不要在 run_shell 里自动执行 sudo 命令（会卡在密码提示），优先用无需 root 的 flatpak --user 等方式，否则把命令告诉用户手动执行")
    return "；".join(parts)


def detect_system() -> dict:
    """探测当前系统发行版、可用包管理器、权限以及推荐安装方式。"""
    system = platform.system()
    osr = _parse_os_release() if system == "Linux" else {}
    family = _distro_family(osr) if osr else "unknown"
    id_ = osr.get("ID", "").lower()
    native_all = [m for m in ALL_NATIVE_PM if shutil.which(m)]
    native_preferred = [m for m in FAMILY_PREFERRED_PM.get(family, ()) if shutil.which(m)]
    universal = [m for m in ("flatpak", "snap") if shutil.which(m)]
    try:
        user = pwd.getpwuid(os.geteuid()).pw_name
    except Exception:  # noqa: BLE001
        user = os.environ.get("USER", "")
    info = {
        "system": system,
        "kernel": platform.release(),
        "arch": platform.machine(),
        "distro": {
            "id": id_,
            "name": osr.get("NAME", ""),
            "version": osr.get("VERSION_ID", ""),
            "codename": osr.get("VERSION_CODENAME", ""),
            "pretty_name": osr.get("PRETTY_NAME", ""),
            "like": osr.get("ID_LIKE", ""),
            "family": family,
        },
        "package_managers": {
            "native_preferred": native_preferred,
            "native_all": native_all,
            "universal": universal,
        },
        "flatpak": shutil.which("flatpak") is not None and "flatpak" in universal,
        "flathub": _flatpak_has_flathub() if "flatpak" in universal else False,
        "user": user,
        "uid": os.geteuid() if hasattr(os, "geteuid") else None,
        "privilege": _sudo_state() if hasattr(os, "geteuid") else "unknown",
        "display": bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
    }
    info["install_guidance"] = _install_guidance(info)
    return info


def detect_system_summary() -> str:
    """生成供 system prompt 使用的简短探测结果。"""
    info = detect_system()
    d = info["distro"]
    name = d.get("pretty_name") or d.get("name") or info.get("system") or "未知系统"
    detail = []
    if d.get("id"):
        detail.append(f"ID={d['id']}")
    if d.get("version"):
        detail.append(f"版本={d['version']}")
    if d.get("codename"):
        detail.append(f"代号={d['codename']}")
    if d.get("family"):
        detail.append(f"家族={d['family']}")
    if info.get("kernel"):
        detail.append(f"内核={info['kernel']}")
    if info.get("arch"):
        detail.append(f"架构={info['arch']}")
    pms = info["package_managers"]
    native = pms.get("native_preferred") or pms.get("native_all") or []
    universal = pms.get("universal") or []
    flatpak_note = ""
    if "flatpak" in universal:
        flatpak_note = "（已配置 flathub 源）" if info.get("flathub") else "（未配置 flathub 源）"
    pm_text = "原生=" + ("、".join(native) if native else "无")
    pm_text += "；通用=" + ("、".join(universal) if universal else "无") + flatpak_note
    priv_map = {
        "root": "以 root 运行（无需 sudo）",
        "passwordless": f"用户 {info.get('user', '')}，sudo 免密可用",
        "needs_password": f"用户 {info.get('user', '')}，sudo 需要密码（不要自动执行 sudo 命令）",
        "no_sudo": f"用户 {info.get('user', '')}，没有 sudo（不要尝试 sudo，优先无需 root 的方式）",
    }
    privilege = priv_map.get(info.get("privilege", ""), info.get("privilege", ""))
    return (
        "本机环境（启动时自动探测）：" + name
        + ("（" + "，".join(detail) + "）" if detail else "")
        + "\n可用包管理器：" + pm_text
        + "\n当前用户与权限：" + privilege
        + "\n软件安装指引：" + info.get("install_guidance", "")
    )


class ToolBox:
    def __init__(self, workdir: str, approve_shell: bool = True, auto_yes: bool = False):
        self.root = Path(workdir).resolve()
        self.approve_shell = approve_shell
        self.auto_yes = auto_yes

    # ---------- 路径安全 ----------
    def _resolve(self, path: str) -> Path:
        p = (self.root / path).expanduser()
        # 英文 Desktop 别名 → 实际桌面目录（中文系统里叫“桌面”）
        try:
            rel_parts = list(p.relative_to(self.root).parts)
            if (rel_parts and rel_parts[0].lower() == "desktop"
                    and not (self.root / "Desktop").exists() and (self.root / "桌面").is_dir()):
                rel_parts[0] = "桌面"
                p = self.root.joinpath(*rel_parts)
        except ValueError:
            pass
        p = p.resolve()
        if self.root != p and self.root not in p.parents:
            raise ValueError(f"路径越界：{path} 不在工作目录 {self.root} 内")
        return p

    # ---------- 工具实现 ----------
    def read_file(self, path: str, start_line: int = 1, max_lines: int = 400) -> str:
        p = self._resolve(path)
        if not p.is_file():
            return f"错误：文件不存在 {path}"
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            return f"读取失败：{e}"
        lines = text.splitlines()
        start = max(1, int(start_line))
        chunk = lines[start - 1: start - 1 + int(max_lines)]
        numbered = "\n".join(f"{start + i:>5}| {ln}" for i, ln in enumerate(chunk))
        more = "" if start - 1 + len(chunk) >= len(lines) else f"\n（还有 {len(lines) - (start - 1 + len(chunk))} 行，可用 start_line 继续读）"
        return _truncate(numbered + more)

    def write_file(self, path: str, content: str) -> str:
        p = self._resolve(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        existed = p.exists()
        p.write_text(content, encoding="utf-8")
        return f"{'覆盖' if existed else '创建'}成功：{path}（{len(content)} 字符）"

    def edit_file(self, path: str, old_text: str, new_text: str) -> str:
        p = self._resolve(path)
        if not p.is_file():
            return f"错误：文件不存在 {path}"
        text = p.read_text(encoding="utf-8")
        count = text.count(old_text)
        if count == 0:
            return "错误：未找到要替换的原文（old_text 必须与文件内容完全一致）"
        if count > 1:
            return f"错误：old_text 出现了 {count} 次，请提供更多上下文使其唯一"
        p.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")
        return f"修改成功：{path}"

    def make_dir(self, path: str) -> str:
        p = self._resolve(path)
        p.mkdir(parents=True, exist_ok=True)
        return f"目录已创建：{path}"

    def list_dir(self, path: str = ".") -> str:
        p = self._resolve(path)
        if not p.is_dir():
            return f"错误：目录不存在 {path}"
        entries = []
        for child in sorted(p.iterdir(), key=lambda c: (c.is_file(), c.name)):
            if child.name.startswith(".") and child.name not in (".env",):
                continue
            if child.is_dir():
                entries.append(f"{child.name}/")
            else:
                try:
                    size = child.stat().st_size
                except OSError:
                    size = -1
                entries.append(f"{child.name}  ({size} B)")
        if not entries:
            return f"目录 {path} 为空"
        return _truncate("\n".join(entries))

    def system_info(self) -> str:
        return json.dumps(detect_system(), ensure_ascii=False, indent=2)

    def run_shell(self, command: str, timeout: int = 60) -> str:
        if self.approve_shell and not self.auto_yes:
            print(f"\n\033[33m⚡ 即将执行命令：\033[0m\n  {command}")
            try:
                answer = input("  允许执行？[y/N/a=全部允许] ").strip().lower()
            except EOFError:
                answer = "n"
            if answer == "a":
                self.auto_yes = True
            elif answer != "y":
                return "用户拒绝执行该命令。"
        try:
            proc = subprocess.run(
                command, shell=True, cwd=str(self.root), capture_output=True,
                text=True, timeout=int(timeout), errors="replace",
            )
        except subprocess.TimeoutExpired:
            return f"命令超时（>{timeout}s）：{command}"
        out = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
        if not out.strip():
            out = "(无输出)"
        return _truncate(f"exit_code={proc.returncode}\n{out}")

    def _browser_launch(self):
        """返回 (命令列表, 环境变量, 错误信息)。root 运行时自动切回图形桌面用户。"""
        browser = next((shutil.which(b) for b in BROWSERS if shutil.which(b)), None)
        if not browser:
            return None, None, "未找到可用的浏览器程序（firefox / firefox-esr / chrome / chromium 等）"
        if os.geteuid() != 0:
            env = None  # 继承当前环境
            if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                return None, None, "当前会话没有 DISPLAY / WAYLAND_DISPLAY（不是图形桌面环境）"
            return [browser], env, ""

        target = _desktop_user()
        if target is None:
            return None, None, "当前以 root 运行，且未找到图形桌面会话（无法连接到用户的显示器）"
        user, home, runtime = target
        env = {
            "HOME": home,
            "USER": user,
            "LOGNAME": user,
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "XDG_RUNTIME_DIR": str(runtime),
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime / 'bus'}",
            "XDG_CURRENT_DESKTOP": "KDE",
            "KDE_FULL_SESSION": "true",
            "KDE_SESSION_VERSION": "5",
            "DESKTOP_SESSION": "plasmawayland",
            "DISPLAY": os.environ.get("DISPLAY") or ":0",
        }
        auth = os.environ.get("XAUTHORITY", "")
        if not (auth and Path(auth).exists()):
            found = sorted(runtime.glob("xauth_*")) + [runtime / "Xauthority"]
            auth = next((str(p) for p in found if p.exists()), "")
        if auth:
            env["XAUTHORITY"] = auth
        wayland = sorted(runtime.glob("wayland-*"))
        if wayland:
            env["WAYLAND_DISPLAY"] = wayland[0].name
        runuser = shutil.which("runuser") or ("/usr/sbin/runuser" if Path("/usr/sbin/runuser").exists() else None)
        if not runuser:
            return None, None, "当前以 root 运行，缺少 runuser，无法切换到桌面用户启动浏览器"
        cmd = [runuser, "-u", user, "--", "/usr/bin/env", "-i"]
        cmd += [f"{k}={v}" for k, v in env.items()]
        cmd.append(browser)
        return cmd, None, ""

    def open_url(self, url: str = "") -> str:
        url = (url or "").strip() or "about:newtab"
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url) and not url.startswith("about:"):
            url = "https://" + url
        if not re.match(r"^(https?://|about:)", url):
            return f"错误：只支持打开 http/https 链接：{url}"
        cmd, env, err = self._browser_launch()
        if err:
            return f"无法打开浏览器：{err}"
        try:
            proc = subprocess.Popen(
                cmd + [url], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
            )
        except OSError as e:
            return f"打开浏览器失败：{e}"
        try:
            code = proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            code = None  # 进程仍在运行 = 浏览器已启动
        if code not in (None, 0):
            return f"打开浏览器失败（退出码 {code}），请确认桌面环境正常、防火墙或显示权限无异常"
        return f"已在浏览器中打开：{url}"

    # ---------- 给模型的 Schema ----------
    SCHEMAS = [
        {
            "type": "function",
            "function": {
                "name": "list_dir",
                "description": "列出目录内容",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string", "description": "目录路径，默认 ."}},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "make_dir",
                "description": "创建目录（含父目录，已存在不报错）",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string", "description": "目录路径"}},
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "读取文本文件，返回带行号的内容",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "文件路径"},
                        "start_line": {"type": "integer", "description": "起始行号，默认 1"},
                        "max_lines": {"type": "integer", "description": "最多读取行数，默认 400"},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "write_file",
                "description": "创建或覆盖文本文件",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "文件路径"},
                        "content": {"type": "string", "description": "完整文件内容"},
                    },
                    "required": ["path", "content"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "edit_file",
                "description": "精确替换文件中的一处文本",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "文件路径"},
                        "old_text": {"type": "string", "description": "被替换的原文，须与文件完全一致且唯一"},
                        "new_text": {"type": "string", "description": "新文本"},
                    },
                    "required": ["path", "old_text", "new_text"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "system_info",
                "description": "探测当前 Linux 发行版（/etc/os-release）、内核架构、可用包管理器（apt/dnf/pacman/zypper/apk/flatpak/snap 等）、当前权限和推荐的软件安装方式；不确定系统或安装方式时先调用",
                "parameters": {
                    "type": "object",
                    "properties": {},
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "run_shell",
                "description": "在用户电脑上执行任意 shell 命令并返回输出（stdout/stderr 和 exit_code）。可用于查看系统信息、运行程序/测试/脚本，以及安装、卸载、更新软件（apt / flatpak / 官方源等）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "description": "要执行的命令"},
                        "timeout": {"type": "integer", "description": "超时秒数，默认 60"},
                    },
                    "required": ["command"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "open_url",
                "description": "在桌面浏览器中打开网址（用户说“打开浏览器”“打开网页”“访问某链接”时用这个，不要用 run_shell 启动浏览器）",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "要打开的网址，如 https://example.com；留空则打开新标签页"},
                    },
                },
            },
        },
    ]

    def dispatch(self, name: str, args: dict) -> str:
        funcs = {
            "list_dir": self.list_dir,
            "make_dir": self.make_dir,
            "read_file": self.read_file,
            "write_file": self.write_file,
            "edit_file": self.edit_file,
            "system_info": self.system_info,
            "run_shell": self.run_shell,
            "open_url": self.open_url,
        }
        fn = funcs.get(name)
        if fn is None:
            return f"错误：未知工具 {name}"
        try:
            return fn(**args)
        except TypeError as e:
            return f"错误：参数不正确 {e}"
        except Exception as e:  # noqa: BLE001
            return f"错误：{type(e).__name__}: {e}"


def tool_result_message(name: str, content: str, call_id: str = "") -> dict:
    """构造回传给模型的工具结果消息。call_id 用于 OpenAI/DeepSeek 格式的配对。"""
    msg = {"role": "tool", "tool_name": name, "content": content}
    if call_id:
        msg["tool_call_id"] = call_id
    return msg
