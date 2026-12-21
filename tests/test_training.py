import pytest
import torch

from eval.benchmark import metrics
from train.common import response_budget
from train.grpo import advantages, grpo_loss


def test_grpo_group_advantages_and_update_direction():
    scores = advantages(torch.tensor([0., 1.]))
    assert scores.tolist() == [-1, 1]
    assert advantages(torch.tensor([1., 1.])).tolist() == [0, 0]
    current = torch.zeros(2, requires_grad=True)
    old = torch.zeros_like(current)
    loss = grpo_loss(current, old, old, scores, 0.02)
    loss.backward()
    assert current.grad.tolist() == pytest.approx([0.5, -0.5])


def test_metric_denominators():
    rows = [
        {"expected": "click", "predicted": "click", "reward": 0, "latency_ms": 40, "output_tokens": 30},
        {"expected": "click", "predicted": "not_found", "reward": 0, "latency_ms": 20, "output_tokens": 12},
        {"expected": "not_found", "predicted": "not_found", "reward": 1, "latency_ms": 80, "output_tokens": 11},
        {"expected": "hotkey", "predicted": None, "reward": 0, "latency_ms": 30, "output_tokens": 36},
    ]
    result = metrics(rows)
    assert result["click_accuracy"] == 0
    assert result["not_found_precision"] == 0.5
    assert result["not_found_recall"] == 1
    assert result["false_refusal_rate"] == 0.3333
    assert result["action_type_accuracy"] == 0.5
    assert result["invalid_outputs"] == 1
    assert result["p50_latency_ms"] == 35
    assert result["p95_latency_ms"] == 80
    assert result["p50_output_tokens"] == 21
    assert result["p95_output_tokens"] == 36
    assert result["total_output_tokens"] == 89


def test_response_budget_without_access_to_expected_action():
    assert response_budget({"kind": "direct"}, 96) == response_budget({"kind": "absent"}, 96) == 44
    assert response_budget({"kind": "compose", "history": [{"action": "click"}]}, 96) == 80
    assert response_budget({"kind": "literal", "history": [{"action": "click"}]}, 96) == 64
    assert response_budget({"kind": "compose", "history": [{"action": "type"}]}, 96) == 44
    assert response_budget({"kind": "trajectory"}, 48) == 76


@pytest.mark.parametrize(("kind", "history", "cap", "native_tokens"), [
    ("direct", [], 96, 40),
    ("absent", [], 96, 42),
    ("literal", [], 64, 42),
    ("trajectory", [], 64, 72),
])
def test_response_budget_fits_native_completion(kind, history, cap, native_tokens):
    assert response_budget({"kind": kind, "history": history}, cap) >= native_tokens
