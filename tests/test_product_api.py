import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine_beeble import Engine, InputFile  # noqa: E402
from tests.test_engine import MP4_BYTES, _job_response, _requests_mock  # noqa: E402

SHOT = "https://s.example/shot.mp4"


def _run(tmp_path, endpoint, item, parameters=None, final=None, profile=None):
    with _requests_mock() as (mock_requests, mock_session):
        mock_session.post.return_value = _job_response({"id": "dap_1", "status": "processing"})
        mock_session.get.return_value = _job_response(
            final or {"id": "dap_1", "status": "success", "outputs": {"render": "https://x/r.mp4"}}
        )
        mock_requests.get.return_value = MagicMock(content=MP4_BYTES)
        full = {
            "endpoint": endpoint,
            "media_type": "video",
            "image_url_param": "source",
            "parameters": parameters or {},
        }
        full.update(profile or {})
        with patch.dict("os.environ", {"BEEBLE_API_KEY": "test-key"}), patch("time.sleep"):
            results = Engine(full, tmp_path).run([item])
        return results, mock_session, mock_requests


def _body(session):
    return session.post.call_args.kwargs["json"]


def test_posts_product_job_and_polls_product_jobs(tmp_path):
    item = InputFile(path=Path("b.md"), prompt="warm", reference_urls=[SHOT])
    results, session, _ = _run(tmp_path, "switchx/switchx-3.0", item, {"max_resolution": 2160})
    assert session.post.call_args.args[0] == "https://api.beeble.ai/v1/products/switchx/jobs"
    assert session.get.call_args.args[0] == "https://api.beeble.ai/v1/product-jobs/dap_1"
    body = _body(session)
    assert body["model_id"] == "switchx-3.0"
    assert body["billing_unit"] == "credits"
    assert body["idempotency_key"]
    assert body["inputs"] == {
        "max_resolution": 2160,
        "generation_type": "video",
        "prompt": "warm",
        "source": SHOT,
    }
    assert results[0].status == "ok"
    assert results[0].path.read_bytes() == MP4_BYTES


def test_job_id_kept_in_output_metadata(tmp_path):
    item = InputFile(path=Path("b.md"), prompt="warm", reference_urls=[SHOT])
    results, _, _ = _run(tmp_path, "switchx/switchx-2.0", item)
    assert results[0].metadata["job_id"] == "dap_1"


def test_request_fields_go_beside_inputs(tmp_path):
    item = InputFile(path=Path("b.md"), prompt="warm", reference_urls=[SHOT])
    params = {"idempotency_key": "k1", "max_credits": 50, "callback_url": "https://h.example/cb"}
    _, session, _ = _run(tmp_path, "switchx/switchx-1.0", item, params)
    body = _body(session)
    assert body["idempotency_key"] == "k1"
    assert body["max_credits"] == 50
    assert body["callback_url"] == "https://h.example/cb"
    assert not set(params) & set(body["inputs"])


def test_slots_route_and_additional_references_stay_a_list(tmp_path):
    refs = {
        "reference_image": ["https://r.example/ref.png"],
        "additional_reference_image": ["https://r.example/a.png", "https://r.example/b.png"],
        "alpha": ["https://r.example/mask.mp4"],
    }
    item = InputFile(path=Path("b.md"), prompt="warm", reference_urls=[SHOT], references=refs)
    _, session, _ = _run(tmp_path, "switchx/switchx-3.0", item)
    inputs = _body(session)["inputs"]
    assert inputs["reference_image"] == "https://r.example/ref.png"
    assert inputs["additional_reference_image"] == refs["additional_reference_image"]
    assert inputs["alpha"] == "https://r.example/mask.mp4"


def test_finish_sends_only_parent_and_target_even_with_a_link(tmp_path):
    item = InputFile(
        path=Path("b.md"),
        prompt="the earlier prompt",
        reference_urls=[SHOT],
        references={"reference_image": ["https://r.example/ref.png"]},
    )
    params = {"parent_job_id": "dap_parent", "target_resolution": 2160}
    results, session, _ = _run(tmp_path, "switchx_finish/switchx-2.0", item, params)
    assert session.post.call_args.args[0] == "https://api.beeble.ai/v1/products/switchx_finish/jobs"
    assert _body(session)["inputs"] == params
    assert results[0].status == "ok"


def test_promptless_product_does_not_send_prompt(tmp_path):
    item = InputFile(path=Path("b.md"), prompt="ignored", reference_urls=[SHOT])
    results, session, _ = _run(tmp_path, "background_remover/matanyone", item,
                               final={"id": "dap_1", "status": "success",
                                      "outputs": {"alpha": "https://x/a.mp4"}})
    assert _body(session)["inputs"] == {"generation_type": "video", "source": SHOT}
    assert results[0].status == "ok"


def test_saves_the_product_result_not_the_preview(tmp_path):
    item = InputFile(path=Path("b.md"), prompt="", reference_urls=[SHOT])
    outputs = {"hdr_preview": "https://x/p.webp", "hdr": "https://x/h.exr", "source": "https://x/s.mp4"}
    results, _, mock_requests = _run(tmp_path, "sdr_to_hdr/sdr-to-hdr-2", item,
                                     final={"id": "dap_1", "status": "success", "outputs": outputs})
    assert [c.args[0] for c in mock_requests.get.call_args_list] == ["https://x/h.exr"]
    assert results[0].status == "ok"


def test_each_product_saves_its_own_output_even_beside_a_render(tmp_path):
    item = InputFile(path=Path("b.md"), prompt="", reference_urls=[SHOT])
    outputs = {"render": "https://x/r.mp4", "alpha": "https://x/a.mp4", "all": "https://x/all.zip"}
    for endpoint, want in (("background_remover/matanyone", "https://x/a.mp4"),
                           ("vfx_passes/switchlight-3", "https://x/all.zip")):
        _, _, mock_requests = _run(tmp_path, endpoint, item,
                                   final={"id": "dap_1", "status": "success", "outputs": outputs})
        assert [c.args[0] for c in mock_requests.get.call_args_list] == [want]


def test_missing_source_is_an_error_before_posting(tmp_path):
    item = InputFile(path=Path("b.md"), prompt="warm")
    results, session, _ = _run(tmp_path, "switchx/switchx-1.0", item)
    assert results[0].status == "error"
    assert "Missing source media (source required)" in results[0].error_msg
    session.post.assert_not_called()


def test_stop_statuses_carry_beebles_reason(tmp_path):
    item = InputFile(path=Path("b.md"), prompt="warm", reference_urls=[SHOT])
    for status, words in (("failed", "failed"), ("cancelled", "was cancelled"),
                          ("credit_required", "needs more Beeble credits")):
        final = {"id": "dap_1", "status": status, "error": {"message": "Source too long"}}
        results, _, _ = _run(tmp_path, "switchx/switchx-1.0", item, final=final)
        assert results[0].status == "error"
        assert results[0].error_msg == f"Beeble job dap_1 {words}: Source too long"


def test_parallel_run_keeps_job_id_and_finish_inputs(tmp_path):
    item = InputFile(path=Path("b.md"), prompt="earlier", reference_urls=[SHOT])
    params = {"parent_job_id": "dap_parent", "target_resolution": 1080}
    results, session, _ = _run(tmp_path, "switchx_finish/switchx-3.0", item,
                               params, profile={"concurrency": 2})
    assert _body(session)["inputs"] == params
    assert results[0].metadata["job_id"] == "dap_1"


def test_blank_settings_are_left_out_and_zero_and_false_stay(tmp_path):
    item = InputFile(path=Path("b.md"), prompt="warm", reference_urls=[SHOT])
    params = {"seed": "", "mode": " ", "max_credits": None, "callback_url": "", "camera_tracking": False, "x": 0}
    _, session, _ = _run(tmp_path, "switchx/switchx-2.0", item, params)
    body = _body(session)
    sent = {**body, **body["inputs"]}
    assert not {"seed", "mode", "max_credits", "callback_url"} & set(sent)
    assert sent["camera_tracking"] is False and sent["x"] == 0

