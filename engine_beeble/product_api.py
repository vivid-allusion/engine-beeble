"""Beeble's Product API: POST /v1/products/{product}/jobs, polled at /v1/product-jobs/{id}."""

import uuid

from .datatypes import InputFile

PRODUCT_CREATE_PATH = "/products/{product}/jobs"
PRODUCT_JOB_PATH = "/product-jobs/{job_id}"
_PRODUCT_REQUEST_FIELDS = ("billing_unit", "idempotency_key", "max_credits", "callback_url")
# Beeble's product pages document no prompt input for these.
_PROMPTLESS_PRODUCTS = ("switchx_finish", "background_remover", "vfx_passes", "sdr_to_hdr")
_LIST_SLOTS = ("additional_reference_image",)
PRODUCT_OUTPUTS = {
    "switchx": "render",
    "switchx_finish": "render",
    "reframe": "render",
    "background_remover": "alpha",
    "vfx_passes": "all",
    "sdr_to_hdr": "hdr",
}
PRODUCT_STOPS = {
    "failed": "failed",
    "cancelled": "was cancelled",
    "credit_required": "needs more Beeble credits",
}


class BeebleProductHelper:
    def _product(self) -> str:
        """Product API endpoints are "<product>/<model_id>"; the SwitchX API's have no slash."""
        endpoint = str(self._profile.get("endpoint", ""))
        return endpoint.split("/", 1)[0] if "/" in endpoint else ""

    def _needs_prompt_or_reference(self, item: InputFile) -> bool:
        if self._product() not in ("", "switchx"):
            return False
        refs = item.references or {}
        return not (refs.get("reference_image_uri") or refs.get("reference_image"))

    def _missing_source(self, payload: dict) -> bool:
        product = self._product()
        if product == "switchx_finish":
            return False
        if product:
            return not payload["inputs"].get("source")
        return not payload.get(self._source_key())

    def _build_product_payload(
        self, params: dict, prompt: str, item: InputFile, media_type: str
    ) -> dict:
        product = self._product()
        body = {"model_id": self._profile["endpoint"].split("/", 1)[1], "billing_unit": "credits"}
        inputs = {}
        for key, value in params.items():
            if key in ("prompt_prefix", "prompt_suffix"):
                continue
            (body if key in _PRODUCT_REQUEST_FIELDS else inputs)[key] = value
        if not body.get("idempotency_key"):
            body["idempotency_key"] = str(uuid.uuid4())
        body["inputs"] = inputs
        if product == "switchx_finish":
            return body
        inputs["generation_type"] = self._generation_type(params, media_type)
        if prompt and product not in _PROMPTLESS_PRODUCTS:
            inputs["prompt"] = prompt
        if not inputs.get("source") and item.reference_urls:
            inputs["source"] = item.reference_urls[0]
        for slot, urls in item.references.items():
            if not urls:
                continue
            if isinstance(urls, list) and slot not in _LIST_SLOTS:
                urls = urls[0]
            inputs[slot] = urls
        return body

    def _stop_message(self, job_id: str, job: dict) -> str:
        error = job.get("error") or {}
        reason = error.get("message") or error.get("detail") or error.get("code")
        message = f"Beeble job {job_id} {PRODUCT_STOPS[job['status']]}"
        return f"{message}: {reason}" if reason else message

    def _result_url(self, output: dict) -> str | None:
        url = output.get(PRODUCT_OUTPUTS.get(self._product(), "render"))
        return url if isinstance(url, str) else None

    def _fetch_product_result(self, url: str) -> bytes:
        import requests

        response = requests.get(url, timeout=300)
        response.raise_for_status()
        return response.content
