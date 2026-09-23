"""模型上游的纯配置准入与逐次 DNS 校验，不信任客户端提供的内网 URL。"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.services.safe_http import PublicResolver, SystemIntranetResolver, SystemPublicResolver
from app.utils.errors import BusinessError, ErrorCode

ProviderOperation = Literal["models", "embedding", "chat"]
OPERATION_PATHS: dict[str, str] = {
    "models": "/models", "embedding": "/embeddings", "chat": "/chat/completions",
}
_TARGET_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_PRIVATE_NETWORKS = tuple(ipaddress.ip_network(value) for value in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
))
_UNSUPPORTED_TRANSITIONS = tuple(ipaddress.ip_network(value) for value in (
    "2002::/16", "2001::/32", "64:ff9b::/96", "64:ff9b:1::/48",
))
_METADATA_ADDRESSES = frozenset((ipaddress.ip_address("fd00:ec2::254"),))


def _reject_target() -> BusinessError:
    return BusinessError(ErrorCode.VALIDATION_ERROR, "Model provider target is not allowed")


def _normalized_address(value: str):
    if "%" in value:
        raise ValueError("scoped addresses are not allowed")
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return address.ipv4_mapped
        if any(address in network for network in _UNSUPPORTED_TRANSITIONS):
            raise ValueError("address translation mechanisms are not supported")
    return address


def _public_address(value: str) -> str:
    address = _normalized_address(value)
    if not address.is_global or any((
        address.is_private, address.is_loopback, address.is_link_local,
        address.is_multicast, address.is_reserved, address.is_unspecified,
    )):
        raise ValueError("only publicly routable addresses are allowed")
    return address.compressed


def _is_intranet(address) -> bool:
    return address not in _METADATA_ADDRESSES and (address.is_loopback or any(
        address.version == network.version and address in network
        for network in _PRIVATE_NETWORKS
    ))


def normalize_hostname(value: str) -> str:
    if not value or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("invalid hostname")
    hostname = value.rstrip(".").lower()
    try:
        address = _normalized_address(hostname)
    except ValueError:
        if len(hostname) > 253 or not all(_HOST_LABEL.fullmatch(label) for label in hostname.split(".")):
            raise ValueError("hostname must be an exact DNS name or IP address") from None
        return hostname
    return address.compressed


def normalize_base_path(value: str) -> str:
    if value and (
        not value.startswith("/") or any(c in value for c in "%\\?#")
        or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
        or "//" in value or any(segment in {".", ".."} for segment in value.split("/"))
    ):
        raise ValueError("invalid provider base path")
    return value.rstrip("/")


def normalize_public_url(value: str) -> str:
    """纯语法校验供 DTO/CLI 使用；实际出站还必须校验全部 DNS 答案。"""

    if not isinstance(value, str) or not value or any(c in value for c in "%\\?#"):
        raise ValueError("invalid public provider URL")
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("invalid public provider URL")
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname
        or parsed.username is not None or parsed.password is not None
        or parsed.port not in (None, 443)):
        raise ValueError("public providers require HTTPS on port 443 without credentials")
    hostname = normalize_hostname(parsed.hostname)
    if hostname == "localhost" or hostname.endswith(".localhost"):
        raise ValueError("public providers cannot use localhost")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        _public_address(str(address))
    authority = f"[{hostname}]" if ":" in hostname else hostname
    return urlunsplit(("https", authority, normalize_base_path(parsed.path), "", ""))


def validate_operation_path(operation: str, api_path: str | None = None) -> str:
    expected = OPERATION_PATHS.get(operation)
    if expected is None or (api_path is not None and api_path != expected):
        raise ValueError("api_path must match the adapter operation")
    return expected


class DeploymentTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    target_id: str = Field(min_length=1, max_length=64)
    scheme: Literal["http", "https"]
    hostname: str
    port: int = Field(ge=1, le=65535)
    base_path: str
    allowed_operations: list[ProviderOperation] = Field(min_length=1, max_length=3)
    resolver: Literal["system", "compose"]
    allowed_addresses: list[str] = Field(min_length=1, max_length=64)
    auth_mode: Literal["bearer", "none"] = "bearer"
    display_name: str | None = Field(default=None, max_length=128)

    @field_validator("target_id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        if not _TARGET_ID.fullmatch(value):
            raise ValueError("invalid deployment target ID")
        return value

    @field_validator("hostname")
    @classmethod
    def valid_hostname(cls, value: str) -> str:
        return normalize_hostname(value)

    @field_validator("base_path")
    @classmethod
    def valid_path(cls, value: str) -> str:
        return normalize_base_path(value)

    @field_validator("allowed_addresses")
    @classmethod
    def valid_addresses(cls, values: list[str]) -> list[str]:
        normalized = []
        for value in values:
            if "/" not in value:
                address = _normalized_address(value)
                if not _is_intranet(address):
                    raise ValueError("deployment targets require private or exact loopback addresses")
                normalized.append(str(address))
                continue
            network = ipaddress.ip_network(value, strict=True)
            if network.prefixlen == network.max_prefixlen:
                address = _normalized_address(str(network.network_address))
                if not _is_intranet(address):
                    raise ValueError("invalid deployment address")
                normalized.append(str(address))
                continue
            elif not any(
                network.version == private.version and network.subnet_of(private)
                for private in _PRIVATE_NETWORKS
            ) or network.prefixlen < (16 if network.version == 4 else 64):
                raise ValueError("use a dedicated service network or an exact IP")
            normalized.append(str(network))
        return normalized

    @property
    def api_url(self) -> str:
        authority = f"[{self.hostname}]" if ":" in self.hostname else self.hostname
        return f"{self.scheme}://{authority}:{self.port}{self.base_path}"


def validate_deployment_targets(values: list[dict]) -> dict[str, DeploymentTarget]:
    targets = {}
    origins = set()
    hostnames = set()
    for value in values:
        target = DeploymentTarget.model_validate(value)
        origin = (target.hostname, target.port)
        if target.target_id in targets or origin in origins or target.hostname in hostnames:
            raise ValueError("deployment target IDs, hostnames, and service origins must be unique")
        targets[target.target_id] = target
        origins.add(origin)
        hostnames.add(target.hostname)
    return targets


def deployment_targets() -> dict[str, DeploymentTarget]:
    # 不缓存启动时清单或解析结果；移除/收紧配置后下一次请求立即重新准入。
    from app.config import settings

    try:
        return validate_deployment_targets(settings.MATH_AGENT_INTRANET_ALLOWLIST)
    except (ValidationError, ValueError, TypeError):
        raise _reject_target() from None


def get_deployment_target(target_id: str) -> DeploymentTarget:
    target = deployment_targets().get(target_id)
    if target is None:
        raise _reject_target()
    return target


def target_reference(target_id: str) -> str:
    if not _TARGET_ID.fullmatch(target_id):
        raise ValueError("invalid deployment target ID")
    return f"target://{target_id}"


def reference_target_id(reference: str) -> str | None:
    if reference.startswith("target://"):
        target_id = reference.removeprefix("target://")
        if not _TARGET_ID.fullmatch(target_id):
            raise _reject_target()
        return target_id
    return None


def credential_required(reference: str) -> bool:
    target_id = reference_target_id(reference)
    return target_id is None or get_deployment_target(target_id).auth_mode != "none"


def validate_credential(reference: str, credential: str) -> None:
    required = credential_required(reference)
    if (required and not credential.strip()) or (not required and credential != ""):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Model provider credential does not match its authentication mode")
    if any(ord(c) < 32 or ord(c) == 127 for c in credential):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid model provider credential")


@dataclass(frozen=True)
class ValidatedTarget:
    api_url: str
    hostname: str
    port: int
    addresses: tuple[str, ...]
    target_id: str | None = None
    auth_mode: Literal["bearer", "none"] = "bearer"
    allowed_operations: tuple[ProviderOperation, ...] = ("models", "embedding", "chat")
    deployment_config: DeploymentTarget | None = None

    @property
    def reference(self) -> str:
        return target_reference(self.target_id) if self.target_id is not None else self.api_url


async def resolve_target(
    reference: str | None = None,
    *,
    target_id: str | None = None,
    public_url: str | None = None,
    resolver: PublicResolver | None = None,
    intranet_resolver: PublicResolver | None = None,
) -> ValidatedTarget:
    if sum(value is not None for value in (reference, target_id, public_url)) != 1:
        raise _reject_target()
    if reference is not None:
        target_id = reference_target_id(reference)
        public_url = reference if target_id is None else None
    try:
        if target_id is not None:
            config = get_deployment_target(target_id)
            api_url, hostname, port = config.api_url, config.hostname, config.port
            selected_resolver = intranet_resolver or SystemIntranetResolver()
        else:
            config = None
            api_url = normalize_public_url(public_url)
            hostname, port = urlsplit(api_url).hostname, 443
            selected_resolver = resolver or SystemPublicResolver()
        try:
            literal = ipaddress.ip_address(hostname)
        except ValueError:
            addresses = await selected_resolver.resolve(hostname, port)
        else:
            addresses = (str(literal),)
        if not addresses:
            raise ValueError("empty DNS answer")
        if config is None:
            validated = tuple(_public_address(value) for value in addresses)
        else:
            networks = tuple(ipaddress.ip_network(value) for value in config.allowed_addresses)
            validated_list = []
            for value in addresses:
                address = _normalized_address(value)
                if not _is_intranet(address) or not any(
                    address.version == network.version and address in network for network in networks
                ):
                    raise ValueError("resolved address is outside the service network")
                validated_list.append(str(address))
            validated = tuple(validated_list)
        return ValidatedTarget(
            api_url=api_url, hostname=hostname, port=port,
            addresses=tuple(dict.fromkeys(validated)), target_id=target_id,
            auth_mode=config.auth_mode if config else "bearer",
            allowed_operations=tuple(config.allowed_operations) if config else ("models", "embedding", "chat"),
            deployment_config=config,
        )
    except (ValueError, OSError, TypeError):
        raise _reject_target() from None


async def validate_provider_target(api_url: str, *, resolver: PublicResolver) -> ValidatedTarget:
    """旧公网校验入口的兼容导出，不自动把内网 URL 升级为部署授权。"""

    return await resolve_target(public_url=api_url, resolver=resolver)
