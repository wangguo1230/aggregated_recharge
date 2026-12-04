"""手机接码服务：号码资源加密存储、兑换码管理与短信查询。"""

from __future__ import annotations

from pathlib import Path

# 保留包名及配置前缀，兼容已有部署和加密数据。
PROJECT_ROOT = Path(__file__).resolve().parent.parent

__all__ = ["PROJECT_ROOT"]
