import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlencode

import boto3
from flask import Flask
from types_boto3_s3.type_defs import TagTypeDef
from werkzeug.datastructures import FileStorage

from app.common.collections.types import FileUploadAnswer


class S3Service:
    def init_app(self, app: Flask) -> None:
        self._app = app
        self._local_root: Path | None = None
        if app.config.get("DELTA_SIDECAR_MODE"):
            self._local_root = Path(tempfile.gettempdir()) / "fs-sidecar-s3"
            self._local_root.mkdir(parents=True, exist_ok=True)
            app.extensions["s3_service"] = self
            return
        # https://docs.aws.amazon.com/boto3/latest/guide/credentials.html
        self._resource = boto3.resource("s3")
        self._bucket_name = str(self._app.config["AWS_S3_BUCKET_NAME"])
        self._bucket = self._resource.Bucket(self._bucket_name)
        app.extensions["s3_service"] = self
        self._client = boto3.client("s3")

    def _local_path(self, key: str) -> Path:
        assert self._local_root is not None
        root = self._local_root.resolve()
        target = (root / key.lstrip("/")).resolve()
        if not target.is_relative_to(root):
            raise ValueError(f"Invalid S3 key: {key}")
        return target

    def upload_file(self, file: FileStorage, key: str, tags: dict[str, str] | None = None) -> None:
        if self._local_root is not None:
            target = self._local_path(key)
            target.parent.mkdir(parents=True, exist_ok=True)
            file.stream.seek(0)
            target.write_bytes(file.stream.read())
            return
        extra_args: dict[str, str] = {}
        if tags:
            extra_args["Tagging"] = urlencode(tags)
        self._bucket.upload_fileobj(Fileobj=file.stream, Key=key, ExtraArgs=extra_args if extra_args else None)

    def download_file(self, key: str) -> bytes:
        if self._local_root is not None:
            return self._local_path(key).read_bytes()
        # prefer using `generate_and_give_access_to_url` instead of this method, at the time of writing
        # there is a signature conflict generating URLs which we should further investigate when there's time
        return self._bucket.Object(key).get()["Body"].read()

    def generate_and_give_access_to_url(self, answer: FileUploadAnswer) -> str:
        raise NotImplementedError("Signed URLs failing on signature mismatch")

    def delete_file(self, key: str) -> None:
        if self._local_root is not None:
            target = self._local_path(key)
            if target.is_file():
                target.unlink()
            return
        self._bucket.delete_objects(Delete={"Objects": [{"Key": key}]})

    def delete_prefix(self, prefix: str) -> None:
        if self._local_root is not None:
            root = self._local_root.resolve()
            norm_prefix = prefix.lstrip("/")
            for path in list(root.rglob("*")):
                if path.is_file() and path.relative_to(root).as_posix().startswith(norm_prefix):
                    path.unlink()
            target = self._local_path(prefix)
            if target.is_dir() and target != root:
                shutil.rmtree(target, ignore_errors=True)
            return
        self._bucket.objects.filter(Prefix=prefix).delete()

    def update_file_tags(self, key: str, tags: dict[str, str]) -> None:
        if self._local_root is not None:
            return
        tag_set = [TagTypeDef(Key=k, Value=v) for k, v in tags.items()]
        self._client.put_object_tagging(Bucket=self._bucket_name, Key=key, Tagging={"TagSet": tag_set})
