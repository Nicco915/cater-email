"""IntegrationConfig：可撤销的 A5 集成配置（一键停用/回退总开关）。

设计要点（对应任务书 §三.1）：
  - ``external_integration_enabled`` 硬默认 False：总开关，关闭即所有
    外部接入入口（桥接 / 受控 Skill 执行器）fail-closed；既有标准
    cater.app 路径 100% 不受影响（本配置绝不拦截标准路径）；
  - 5 项权限红线硬默认 False，``validate()`` 拒绝任何未经显式放行的
    越权配置（红线 True 一律抛 PermissionError，A5 第一阶段不存在
    放行路径）；
  - ``protected_db_paths`` 注册受保护的生产库路径/目录前缀；注册时即固定
    规范绝对路径（``os.path.realpath(os.path.abspath(p))``），此后任何
    ``os.chdir()`` 都不会使受保护集合漂移；判定前对目标做 symlink 解析
    （resolve），任何指向受保护路径的初始化/迁移一律 fail-closed；除此
    之外还做 **inode 硬链接身份核对**：候选路径（或其 realpath）存在时，
    将其 ``(st_dev, st_ino)`` 与受保护路径本身及受保护目录内所有文件
    比对，硬链接指向受保护库同样命中（``DB_PATH_PROTECTED``），彻底封堵
    硬链接绕过；不存在的“生产库”路径同样拒绝；
  - 支持运行时动态启停（``disable(reason)`` / ``enable(actor, reason)``），
    每次变更 version+1 并记录可审计变更描述。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


class IntegrationConfigError(PermissionError):
    """A5 集成配置非法（红线违例 / 受保护路径 / 未放行操作）。"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


REDLINE_FIELDS = (
    "production_authorized",
    "upload_authorized",
    "amount_exception_authorized",
    "parts_draft_promoted",
    "live_platform_authorized",
)


@dataclass
class IntegrationConfig:
    external_integration_enabled: bool = False
    production_authorized: bool = False
    upload_authorized: bool = False
    amount_exception_authorized: bool = False
    parts_draft_promoted: bool = False
    live_platform_authorized: bool = False
    protected_db_paths: list = field(default_factory=list)
    version: int = 1
    _changes: list = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        # 注册时即固定规范绝对路径：此后任何 os.chdir() 都不会使受保护
        # 集合漂移（相对前缀不再按调用时 cwd 重新 realpath）。
        self.protected_db_paths = [
            self._canonical(p) for p in self.protected_db_paths
            if str(p or "").strip()]

    @staticmethod
    def _canonical(path) -> str:
        return os.path.realpath(os.path.abspath(str(path).strip()))

    # ---- 红线校验（fail-closed）----

    def validate(self) -> None:
        """任何权限红线为 True 一律拒绝（A5 第一阶段无放行路径）。"""
        raised = [name for name in REDLINE_FIELDS
                  if bool(getattr(self, name))]
        if raised:
            raise IntegrationConfigError(
                "PERMISSION_REDLINE_VIOLATION",
                f"权限红线未放行，拒绝越权配置：{raised}"
                "（A5 第一阶段 production_authorized/upload_authorized/"
                "amount_exception_authorized/parts_draft_promoted/"
                "live_platform_authorized 必须恒为 False）")

    # ---- 运行时动态启停（立即生效，可审计）----

    def enable(self, *, actor: str, reason: str) -> None:
        if not str(actor or "").strip():
            raise IntegrationConfigError("ACTOR_REQUIRED", "启用必须提供真实 actor")
        if not str(reason or "").strip():
            raise IntegrationConfigError("REASON_REQUIRED",
                                         "启用必须提供可审计理由 reason")
        self.validate()
        self.external_integration_enabled = True
        self.version += 1
        self._changes.append(
            f"v{self.version}: external_integration_enabled=True "
            f"by {actor.strip()} ({reason.strip()})")

    def disable(self, reason: str) -> None:
        if not str(reason or "").strip():
            raise IntegrationConfigError("REASON_REQUIRED",
                                         "停用必须提供可审计理由 reason")
        self.external_integration_enabled = False
        self.version += 1
        self._changes.append(
            f"v{self.version}: external_integration_enabled=False "
            f"({reason.strip()})")

    def collect_changes(self) -> list:
        out, self._changes = self._changes, []
        return out

    # ---- 受保护生产库路径（注册时固定绝对路径 + symlink/inode 双重比对）----

    def register_protected_db_path(self, path) -> None:
        raw = str(path or "").strip()
        if not raw:
            raise IntegrationConfigError("PROTECTED_PATH_EMPTY",
                                         "受保护路径不能为空")
        canonical = self._canonical(raw)
        if canonical not in self.protected_db_paths:
            self.protected_db_paths.append(canonical)
            self.version += 1
            self._changes.append(
                f"v{self.version}: protected_db_paths += {canonical}")

    def is_protected_db_path(self, path) -> str | None:
        """返回拒绝原因字符串或 None。

        三道防线：
          1. 路径前缀比对（目标 realpath 后 vs 注册时固定的规范绝对路径，
             相对路径注册后 chdir 不再漂移）；
          2. inode 硬链接身份核对：目标（或其 realpath）存在时，比较
             ``(st_dev, st_ino)`` 与受保护路径本身、受保护目录内全部
             文件，硬链接/同文件异名一律命中；
          3. 错误码统一为 ``DB_PATH_PROTECTED``（不把宿主机临时绝对
             路径拼进错误码字符串，O7）。
        """
        raw = str(path or "").strip()
        if not raw:
            return "DB_PATH_EMPTY"
        resolved = os.path.realpath(raw)
        for prefix in self.protected_db_paths:
            if resolved == prefix or _is_within(resolved, prefix):
                return "DB_PATH_PROTECTED"
        candidate_ids = self._inode_ids(resolved)
        if candidate_ids:
            for prefix in self.protected_db_paths:
                if candidate_ids & self._protected_inode_ids(prefix):
                    return "DB_PATH_PROTECTED"
        return None

    @staticmethod
    def _inode_ids(resolved: str) -> set:
        try:
            st = os.stat(resolved)
        except OSError:
            return set()
        return {(st.st_dev, st.st_ino)}

    @classmethod
    def _protected_inode_ids(cls, prefix: str) -> set:
        """受保护路径本身 + 受保护目录内全部文件的 (st_dev, st_ino)。"""
        ids = set()
        try:
            st = os.stat(prefix)
        except OSError:
            return ids
        ids.add((st.st_dev, st.st_ino))
        if os.path.isdir(prefix):
            for dirpath, _dirnames, filenames in os.walk(prefix):
                for name in filenames:
                    ids |= cls._inode_ids(os.path.join(dirpath, name))
        return ids

    def assert_db_allowed(self, path) -> Path:
        """初始化/迁移前的 fail-closed 闸：不存在的库 / 受保护路径一律拒绝。"""
        reason = self.is_protected_db_path(path)
        if reason is not None:
            raise IntegrationConfigError(reason,
                                         f"数据库路径 {path!r} 命中受保护"
                                         f"生产库前缀：拒绝初始化/迁移")
        target = Path(str(path))
        if not target.exists():
            raise IntegrationConfigError(
                "DB_PATH_NOT_FOUND",
                f"数据库 {path!r} 不存在：A5 绝不对不存在的“生产库”执行"
                "初始化/迁移（fail-closed）")
        return target


def _is_within(child: str, parent: str) -> bool:
    child_p = Path(child)
    parent_p = Path(parent)
    try:
        child_p.relative_to(parent_p)
        return True
    except ValueError:
        return False
