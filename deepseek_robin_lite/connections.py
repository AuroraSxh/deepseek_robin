"""Optional model connections, scoped to a local Robin process."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import ClassVar
from urllib.parse import urlsplit


def _endpoint(value: str) -> str:
    address = value.strip().rstrip("/")
    try:
        parsed = urlsplit(address)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ValueError("请检查接口地址和端口。") from None
    if (not host or port == 0 or parsed.netloc.endswith(":")
            or not re.fullmatch(r"[a-zA-Z0-9.:\[\]-]+", parsed.netloc)
            or not re.fullmatch(r"[a-zA-Z0-9._~/-]*", parsed.path)
            or not address.isascii() or not address.isprintable()
            or any(c in address for c in "?# @\\")
            or any(part in {".", ".."} for part in parsed.path.split("/"))):
        raise ValueError("请填写不含账号、密钥和查询参数的接口根地址。")
    local = host in {"localhost", "127.0.0.1", "::1"}
    if parsed.scheme != "https" and not (local and parsed.scheme == "http"):
        raise ValueError("远程接口必须使用 HTTPS，本机回环地址可用 HTTP。")
    if local and port == 8788:
        raise ValueError("本机 Qoder 请从模型菜单直接选择。")
    # Accept a complete Chat Completions URL as well as a provider's base URL.
    path = parsed.path.removesuffix("/chat/completions").rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc.lower()}{path}"


def validate_model(value: str) -> str:
    model = value.strip()
    if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,159}", model)
            or re.match(r"(?i)sk-[a-z0-9_-]{16,}", model)):
        raise ValueError("请检查模型 ID，密钥只能填在 API Key 一栏。")
    return model


@dataclass(frozen=True, slots=True)
class ApiConnection:
    base_url: str = field(repr=False)
    model: str
    api_key: str = field(repr=False)

    def __post_init__(self) -> None:
        key, model = self.api_key.strip(), validate_model(self.model)
        if not re.fullmatch(r"[!-~]{1,2048}", key):
            raise ValueError("请填写有效的 API Key，不要包含空格或换行。")
        if len(self.base_url) > 1024 or key == model or (len(key) >= 6 and (key in model or key in self.base_url)):
            raise ValueError("请检查接口地址和模型名称，密钥只能填在 API Key 一栏。")
        object.__setattr__(self, "base_url", _endpoint(self.base_url))
        object.__setattr__(self, "model", model)
        object.__setattr__(self, "api_key", key)

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self.base_url}\n{self.model}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class CodeBuddyConnection:
    model: str = "default"
    # Distinct namespace for cache keys and run manifests, never an HTTP target.
    base_url: ClassVar[str] = "codebuddy://local"

    def __post_init__(self) -> None:
        object.__setattr__(self, "model", validate_model(self.model.strip() or "default"))

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self.base_url}\n{self.model}".encode()).hexdigest()


ModelConnection = ApiConnection | CodeBuddyConnection
