#!/usr/bin/env python3
"""Text-to-image request script for an OpenAI-compatible image endpoint."""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
import uuid

DEFAULT_BASE_URL = "https://api.openai.com"
DEFAULT_MODEL = "gpt-image-2"


def load_env_files() -> None:
    for filename in (".env.local", ".env"):
        path = Path(filename)
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            name, value = stripped.split("=", 1)
            name = name.strip()
            if name in os.environ:
                continue
            os.environ[name] = value.strip().strip("'\"")


def env_api_key() -> str:
    load_env_files()
    for name in ("IMAGE_API_KEY", "OPENAI_API_KEY"):
        value = os.environ.get(name)
        if value:
            return value
    raise SystemExit(
        "Missing API key. Set IMAGE_API_KEY or OPENAI_API_KEY, for example:\n  export IMAGE_API_KEY='your-api-key'"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate an image with gpt-image-2 via an OpenAI-compatible API.")
    parser.add_argument("prompt", nargs="?", help="Text prompt for the image.")
    parser.add_argument("--prompt-file", help="Read the image prompt from a UTF-8 text file.")
    parser.add_argument(
        "--image",
        help="Optional source image path. When set, calls /v1/images/edits for image-to-image.",
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("OPENAI_BASE_URL", DEFAULT_BASE_URL),
        help=f"API base URL. Defaults to OPENAI_BASE_URL or {DEFAULT_BASE_URL}.",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("IMAGE_MODEL", DEFAULT_MODEL),
        help=f"Image model name. Defaults to IMAGE_MODEL or {DEFAULT_MODEL}.",
    )
    parser.add_argument("--size", default="1024x1024", help="Image size, e.g. 1024x1024.")
    parser.add_argument("--quality", default=None, help="Optional quality value.")
    parser.add_argument("--n", type=int, default=1, help="Number of images to generate.")
    parser.add_argument("--timeout", type=int, default=300, help="HTTP timeout in seconds.")
    parser.add_argument("--retries", type=int, default=0, help="Retry count for 502/503/504 errors.")
    parser.add_argument(
        "--response-format",
        choices=("b64_json", "url"),
        default="b64_json",
        help="Use b64_json to save a PNG locally, or url to print returned image URLs.",
    )
    parser.add_argument(
        "--output",
        default="generated-image.png",
        help="Output PNG path when --response-format=b64_json.",
    )
    return parser


def read_prompt(args: argparse.Namespace) -> str:
    if args.prompt_file:
        return Path(args.prompt_file).read_text(encoding="utf-8").strip()
    if args.prompt:
        return args.prompt
    raise SystemExit("Provide a prompt argument or --prompt-file.")


def build_json_request(args: argparse.Namespace, endpoint: str, prompt: str) -> urllib.request.Request:
    payload = {
        "model": args.model,
        "prompt": prompt,
        "size": args.size,
        "n": args.n,
        "response_format": args.response_format,
    }
    if args.quality:
        payload["quality"] = args.quality

    return urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {env_api_key()}",
            "Content-Type": "application/json",
        },
        method="POST",
    )


def multipart_field(name: str, value: str, boundary: str) -> bytes:
    return (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n').encode()


def multipart_file(name: str, path: Path, boundary: str) -> bytes:
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    header = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{name}"; filename="{path.name}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode()
    return header + path.read_bytes() + b"\r\n"


def build_multipart_request(args: argparse.Namespace, endpoint: str, prompt: str) -> urllib.request.Request:
    image_path = Path(args.image)
    if not image_path.exists():
        raise SystemExit(f"Image file does not exist: {image_path}")

    boundary = f"----gpt-image-2-{uuid.uuid4().hex}"
    parts = [
        multipart_field("model", args.model, boundary),
        multipart_field("prompt", prompt, boundary),
        multipart_field("size", args.size, boundary),
        multipart_field("n", str(args.n), boundary),
        multipart_field("response_format", args.response_format, boundary),
        multipart_file("image", image_path, boundary),
    ]
    if args.quality:
        parts.insert(-1, multipart_field("quality", args.quality, boundary))
    body = b"".join(parts) + f"--{boundary}--\r\n".encode()

    return urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Authorization": f"Bearer {env_api_key()}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )


def request_image(args: argparse.Namespace) -> dict:
    base_url = args.base_url.rstrip("/")
    prompt = read_prompt(args)
    if args.image:
        endpoint = f"{base_url}/v1/images/edits"
        request = build_multipart_request(args, endpoint, prompt)
    else:
        endpoint = f"{base_url}/v1/images/generations"
        request = build_json_request(args, endpoint, prompt)

    try:
        with urllib.request.urlopen(request, timeout=args.timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {exc.code} from image API:\n{body}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"Could not reach image API: {exc}") from exc


def save_b64_images(data: dict, output: str) -> None:
    items = data.get("data") or []
    if not items:
        raise SystemExit(f"No image data returned:\n{json.dumps(data, indent=2)}")

    output_path = Path(output)
    for index, item in enumerate(items):
        encoded = item.get("b64_json")
        if not encoded:
            raise SystemExit(f"Response item did not contain b64_json:\n{json.dumps(item, indent=2)}")

        path = output_path
        if len(items) > 1:
            path = output_path.with_name(f"{output_path.stem}-{index + 1}{output_path.suffix or '.png'}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(encoded))
        print(f"Saved {path}")


def print_urls(data: dict) -> None:
    for item in data.get("data") or []:
        url = item.get("url")
        if url:
            print(url)


def main() -> int:
    args = build_parser().parse_args()
    for attempt in range(args.retries + 1):
        try:
            data = request_image(args)
            break
        except SystemExit as exc:
            message = str(exc)
            retryable = any(f"HTTP {code}" in message for code in (502, 503, 504))
            if attempt >= args.retries or not retryable:
                raise
            wait_seconds = min(2**attempt, 10)
            print(f"{message}\nRetrying in {wait_seconds}s...", file=sys.stderr)
            time.sleep(wait_seconds)
    if args.response_format == "url":
        print_urls(data)
    else:
        save_b64_images(data, args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
