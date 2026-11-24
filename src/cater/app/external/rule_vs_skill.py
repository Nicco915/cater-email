"""规则库（RuleRegistry）与受控 Skill 执行器（ControlledSkillExecutor）严格分离。

**结构上禁止任何脚本/可执行代码进入 RuleRegistry**：
  - :func:`admit_declarative_rule` 是声明式受限映射的唯一入口：递归扫描
    载荷，对所有 dict 键做 ``NFKC`` 归一化（``str(k) → NFKC → strip →
    lower``，彻底拦截全角 ``ｃｏｄｅ``、带空白键、大小写变体），显式拒绝
    任何脚本/代码/可执行字段或值（``script``/``code``/``entrypoint``/
    ``command``/``shell``/``python``/``exec``/``eval``/
    ``package_sha256``/``files``/``.py``/``.sh`` 可执行路径等）；对载荷中
    **所有字符串值**（``mapping_template``/``identity_links``/
    ``applies_to``/``rejects``/``description``/``test_source`` 等全部字段，
    **Grok v4 F5 封口起含 ``reason``/``actor`` 全部落库参数**）
    经 NFKC 归一化并**剔除全部零宽/格式/控制字符**（``unicodedata``
    分类 ``Cf``/``Cc`` 及 ``\\u200b-\\u200f``/``\\u202a-\\u202e``/
    ``\\u2060-\\u206f``/``\\ufeff``，**保留 ``\\n``/``\\r``/``\\t`` 供
    AST 语法解析**，封堵 ``__imp\\u200bort__`` 式插入）
    后执行**双层拦截**：① **Python AST 结构检查（Grok v5 F5 最终
    封口：默认拒绝 fail-closed）**（对原文与 ``text.strip()`` 分别
    尝试 ``ast.parse(mode="eval"/"exec")``：解析成功且出现
    ``Import``/``ImportFrom``/``Lambda``/``FunctionDef``/
    ``AsyncFunctionDef``/``ClassDef``/``With``/``For``/``While``/``Try``/
    ``Raise``/``Global``/``Nonlocal`` 语句节点，或任意
    ``ast.Attribute`` 的 ``attr``/``ast.Name`` 的 ``id`` 满足 dunder
    反射 ``__*__``，或任意 ``JoinedStr``/``FormattedValue`` 内含
    ``Call``/``Subscript``/``Attribute``（``f"{os['system']('id')}"``
    类），或**其余一切** ``ast.Call``（``Subscript`` 调用
    ``os['posix_spawn'](...)``/``IfExp`` 调用/嵌套 ``Call``/
    ``Attribute`` 调用/内置调用 ``str(1)`` 等任何形式，不再按
    ``func`` 类型枚举放行），立即拒绝；唯一豁免为窄白名单：该 ``Call``
    是整个顶层唯一表达式且 ``func`` 为非内置/非危险/非 dunder 的
    ``ast.Name``、恰好 1 个位置参数、参数为整型 ``Constant``——即仅
    放行 ``"Invoice (2)"``/``"Invoice(2)"`` 类工作表编号后缀，
    ``str(1)`` 等内置调用一律拒绝）；② **正则回退检查**（先折叠
    反斜杠续行——反斜杠后
    紧跟换行/回车的续行连接一律删除（等价于
    ``re.sub(r"backslash + [CRLF]", "", text)`` 语义）
    并 NFKC/零宽清理，再匹配**结构性三类**：
    再匹配**结构性三类**：任意 dunder 魔术属性/方法
    ``__[a-zA-Z0-9_]+__``（一次性拦截 ``__import__``/``__getattribute__``/
    ``__builtins__``/``__subclasses__``/``__globals__``/``__class__``/
    ``__mro__``/``__loader__``/``__code__`` 等全部反射入口）+ 任意敏感
    模块成员访问（``os``/``sys``/``posix``/``subprocess``/``shutil``/
    ``ctypes``/``pty``/``importlib``/``runpy``/``builtins``/``pickle``/
    ``marshal``/``socket``/``urllib``/``http``/``requests``/``codecs``/
    ``operator``/``inspect``/``gc``/``signal`` 的成员调用，``\\b`` 边界
    不误伤 ``gross.weight`` 类普通词）+ 内置危险调用（``eval(``/``exec(``/
    ``compile(``/``open(``/``popen(``/``getattr(``/``setattr(``/``delattr(``/
    ``globals(``/``locals(``/``vars(``/``breakpoint(``/``input(``/``import ``/
    ``from … import``/``lambda``/``#!/``/反引号/``$(``）及 ``.py``/``.sh``/
    ``.bat``/``.ps1``/``.exe`` 可执行后缀），全部以
    ``EXECUTABLE_PAYLOAD_REJECTED`` 拒绝；校验通过后委托既有
    ``RuleRegistry.create_rule``（draft），启用必须走显式
    ``RuleRegistry.review_rule(..., action="enable")``；
  - 需要执行固定脚本/包的 skill（如合成整机固定包 ``machine-1433-
    confirmed``）进入独立的 :class:`SkillPackageRegistry` +
    :class:`ControlledSkillExecutor`：状态机 draft → reviewed → enabled →
    disabled（停用必须记录 disable_reason、replay_policy 与
    disable_category，**绝不删除旧版本或历史执行记录**）；执行前强制校验
    总开关 / 权限红线热路径 ``config.validate()`` / 包状态 / 目录全量完整
    性（磁盘文件集合与受管清单**完全相等**，清单外新增文件立即拒绝；
    遍历同步检查 ``os.walk`` 的 ``dirnames``，包内任何未登记符号链接
    目录一律 ``SKILL_PACKAGE_SYMLINK`` 拒绝）/
    受管文件全量 SHA-256 精确匹配 / 全祖先链路符号链接拒绝（包根自身、
    包内每一级相对路径组件、输入目录及内部、输出目录从根目录 ``/``
    起**每一个前缀组件**（仅豁免 macOS 系统顶层 ``/tmp``/``/var``/
    ``/etc``），均在 ``resolve()`` 之前检查，不得停在最近已存在祖先；
    **严禁 ``abspath``/``normpath`` 词法折叠，原始路径组件含 ``..`` 一律
    拒绝（Grok v3 F3 残留结构性封堵））/
    输入目录递归只读（每个
    子目录与文件 ``mode & 0o222 == 0``）+ 执行前后递归 SHA-256 防篡改 /
    输出目录独占创建；安全停用历史重放结构化类别闸：仅当
    ``disable_category in {"deprecation","superseded"}`` 且
    ``replay_policy == "allow_historical_replay"`` 且归一化
    disable_reason 不含任何安全/完整性关键词时才允许
    ``historical_replay=True``，其余一律
    ``SKILL_REPLAY_FORBIDDEN_SECURITY``；所有执行与拒绝写入
    ``external_integration_events``。

  **护栏边界（如实声明）**：``ControlledSkillExecutor`` 负责宿主侧的
  包完整性 / 白名单 / 只读输入 / 独占输出 / 结构化重放闸；**OS 级无网络
  与文件系统命名空间隔离由外层容器强制**（``--network none
  --read-only --cap-drop ALL --user 65534:65534``，A1/A3 已验证），
  不冒称 Python ``subprocess`` 自身提供网络命名空间。
"""

from __future__ import annotations

import ast
import builtins
import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

from cater.app.external.config import IntegrationConfig, IntegrationConfigError

# ---------------------------------------------------------------------------
# 可执行载荷拦截
# ---------------------------------------------------------------------------

_FORBIDDEN_FIELD_RE = re.compile(
    r"^(script|code|entrypoint|command|shell|python|exec|eval|package_sha256"
    r"|files|binary|payload_exec|run|callback|hook)$", re.IGNORECASE)
_EXECUTABLE_SUFFIXES = (".py", ".sh", ".exe", ".bat", ".cmd", ".ps1",
                        ".com", ".dll", ".so")
_PATH_LIKE_FIELD_RE = re.compile(
    r"(path|file|dir|root|entry|script|command)", re.IGNORECASE)

# 字符串值中的可执行代码模式（对 NFKC 归一化 + 零宽/控制字符剔除并折叠
# 反斜杠续行后的小写文本匹配，F5 + Grok v2/v3/v4 F5 残留封堵）。
# Grok v3 起不再逐个枚举函数名，改按三类**结构性模式**拦截，一次性堵死
# 整族执行原语与反射入口；Grok v4 起全部改为括号化变体（`\(?…\)?`），
# `(eval)(…)`/`(os).posix_spawn(…)` 等括号包裹形状同样命中。
_EXECUTABLE_VALUE_RES = (
    # 1) 任意 Python dunder 魔术属性/方法：一次性拦截 __import__ /
    #    __getattribute__ / __builtins__ / __subclasses__ / __globals__ /
    #    __class__ / __mro__ / __loader__ / __code__ 等全部反射入口。
    re.compile(r"__[a-zA-Z0-9_]+__"),
    # 2) 任意敏感模块成员访问：一次性拦截 os.posix_spawn / os.system /
    #    os.popen / sys.modules / posix.system / multiprocessing.Process
    #    等全部模块调用（\b 词边界 + 可选括号包裹，保证不误伤
    #    gross.weight 这类普通英文词）。
    re.compile(
        r"\(?\b(?:os|sys|posix|nt|subprocess|shutil|ctypes|pty|importlib|"
        r"runpy|builtins|pickle|marshal|multiprocessing|socket|urllib|"
        r"http|requests|codecs|operator|inspect|gc|signal)\b\)?"
        r"\s*\.\s*[a-zA-Z_]"),
    # 3) 内置危险调用与脚本原语（eval/exec/compile/open/popen/getattr/
    #    setattr/delattr/globals/locals/vars/dir/breakpoint/input/system/
    #    spawn/execv/execl/execvp/posix_spawn/posix_spawnp、import 语句、
    #    from-import、lambda、shebang、反引号与 $( 命令替换）。
    re.compile(r"\(?\b(?:eval|exec|compile|open|popen|getattr|setattr|"
               r"delattr|globals|locals|vars|dir|breakpoint|input|system|"
               r"spawn|execv|execl|execvp|posix_spawn|posix_spawnp)\b\)?"
               r"\s*\("),
    re.compile(r"\bimport\s"),
    re.compile(r"\bfrom\s+\S+\s+import\b"),
    re.compile(r"\blambda\b"),
    re.compile(r"#!"),
    re.compile(r"`[^`\n]*`|\$\("),
)

# ---- Grok v4 F5 封口：Python AST 结构拦截 --------------------------------
# 语句级节点：出现任意一个即判定为可执行代码（表达式值如 "Invoice (2)"
# 只会产生 Call/Name/Constant 节点，不在此列，零误伤）。
_EXECUTABLE_AST_NODES = (
    ast.Import, ast.ImportFrom, ast.Lambda, ast.FunctionDef,
    ast.AsyncFunctionDef, ast.ClassDef, ast.With, ast.For, ast.While,
    ast.Try, ast.Raise, ast.Global, ast.Nonlocal,
)

# 危险内置/执行名集合：Call 的 func 为裸 Name 且 id 命中即拒绝（一次性
# 拦截 (eval)(...)/(exec)(...)/(open)('/etc/passwd')/(getattr)(...) 等
# 括号包裹形状；普通业务词如 "Invoice (2)" 的 Name 不在集合内）。
_DANGEROUS_CALL_NAMES = frozenset({
    "eval", "exec", "compile", "open", "popen", "getattr", "setattr",
    "delattr", "globals", "locals", "vars", "dir", "breakpoint", "input",
    "system", "spawn", "execv", "execl", "execvp", "posix_spawn",
    "posix_spawnp", "__import__",
})

# Python 全部内置名（Grok v5 F5 最终封口 + Grok v6 非阻断发现闭合）：
# AST 白名单窄豁免要求调用名不得为任何内置名——``str(1)``/``type(2)``/
# ``print(1)``/``chr(...)`` 等内置调用一律 EXECUTABLE_PAYLOAD_REJECTED，
# 只有类似 ``"Invoice (2)"`` 的普通业务词 + 整型后缀才放行。
# Grok v6 闭合：集合按小写归一化存储，与 ``_is_whitelisted_sheet_suffix_call``
# 的 ``func.id.lower()`` 查询同口径——``SystemExit(1)``/``OSError(1)``/
# ``KeyboardInterrupt(1)``/``MemoryError(1)``/``Exception(1)``/
# ``Ellipsis(1)``/``NotImplemented(1)`` 等 PascalCase/大写内置名同样拒绝。
_BUILTIN_CALL_NAMES = frozenset(name.lower() for name in dir(builtins))

# dunder 反射：`__*__`（Attribute.attr 或 Name.id 整体满足即拒绝）。
_DUNDER_FULL_RE = re.compile(r"__.*__")

# 零宽/格式/控制字符（F5 残留）：unicodedata 分类 Cf/Cc 及显式区间
# （U+200B–U+200F / U+202A–U+202E / U+2060–U+206F / U+FEFF 双向覆写与
# 零宽连接等），匹配前一律剔除，封堵 "__imp​ort__" 式插入。
_INVISIBLE_CATEGORIES = frozenset({"Cf", "Cc"})
_INVISIBLE_EXTRA = frozenset(
    "\u200b\u200c\u200d\u200e\u200f"
    "\u202a\u202b\u202c\u202d\u202e"
    "\u2060\u2061\u2062\u2063\u2064\u2066\u2067\u2068\u2069"
    "\u206a\u206b\u206c\u206d\u206e\u206f\ufeff")


# 语法解析保留字符：\n / \r / \t 同样是 unicodedata 分类 Cc，但剔除它们
# 会把 ``os.\<换行>posix_spawn(...)`` 式反斜杠续行折成非法文本、使 AST
# 与续行折叠双双失效，故一律保留（其余 Cf/Cc 及零宽区间字符照常剔除）。
_STRIP_KEEP_CHARS = frozenset("\n\r\t")


def _strip_invisible(text: str) -> str:
    """剔除全部零宽/格式/控制字符（NFKC 归一化之前或之后均可调用）。

    ``\\n``/``\\r``/``\\t`` 予以保留，供 AST 语法解析与反斜杠续行折叠。"""
    return "".join(
        ch for ch in text
        if ch in _STRIP_KEEP_CHARS or (
            unicodedata.category(ch) not in _INVISIBLE_CATEGORIES
            and ch not in _INVISIBLE_EXTRA))


def _is_whitelisted_sheet_suffix_call(tree, node) -> bool:
    """Grok v5 F5 唯一豁免（窄白名单）：顶层唯一表达式的工作表编号后缀。

    仅当全部条件满足才放行该 ``ast.Call``：

      - ``node`` 是整个顶层唯一表达式（eval 模式 ``isinstance(tree,
        ast.Expression) and tree.body is node``；exec 模式
        ``len(tree.body) == 1 and isinstance(tree.body[0], ast.Expr) and
        tree.body[0].value is node``）；
      - ``node.func`` 为 ``ast.Name``，且 ``id.lower()`` 不在
        ``_DANGEROUS_CALL_NAMES``、不是 dunder（不以 ``__`` 开头结尾）、
        不在 ``_BUILTIN_CALL_NAMES``（``str(1)``/``type(2)``/
        ``print(1)``/``chr(...)`` 等内置调用一律拒绝）；
      - ``len(node.args) == 1`` 且 ``not node.keywords``；
      - ``node.args[0]`` 为 ``ast.Constant`` 且 ``type(value) is int``
        （仅允许类似 ``"Invoice (2)"`` / ``"Invoice(2)"`` 的工作表
        编号后缀；``bool`` 因 ``type(True) is bool`` 天然排除）。

    其余**一切** ``ast.Call``（``Subscript`` / ``IfExp`` / ``BoolOp`` /
    ``Lambda`` / 嵌套 ``Call`` / ``Attribute`` / f-string 内调用等任何
    形式）全部默认拒绝（fail-closed）。
    """
    if isinstance(tree, ast.Expression):
        if tree.body is not node:
            return False
    elif isinstance(tree, ast.Module):
        if not (len(tree.body) == 1
                and isinstance(tree.body[0], ast.Expr)
                and tree.body[0].value is node):
            return False
    else:
        return False
    func = node.func
    if not isinstance(func, ast.Name):
        return False
    lowered = (func.id or "").lower()
    if lowered.startswith("__") and lowered.endswith("__"):
        return False
    if lowered in _DANGEROUS_CALL_NAMES or lowered in _BUILTIN_CALL_NAMES:
        return False
    if len(node.args) != 1 or node.keywords:
        return False
    arg = node.args[0]
    return isinstance(arg, ast.Constant) and type(arg.value) is int


def _ast_executable_hit(text: str) -> bool:
    """Python AST 结构检查（Grok v5 F5 最终封口双层拦截第 ① 层）。

    对 ``text`` 与 ``text.strip()`` 分别尝试 ``ast.parse(mode="eval")``
    与 ``ast.parse(mode="exec")``；解析成功即进入**默认拒绝
    （fail-closed）**遍历，命中以下任一即拒绝：

      - 语句节点（``Import``/``ImportFrom``/``Lambda``/``FunctionDef``/
        ``AsyncFunctionDef``/``ClassDef``/``With``/``For``/``While``/
        ``Try``/``Raise``/``Global``/``Nonlocal``）；
      - 任意 ``ast.Attribute`` 的 ``attr`` 或 ``ast.Name`` 的 ``id``
        满足 dunder 反射 ``__*__``；
      - 任意 ``JoinedStr``/``FormattedValue`` 内含 ``Call``/``Subscript``/
        ``Attribute``（如 ``f"{os['system']('id')}"`` /
        ``f"{a.b}"``）；
      - **其余一切** ``ast.Call``——不再按 ``func`` 类型枚举放行，
        ``Subscript`` 调用（``os['posix_spawn'](...)`` /
        ``(os)['posix_spawnp'](...)`` / ``[os['system']][0]('id')`` /
        ``os[\n'posix_spawn'](...)``）、``IfExp`` 调用
        （``(os['system'] if 1 else None)('id')``）、嵌套 ``Call``
        （``(getattr)(os,'popen')('id')``）、``Attribute`` 调用
        （``os.posix_spawn(...)``/``''.join(...)``）、f-string 内调用、
        内置调用（``str(1)``）等全部
        ``EXECUTABLE_PAYLOAD_REJECTED``；唯一豁免为
        :func:`_is_whitelisted_sheet_suffix_call` 窄白名单
        （``"Invoice (2)"`` / ``"Invoice(2)"`` 类工作表编号后缀）。

    普通业务字符串（``"gross.weight"`` 仅普通 ``Attribute``、
    ``"parts_invoice_v1"``/``"net_amount_v2"`` 仅 ``Name``、中英文表头
    不可解析）零误伤。解析失败（SyntaxError/ValueError）不命中，交给
    正则回退层处理夹杂片段。
    """
    for candidate in (text, text.strip()):
        if not candidate:
            continue
        tree = None
        for mode in ("eval", "exec"):
            try:
                tree = ast.parse(candidate, mode=mode)
                break
            except (SyntaxError, ValueError):
                continue
        if tree is None:
            continue
        # f-string 内层节点集合：JoinedStr/FormattedValue 内含
        # Call/Subscript/Attribute 一律拒绝（如 f"{os['system']('id')}"、
        # f"{a.b}"），阻断经 f-string 表达式求值逃逸。
        fstring_inner = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                for sub in ast.walk(node):
                    fstring_inner.add(id(sub))
        for node in ast.walk(tree):
            if isinstance(node, _EXECUTABLE_AST_NODES):
                return True
            if isinstance(node, ast.Attribute) and \
                    _DUNDER_FULL_RE.fullmatch(node.attr or ""):
                return True
            if isinstance(node, ast.Name) and \
                    _DUNDER_FULL_RE.fullmatch(node.id or ""):
                return True
            if isinstance(node, (ast.Call, ast.Subscript, ast.Attribute)) \
                    and id(node) in fstring_inner:
                return True
            if isinstance(node, ast.Call) and \
                    not _is_whitelisted_sheet_suffix_call(tree, node):
                # 默认拒绝：非窄白名单的一切 Call（Subscript/IfExp/BoolOp/
                # Lambda/嵌套/Attribute/f-string 内/内置名等任何形式）。
                return True
    return False


def _fold_continuations(text: str) -> str:
    """折叠反斜杠续行（``\\`` + 换行）并做 NFKC/零宽清理（Grok v4）。

    ``os.\\<换行>posix_spawn(...)`` 折叠为 ``os.posix_spawn(...)`` 后
    进入正则回退检查，封堵续行拆词绕过。"""
    folded = re.sub(r"\\\s*[\r\n]+\s*", "", text)
    return _strip_invisible(unicodedata.normalize("NFKC", folded))


def _regex_executable_hit(text: str) -> bool:
    """正则回退检查（双层拦截第 ② 层，针对夹杂在普通文本/多行注释中
    的片段）：续行折叠 + 可执行后缀 + 结构性三类模式。"""
    folded = _fold_continuations(text)
    lower = folded.strip().lower()
    if lower.endswith(_EXECUTABLE_SUFFIXES):
        return True
    if any(pattern.search(lower) for pattern in _EXECUTABLE_VALUE_RES):
        return True
    if re.search(r"(^|[/\s])(exec|eval)\s*\(", lower):
        return True
    return False


def _normalize_key(key) -> str:
    """dict 键归一化：NFKC + 去零宽/控制字符 + 去前后空白 + 小写。

    （拦截全角/空白/大小写变体，以及零宽字符插入的键名混淆。）"""
    return _strip_invisible(unicodedata.normalize("NFKC", str(key))).strip() \
        .lower()


class A5Reject(IntegrationConfigError):
    """A5 集成拒绝（含结构化错误码）。"""


def scan_executable_payload(value, *, path: str = "") -> list:
    """递归扫描载荷，返回命中的可执行字段/值路径列表（空 = 干净）。

    F5：所有 dict 键先经 :func:`_normalize_key` 归一化再匹配禁用字段名
    （全角 ``ｃｏｄｅ``、带空格键、大小写变体一律命中）；所有字符串值
    经 NFKC 归一化并剔除零宽/格式/控制字符（保留 ``\\n``/``\\r``/
    ``\\t``）后执行**双层拦截**——① :func:`_ast_executable_hit` Python
    AST 结构检查（**Grok v5 F5 最终封口：默认拒绝 fail-closed**——
    语句节点 / dunder 反射 / f-string 内 Call·Subscript·Attribute /
    其余一切 ``ast.Call`` 全部拒绝；唯一豁免
    :func:`_is_whitelisted_sheet_suffix_call` 窄白名单：
    ``"Invoice (2)"``/``"Invoice(2)"`` 类顶层唯一表达式 + 非内置/非危险
    非 dunder ``Name`` + 单整型 ``Constant`` 参数；``Subscript``/
    ``IfExp``/嵌套/``Attribute``/内置调用等任何形式一律拒绝）
    + ② :func:`_regex_executable_hit` 续行折叠后的正则回退
    （Grok v5 F5：``os['posix_spawn'](...)``/``(os)['posix_spawnp'](...)``/
    ``[os['system']][0]('id')``/``(os['system'] if 1 else None)('id')``/
    ``os[\n'posix_spawn'](...)``/``f"{os['system']('id')}"``/
    ``(os).posix_spawn(...)``/``(eval)(...)``/
    ``os.\\<换行>posix_spawn(...)``/``multiprocessing.Process(...)`` 等
    全部形状 ``EXECUTABLE_PAYLOAD_REJECTED``；正例 ``"Invoice (2)"`` /
    ``"gross.weight"`` / ``"parts_invoice_v1"`` / 中英文表头零误伤）。
    """
    hits: list = []
    if isinstance(value, dict):
        for key, item in value.items():
            key_norm = _normalize_key(key)
            here = f"{path}.{key}" if path else str(key)
            if _FORBIDDEN_FIELD_RE.match(key_norm):
                hits.append(here)
                continue
            if isinstance(item, str) and _PATH_LIKE_FIELD_RE.search(key_norm):
                lower = _strip_invisible(unicodedata.normalize(
                    "NFKC", item)).strip().lower()
                if lower.endswith(_EXECUTABLE_SUFFIXES) or ".." in Path(
                        item.replace("\\", "/")).parts:
                    hits.append(here)
            hits.extend(scan_executable_payload(item, path=here))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            hits.extend(scan_executable_payload(
                item, path=f"{path}[{index}]"))
    elif isinstance(value, str):
        text = _strip_invisible(unicodedata.normalize("NFKC", value))
        lower = text.strip().lower()
        if lower.endswith(_EXECUTABLE_SUFFIXES):
            hits.append(path)
        elif _ast_executable_hit(text) or _regex_executable_hit(text):
            hits.append(path)
    return hits


# ---------------------------------------------------------------------------
# 声明式受限映射入口（唯一允许进入 RuleRegistry 的 A5 通道）
# ---------------------------------------------------------------------------

def admit_declarative_rule(registry, *, rule_key: str, template: dict,
                           applies_to=None, rejects=None, actor: str,
                           reason: str, name: str = "",
                           description: str = "",
                           profile_pins=None, test_source=None) -> dict:
    """声明式受限映射经可执行载荷扫描后进入既有 RuleRegistry（draft）。

    Grok v4 F5 封口：**全部落库参数**（含此前遗漏的 ``reason``/``actor``，
    二者原样进入 ``rule_reviews.reason``/``rule_reviews.actor`` 与
    ``mapping_rules.created_by``）一并纳入扫描字典——经 ``reason``/
    ``actor`` 传入的任何可执行载荷一律 ``EXECUTABLE_PAYLOAD_REJECTED``
    且 ``mapping_rules``/``rule_reviews`` 零写入。
    """
    if not str(actor or "").strip():
        raise A5Reject("ACTOR_REQUIRED", "规则登记必须提供真实 actor")
    if not str(reason or "").strip():
        raise A5Reject("REASON_REQUIRED", "规则登记必须提供可审计理由 reason")
    hits = scan_executable_payload({
        "rule_key": rule_key, "name": name, "description": description,
        "template": template, "applies_to": applies_to or {},
        "rejects": rejects or [], "profile_pins": profile_pins or {},
        "test_source": test_source, "actor": actor, "reason": reason,
    })
    if hits:
        raise A5Reject(
            "EXECUTABLE_PAYLOAD_REJECTED",
            f"规则载荷含可执行/脚本字段或值，拒绝进入 RuleRegistry：{hits}")
    return registry.create_rule(
        rule_key=rule_key, name=name or rule_key,
        mapping_template=template, applies_to=applies_to, rejects=rejects,
        profile_pins=profile_pins, test_source=test_source,
        description=description, actor=actor.strip(), role="a5-integrator",
        reason=reason.strip())


# ---------------------------------------------------------------------------
# 事件 sink（external_integration_events）
# ---------------------------------------------------------------------------

class EventSink:
    """审计事件 sink：内存 buffer + 同步落库。

    O6：默认 ``strict=True`` —— 数据库写入异常**绝不静默吞掉**，写失败显式
    抛 ``RuntimeError``（事件仍在内存 buffer 留痕），确保拒绝路径审计可靠
    落库；仅显式 ``strict=False``（如 v22 旧库诊断场景）才降级为内存留痕。
    """

    def __init__(self, db=None, *, strict: bool = True):
        self.db = db
        self.strict = strict
        self.buffer: list = []

    def write(self, *, event_type: str, external_task_id=None,
              prod_task_id=None, package_id=None, actor=None, status=None,
              code=None, detail=None, strict: bool | None = None) -> dict:
        from cater.app.util import utc_now
        event = {
            "event_type": str(event_type),
            "external_task_id": (str(external_task_id)
                                 if external_task_id is not None else None),
            "prod_task_id": (str(prod_task_id)
                             if prod_task_id is not None else None),
            "package_id": (str(package_id)
                           if package_id is not None else None),
            "actor": str(actor) if actor is not None else None,
            "status": str(status) if status is not None else None,
            "code": str(code) if code is not None else None,
            "detail_json": (json.dumps(detail, ensure_ascii=False,
                                       sort_keys=True, default=str)
                            if detail is not None else None),
            "created_at": utc_now(),
        }
        self.buffer.append(dict(event))
        if self.db is not None:
            try:
                self.db.insert(
                    "INSERT INTO external_integration_events ("
                    " event_type, external_task_id, prod_task_id, package_id,"
                    " actor, status, code, detail_json, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (event["event_type"], event["external_task_id"],
                     event["prod_task_id"], event["package_id"],
                     event["actor"], event["status"], event["code"],
                     event["detail_json"], event["created_at"]))
            except Exception as exc:
                if strict if strict is not None else self.strict:
                    raise RuntimeError(
                        f"审计事件落库失败（external_integration_events）："
                        f"{type(exc).__name__}: {exc}"
                        f"（event_type={event['event_type']}, "
                        f"code={event['code']}）") from exc
        return event


# ---------------------------------------------------------------------------
# 受控 Skill 包注册表（独立于 RuleRegistry）
# ---------------------------------------------------------------------------

SKILL_STATUSES = ("draft", "reviewed", "enabled", "disabled")
_REVIEW_ACTIONS = ("create", "review", "enable", "disable")
_PACKAGE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# 安全停用结构化类别（F3）：未显式指定或未知类别一律按安全/保守策略
# 禁止历史重放。
DISABLE_CATEGORIES = frozenset({
    "deprecation", "superseded", "security", "integrity", "tamper",
    "policy_violation",
})
# 历史重放安全放行仅限这两类。
_REPLAY_SAFE_CATEGORIES = frozenset({"deprecation", "superseded"})


class SkillPackageRegistry:
    """受控 Skill 包注册表：draft → reviewed → enabled → disabled。

    停用必须记录 disable_reason 与 replay_policy；**绝不删除旧版本或
    历史执行/审核记录**。全部状态迁移在单事务内落 skill_package_reviews。
    """

    def __init__(self, db, logger=None):
        self.db = db
        self.logger = logger

    @staticmethod
    def _decode(row) -> dict:
        item = dict(row)
        item["manifest"] = json.loads(item.pop("manifest_json") or "{}")
        return item

    def get(self, package_id: str, version: int):
        row = self.db.fetchone(
            "SELECT * FROM skill_packages WHERE package_id = ? AND version = ?",
            (str(package_id), int(version)))
        return self._decode(row) if row is not None else None

    def require(self, package_id: str, version: int) -> dict:
        package = self.get(package_id, version)
        if package is None:
            raise KeyError(f"{package_id}@{version}")
        return package

    def list(self, package_id: str | None = None,
             status: str | None = None) -> list:
        sql = "SELECT * FROM skill_packages"
        clauses, params = [], []
        if package_id:
            clauses.append("package_id = ?")
            params.append(str(package_id))
        if status:
            clauses.append("status = ?")
            params.append(str(status))
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY package_id, version"
        return [self._decode(r) for r in self.db.fetchall(sql, params)]

    def reviews(self, package_id: str, version: int) -> list:
        return [dict(r) for r in self.db.fetchall(
            "SELECT * FROM skill_package_reviews WHERE package_id = ?"
            " AND version = ? ORDER BY id", (str(package_id), int(version)))]

    def register(self, *, package_id: str, version: int, entrypoint: str,
                 files: dict, manifest: dict, actor: str, reason: str,
                 package_sha256: str | None = None) -> dict:
        """登记新包版本（draft）。files = {相对路径: sha256} 受管清单。"""
        if not _PACKAGE_ID_RE.match(str(package_id or "")):
            raise A5Reject("PACKAGE_ID_INVALID", f"包 ID 非法：{package_id!r}")
        if isinstance(version, bool) or not isinstance(version, int) \
                or version < 1:
            raise A5Reject("PACKAGE_VERSION_INVALID", "版本必须是正整数")
        if not str(actor or "").strip() or not str(reason or "").strip():
            raise A5Reject("ACTOR_REASON_REQUIRED",
                           "登记必须提供真实 actor 与可审计理由")
        if not isinstance(files, dict) or not files:
            raise A5Reject("PACKAGE_FILES_EMPTY", "受管文件清单不能为空")
        for rel, digest in files.items():
            rel_path = Path(str(rel))
            if rel_path.is_absolute() or ".." in rel_path.parts \
                    or str(rel).startswith("/"):
                raise A5Reject("PACKAGE_FILE_PATH_INVALID",
                               f"受管文件路径非法：{rel!r}")
            if not _SHA256_RE.match(str(digest or "")):
                raise A5Reject("PACKAGE_FILE_DIGEST_INVALID",
                               f"受管文件哈希非法：{rel!r}")
        entry = str(entrypoint or "").strip()
        if not entry or Path(entry).is_absolute() or ".." in Path(
                entry.replace("\\", "/")).parts:
            raise A5Reject("ENTRYPOINT_INVALID", f"入口非法：{entrypoint!r}")
        if entry not in files:
            raise A5Reject("ENTRYPOINT_NOT_MANAGED",
                           "入口必须是受管文件清单内成员（白名单）")
        manifest = dict(manifest or {})
        manifest.setdefault("handler", "builtin_copy")
        manifest["files"] = dict(files)
        manifest["entrypoint"] = entry
        if package_sha256 is None:
            package_sha256 = json.dumps(
                {"package_id": package_id, "version": version,
                 "files": files, "entrypoint": entry},
                ensure_ascii=False, sort_keys=True)
            from cater.app.util import sha256_text
            package_sha256 = sha256_text(package_sha256)
        if not _SHA256_RE.match(package_sha256):
            raise A5Reject("PACKAGE_DIGEST_INVALID", "包摘要必须是 64 位十六进制")
        if self.get(package_id, version) is not None:
            raise A5Reject("PACKAGE_VERSION_EXISTS",
                           f"包 {package_id}@{version} 已存在（版本不可变，"
                           "新版本须递增）")
        from cater.app.util import utc_now
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO skill_packages (package_id, version,"
                " package_sha256, entrypoint, manifest_json, status,"
                " disable_reason, replay_policy, created_by, created_at,"
                " updated_at) VALUES (?, ?, ?, ?, ?, 'draft', NULL, NULL,"
                " ?, ?, ?)",
                (str(package_id), int(version), package_sha256, entry,
                 json.dumps(manifest, ensure_ascii=False, sort_keys=True),
                 actor.strip(), now, now))
            self._insert_review(conn, package_id, version, "create", "draft",
                                "draft", actor, reason, None, now)
        return self.require(package_id, version)

    def review(self, *, package_id: str, version: int, action: str,
               actor: str, reason: str, replay_policy: str | None = None,
               disable_reason: str | None = None,
               disable_category: str | None = None) -> dict:
        """显式审核状态迁移：review（draft→reviewed）/ enable（reviewed→
        enabled）/ disable（任意非 disabled → disabled，必须给出
        disable_reason、replay_policy 与 disable_category）。

        ``disable_category`` 枚举：``deprecation`` / ``superseded`` /
        ``security`` / ``integrity`` / ``tamper`` / ``policy_violation``；
        未显式指定或类别未知时按安全/保守策略存储为 ``None``（执行器侧
        一律禁止历史重放，绝不 fail-open）。
        """
        if action not in ("review", "enable", "disable"):
            raise A5Reject("REVIEW_ACTION_INVALID",
                           f"仅支持 review/enable/disable：{action!r}")
        if not str(actor or "").strip() or not str(reason or "").strip():
            raise A5Reject("ACTOR_REASON_REQUIRED",
                           "审核必须提供真实 actor 与可审计理由")
        package = self.require(package_id, version)
        current = str(package["status"])
        transitions = {"review": ("draft", "reviewed"),
                       "enable": ("reviewed", "enabled"),
                       "disable": None}
        from cater.app.util import utc_now
        now = utc_now()
        if action == "disable":
            if current == "disabled":
                raise A5Reject("SKILL_ALREADY_DISABLED", "包已处于 disabled")
            if not str(disable_reason or "").strip():
                raise A5Reject("DISABLE_REASON_REQUIRED",
                               "停用必须记录 disable_reason")
            if replay_policy not in ("allow_historical_replay",
                                     "no_replay"):
                raise A5Reject("REPLAY_POLICY_INVALID",
                               "停用必须显式声明 replay_policy"
                               "（allow_historical_replay / no_replay）")
            category = str(disable_category or "").strip().lower()
            category = category if category in DISABLE_CATEGORIES else None
            new_status = "disabled"
            with self.db.transaction() as conn:
                conn.execute(
                    "UPDATE skill_packages SET status = ?, disable_reason = ?,"
                    " disable_category = ?, replay_policy = ?, updated_at = ?"
                    " WHERE package_id = ? AND version = ?",
                    (new_status, disable_reason.strip(), category,
                     replay_policy, now, str(package_id), int(version)))
                self._insert_review(conn, package_id, version, "disable",
                                    current, new_status, actor, reason,
                                    replay_policy, now)
            return self.require(package_id, version)
        need, new_status = transitions[action]
        if current != need:
            raise A5Reject(
                "SKILL_STATE_INVALID",
                f"包 {package_id}@{version} 状态为 {current}，不接受 "
                f"action={action}（需要 {need}）")
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE skill_packages SET status = ?, updated_at = ?"
                " WHERE package_id = ? AND version = ?",
                (new_status, now, str(package_id), int(version)))
            self._insert_review(conn, package_id, version, action, current,
                                new_status, actor, reason, None, now)
        return self.require(package_id, version)

    @staticmethod
    def _insert_review(conn, package_id, version, action, from_status,
                       to_status, actor, reason, replay_policy, now):
        conn.execute(
            "INSERT INTO skill_package_reviews (package_id, version, action,"
            " from_status, to_status, actor, reason, replay_policy,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (str(package_id), int(version), action, from_status, to_status,
             actor.strip(), reason.strip(), replay_policy, now))


# ---------------------------------------------------------------------------
# 受控 Skill 执行器
# ---------------------------------------------------------------------------

# 安全/完整性关键词（对归一化后的 disable_reason 匹配，F3）。
_SECURITY_DISABLE_RE = re.compile(
    r"(tamper|篡改|security|安全|malicious|恶意)", re.IGNORECASE)
_SECURITY_KEYWORDS = (
    "tamper", "integrity", "hash", "mismatch", "security", "malicious",
    "vuln", "exploit", "bypass", "corrupt",
    "篡改", "完整性", "哈希", "安全", "恶意", "漏洞", "绕过", "损坏",
)
_ZERO_WIDTH_CONTROL_RE = re.compile(
    "[\\u200b-\\u200f\\ufeff\\u2060\\u0000-\\u001f\\u007f]")


def _normalize_disable_reason(reason: str) -> str:
    """停用原因归一化：NFKC + 去零宽/控制字符 + 小写（封堵零宽插入绕过）。"""
    text = unicodedata.normalize("NFKC", str(reason or ""))
    text = _ZERO_WIDTH_CONTROL_RE.sub("", text)
    return text.lower()


# macOS 系统顶层符号链接豁免（F3 残留）：仅豁免这三个系统顶层链接，
# 路径其余任何层级的符号链接一律在 resolve 之前拒绝。
_SYSTEM_TOP_SYMLINKS = frozenset({"/tmp", "/var", "/etc"})


def full_hierarchy_symlink(path) -> str | None:
    """从根目录 ``/`` 逐级向下检查路径**每一个前缀组件**是否为符号链接。

    F3 残留 + Grok v3 F3 残留封堵（结构性）：

      - **严禁先调用 ``os.path.abspath`` / ``os.path.normpath``**——它们只
        做词法折叠，会把 ``jump/..`` 中的链接组件 ``jump`` 从待查前缀里
        删掉，而内核创建目录是**先跟随符号链接、再解释 ``..``**：检查看到
        的路径和实际创建的路径不是同一处，产物写穿到链接另一侧；
      - 因此只使用**原始路径组件**（``Path(str(path)).parts``）：若含
        ``".."`` 穿越组件，直接返回 ``".."``——调用方
        （``OUTPUT_SYMLINK`` / ``ARCHIVE_INVALID``）一律拒绝，任何受控
        路径都不允许携带 ``..``；
      - 相对路径：先检查 ``os.getcwd()`` 的全部前缀组件，再把相对路径
        的每个原始组件逐级拼接上去，逐级 ``os.path.islink(prefix)``；
      - 仅豁免 macOS 系统顶层符号链接 ``/tmp`` / ``/var`` / ``/etc``。

    必须在 ``.resolve()`` 之前调用。返回首个符号链接组件路径（或 ``..``
    穿越组件），无则 None。
    """
    raw = Path(str(path))
    parts = raw.parts
    if ".." in parts:
        # 任何受控路径不允许携带 .. 穿越组件（内核语义 != 词义折叠）。
        return ".."
    if raw.is_absolute():
        prefix = Path(raw.anchor or "/")
        comps = parts[1:] if raw.anchor else parts
    else:
        cwd = Path(os.getcwd())
        if ".." in cwd.parts:
            return str(cwd)
        prefix = Path(cwd.anchor or "/")
        for comp in cwd.parts[1:]:
            prefix = prefix / comp
            text = str(prefix)
            if text in _SYSTEM_TOP_SYMLINKS:
                continue
            if os.path.islink(prefix):
                return text
        comps = parts
    for comp in comps:
        prefix = prefix / comp
        text = str(prefix)
        if text in _SYSTEM_TOP_SYMLINKS:
            continue
        if os.path.islink(prefix):
            return text
    return None


class ControlledSkillExecutor:
    """受控 Skill 执行器：执行前强制校验链，全部执行与拒绝写入审计事件。

    护栏边界（如实声明）：本执行器负责宿主侧包完整性 / 白名单 / 只读输入
    / 独占输出 / 结构化安全重放闸；**OS 级无网络与文件系统命名空间隔离由
    外层容器强制**（``--network none --read-only --cap-drop ALL
    --user 65534:65534``，A1/A3 已验证），不冒称 Python ``subprocess``
    自身提供网络命名空间。
    """

    def __init__(self, config: IntegrationConfig, registry: SkillPackageRegistry,
                 *, events: EventSink | None = None):
        self.config = config
        self.registry = registry
        self.events = events or EventSink(registry.db)

    def _reject(self, code: str, package_id, version, actor, message: str,
                **detail):
        self.events.write(event_type="skill_execution_rejected",
                          package_id=f"{package_id}@{version}",
                          actor=actor, status="rejected", code=code,
                          detail={"reason": message, **detail})
        raise A5Reject(code, message)

    # ---- 符号链接层级检查（F3：在 resolve() 之前检查每一级组件）----

    @staticmethod
    def _symlink_in_hierarchy(path: Path, *, stop_at: Path | None = None
                              ) -> str | None:
        """返回 path 到 stop_at（含两端）之间首个符号链接组件，无则 None。

        必须在 ``.resolve()`` 之前调用（resolve 之后 ``is_symlink`` 恒假）。
        """
        chain = []
        cur = Path(path)
        while True:
            chain.append(cur)
            if stop_at is not None and cur == stop_at:
                break
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
        for comp in reversed(chain):
            if os.path.islink(comp):
                return str(comp)
        return None

    # ---- 目录树小工具 ----

    @staticmethod
    def _tree_files(root: Path) -> dict:
        """{相对 posix 路径: 绝对 Path}（递归全量；不含目录本身）。"""
        out = {}
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                full = Path(dirpath) / name
                out[str(full.relative_to(root).as_posix())] = full
        return out

    @staticmethod
    def _tree_symlink_dir(root: Path):
        """目录树内首个符号链接目录（os.walk 不进入其文件，需显式查 dirnames）。"""
        for dirpath, dirnames, _filenames in os.walk(root):
            for name in dirnames:
                full = Path(dirpath) / name
                if os.path.islink(full):
                    return full
        return None

    @staticmethod
    def _tree_hashes(root: Path) -> dict:
        import hashlib
        out = {}
        for rel, full in ControlledSkillExecutor._tree_files(root).items():
            out[rel] = hashlib.sha256(full.read_bytes()).hexdigest()
        return out

    @staticmethod
    def _assert_readonly_tree(root: Path) -> Path | None:
        """递归权限位校验：每个子目录与文件都要求 ``mode & 0o222 == 0``。"""
        for dirpath, dirnames, filenames in os.walk(root):
            for name in list(dirnames) + list(filenames):
                full = Path(dirpath) / name
                try:
                    mode = os.stat(full, follow_symlinks=False).st_mode
                except OSError:
                    return full
                if mode & 0o222:
                    return full
        return None

    def execute(self, package_id: str, version: int, *, package_root,
                input_dir, output_dir, actor: str,
                historical_replay: bool = False,
                entrypoint: str | None = None,
                timeout_seconds: int = 60) -> dict:
        """在全部强制校验通过后执行受控包（输入只读、输出独占）。"""
        actor = str(actor or "").strip()
        package_id = str(package_id)
        version = int(version)
        package = None
        try:
            # 1) 总开关 fail-closed
            if not self.config.external_integration_enabled:
                self._reject("EXTERNAL_INTEGRATION_DISABLED", package_id,
                             version, actor,
                             "external_integration_enabled=False：受控 Skill"
                             " 执行立即 fail-closed")
            # 1b) 权限红线热路径校验（O2）：拦截直接赋值篡改红线为 True 的配置
            self.config.validate()
            if not actor:
                self._reject("ACTOR_REQUIRED", package_id, version, actor,
                             "执行必须提供真实 actor")
            # 2) 包存在性
            try:
                package = self.registry.require(package_id, version)
            except KeyError:
                self._reject("SKILL_NOT_FOUND", package_id, version, actor,
                             "包不存在")
            # 3) 状态机（新任务拒绝 draft/reviewed/disabled）
            status = str(package["status"])
            replay_allowed = False
            if status == "draft":
                self._reject("SKILL_NOT_ENABLED_DRAFT", package_id, version,
                             actor, "draft 包禁止新任务执行")
            if status == "reviewed":
                self._reject("SKILL_NOT_ENABLED_REVIEWED", package_id,
                             version, actor, "reviewed 包禁止新任务执行")
            if status == "disabled":
                policy = str(package.get("replay_policy") or "no_replay")
                disable_reason = str(package.get("disable_reason") or "")
                category = str(package.get("disable_category") or "").strip()
                normalized = _normalize_disable_reason(disable_reason)
                security_stop = bool(
                    _SECURITY_DISABLE_RE.search(disable_reason)) or any(
                    kw in normalized for kw in _SECURITY_KEYWORDS)
                if not historical_replay:
                    self._reject("SKILL_DISABLED", package_id, version,
                                 actor, "disabled 包禁止新任务执行",
                                 disable_reason=disable_reason)
                if policy != "allow_historical_replay":
                    self._reject("SKILL_REPLAY_FORBIDDEN", package_id,
                                 version, actor,
                                 "replay_policy 非 allow_historical_replay："
                                 "历史重放拒绝", replay_policy=policy)
                # 结构化类别闸（F3）：仅 deprecation/superseded 可进入关键词核验；
                # 未显式指定或未知类别一律按安全/保守策略禁止重放。
                if category.lower() not in _REPLAY_SAFE_CATEGORIES:
                    self._reject("SKILL_REPLAY_FORBIDDEN_SECURITY",
                                 package_id, version, actor,
                                 "disable_category 未显式声明为 "
                                 "deprecation/superseded（当前="
                                 f"{category or '未指定'}）：按安全/保守策略"
                                 "强制禁止历史重放", disable_category=category,
                                 disable_reason=disable_reason)
                if security_stop:
                    self._reject("SKILL_REPLAY_FORBIDDEN_SECURITY",
                                 package_id, version, actor,
                                 "disable_reason 归一化后含安全/完整性关键词："
                                 "强制禁止历史重放", disable_reason=disable_reason)
                replay_allowed = True
            # 4) 包根目录校验（resolve 前查 symlink；resolve 后仍可复核）
            raw_root = Path(str(package_root))
            if os.path.islink(raw_root):
                self._reject("PACKAGE_ROOT_SYMLINK", package_id, version,
                             actor, "包根目录不得是符号链接（resolve 前检查）")
            root = raw_root.resolve()
            if not root.is_dir():
                self._reject("PACKAGE_ROOT_INVALID", package_id, version,
                             actor, f"包根目录不存在：{package_root}")
            manifest = package["manifest"]
            managed = dict(manifest.get("files") or {})
            # 5) 全祖先链路符号链接拒绝：包内每个子目录/受管文件每一级相对
            #    路径组件不得为符号链接（封堵父目录 symlink 越界）。
            for rel in sorted(managed):
                chain_link = self._symlink_in_hierarchy(
                    raw_root / rel, stop_at=raw_root.parent)
                if chain_link is not None:
                    self._reject("SKILL_PACKAGE_SYMLINK", package_id, version,
                                 actor, f"包内路径组件为符号链接：{chain_link}",
                                 rel=rel)
            # 6) 目录全量完整性：磁盘实际文件集合与受管清单**完全相等**，
            #    清单外任何新增文件（如 untracked.py）立即拒绝；同时检查
            #    os.walk 的 dirnames——包内任何未登记符号链接目录即便不列出
            #    其文件也一律拒绝（F3 残留 / Grok v2 观察 #1）。
            actual_files = self._tree_files(root)
            extra = sorted(set(actual_files) - set(managed))
            if extra:
                self._reject("SKILL_UNTRACKED_FILES", package_id, version,
                             actor, f"包目录存在清单外未登记文件：{extra}",
                             extra_files=extra)
            symlink_dir = self._tree_symlink_dir(root)
            if symlink_dir is not None:
                self._reject("SKILL_PACKAGE_SYMLINK", package_id, version,
                             actor, "包内存在未登记符号链接目录："
                                    f"{symlink_dir}")
            # 7) 入口校验：包根内、白名单内、无 ..、非可执行后缀
            entry = str(entrypoint or package["entrypoint"])
            entry_path = Path(entry)
            if entry_path.is_absolute() or ".." in entry_path.parts:
                self._reject("ENTRYPOINT_TRAVERSAL", package_id, version,
                             actor, f"入口含路径穿越：{entry}")
            if entry not in managed:
                self._reject("ENTRYPOINT_NOT_WHITELISTED", package_id,
                             version, actor, f"入口不在受管白名单：{entry}")
            if entry.lower().endswith((".sh", ".exe", ".bat")):
                self._reject("ENTRYPOINT_KIND_FORBIDDEN", package_id,
                             version, actor, "入口类型禁止执行")
            real_entry = (root / entry).resolve()
            if not _is_within(real_entry, root) or real_entry == root:
                self._reject("ENTRYPOINT_ESCAPE", package_id, version,
                             actor, "入口解析后越出包根")
            if real_entry.is_symlink():
                self._reject("ENTRYPOINT_SYMLINK", package_id, version,
                             actor, "入口不得是符号链接")
            if not real_entry.is_file():
                self._reject("ENTRYPOINT_MISSING", package_id, version,
                             actor, f"入口文件缺失：{entry}")
            # 8) 受管文件全量 SHA-256 精确匹配（篡改立即拒绝）
            from cater.app.util import sha256_file
            for rel, expected in sorted(managed.items()):
                target = root / rel
                if target.is_symlink():
                    self._reject("SKILL_FILE_SYMLINK", package_id, version,
                                 actor, f"受管文件是符号链接：{rel}")
                if not target.is_file():
                    self._reject("SKILL_FILE_MISSING", package_id, version,
                                 actor, f"受管文件缺失：{rel}")
                actual = sha256_file(target)
                if actual != str(expected):
                    self._reject("SKILL_TAMPERED", package_id, version,
                                 actor, f"受管文件哈希失配（篡改）：{rel}",
                                 expected=str(expected)[:16],
                                 actual=actual[:16])
            # 9) 输入目录：存在、非符号链接（自身+内部全层级）、递归只读
            raw_in = Path(str(input_dir))
            if os.path.islink(raw_in) or not raw_in.is_dir():
                self._reject("INPUT_DIR_INVALID", package_id, version,
                             actor, "输入目录不存在或是符号链接")
            in_link = self._symlink_in_hierarchy(raw_in)
            if in_link is not None:
                self._reject("INPUT_SYMLINK", package_id, version, actor,
                             f"输入目录内部含符号链接：{in_link}")
            in_dir = raw_in.resolve()
            if os.access(in_dir, os.W_OK):
                self._reject("INPUT_NOT_READONLY", package_id, version,
                             actor, "输入目录必须只读（拒绝可写输入）")
            writable = self._assert_readonly_tree(in_dir)
            if writable is not None:
                self._reject("INPUT_NOT_READONLY", package_id, version,
                             actor, f"输入目录内文件可写（mode & 0o222 != 0）："
                                    f"{writable}")
            input_hashes_before = self._tree_hashes(in_dir)
            # 10) 输出目录：从根目录 ``/`` 起逐级检查**每一个前缀组件**不得
            #     为符号链接（F3 残留封堵：不得停在「最近已存在祖先」——
            #     ``os.path.lexists`` 会穿过中间符号链接使祖父级链接漏检；
            #     仅豁免 macOS 系统顶层 /tmp /var /etc），且独占创建
            #     （已存在即拒绝，绝不覆盖）
            raw_out = Path(str(output_dir))
            out_link = full_hierarchy_symlink(raw_out)
            if out_link is not None:
                self._reject("OUTPUT_SYMLINK", package_id, version, actor,
                             "输出目录路径链路任一前缀组件为符号链接：拒绝"
                             "（越界创建封堵，全祖先检查）",
                             symlink=out_link)
            out_dir = raw_out
            if out_dir.exists() or out_dir.is_symlink():
                self._reject("OUTPUT_DIR_OCCUPIED", package_id, version,
                             actor, "输出目录已存在或为符号链接：独占创建拒绝")
            try:
                out_dir.mkdir(parents=False)
            except FileExistsError:
                self._reject("OUTPUT_DIR_OCCUPIED", package_id, version,
                             actor, "输出目录已被并发创建：拒绝")
            except OSError as exc:
                self._reject("OUTPUT_DIR_CREATE_FAILED", package_id,
                             version, actor, f"输出目录创建失败：{exc}")
            # Grok v4 观察修复：输出目录已通过 full_hierarchy_symlink 全
            # 前缀校验并独占创建，此处统一解析为绝对路径再交给子进程
            # （cwd 与入口参数同源），避免相对路径在 cwd=out_dir 时被
            # 入口按 argv 二次拼接导致 SKILL_EXECUTION_ERROR。
            out_dir = out_dir.resolve()
            # 11) 受控执行
            handler = str(manifest.get("handler") or "builtin_copy")
            try:
                if handler == "restricted_subprocess_py":
                    if not entry.lower().endswith(".py"):
                        self._reject("HANDLER_ENTRY_MISMATCH", package_id,
                                     version, actor,
                                     "restricted_subprocess_py 仅接受 .py 入口")
                    result = self._run_restricted(
                        real_entry, in_dir, out_dir, timeout_seconds)
                elif handler == "builtin_copy":
                    result = self._run_builtin_copy(managed, root, in_dir,
                                                    out_dir)
                else:
                    self._reject("HANDLER_UNKNOWN", package_id, version,
                                 actor, f"未知 handler：{handler}")
            except A5Reject:
                raise
            except Exception as exc:
                self.events.write(event_type="skill_execution_failed",
                                  package_id=f"{package_id}@{version}",
                                  actor=actor, status="failed",
                                  code="SKILL_EXECUTION_ERROR",
                                  detail={"error": f"{type(exc).__name__}:"
                                                   f" {exc}"})
                raise
            # 12) 执行后输入递归哈希复核（子进程不得篡改/增删任何输入文件）
            if self._tree_hashes(in_dir) != input_hashes_before:
                self._reject("INPUT_MUTATED", package_id, version, actor,
                             "执行后输入目录内容发生变化（篡改/增删）")
            self.events.write(
                event_type="skill_execution",
                package_id=f"{package_id}@{version}", actor=actor,
                status="ready",
                code="OK",
                detail={"handler": handler, "historical_replay": replay_allowed,
                        "input_files": result.get("input_files"),
                        "output_files": result.get("output_files")})
            return {"status": "ready", "package_id": package_id,
                    "version": version, "historical_replay": replay_allowed,
                    "output_dir": str(out_dir), **result}
        except A5Reject:
            raise

    @staticmethod
    def _run_restricted(entry: Path, in_dir: Path, out_dir: Path,
                        timeout_seconds: int) -> dict:
        """受限子进程执行固定 .py 入口：-I -B、最小环境、超时强杀；入口只拿
        到输入/输出两个受控目录参数。

        如实声明：本进程护栏仅覆盖宿主侧完整性/只读/独占校验（见类
        docstring）；**OS 级无网络与文件系统命名空间隔离由外层容器强制**
        （``--network none --read-only --cap-drop ALL --user 65534:65534``，
        A1/A3 已验证），Python ``subprocess`` 自身不提供网络命名空间。
        """
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONHASHSEED": "0",
            "HOME": str(out_dir),
        }
        proc = subprocess.run(
            [sys.executable, "-I", "-B", str(entry), str(in_dir),
             str(out_dir)],
            capture_output=True, text=True, timeout=timeout_seconds,
            env=env, cwd=str(out_dir))
        if proc.returncode != 0:
            raise A5Reject(
                "SKILL_EXECUTION_ERROR",
                f"受控入口退出码 {proc.returncode}："
                f"{proc.stderr.strip()[:300]}")
        outputs = sorted(p.name for p in out_dir.iterdir() if p.is_file())
        return {"exit_code": proc.returncode,
                "stdout": proc.stdout[-500:],
                "input_files": sorted(p.name for p in in_dir.iterdir()
                                      if p.is_file()),
                "output_files": outputs}

    @staticmethod
    def _run_builtin_copy(managed: dict, root: Path, in_dir: Path,
                          out_dir: Path) -> dict:
        """内置确定性 handler：登记受管文件字节投影 + 输入清单（绝不解释
        执行任何脚本）。"""
        import shutil
        from cater.app.util import sha256_file
        manifest_out = {
            "managed_files": {
                rel: sha256_file(root / rel) for rel in sorted(managed)},
            "input_files": sorted(
                p.name for p in in_dir.iterdir() if p.is_file()),
        }
        (out_dir / "skill_result.json").write_text(
            json.dumps(manifest_out, ensure_ascii=False, indent=2,
                       sort_keys=True), encoding="utf-8")
        return {"exit_code": 0, "stdout": "",
                "input_files": manifest_out["input_files"],
                "output_files": ["skill_result.json"]}


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False
