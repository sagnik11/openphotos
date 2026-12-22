"""The files and commands of docs/deploy-cloudflare.md, to run them as they are written there."""

import os
import re
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config as BotoConfig
from sitekit import Bucket

GUIDE = Path(__file__).parents[3] / "docs/deploy-cloudflare.md"


def documented(heading: str, values: dict[str, str]) -> tuple[str, list[str]]:
    """The settings file and the commands of a section, with ``values`` for the placeholders."""
    section = GUIDE.read_text("utf-8").split(f"\n## {heading}\n")[1].split("\n## ")[0]
    blocks = re.findall(r"^ {3}```(?:sh)?\n(.*?)^ {3}```$", section, re.S | re.M)
    lines = [line.strip().split("=", 1) for line in blocks[0].splitlines()]
    assert {name for name, value in lines if "<" in value or "..." in value} == set(values)
    env = "".join(f"{name}={values.get(name, value)}\n" for name, value in lines)
    return env, [block.strip() for block in blocks[1:]]


def s3_values(bucket: str) -> dict[str, str]:
    """What a person puts in for the bucket: here, the S3 server of the CI job."""
    return {
        "OPENPHOTOS_STORAGE_S3_BUCKET": bucket,
        "OPENPHOTOS_STORAGE_S3_ENDPOINT_URL": os.environ["OPENPHOTOS_TEST_S3_ENDPOINT"],
        "OPENPHOTOS_STORAGE_S3_ACCESS_KEY_ID": os.environ["OPENPHOTOS_TEST_S3_ACCESS_KEY"],
        "OPENPHOTOS_STORAGE_S3_SECRET_ACCESS_KEY": os.environ["OPENPHOTOS_TEST_S3_SECRET_KEY"],
    }


def with_image(command: str) -> str:
    """The command with the image under test, on the network of the S3 server."""
    assert command.startswith("docker run ") and " openphotos-server " in command
    return command.replace("docker run ", "docker run --network host ", 1).replace(
        " openphotos-server ", f" {os.environ['OPENPHOTOS_TEST_IMAGE']} ", 1
    )


class RealBucket:
    """A copy of ``bucket`` on the S3 server."""

    def __init__(self, bucket: Bucket, name: str) -> None:
        self.name = name
        self._from = bucket
        values = s3_values(name)
        self._s3: Any = boto3.client(
            "s3",
            endpoint_url=values["OPENPHOTOS_STORAGE_S3_ENDPOINT_URL"],
            aws_access_key_id=values["OPENPHOTOS_STORAGE_S3_ACCESS_KEY_ID"],
            aws_secret_access_key=values["OPENPHOTOS_STORAGE_S3_SECRET_ACCESS_KEY"],
            region_name="us-east-1",
            config=BotoConfig(s3={"addressing_style": "path"}),
        )

    def fill(self) -> None:
        self._s3.create_bucket(Bucket=self.name)
        for key in self._from.names():
            self._s3.put_object(Bucket=self.name, Key=key, Body=self._from.data(key))

    def etags(self) -> dict[str, str]:
        pages = self._s3.get_paginator("list_objects_v2").paginate(Bucket=self.name)
        return {o["Key"]: o["ETag"] for page in pages for o in page.get("Contents", [])}
