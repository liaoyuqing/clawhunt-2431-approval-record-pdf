"""对象存储端口与两种实现。

业务层只依赖 `ObjectStore` 抽象：

- `MemoryObjectStore`：进程内字典实现，测试里可以直接「篡改」某个 key 的字节；
  预签名计数（`presign_calls`）与读取计数（`get_calls`）都可断言。
- `S3ObjectStore`：boto3 适配 MinIO / S3；预签名 URL 有效期 300 秒（5 分钟）。

测试默认用 `MemoryObjectStore`，生产换 `S3ObjectStore`，业务代码不改。
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from typing import BinaryIO, Iterator, Protocol

CHUNK_SIZE = 8192  # 8 KB 一块，流式读回重算哈希


@dataclass
class StoredObject:
    """一个已写入对象的元信息。"""

    object_key: str
    sha256: str
    size_bytes: int


class ObjectStore(Protocol):
    """对象存储端口。"""

    def put_bytes(self, object_key: str, data: bytes) -> StoredObject:
        ...

    def open_stream(self, object_key: str) -> BinaryIO:
        ...

    def exists(self, object_key: str) -> bool:
        ...

    def presign_get(self, object_key: str, expires_seconds: int = 300) -> str:
        ...


class ObjectNotFound(Exception):
    """对象不存在（被删除）。"""


@dataclass
class MemoryObjectStore:
    """进程内对象存储。测试用它篡改对象、断言预签名/读取次数。"""

    bucket: str = "attachments"
    objects: dict[str, bytes] = field(default_factory=dict)
    presign_calls: int = 0
    get_calls: int = 0

    def put_bytes(self, object_key: str, data: bytes) -> StoredObject:
        self.objects[object_key] = bytes(data)
        return StoredObject(
            object_key=object_key,
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
        )

    def open_stream(self, object_key: str) -> BinaryIO:
        import io

        self.get_calls += 1
        if object_key not in self.objects:
            raise ObjectNotFound(object_key)
        return io.BytesIO(self.objects[object_key])

    def exists(self, object_key: str) -> bool:
        return object_key in self.objects

    def tamper(self, object_key: str, new_bytes: bytes) -> None:
        """测试钩子：用新字节覆盖同一 key，模拟对象存储被篡改。"""

        if object_key not in self.objects:
            raise ObjectNotFound(object_key)
        self.objects[object_key] = bytes(new_bytes)

    def delete(self, object_key: str) -> None:
        """测试钩子：删除对象，模拟对象丢失。"""

        self.objects.pop(object_key, None)

    def presign_get(self, object_key: str, expires_seconds: int = 300) -> str:
        self.presign_calls += 1
        if object_key not in self.objects:
            raise ObjectNotFound(object_key)
        token = uuid.uuid4().hex
        return (
            f"memory-store://{self.bucket}/{object_key}"
            f"?token={token}&expires={int(expires_seconds)}"
        )


def iter_chunks(stream: BinaryIO, chunk_size: int = CHUNK_SIZE) -> Iterator[bytes]:
    """按块读流。"""

    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            return
        yield chunk


def sha256_stream(stream: BinaryIO, chunk_size: int = CHUNK_SIZE) -> tuple[str, int]:
    """流式重算 SHA-256 与字节数（不一次性读进内存）。"""

    digest = hashlib.sha256()
    total = 0
    for chunk in iter_chunks(stream, chunk_size):
        digest.update(chunk)
        total += len(chunk)
    return digest.hexdigest(), total


@dataclass
class S3ObjectStore:
    """boto3 适配（MinIO / S3）。预签名有效期固定 300 秒。"""

    client: object
    bucket: str

    @classmethod
    def from_settings(
        cls,
        *,
        endpoint_url: str | None,
        access_key: str | None,
        secret_key: str | None,
        bucket: str,
        region: str = "us-east-1",
    ) -> "S3ObjectStore":
        import boto3

        client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
        )
        return cls(client=client, bucket=bucket)

    def put_bytes(self, object_key: str, data: bytes) -> StoredObject:
        self.client.put_object(Bucket=self.bucket, Key=object_key, Body=data)
        return StoredObject(
            object_key=object_key,
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
        )

    def open_stream(self, object_key: str) -> BinaryIO:
        try:
            resp = self.client.get_object(Bucket=self.bucket, Key=object_key)
        except Exception as exc:  # boto3 各版本异常类型不一，统一转成 ObjectNotFound
            name = type(exc).__name__
            if "NoSuchKey" in name or "404" in str(exc) or "Not Found" in str(exc):
                raise ObjectNotFound(object_key) from exc
            raise
        return resp["Body"]

    def exists(self, object_key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=object_key)
            return True
        except Exception:
            return False

    def presign_get(self, object_key: str, expires_seconds: int = 300) -> str:
        return self.client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": object_key},
            ExpiresIn=int(expires_seconds),
        )
