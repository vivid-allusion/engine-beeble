import importlib
import os
import ssl
import time
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from .datatypes import EngineError, InputFile, OutputFile, ProgressEvent
from .product_api import PRODUCT_CREATE_PATH, PRODUCT_JOB_PATH, PRODUCT_STOPS, BeebleProductHelper
from .profile_helpers import BeebleProfileHelper
from .safe_write import write_atomic

_CREATE_PATH = "/switchx/generations"
_JOB_PATH = "/switchx/generations/{job_id}"


class Engine(BeebleProductHelper, BeebleProfileHelper):
    PLATFORM: str = "beeble"
    PROVIDER_NAME: str = "Beeble"
    PROVIDER_HOMEPAGE: str = "https://beeble.ai"
    API_KEY_ENV_VAR: str = "BEEBLE_API_KEY"
    API_KEY_PATTERN: str = r".+"
    BASE_URL: str = "https://api.beeble.ai/v1"

    def __init__(
        self,
        profile: dict,
        output_dir: str | Path,
        api_key: str | None = None,
        on_progress: Callable[[str], None] | None = None,
    ):
        self._profile = profile
        self._output_dir = Path(output_dir)
        self._api_key = api_key
        self._on_progress = on_progress
        self._prefix = profile.get("prompt_prefix", "")
        self._suffix = profile.get("prompt_suffix", "")
        self._base_url = (
            profile.get("base_url") or profile.get("api_base_url") or self.BASE_URL
        ).rstrip("/")
        try:
            self._poll_interval = float(profile.get("poll_interval", 2) or 2)
        except (TypeError, ValueError):
            self._poll_interval = 2.0
        try:
            self._timeout = float(profile.get("timeout_seconds") or 0)
        except (TypeError, ValueError):
            self._timeout = 0.0
        self._concurrency = profile.get("concurrency", 1)

    def run(self, inputs: list[InputFile]) -> list[OutputFile]:
        self._validate_preflight()

        import requests

        if self._concurrency > 1:
            from . import runner

            return runner.run_batch(self, inputs)

        session = requests.Session()
        session.headers["x-api-key"] = self._resolve_api_key()

        params = dict(self._profile.get("parameters", {}))
        save_alpha = self._save_alpha(params)
        media_type = self._profile.get("media_type", "") or "video"
        self._output_dir.mkdir(parents=True, exist_ok=True)

        results: list[OutputFile] = []
        total = len(inputs)

        for idx, item in enumerate(inputs):
            stem = item.path.stem
            current = idx + 1
            prefix = f"[{current}/{total}]"
            rel_dir = str(item.metadata.get("relative_dir", "") or "")
            dest_dir = self._output_dir / rel_dir if rel_dir else self._output_dir
            ts = self._now_string()
            ext = self._default_extension(media_type)
            expected = dest_dir / f"{ts}-{stem}-{idx}{ext}"

            prompt = f"{self._prefix}{item.prompt}{self._suffix}".strip()
            if not prompt and self._needs_prompt_or_reference(item):
                results.append(
                    OutputFile(
                        source_path=item.path,
                        status="error",
                        error_msg="Empty prompt and no reference image provided",
                        media_type=media_type,
                        expected_path=expected,
                    )
                )
                continue

            if prompt:
                self._emit(f"{prefix} 📝 Input: {item.path.name}")

            try:
                payload = self._build_beeble_payload(params, prompt, item, media_type)
                if self._missing_source(payload):
                    results.append(
                        OutputFile(
                            source_path=item.path,
                            status="error",
                            error_msg=f"Missing source media ({self._source_key()} required)",
                            media_type=media_type,
                            expected_path=expected,
                        )
                    )
                    continue

                job_id, saved = self._run_job(
                    session,
                    payload,
                    media_type,
                    stem,
                    idx,
                    prefix,
                    current,
                    total,
                    rel_dir,
                    expected,
                    save_alpha=save_alpha,
                )
                if not saved:
                    results.append(
                        OutputFile(
                            source_path=item.path,
                            status="error",
                            error_msg="No output returned from Beeble",
                            media_type=media_type,
                            expected_path=expected,
                        )
                    )
                else:
                    for saved_path in saved:
                        results.append(
                            OutputFile(
                                source_path=item.path,
                                path=saved_path,
                                status="ok",
                                media_type=media_type,
                                metadata={"api_payload": payload, "job_id": job_id},
                            )
                        )
                    continue

            except Exception as exc:
                self._emit(f"{prefix} Error: {exc}", level="error", current=current, total=total)
                results.append(
                    OutputFile(
                        source_path=item.path,
                        status="error",
                        error_msg=str(exc),
                        media_type=media_type,
                        expected_path=expected,
                    )
                )

        return results

    def _build_beeble_payload(
        self, params: dict, prompt: str, item: InputFile, media_type: str
    ) -> dict:
        # A blank setting means "not set": leave it out rather than send it.
        params = {
            k: v
            for k, v in params.items()
            if v is not None and not (isinstance(v, str) and not v.strip())
        }
        if self._product():
            return self._build_product_payload(params, prompt, item, media_type)
        payload = dict(params)
        payload.pop("prompt_prefix", None)
        payload.pop("prompt_suffix", None)
        payload["generation_type"] = self._generation_type(params, media_type)
        if prompt:
            payload["prompt"] = prompt
        source_key = self._source_key()
        source = payload.get(source_key)
        if not source and item.reference_urls:
            source = item.reference_urls[0]
        if source:
            payload[source_key] = source
        for slot, urls in item.references.items():
            if not urls:
                continue
            payload[slot] = urls[0] if isinstance(urls, list) else urls
        return payload

    def _generation_type(self, params: dict, media_type: str) -> str:
        explicit = params.get("generation_type")
        if explicit in ("image", "video"):
            return explicit
        return media_type if media_type in ("image", "video") else "video"

    def _source_key(self) -> str:
        """Primary input key: profile's image_url_param, else reference_param,
        else the provider default source_uri."""
        for key in ("image_url_param", "reference_param"):
            value = self._profile.get(key)
            if value:
                return str(value)
        return "source_uri"

    def _save_alpha(self, params: dict) -> bool:
        """Whether to also download the job's alpha matte.

        Read from the profile's parameters (``save_alpha: true``), else the
        top-level ``save_alpha`` key. The flag is consumed here and never
        sent to the API.
        """
        value = params.pop("save_alpha", None)
        if value is None:
            value = self._profile.get("save_alpha")
        return bool(value)

    def _now_string(self) -> str:
        return datetime.now().strftime("%y%m%d_%H%M%S")

    def _run_job(
        self,
        session,
        payload: dict,
        media_type: str,
        stem: str,
        idx: int,
        prefix: str,
        current: int,
        total: int,
        rel_dir: str,
        expected: Path,
        save_alpha: bool = False,
    ) -> tuple[str, list[Path]]:
        product = self._product()
        create_path = PRODUCT_CREATE_PATH.format(product=product) if product else _CREATE_PATH
        job_path = PRODUCT_JOB_PATH if product else _JOB_PATH
        response = session.post(f"{self._base_url}{create_path}", json=payload, timeout=60)
        if not response.ok:
            raise RuntimeError(self._error_text(response, f"Beeble HTTP {response.status_code}"))
        body = response.json()
        job_id = body.get("id")
        if not job_id:
            raise RuntimeError("No job ID in Beeble response")
        self._emit(f"{prefix} ⏳ Job created: {job_id}")

        started = time.monotonic()
        last_progress = None
        while True:
            if self._timeout and time.monotonic() - started > self._timeout:
                raise RuntimeError(f"Job {job_id} timed out after {self._timeout}s")
            job_response = session.get(
                f"{self._base_url}{job_path.format(job_id=job_id)}", timeout=60
            )
            if not job_response.ok:
                raise RuntimeError(
                    self._error_text(job_response, f"Job poll HTTP {job_response.status_code}")
                )
            job = job_response.json()
            status = job.get("status", "")
            progress = job.get("progress")
            if progress != last_progress:
                last_progress = progress
                self._emit(f"{prefix} ⏳ Job {status} ({progress}%)")
            if status == ("success" if product else "completed"):
                self._emit(f"{prefix} ✅ Job completed")
                output = job.get("outputs" if product else "output") or {}
                render = self._result_url(output)
                if not render:
                    return job_id, []
                saved = self._download(
                    render, media_type, stem, idx, prefix, current, total, rel_dir, payload
                )
                alpha = output.get("alpha")
                if save_alpha and alpha:
                    saved.extend(
                        self._download(
                            alpha,
                            media_type,
                            stem,
                            idx,
                            prefix,
                            current,
                            total,
                            rel_dir,
                            payload,
                            tag="-alpha",
                        )
                    )
                return job_id, saved
            if status == "failed" and not product:
                raise RuntimeError(f"Job failed: {job.get('error') or 'unknown error'}")
            if product and status in PRODUCT_STOPS:
                raise RuntimeError(self._stop_message(job_id, job))
            time.sleep(self._poll_interval)

    def _download(
        self,
        url: str,
        media_type: str,
        stem: str,
        idx: int,
        prefix: str,
        current: int,
        total: int,
        rel_dir: str,
        api_payload: dict | None = None,
        tag: str = "",
    ) -> list[Path]:
        dest_dir = self._output_dir / rel_dir if rel_dir else self._output_dir
        dest_dir.mkdir(parents=True, exist_ok=True)

        ts = datetime.now().strftime("%y%m%d_%H%M%S")
        self._emit(f"{prefix} ⬇️  Downloading...")
        if self._product():
            data = self._fetch_product_result(url)
        else:
            # Windows' system store can lack roots that certifi has.
            try:
                import certifi

                context = ssl.create_default_context(cafile=certifi.where())
            except ImportError:
                context = None
            with urllib.request.urlopen(url, timeout=300, context=context) as stream:
                data = stream.read()
        ext = self._sniff_extension(data, media_type)
        dest = dest_dir / f"{ts}-{stem}-{idx}{tag}{ext}"
        write_atomic(dest, data)
        self._emit(
            f"{prefix} 💾 Saved: {dest.name}",
            current=current,
            total=total,
            saved_path=dest,
            api_payload=api_payload,
        )
        return [dest]

    def _sniff_extension(self, data: bytes, media_type: str) -> str:
        for magic, ext in (
            (b"\xff\xd8\xff", ".jpg"),
            (b"\x89PNG\r\n\x1a\n", ".png"),
            (b"GIF87a", ".gif"),
            (b"GIF89a", ".gif"),
        ):
            if data.startswith(magic):
                return ext
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return ".webp"
        if data[4:8] == b"ftyp":
            return ".mp4"
        if data.startswith(b"PK\x03\x04"):
            return ".zip"
        if data.startswith(b"\x76\x2f\x31\x01"):
            return ".exr"
        return self._default_extension(media_type)

    def _error_text(self, response, fallback: str) -> str:
        try:
            data = response.json()
            error = data.get("error") or {}
            message = error.get("message") or data.get("message") or ""
            return message or fallback
        except ValueError:
            return fallback

    def _validate_preflight(self):
        if not self._profile.get("endpoint"):
            raise EngineError("Missing or empty 'endpoint' in profile")
        if (
            isinstance(self._concurrency, bool)
            or not isinstance(self._concurrency, int)
            or self._concurrency < 1
        ):
            raise EngineError(
                f"Invalid 'concurrency' in profile: {self._concurrency!r} — "
                "must be a whole number >= 1"
            )
        try:
            importlib.import_module("requests")
        except ImportError:
            raise EngineError("requests not installed. Run: pip install requests") from None
        if not self._resolve_api_key():
            raise EngineError(f"{self.API_KEY_ENV_VAR} not set in environment or .env file")

    def _resolve_api_key(self) -> str:
        if self._api_key:
            return self._api_key
        return os.environ.get(self.API_KEY_ENV_VAR, "")

    def _emit(
        self,
        message: str,
        level: str = "info",
        current: int = 0,
        total: int = 0,
        saved_path: Path | None = None,
        api_payload: dict | None = None,
    ):
        if self._on_progress:
            self._on_progress(
                ProgressEvent(
                    message=message,
                    level=level,
                    current=current,
                    total=total,
                    saved_path=saved_path,
                    api_payload=api_payload,
                )
            )
